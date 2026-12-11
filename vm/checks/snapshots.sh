#!/bin/bash
# Snapshot and recovery checks on an installed system. Run as root inside the test VM by
# vm/boot_check.py (vm/emvm test/check), with the installed user's name as $1. Changes the
# system (creates snapshots, files and a second user): for disposable test VMs only.
#
# Prints "CHECK ok: ..." / "CHECK FAILED: ..." per check and a final CHECK-RESULT line.
set -u
export SYSTEMD_PAGER= PAGER=cat  # the serial console is a terminal: no pagers
user=$1
home=/home/$user
other=emvmother  # a second, non-admin user
fail=0
out=$(mktemp)

ok() { echo "CHECK ok: $*"; }
bad() { echo "CHECK FAILED: $*"; fail=1; }
# check DESCRIPTION COMMAND...: passes if the command succeeds
check() {
	local what=$1; shift
	if "$@" >"$out" 2>&1; then ok "$what"; else bad "$what"; sed 's/^/    /' "$out"; fi
}
# refuse DESCRIPTION COMMAND...: passes if the command fails
refuse() {
	local what=$1; shift
	if "$@" >"$out" 2>&1; then bad "$what (it succeeded)"; sed 's/^/    /' "$out"; else ok "$what"; fi
}
equals() {  # equals DESCRIPTION EXPECTED ACTUAL
	if [[ $2 == "$3" ]]; then ok "$1"; else bad "$1: expected '$2', got '$3'"; fi
}
# in_snapshot USER N read|write PATH: open snapshot N's root as root, drop to USER, then read or
# create PATH relative to it. Checks on the way that USER cannot list /home/.snapshots itself.
in_snapshot() {
	python3 -I - "$@" <<'PY'
import os, pwd, sys
user, n, op, rel = sys.argv[1:5]
root = os.open(f"/home/.snapshots/{n}/snapshot", os.O_PATH | os.O_DIRECTORY)
pw = pwd.getpwnam(user)
os.setgroups(os.getgrouplist(user, pw.pw_gid)); os.setgid(pw.pw_gid); os.setuid(pw.pw_uid)
try:
    os.listdir("/home/.snapshots")
    sys.exit("the user could list /home/.snapshots")
except PermissionError:
    pass
if op == "read":
    sys.stdout.write(os.read(os.open(rel, os.O_RDONLY, dir_fd=root), 4096).decode().strip())
else:
    os.open(rel, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=root)
PY
}

# Snapshot numbers of a config, optionally only those with a given cleanup algorithm.
numbers() {
	snapper --csvout --no-headers -c "$1" list --columns number,cleanup |
		awk -F, -v c="${2-}" '$1 != 0 && (c == "" || $2 == c) {print $1}'
}
count() { numbers "$@" | wc -l; }
setting() { sed -n "s/^$2=\"\(.*\)\"$/\1/p" "/etc/snapper/configs/$1"; }

echo "== snapper $(snapper --version | head -n 1), kernel $(uname -r)"

echo "== configuration"
equals "configs listed" "home,/home root,/" \
	"$(snapper --csvout --no-headers list-configs --columns config,subvolume | sort | tr '\n' ' ' | sed 's/ $//')"
equals "SNAPPER_CONFIGS" 'SNAPPER_CONFIGS="root home"' "$(cat /etc/conf.d/snapper)"
equals "home: timeline on" "yes yes" "$(setting home TIMELINE_CREATE) $(setting home TIMELINE_CLEANUP)"
equals "home: retention 24/7/4/3/0" "24 7 4 3 0" "$(for k in HOURLY DAILY WEEKLY MONTHLY YEARLY; do
	setting home TIMELINE_LIMIT_$k; done | tr '\n' ' ' | sed 's/ $//')"
equals "root: timeline off" "no no" "$(setting root TIMELINE_CREATE) $(setting root TIMELINE_CLEANUP)"
for c in root home; do
	equals "$c: only root may use snapper" "" "$(setting $c ALLOW_USERS)$(setting $c ALLOW_GROUPS)"
done
check "/home/.snapshots is a btrfs subvolume" btrfs subvolume show /home/.snapshots
equals "/home/.snapshots is snapper's root:root 750" "750 root:root" "$(stat -c '%a %U:%G' /home/.snapshots)"
for t in snapper-timeline.timer snapper-cleanup.timer; do
	check "$t enabled and active" systemctl is-active --quiet "$t"
done
refuse "no portage hook for pre/post snapshots" grep -rqs snapper /etc/portage/bashrc

echo "== layout: what is left out of snapshots, what stays in /"
refuse "fstab's comment names no snapshot" sh -c "grep '^#' /etc/fstab | grep -q '\.snapshots/'"
for p in /var/db/pkg /var/lib/portage /var/cache/edb /opt /usr/local; do
	[[ -e $p ]] && equals "$p is in the root subvolume" "/" "$(findmnt -no TARGET -T "$p")"
done
equals "~/.cache is a subvolume" "256" "$(stat -c %i "$home/.cache")"
equals "~/.cache is the user's, mode 700" "$user 700" "$(stat -c '%U %a' "$home/.cache")"
runuser -u "$user" -- sh -c 'echo cached > ~/.cache/emvm-test'
k=$(snapper -c home create --description 'emvm cache test' --print-number)
equals "a home snapshot has ~/.cache empty" "" "$(ls -A "/home/.snapshots/$k/snapshot/$user/.cache")"
rm -f "$home/.cache/emvm-test"
snapper -c home delete "$k"
if [[ -x /usr/bin/flatpak ]]; then
	equals "/var/lib/flatpak is @flatpak" "/@flatpak" "$(findmnt -no FSROOT /var/lib/flatpak)"
	check "Flathub remote is in it" sh -c "flatpak remotes --system --columns=name | grep -qx flathub"
else
	refuse "no @flatpak without Flatpak" findmnt /var/lib/flatpak
fi

echo "== timer: what snapper-timeline.timer runs"
home_before=$(count home timeline) root_before=$(count root timeline)
# --wait: the service is Type=simple, so a plain start returns before the snapshot exists
check "snapper-timeline.service runs" systemctl start --wait snapper-timeline.service
equals "a new home timeline snapshot" $((home_before + 1)) "$(count home timeline)"
equals "no root timeline snapshot" "$root_before" "$(count root timeline)"
check "snapper-cleanup.service runs" systemctl start --wait snapper-cleanup.service

echo "== file recovery"
runuser -u "$user" -- sh -c "mkdir -p ~/Documents && echo 'original text' > ~/Documents/report.txt &&
	echo 'keep me' > ~/Documents/notes.txt"
n=$(snapper -c home create --description 'emvm recovery test' --print-number)
runuser -u "$user" -- sh -c "echo 'overwritten' > ~/Documents/report.txt && rm ~/Documents/notes.txt"
equals "snapshot $n has the original" "original text" "$(cat /home/.snapshots/$n/snapshot/$user/Documents/report.txt)"
# A deleted file, copied back with its owner and mode
check "copy a deleted file back" cp -a "/home/.snapshots/$n/snapshot/$user/Documents/notes.txt" "$home/Documents/"
equals "restored content" "keep me" "$(cat "$home/Documents/notes.txt")"
equals "restored owner" "$user" "$(stat -c %U "$home/Documents/notes.txt")"
# An overwritten file, put back in place by snapper
check "undochange an overwritten file" snapper -c home undochange "$n..0" "$home/Documents/report.txt"
equals "undone content" "original text" "$(cat "$home/Documents/report.txt")"
equals "undone owner" "$user" "$(stat -c %U "$home/Documents/report.txt")"
# A deleted file, brought back by snapper
rm "$home/Documents/notes.txt"
check "undochange a deleted file" snapper -c home undochange "$n..0" "$home/Documents/notes.txt"
equals "undeleted content and owner" "keep me $user" \
	"$(cat "$home/Documents/notes.txt") $(stat -c %U "$home/Documents/notes.txt")"

echo "== permissions"
id "$other" >/dev/null 2>&1 || useradd --create-home "$other"
runuser -u "$other" -- sh -c 'echo secret > ~/private.txt && chmod 600 ~/private.txt'
m=$(snapper -c home create --description 'emvm permission test' --print-number)
equals "snapshot keeps owner and mode" "$other 600" \
	"$(stat -c '%U %a' "/home/.snapshots/$m/snapshot/$other/private.txt")"
runuser -u "$other" -- sh -c 'echo public > ~/public.txt && chmod 644 ~/public.txt'
m2=$(snapper -c home create --description 'emvm permission test 2' --print-number)
# /home/.snapshots is the one barrier...
refuse "a user cannot list /home/.snapshots" runuser -u "$other" -- ls /home/.snapshots
refuse "the admin user (without sudo) cannot list /home/.snapshots" runuser -u "$user" -- ls /home/.snapshots
refuse "the admin user (without sudo) cannot read another user's old files" \
	runuser -u "$user" -- cat "/home/.snapshots/$m2/snapshot/$other/private.txt"
# ...the snapshot directories under it are readable by everyone (snapper's defaults)...
readable() { (( (8#$(stat -c %a "$1") & 8#$2) == 8#$2 )); }
check "snapshot directory $m2 is world-readable" readable "/home/.snapshots/$m2" 5
check "its info.xml is world-readable" readable "/home/.snapshots/$m2/info.xml" 4
check "the snapshot's root is world-readable" readable "/home/.snapshots/$m2/snapshot" 5
# ...so a process that root hands the snapshot's root to, and that then runs as the user (what
# a privileged helper does for a snapshot browser), sees the user's old files with the user's
# own permissions as they were when the snapshot was taken.
equals "the user reads their own old file through the handed-over snapshot" "secret" \
	"$(in_snapshot "$other" "$m2" read "$other/private.txt")"
equals "the admin user reads theirs" "original text" \
	"$(in_snapshot "$user" "$n" read "$user/Documents/report.txt")"
refuse "but not another user's private old file" in_snapshot "$user" "$m2" read "$other/private.txt"
refuse "nor write into the snapshot, even their own home in it" \
	in_snapshot "$user" "$n" write "$user/Documents/new.txt"
# Homes are 0700 with the private_home Extra (Gentoo's default is 0755): then another user's
# world-readable files are denied in the snapshot as they are live. A browser restricts itself to
# the caller's own home either way.
echo "   (info) another user's world-readable old file through the snapshot: $(
	in_snapshot "$user" "$m2" read "$other/public.txt" 2>/dev/null || echo denied) (home mode $(stat -c %a "/home/$other"))"
refuse "the admin user (without sudo) cannot use snapper" runuser -u "$user" -- snapper -c home list
refuse "the admin user (without sudo) cannot delete snapshots" runuser -u "$user" -- snapper -c home delete "$m"

echo "== root checkpoints"
c=$(snapper -c root create --description 'Before major system change' --print-number)
check "checkpoint $c listed" sh -c "snapper --csvout --no-headers -c root list --columns number | grep -qx $c"
check "checkpoint $c has /etc" test -f "/.snapshots/$c/snapshot/etc/fstab"
check "checkpoint $c deleted" snapper -c root delete "$c"
# snapper's list, not the directory: that can linger for a while after `delete` returns
refuse "checkpoint $c gone" sh -c "snapper --csvout --no-headers -c root list --columns number | grep -qx $c"
d=$(snapper -c root create --cleanup-algorithm number --description 'emvm numbered checkpoint' --print-number)
equals "checkpoint with number cleanup" "$d" "$(numbers root number | tail -n 1)"
snapper -c root delete "$d"

if [[ -x /usr/bin/btrfs-assistant ]]; then
	echo "== desktop: Btrfs Assistant and polkit"
	check "wheel members are polkit admins" grep -q '"unix-group:wheel"' /etc/polkit-1/rules.d/10-admin.rules
	# polkitd starts on demand (gdm asks at boot, sddm doesn't): start it to see it load the rules
	systemctl start polkit.service
	# polkitd also looks in rules directories that need not exist (/run, /usr/local) and logs
	# "Error opening rules directory" for each: not a problem with the rules.
	refuse "polkit loaded its rules without errors" sh -c \
		"journalctl -b --no-pager -u polkit.service | grep -i 'error\|exception' | grep -v 'Error opening rules directory: .*No such file or directory'"
	check "polkit finished loading its rules" sh -c \
		"journalctl -b --no-pager -u polkit.service | grep -q 'Finished loading, compiling and executing'"
	check "btrfs-assistant's privileged helper is installed" test -x /usr/lib/btrfs-assistant/btrfs-assistant-helper
fi

echo "== configuring again (as a resumed install does)"
before=$(numbers home | tr '\n' ' ')
check "create-config is skipped" sh -c \
	'test -e /etc/snapper/configs/home || snapper --no-dbus -c home create-config /home'
check "set-config again" snapper --no-dbus -c home set-config TIMELINE_CREATE=yes TIMELINE_CLEANUP=yes
equals "snapshots kept" "$before" "$(numbers home | tr '\n' ' ')"
equals "one home config" "1" "$(snapper --csvout --no-headers list-configs --columns subvolume | grep -cx /home)"
equals "one /home/.snapshots subvolume" "1" \
	"$(btrfs subvolume list -o /home | grep -c ' path @home/\.snapshots$' || true)"

rm -f "$out"
echo "CHECK-RESULT: $([[ $fail == 0 ]] && echo PASS || echo FAIL)"
