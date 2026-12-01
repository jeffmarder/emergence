"""Package selections, profiles and portage settings.

Policy: keep USE flags at what the official Gentoo binhost was built with, so prebuilt
packages match. The USE-related settings derived from hardware live in tuning.py.
"""

from __future__ import annotations

from .config import Binhost, Desktop
from .hw import Hardware

PROFILE_BASE = "default/linux/amd64/23.0"

PROFILES = {
    Desktop.KDE: f"{PROFILE_BASE}/desktop/plasma/systemd",
    Desktop.GNOME: f"{PROFILE_BASE}/desktop/gnome/systemd",
    Desktop.NONE: f"{PROFILE_BASE}/systemd",
}

STAGE3_VARIANTS = {
    Desktop.KDE: "stage3-amd64-desktop-systemd",
    Desktop.GNOME: "stage3-amd64-desktop-systemd",
    Desktop.NONE: "stage3-amd64-systemd",
}

DISPLAY_MANAGERS = {Desktop.KDE: "sddm", Desktop.GNOME: "gdm", Desktop.NONE: None}

BASE = [
    "sys-kernel/gentoo-kernel-bin",
    "sys-fs/btrfs-progs",
    "sys-fs/dosfstools",
    "app-backup/snapper",
    "app-admin/sudo",
    "net-misc/networkmanager",
    "sys-apps/zram-generator",
    "app-portage/gentoolkit",
    "app-shells/bash-completion",
]

DESKTOP_COMMON = [
    "media-video/pipewire",
    "media-video/wireplumber",
    "www-client/firefox-bin",
    "sys-apps/flatpak",
    "media-fonts/noto",
    "media-fonts/noto-emoji",
    # Browse snapper snapshots and restore files (stable on amd64; not on the binhost, a small
    # Qt 6 build). Desktops only: it is a GUI.
    "app-admin/btrfs-assistant",
]

DESKTOPS = {
    Desktop.KDE: [
        "kde-plasma/plasma-meta",
        "gui-apps/sddm",
        "kde-apps/konsole",
        "kde-apps/dolphin",
        "kde-apps/kate",
        "kde-apps/ark",
        "kde-plasma/spectacle",
        "kde-apps/gwenview",
        "kde-apps/okular",
    ],
    Desktop.GNOME: ["gnome-base/gnome", "gnome-base/gdm"],
    Desktop.NONE: [],
}

# USE a desktop needs beyond its profile: only what emerge itself stops and asks for when the
# desktop is installed by hand, set to what the binhost built, so the binary is used.
# /etc/portage/package.use/<desktop>, one per desktop that needs it.
DESKTOP_PACKAGE_USE: dict[Desktop, list[str]] = {
    Desktop.GNOME: [
        "# GNOME's settings (gnome-control-center) pull in samba, which needs ngtcp2 with gnutls.",
        "# The gnome profile doesn't enable it, so emerge stops and asks for it; the binhost has",
        "# ngtcp2 built this way.",
        "net-libs/ngtcp2 gnutls",
    ],
}


def desktop_package_use_files(desktop: Desktop) -> dict[str, str]:
    """/etc/portage/package.use/<desktop> -> content, for a desktop that needs one."""
    lines = DESKTOP_PACKAGE_USE.get(desktop)
    return {f"/etc/portage/package.use/{desktop.value}": "\n".join(lines) + "\n"} if lines else {}


def world_packages(
    desktop: Desktop, *, encrypt: bool, hw: Hardware, hardware_pkgs: list[str], extra: list[str]
) -> list[str]:
    pkgs = list(BASE)
    if encrypt:
        pkgs.append("sys-fs/cryptsetup")
    if desktop is not Desktop.NONE:
        pkgs += DESKTOP_COMMON + DESKTOPS[desktop]
    for p in hardware_pkgs + extra:
        if p not in pkgs:
            pkgs.append(p)
    return pkgs


# Tools dracut runs when the kernel's postinst builds the first initramfs: its btrfs and crypt
# modules refuse to install without btrfs-progs and cryptsetup ("Module 'btrfs' cannot be
# installed"). Portage has no dependency from the kernel to these, so they go in an emerge of
# their own before the kernel. Firmware and microcode do NOT belong here: with USE=dist-kernel
# they depend on the kernel (virtual/dist-kernel), which would pull the kernel into this emerge
# again. They are installed with everything else; their postinst regenerates the initramfs.
INITRAMFS_PACKAGES = (
    "sys-fs/btrfs-progs",
    "sys-fs/cryptsetup",
)


def initramfs_packages(pkgs: list[str]) -> list[str]:
    """The packages from `pkgs` that must be installed before the kernel."""
    return [p for p in pkgs if p in INITRAMFS_PACKAGES]


def binhost_variant(choice: Binhost, hw: Hardware) -> str:
    if choice is Binhost.AUTO:
        return "x86-64-v3" if hw.x86_64_v3 else "x86-64"
    return choice.value


def binrepos_conf(mirror: str, variant: str) -> str:
    """The official Gentoo binhost, as in the Handbook (Base: "Adding a binary package host").

    With x86-64-v3 the baseline x86-64 repository is kept as a lower-priority fallback, because
    "sometimes a package might not yet be available in a x86-64-v3 variant" (Handbook).
    """
    base = f"{mirror.rstrip('/')}/releases/amd64/binpackages/23.0"
    repos = [("gentoo", 9959, "x86-64")]
    if variant == "x86-64-v3":
        repos.append(("gentoo-x86-64-v3", 9999, "x86-64-v3"))
    return "\n".join(
        f"[{name}]\npriority = {prio}\nsync-uri = {base}/{v}/\nverify-signature = true\n"
        for name, prio, v in repos
    )


# Environment for non-interactive emerge runs during installation.
EMERGE_ENV = {
    "CLEAN_DELAY": "0",
    "EMERGE_WARNING_DELAY": "0",
    "NOCOLOR": "true",
    # One line per download instead of a progress bar in the install log.
    "FETCHCOMMAND": 'wget -t 3 -T 60 -nv -O "${DISTDIR}/${FILE}" "${URI}"',
    "RESUMECOMMAND": 'wget -c -t 3 -T 60 -nv -O "${DISTDIR}/${FILE}" "${URI}"',
}
EMERGE_OPTS = ["--verbose", "--getbinpkg", "--quiet-build=y", "--autounmask=n"]
