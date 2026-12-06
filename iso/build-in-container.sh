#!/bin/bash
# Runs inside the privileged builder container started by iso/build.sh.
#
#   1. builder: sync the repo, install squashfs/xorriso/mtools from binary packages
#   2. rootfs: verified stage3 + live packages (binary packages), emergence in /opt/emergence
#   3. boot:   one unified kernel image (dracut --uefi, dmsquash-live) on an EFI boot image
#   4. iso:    squashfs root + EFI boot image -> hybrid ISO (CD or USB stick, UEFI only)
set -euo pipefail

SRC=/src
OUT=/out
WORK=/work
ROOT=$WORK/rootfs
STAGING=$WORK/staging
LABEL=EMERGENCE
MIRROR=${MIRROR:-https://distfiles.gentoo.org}
CMDLINE="root=live:CDLABEL=$LABEL rd.live.image rd.live.overlay.overlayfs=1 console=tty0 console=ttyS0,115200"

log() { printf '\n==> %s\n' "$*"; }

in_root() {
	chroot "$ROOT" /usr/bin/env -i HOME=/root TERM=linux LANG=C.UTF-8 \
		PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin \
		CLEAN_DELAY=0 EMERGE_WARNING_DELAY=0 NOCOLOR=true "$@"
}

cleanup() {
	for m in var/cache/binhost var/cache/distfiles var/db/repos/gentoo dev sys proc; do
		mountpoint -q "$ROOT/$m" && umount --recursive --lazy "$ROOT/$m"
	done
	return 0
}
trap cleanup EXIT

# --------------------------------------------------------------------------- builder
log "Preparing the builder"
[[ -d /var/db/repos/gentoo/profiles ]] || emerge-webrsync --quiet
getuto
# xz-capable squashfs-tools: this USE matches a build on the binhost (no compiling).
echo "sys-fs/squashfs-tools lzma lzo" > /etc/portage/package.use/squashfs-tools
FEATURES="getbinpkg" emerge --quiet-build=y --noreplace \
	sys-fs/squashfs-tools dev-libs/libisoburn sys-fs/mtools sys-fs/dosfstools

# --------------------------------------------------------------------------- rootfs
log "Fetching and verifying stage3"
cleanup
rm -rf "$ROOT" "$STAGING"
mkdir -p "$ROOT" "$STAGING/LiveOS" "$WORK/downloads" "$WORK/binhost" "$WORK/distfiles"
tarball=$(PYTHONPATH=$SRC/src python3 -m emergence.stage3 stage3-amd64-systemd "$WORK/downloads" \
	--mirror "$MIRROR")
# Skip the stage3's static device nodes: rootless podman cannot create them, the build
# bind-mounts /dev into the chroot, and the live system gets a devtmpfs at boot.
tar xpf "$tarball" --xattrs-include='*.*' --numeric-owner --exclude='./dev/*' -C "$ROOT"

log "Preparing the chroot"
mount --types proc /proc "$ROOT/proc"
mount --rbind /sys "$ROOT/sys" && mount --make-rslave "$ROOT/sys"
mount --rbind /dev "$ROOT/dev" && mount --make-rslave "$ROOT/dev"
mkdir -p "$ROOT/var/db/repos/gentoo"
mount --bind /var/db/repos/gentoo "$ROOT/var/db/repos/gentoo"
# Binary packages fetched from the binhost (portage keeps them in /var/cache/binhost).
mkdir -p "$ROOT/var/cache/binhost"
mount --bind "$WORK/binhost" "$ROOT/var/cache/binhost"
mount --bind "$WORK/distfiles" "$ROOT/var/cache/distfiles"
cp --dereference /etc/resolv.conf "$ROOT/etc/resolv.conf"

cat >> "$ROOT/etc/portage/make.conf" <<'EOF'

# --- emergence live ISO ---
ACCEPT_LICENSE="-* @FREE @BINARY-REDISTRIBUTABLE"
# No buildpkg: locally built packages are unsigned, and binpkg-request-signature rejects them.
FEATURES="${FEATURES} getbinpkg binpkg-request-signature"
# Keep wget quiet (one line per download instead of a progress bar).
FETCHCOMMAND="wget -t 3 -T 60 -nv -O \"\${DISTDIR}/\${FILE}\" \"\${URI}\""
RESUMECOMMAND="wget -c -t 3 -T 60 -nv -O \"\${DISTDIR}/\${FILE}\" \"\${URI}\""
EOF
cp "$SRC/iso/package.use" "$ROOT/etc/portage/package.use/00-emergence-live"

log "Installing live packages (binary packages)"
in_root getuto
in_root emerge --quiet-build=y --getbinpkg --update --deep --newuse @world
mapfile -t pkgs < <(sed -e 's/#.*//' -e '/^\s*$/d' "$SRC/iso/packages.live")
in_root emerge --quiet-build=y --getbinpkg --noreplace "${pkgs[@]}"

log "Installing emergence into /opt/emergence"
mkdir -p "$ROOT/tmp/emergence-src"
tar -C "$SRC" --exclude=.git --exclude=.venv --exclude=work --exclude=out -cf - . \
	| tar -C "$ROOT/tmp/emergence-src" -xf -
in_root python3 -m venv /opt/emergence
in_root /opt/emergence/bin/pip install --quiet --no-cache-dir /tmp/emergence-src
rm -rf "$ROOT/tmp/emergence-src"
# /usr/local/bin/emergence (from the overlay) runs this venv, or the host's source in vm/emvm dev mode.

log "Configuring the live system"
cp -a "$SRC/iso/overlay/." "$ROOT/"
chmod 0755 "$ROOT/usr/local/sbin/emergence-auto" "$ROOT/usr/local/bin/emergence"
echo "emergence-live" > "$ROOT/etc/hostname"
printf 'en_US.UTF-8 UTF-8\nC.UTF-8 UTF-8\n' > "$ROOT/etc/locale.gen"
in_root locale-gen
echo 'LANG=en_US.UTF-8' > "$ROOT/etc/locale.conf"
: > "$ROOT/etc/machine-id"   # empty: a fresh machine id on every live boot
in_root passwd --delete root
# systemd-resolved: systemd-tmpfiles points /etc/resolv.conf at its stub at boot, so without it
# running there is no DNS at all (NetworkManager leaves a resolved-owned resolv.conf alone).
in_root systemctl enable NetworkManager NetworkManager-wait-online systemd-resolved emergence-auto.service

log "Building the live unified kernel image"
kver=$(ls "$ROOT/usr/lib/modules" | sort -V | tail -n 1)
in_root dracut --force --no-hostonly --kver "$kver" \
	--add "dmsquash-live overlayfs" --compress zstd \
	--uefi --uefi-stub /usr/lib/systemd/boot/efi/linuxx64.efi.stub \
	--kernel-cmdline "$CMDLINE" \
	/tmp/BOOTX64.EFI
mv "$ROOT/tmp/BOOTX64.EFI" "$WORK/BOOTX64.EFI"

log "Cleaning the rootfs"
cleanup
rm -rf "$ROOT"/var/cache/binhost "$ROOT"/var/cache/binpkgs/* "$ROOT"/var/cache/distfiles/* "$ROOT"/var/db/repos/gentoo \
	"$ROOT"/var/tmp/portage "$ROOT"/tmp/* "$ROOT"/usr/src/linux-* "$ROOT"/etc/resolv.conf
mkdir -p "$ROOT/var/db/repos/gentoo"

log "Creating the squashfs image"
mksquashfs "$ROOT" "$STAGING/LiveOS/squashfs.img" -noappend -comp xz -Xbcj x86 -b 1M \
	-wildcards -e 'proc/*' 'sys/*' 'dev/*' 'run/*' 'tmp/*'

log "Creating the EFI boot image"
efi_kib=$(( $(stat -c %s "$WORK/BOOTX64.EFI") / 1024 + 8192 ))
rm -f "$WORK/efiboot.img"
mkfs.fat -C -n EFIBOOT "$WORK/efiboot.img" "$efi_kib"
mmd -i "$WORK/efiboot.img" ::/EFI ::/EFI/BOOT
mcopy -i "$WORK/efiboot.img" "$WORK/BOOTX64.EFI" ::/EFI/BOOT/BOOTX64.EFI

log "Creating the ISO"
iso="$OUT/emergence-$(date +%Y%m%d).iso"
# The EFI image lives inside the ISO9660 volume (/boot/efiboot.img), not appended after it.
# It is bigger than El Torito's 16-bit load size, so xorriso records 0 and OVMF sizes the
# boot partition as "up to the end of the ISO9660 volume": an image appended *after* the
# volume gets size 0 and the firmware reports "Not Found". -efi-boot-part --efi-boot-image
# adds a GPT ESP entry pointing at the same image, so a dd'ed USB stick boots too.
xorriso -as mkisofs -iso-level 3 -full-iso9660-filenames -joliet -rational-rock \
	-volid "$LABEL" -graft-points \
	-e /boot/efiboot.img -no-emul-boot \
	-efi-boot-part --efi-boot-image --protective-msdos-label \
	-output "$iso" "$STAGING" /boot/efiboot.img="$WORK/efiboot.img"
# Bare file name, so `sha256sum -c` works from out/ on the host.
(cd "$OUT" && sha256sum "${iso##*/}" > "${iso##*/}.sha256")
log "Done: $iso"
