#!/bin/bash
# What happens to an older kernel on an installed system: run as root inside the test VM by
# vm/boot_check.py (`vm/emvm check ANSWERS kernels.sh`). Needs the network; changes the system.
#
# Installs the previous stable gentoo-kernel-bin next to the current one (the situation after a
# kernel update), then shows what `emerge --depclean` removes and what it leaves on the ESP,
# and that a kernel added to @world by slot is kept. Run it again after a reboot to see the
# boot still works. Reports facts rather than pass/fail, except for the setup itself.
set -u
export SYSTEMD_PAGER= PAGER=cat  # the serial console is a terminal: no pagers
fail=0
run() { echo "# $*"; "$@" 2>&1 | sed 's/^/    /'; return "${PIPESTATUS[0]}"; }
state() {
	echo "== $1"
	echo "running: $(uname -r)"
	echo "installed: $(cd /var/db/pkg/sys-kernel && ls -d gentoo-kernel-bin-* | tr '\n' ' ')"
	echo "modules: $(ls /lib/modules | tr '\n' ' ')"
	echo "ESP: $(cd /efi && ls -d */*/ 2>/dev/null | grep -v '^EFI\|^loader' | tr '\n' ' ')"
	echo "entries: $(ls /efi/loader/entries | tr '\n' ' ')"
	echo "world: $(grep gentoo-kernel-bin /var/lib/portage/world | tr '\n' ' ')"
}

repo=/var/db/repos/gentoo/sys-kernel/gentoo-kernel-bin
cur=$(portageq best_version / sys-kernel/gentoo-kernel-bin | sed 's/.*gentoo-kernel-bin-//')
old=$(cd "$repo" && grep -l 'KEYWORDS=.*[" ]amd64' gentoo-kernel-bin-*.ebuild |
	sed 's/gentoo-kernel-bin-//; s/\.ebuild$//' | sort -V | awk -v c="$cur" '$0 != c' |
	while read -r v; do [[ $(printf '%s\n%s\n' "$v" "$cur" | sort -V | tail -n 1) == "$cur" ]] && echo "$v"; done |
	tail -n 1)
echo "current kernel package $cur, previous stable $old"
[[ -n $old ]] || { echo "CHECK-RESULT: FAIL"; exit 0; }

state "before"
if [[ ! -d /var/db/pkg/sys-kernel/gentoo-kernel-bin-$old ]]; then
	run emerge --oneshot --getbinpkg --quiet-build "=sys-kernel/gentoo-kernel-bin-$old" || fail=1
fi
state "with two kernels installed"
run bootctl list --no-pager

echo "== what depclean would remove (old kernel not in @world)"
run emerge --pretend --depclean

echo "== keeping a known-good kernel: add it to @world by slot"
run emerge --noreplace "sys-kernel/gentoo-kernel-bin:$old" || fail=1
run emerge --pretend --depclean
state "after pinning"

echo "== unpinning and depcleaning for real"
run emerge --deselect "sys-kernel/gentoo-kernel-bin:$old"
run emerge --depclean
state "after depclean"
for d in /efi/*/"$old"*/; do
	[[ -d $d ]] && echo "LEFT ON THE ESP: $d (modules: $(ls -d /lib/modules/"$old"* 2>/dev/null || echo none))"
done
run bootctl list --no-pager

echo "CHECK-RESULT: $([[ $fail == 0 ]] && echo PASS || echo FAIL)"
