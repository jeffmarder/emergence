#!/bin/bash
# Build the emergence live ISO in a privileged podman container.
#
#   iso/build.sh            -> out/emergence-YYYYMMDD.iso
#
# Binary packages and distfiles are cached in ./work between builds.
#
# Works with rootless podman. Files under ./work are then owned by your subordinate uids;
# delete them with:  podman unshare rm -rf work/rootfs   (or the whole work/ directory)
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
image=${EMERGENCE_BUILDER_IMAGE:-docker.io/gentoo/stage3:systemd}
mkdir -p "$repo/out" "$repo/work"

# One build at a time: builds share work/ and each one recreates work/rootfs.
# The lock is held by fd 9, which podman inherits for the lifetime of the build.
exec 9>"$repo/work/.build.lock"
if ! flock -n 9; then
	echo "iso/build.sh: another build is already running (lock: work/.build.lock)" >&2
	exit 1
fi

# --privileged: the build mounts proc/sys/dev into the live rootfs and chroots into it.
exec podman run --rm --privileged \
	--volume "$repo:/src:ro" \
	--volume "$repo/out:/out" \
	--volume "$repo/work:/work" \
	--env MIRROR="${MIRROR:-https://distfiles.gentoo.org}" \
	"$image" /src/iso/build-in-container.sh
