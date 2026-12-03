"""Configuration files written into the target system.

Configuration of installed packages only: no scripts, wrappers or programs of our own, so the
result is a plain Gentoo system (see DESIGN.md, "Vanilla Gentoo").
"""

from __future__ import annotations


def loader_conf(timeout: int, lock_editor: bool = False) -> str:
    # The menu editor is left at systemd-boot's default (enabled) unless locked under Extras:
    # `e` on an entry adds kernel parameters for recovery (systemd.unit=emergency.target,
    # nomodeset). It does not get past LUKS, which still asks for the passphrase.
    return f"timeout {timeout}\nconsole-mode keep\n" + ("editor no\n" if lock_editor else "")


# A static wired address (NetworkManager keyfile). Without interface-name it applies to the
# first wired device NetworkManager finds; it is preferred over the automatic DHCP profile.
NM_STATIC_PATH = "/etc/NetworkManager/system-connections/wired-static.nmconnection"


def nm_static_connection(net) -> str:
    """`net` is a config.NetworkConfig with an address."""
    addr = net.address + (f",{net.gateway}" if net.gateway else "")
    dns = "".join(f"{d};" for d in net.dns)
    return (
        "[connection]\nid=Wired (static)\ntype=ethernet\nautoconnect=true\nautoconnect-priority=10\n\n"
        "[ethernet]\n\n"
        f"[ipv4]\nmethod=manual\naddress1={addr}\n" + (f"dns={dns}\nignore-auto-dns=true\n" if dns else "")
        + "\n[ipv6]\nmethod=auto\n"
    )


# Snapper's config for / : manual checkpoints only. Timeline snapshots of / are off because one
# can land in the middle of an emerge, and the kernels and initramfs on the ESP are not in them,
# so they are not reliable restore points for the system (README: "Snapshots and recovery").
# Number cleanup applies only to checkpoints created with `--cleanup-algorithm number`. Written
# by hand: / already is snapshot 1 under /.snapshots (layout.py), so `snapper create-config /`
# would refuse. Only root may use snapper (empty ALLOW_USERS/ALLOW_GROUPS, as on openSUSE): an
# allowed user could delete snapshots or undo changes as root without a password.
SNAPPER_ROOT_CONFIG = """\
# snapper config for / (manual checkpoints; see README, "Snapshots and recovery")
SUBVOLUME="/"
FSTYPE="btrfs"
QGROUP=""
SPACE_LIMIT="0.5"
FREE_LIMIT="0.2"
ALLOW_USERS=""
ALLOW_GROUPS=""
SYNC_ACL="no"
BACKGROUND_COMPARISON="yes"
NUMBER_CLEANUP="yes"
NUMBER_MIN_AGE="1800"
NUMBER_LIMIT="10"
NUMBER_LIMIT_IMPORTANT="5"
TIMELINE_CREATE="no"
TIMELINE_CLEANUP="no"
EMPTY_PRE_POST_CLEANUP="yes"
EMPTY_PRE_POST_MIN_AGE="1800"
"""

# Snapper's config for /home, applied with `snapper set-config` on top of the default template
# after `snapper create-config /home`. Hourly timeline snapshots, cleaned up by count only:
# snapper cleans up by space only when the limits are ranges, and SPACE_LIMIT needs btrfs
# quotas, which are off (snapper(8), "cleanup").
SNAPPER_HOME_SETTINGS: tuple[tuple[str, str], ...] = (
    ("ALLOW_USERS", ""),
    ("ALLOW_GROUPS", ""),
    ("SYNC_ACL", "no"),
    ("TIMELINE_CREATE", "yes"),
    ("TIMELINE_CLEANUP", "yes"),
    ("TIMELINE_MIN_AGE", "1800"),
    ("TIMELINE_LIMIT_HOURLY", "24"),
    ("TIMELINE_LIMIT_DAILY", "7"),
    ("TIMELINE_LIMIT_WEEKLY", "4"),
    ("TIMELINE_LIMIT_MONTHLY", "3"),
    ("TIMELINE_LIMIT_QUARTERLY", "0"),
    ("TIMELINE_LIMIT_YEARLY", "0"),
)

SNAPPER_CONFIGS = ("root", "home")
SNAPPER_CONFD = f'SNAPPER_CONFIGS="{" ".join(SNAPPER_CONFIGS)}"\n'

DRACUT_CONF = """\
hostonly="yes"
# Keep root= out of the initramfs: it comes from the kernel command line (/etc/kernel/cmdline),
# the one place it is set.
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

# polkit's administrator rule (Gentoo wiki, Polkit). Gentoo's default admin is root
# (/usr/share/polkit-1/rules.d/50-default.rules), whose account is locked, so every "authenticate
# as administrator" prompt on the desktop (Btrfs Assistant, KDE's and GNOME's system settings)
# could never succeed. Members of wheel, who may use sudo, authenticate with their own password
# instead. 10- sorts before 50-default, and the first rule that answers wins.
POLKIT_ADMIN_RULE_PATH = "/etc/polkit-1/rules.d/10-admin.rules"
POLKIT_ADMIN_RULE = """\
// Administrators are the members of wheel (the group that may use sudo); root is locked.
polkit.addAdminRule(function(action, subject) {
    return ["unix-group:wheel"];
});
"""

XORG_KEYBOARD = """\
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "{layout}"
EndSection
"""
