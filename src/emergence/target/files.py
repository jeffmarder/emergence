"""Configuration files written into the target system.

Only stock configuration: no scripts, wrappers or units of our own are installed, so the result
is a plain Gentoo system (see DESIGN.md, "Vanilla Gentoo").
"""

from __future__ import annotations


def loader_conf(timeout: int) -> str:
    # The boot menu editor stays enabled (systemd-boot's default): pressing `e` on an entry is
    # how a snapper snapshot is booted by hand (README: "Booting a snapshot").
    return f"timeout {timeout}\nconsole-mode keep\neditor yes\n"


SNAPPER_ROOT_CONFIG = """\
# snapper config for /
SUBVOLUME="/"
FSTYPE="btrfs"
QGROUP=""
SPACE_LIMIT="0.5"
FREE_LIMIT="0.2"
ALLOW_USERS=""
ALLOW_GROUPS="wheel"
SYNC_ACL="yes"
BACKGROUND_COMPARISON="yes"
NUMBER_CLEANUP="yes"
NUMBER_MIN_AGE="1800"
NUMBER_LIMIT="10"
NUMBER_LIMIT_IMPORTANT="5"
TIMELINE_CREATE="yes"
TIMELINE_CLEANUP="yes"
TIMELINE_MIN_AGE="1800"
TIMELINE_LIMIT_HOURLY="5"
TIMELINE_LIMIT_DAILY="7"
TIMELINE_LIMIT_WEEKLY="2"
TIMELINE_LIMIT_MONTHLY="1"
TIMELINE_LIMIT_QUARTERLY="0"
TIMELINE_LIMIT_YEARLY="0"
EMPTY_PRE_POST_CLEANUP="yes"
EMPTY_PRE_POST_MIN_AGE="1800"
"""

SNAPPER_CONFD = 'SNAPPER_CONFIGS="root"\n'

DRACUT_CONF = """\
hostonly="yes"
# Keep root=/rootflags= out of the initramfs: they come from the kernel command line
# (/etc/kernel/cmdline), so a snapshot can be booted by adding rootflags=subvol=... there.
hostonly_cmdline="no"
compress="zstd"
add_dracutmodules+=" btrfs "
"""

# Minimum modules for unlocking LUKS with dracut (Full Disk Encryption From Scratch, Gentoo wiki).
DRACUT_CRYPT_CONF = 'add_dracutmodules+=" crypt dm rootfs-block "\n'

ZRAM_CONF = """\
[zram0]
zram-size = min(ram / 2, 8192)
compression-algorithm = zstd
"""

SUDOERS_WHEEL = "%wheel ALL=(ALL:ALL) ALL\n"

XORG_KEYBOARD = """\
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "{layout}"
EndSection
"""
