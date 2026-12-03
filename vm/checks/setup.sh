#!/bin/bash
# The Extras and printing setup on an installed system (see tuning.setup_features). Run as root
# inside the test VM by vm/boot_check.py (`vm/emvm check ANSWERS setup.sh`), with the installed
# user's name as $1, who is logged in on the serial console. Read-only: changes nothing.
#
# Checks what each answers file turns on: desktop defaults with a desktop, SSH and a static
# address where the answers ask for them. Prints "CHECK ok/FAILED" lines and CHECK-RESULT.
set -u
export SYSTEMD_PAGER= PAGER=cat
user=$1
fail=0
out=$(mktemp)
ok() { echo "CHECK ok: $*"; }
bad() { echo "CHECK FAILED: $*"; fail=1; }
check() {
	local what=$1; shift
	if "$@" >"$out" 2>&1; then ok "$what"; else bad "$what"; sed 's/^/    /' "$out"; fi
}
refuse() {
	local what=$1; shift
	if "$@" >"$out" 2>&1; then bad "$what (it succeeded)"; sed 's/^/    /' "$out"; else ok "$what"; fi
}
equals() { if [[ $2 == "$3" ]]; then ok "$1"; else bad "$1: expected '$2', got '$3'"; fi; }
installed() { [[ -n $(qlist -Ie "$1" 2>/dev/null) ]]; }

echo "== always (on by default)"
equals "home directory is private" "700" "$(stat -c %a "/home/$user")"
check "login.defs sets HOME_MODE for later users" grep -qE '^HOME_MODE\s+0700' /etc/login.defs
check "zz-autounmask files" test -f /etc/portage/package.use/zz-autounmask -a -f /etc/portage/package.accept_keywords/zz-autounmask
check "eix has a database" eix -e --only-names sys-apps/portage
check "portage-utils (qlist)" qlist -I sys-apps/portage
equals "next-steps file, owned by the user" "$user" "$(stat -c %U "/home/$user/gentoo-next-steps.md")"

if [[ -e /etc/systemd/system/display-manager.service ]]; then
	echo "== desktop defaults"
	check "PipeWire enabled for every user" test -L /etc/systemd/user/sockets.target.wants/pipewire.socket
	check "pipewire-pulse enabled for every user" test -L /etc/systemd/user/sockets.target.wants/pipewire-pulse.socket
	check "wireplumber enabled for every user" sh -c 'ls /etc/systemd/user/*.wants/wireplumber.service'
	check "PipeWire runs in the user's session" systemctl --user --machine="$user@" is-active pipewire.socket
	check "rtkit is installed" installed sys-auth/rtkit
	check "Flathub remote" sh -c 'flatpak remotes --columns=name | grep -qx flathub'
	check "prebuilt qtwebengine (bindist)" grep -qx 'dev-qt/qtwebengine bindist' /etc/portage/package.use/qtwebengine_bindist
	echo "== printing"
	check "user is in lpadmin" sh -c "id -nG '$user' | tr ' ' '\n' | grep -qx lpadmin"
	check "avahi-daemon is running" systemctl is-active avahi-daemon
	check "resolved leaves mDNS to avahi" sh -c 'systemd-analyze cat-config systemd/resolved.conf | grep -qx "MulticastDNS=no"'
	check "nsswitch asks mDNS" grep -qE '^hosts:.*mdns_minimal \[NOTFOUND=return\]' /etc/nsswitch.conf
	check "this machine's .local name resolves" getent hosts "$(hostname).local"
	refuse "avahi doesn't advertise SSH" test -e /etc/avahi/services/ssh.service
	check "cups.socket is enabled" systemctl is-enabled cups.socket
fi

if systemctl is-enabled ufw >/dev/null 2>&1; then
	echo "== firewall"
	check "ufw.conf ENABLED=yes" grep -qx 'ENABLED=yes' /etc/ufw/ufw.conf
	check "firewall is active" sh -c 'ufw status | grep -q "Status: active"'
	check "incoming is denied by default" sh -c 'ufw status verbose | grep -q "deny (incoming)"'
	if installed net-dns/avahi; then
		check "firewall allows mDNS (printing)" sh -c 'ufw status | grep -q "^5353/udp .*ALLOW"'
	fi
	if systemctl is-enabled sshd >/dev/null 2>&1; then
		check "firewall allows SSH" sh -c 'ufw status | grep -q "^22/tcp .*ALLOW"'
		check "and over IPv6" sh -c 'ufw status | grep -q "^22/tcp (v6) .*ALLOW"'
	fi
fi

if systemctl is-enabled sshd >/dev/null 2>&1; then
	echo "== SSH server"
	check "sshd is running" systemctl is-active sshd
	# sshd -T prints lower-case names in older OpenSSH, mixed case in newer
	equals "no root login" "permitrootlogin no" "$(sshd -T | grep -i '^permitrootlogin ' | tr A-Z a-z)"
	if [[ -s /home/$user/.ssh/authorized_keys ]]; then
		equals "keys only" "passwordauthentication no" "$(sshd -T | grep -i '^passwordauthentication ' | tr A-Z a-z)"
		equals "authorized_keys is the user's, 600" "$user 600" "$(stat -c '%U %a' "/home/$user/.ssh/authorized_keys")"
	fi
fi

conn=/etc/NetworkManager/system-connections/wired-static.nmconnection
if [[ -e $conn ]]; then
	echo "== static address"
	addr=$(sed -n 's/^address1=\([^,]*\).*/\1/p' "$conn")
	equals "connection file is root's, 600" "root 600" "$(stat -c '%U %a' "$conn")"
	check "the wired device has $addr" sh -c "nmcli -g IP4.ADDRESS device show | grep -qx '$addr'"
	check "the connection is active" sh -c "nmcli -g NAME connection show --active | grep -qx 'Wired (static)'"
fi

echo "CHECK-RESULT: $([[ $fail == 0 ]] && echo PASS || echo FAIL)"
