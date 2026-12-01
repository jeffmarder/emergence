"""Disk and btrfs layout (openSUSE-style, the layout snapper's root config expects).

    @                        top-level container, never mounted as /
    @/.snapshots             -> /.snapshots (snapper checkpoints of /)
    @/.snapshots/1/snapshot  -> /  (selected via the btrfs *default subvolume*)
    @home, @var_log, ...     -> mounted explicitly, not part of checkpoints of /
    @home/.snapshots         -> /home/.snapshots, created by `snapper create-config /home`

/ is mounted without a subvol= option and follows the default subvolume. /var/db/pkg stays in
the root subvolume with the rest of the installed system.
"""

from __future__ import annotations

from dataclasses import dataclass

TARGET = "/mnt/gentoo"
TOPLEVEL_MNT = "/mnt/emergence-top"
LUKS_NAME = "cryptroot"
ESP_MOUNT = "/efi"
SNAPSHOTS_SUBVOL = "@/.snapshots"
ROOT_SUBVOL = f"{SNAPSHOTS_SUBVOL}/1/snapshot"
BTRFS_LABEL = "gentoo"
BTRFS_OPTS = "noatime,compress=zstd:1"
# Handbook (System, fstab example for UEFI): the ESP is readable by root only.
ESP_OPTS = "noatime,umask=0077,tz=UTC"

# Placeholders resolved by the executor once the filesystems exist.
BTRFS_UUID = "@@BTRFS_UUID@@"
ESP_UUID = "@@ESP_UUID@@"
LUKS_UUID = "@@LUKS_UUID@@"


@dataclass(frozen=True)
class Subvol:
    name: str
    mountpoint: str
    nocow: bool = False
    mode: int | None = None  # chmod after mounting, if the directory needs special perms


SUBVOLUMES: tuple[Subvol, ...] = (
    Subvol(SNAPSHOTS_SUBVOL, "/.snapshots", mode=0o750),
    Subvol("@home", "/home"),
    Subvol("@var_log", "/var/log"),
    Subvol("@var_tmp", "/var/tmp", mode=0o1777),  # portage build dir: not worth snapshotting
    Subvol("@distfiles", "/var/cache/distfiles"),
    Subvol("@binpkgs", "/var/cache/binpkgs"),
    Subvol("@repos", "/var/db/repos"),
)
SWAP_SUBVOL = Subvol("@swap", "/swap", nocow=True, mode=0o700)
SWAPFILE = "/swap/swapfile"


def subvolumes(swap: bool) -> tuple[Subvol, ...]:
    return SUBVOLUMES + ((SWAP_SUBVOL,) if swap else ())


def fstab(swap: bool) -> str:
    rows = [("UUID=" + BTRFS_UUID, "/", "btrfs", BTRFS_OPTS, "0 0")]
    for sv in subvolumes(swap):
        rows.append(("UUID=" + BTRFS_UUID, sv.mountpoint, "btrfs", f"{BTRFS_OPTS},subvol=/{sv.name}", "0 0"))
    rows.append(("UUID=" + ESP_UUID, ESP_MOUNT, "vfat", ESP_OPTS, "0 2"))
    if swap:
        rows.append((SWAPFILE, "none", "swap", "defaults", "0 0"))
    width = [max(len(r[i]) for r in rows) for i in range(4)]
    lines = [
        "# / has no subvol= option on purpose: it follows the btrfs default subvolume",
        "# (@/.snapshots/1/snapshot).",
    ]
    for r in rows:
        lines.append("  ".join(c.ljust(w) for c, w in zip(r[:4], width, strict=True)) + "  " + r[4])
    return "\n".join(lines) + "\n"


def snapper_info_xml(num: int, description: str, date_utc: str) -> str:
    return (
        '<?xml version="1.0"?>\n'
        "<snapshot>\n"
        "  <type>single</type>\n"
        f"  <num>{num}</num>\n"
        f"  <date>{date_utc}</date>\n"
        f"  <description>{description}</description>\n"
        "</snapshot>\n"
    )
