"""Turn an InstallConfig into a Plan: an ordered list of steps made of simple actions.

build_plan() is pure: it touches nothing, so the plan can be reviewed, printed, diffed and
unit-tested. The Executor carries it out.

Values only known at install time (filesystem UUIDs, the downloaded tarball path) are
written as @@NAME@@ placeholders and captured into "facts" by earlier actions.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from . import layout as L
from . import packages as P
from . import tuning as TU
from .config import Desktop, InstallConfig, Secrets
from .hw import Hardware, partition_path
from .target import files as F
from .target import nextsteps as NS

# --------------------------------------------------------------------------- actions


@dataclass(frozen=True)
class Run:
    """Run a command on the live system, or inside the target with chroot=True."""

    argv: tuple[str, ...]
    chroot: bool = False
    stdin_secret: str | None = None  # name of a secret fed on stdin (never logged)
    unless: tuple[str, ...] | None = None  # skip if this host command succeeds
    capture: str | None = None  # store stripped stdout as this fact
    env: tuple[tuple[str, str], ...] = ()

    def describe(self) -> str:
        cmd = shlex.join(self.argv)
        if self.chroot:
            cmd = f"[chroot] {cmd}"
        if self.env:
            cmd = " ".join(f"{k}={v}" for k, v in self.env) + " " + cmd
        if self.stdin_secret:
            cmd += f"  < <secret:{self.stdin_secret}>"
        if self.capture:
            cmd += f"  -> @@{self.capture}@@"
        if self.unless:
            cmd += f"  (unless: {shlex.join(self.unless)})"
        return cmd


@dataclass(frozen=True)
class WriteFile:
    path: str  # absolute path on the live system (normally under the target mount)
    content: str
    mode: int = 0o644
    append: bool = False

    def describe(self) -> str:
        verb = "append to" if self.append else "write"
        return f"{verb} {self.path} (mode {self.mode:o}, {len(self.content)} bytes)"


@dataclass(frozen=True)
class Symlink:
    target: str
    path: str

    def describe(self) -> str:
        return f"symlink {self.path} -> {self.target}"


@dataclass(frozen=True)
class Call:
    """A Python operation implemented by the executor (see executor.CALLS)."""

    name: str
    kwargs: tuple[tuple[str, object], ...]
    description: str
    capture: str | None = None

    def describe(self) -> str:
        return self.description + (f"  -> @@{self.capture}@@" if self.capture else "")


Action = Run | WriteFile | Symlink | Call


@dataclass
class Step:
    id: str
    title: str
    actions: list[Action]
    # Steps that (re)establish live state (open LUKS, mounts) must run again on --resume.
    rerun_on_resume: bool = False


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)

    def describe(self) -> str:
        out = []
        for i, s in enumerate(self.steps, 1):
            out.append(f"{i:2}. {s.title}  [{s.id}]")
            out += [f"      {a.describe()}" for a in s.actions]
        return "\n".join(out)


def plan_secrets(cfg: InstallConfig, secrets: Secrets) -> dict[str, str]:
    """The named secrets the plan's actions consume on stdin."""
    out: dict[str, str] = {}
    if secrets.luks_passphrase:
        # No trailing newline: cryptsetup --key-file=- uses the input verbatim, and the
        # passphrase typed at boot is newline-terminated (the newline is stripped).
        out["luks_passphrase"] = secrets.luks_passphrase
    if secrets.user_password:
        out["user_chpasswd"] = f"{cfg.user.username}:{secrets.user_password}\n"
    return out


def locale_gen(locale: str, extra: list[str] = ()) -> str:
    lines = [locale_gen_line(x) for x in dict.fromkeys([locale, *extra])]
    return "\n".join([*lines, "C.UTF-8 UTF-8"]) + "\n"


def locale_gen_line(locale: str) -> str:
    charset = locale.split(".", 1)[1].split("@")[0] if "." in locale else "UTF-8"
    return f"{locale} {charset}"


def run(*argv: str, **kw) -> Run:
    return Run(tuple(argv), **kw)


def chroot(*argv: str, **kw) -> Run:
    return Run(tuple(argv), chroot=True, **kw)


def emerge(*args: str) -> Run:
    return chroot("emerge", *P.EMERGE_OPTS, *args, env=tuple(P.EMERGE_ENV.items()))


def not_mounted(path: str) -> tuple[str, ...]:
    """`unless` condition: skip the action if `path` is already a mount point."""
    return ("mountpoint", "-q", path)


def private_mountpoint(path: str) -> list[Action]:
    """Turn `path` into a private mount point before anything is mounted on it.

    The live system's / is a shared mount (systemd's default), so every mount under it is copied
    into the private mount namespaces of sandboxed services (udev, NetworkManager, logind,
    resolved, ...). Unmounting does not reliably propagate back out (the chroot's bind mounts get
    in the way), and those leftover copies keep the LUKS device busy: `cryptsetup close` fails
    with "Device or resource busy". Mounts on a private bind are never propagated.
    """
    return [
        run("mkdir", "-p", path),
        run("mount", "--bind", path, path, unless=not_mounted(path)),
        run("mount", "--make-private", path),
    ]


def mounted(path: str) -> tuple[str, ...]:
    """`unless` condition: skip the action if `path` is NOT a mount point."""
    return ("sh", "-c", 'mountpoint -q "$1" && exit 1 || exit 0', "sh", path)


# systemd's presets enable these; NetworkManager is used instead.
NETWORKD_UNITS = ("systemd-networkd.service", "systemd-networkd-wait-online.service",
                  "systemd-network-generator.service")

LUKS_HEADER_BACKUP = "/root/luks-header-backup.img"

GETUTO_RETRY = (
    "for attempt in 1 2 3; do getuto && exit 0; "
    'echo "getuto failed (attempt $attempt), retrying with a fresh keyring" >&2; '
    "rm -rf /etc/portage/gnupg; done; exit 1"
)


def luks_header_backup(root_part: str) -> list[Action]:
    """Full Disk Encryption From Scratch (Gentoo wiki): "Do not forget" the LUKS header backup.
    It is saved inside the new system; the user is told to copy it somewhere off this disk."""
    dest = t(LUKS_HEADER_BACKUP)
    return [
        run("cryptsetup", "luksHeaderBackup", root_part, "--header-backup-file", dest,
            unless=("test", "-e", dest)),
        run("chmod", "600", dest),
        run("echo", f"IMPORTANT: copy the LUKS header backup {LUKS_HEADER_BACKUP} to a USB stick or another"
                    " machine, then delete it here. If the header is ever damaged, it is the only way"
                    " to recover the data."),
    ]


def t(path: str) -> str:
    """Path inside the target, as seen from the live system."""
    return L.TARGET + path


# --------------------------------------------------------------------------- the plan


def build_plan(cfg: InstallConfig, hw: Hardware) -> Plan:
    """Raises tuning.TuningError if the config cannot work on this hardware."""
    disk = cfg.disk.device
    esp_part = partition_path(disk, 1)
    root_part = partition_path(disk, 2)
    encrypt = cfg.disk.encrypt
    rootdev = f"/dev/mapper/{L.LUKS_NAME}" if encrypt else root_part
    swap = cfg.disk.swapfile_gib > 0
    desktop = cfg.desktop
    flatpak = desktop is not Desktop.NONE  # sys-apps/flatpak comes with every desktop
    steps: list[Step] = []

    steps.append(Step("preflight", "Check the live environment", [
        Call("preflight", (("device", disk), ("mirror", cfg.portage.mirror)),
             f"check UEFI, required tools, DNS and that {disk} is unused"),
    ]))

    steps.append(Step("partition", f"Erase and partition {disk}", [
        run("wipefs", "--all", "--force", disk),
        run("sgdisk", "--zap-all", disk),
        run(
            "sgdisk",
            f"--new=1:0:+{cfg.disk.esp_size_mib}M", "--typecode=1:ef00", "--change-name=1:EFI",
            "--new=2:0:0", f"--typecode=2:{'8309' if encrypt else '8304'}",
            f"--change-name=2:{'cryptroot' if encrypt else 'root'}",
            disk,
        ),
        # sgdisk already asks the kernel to re-read the table; partx (util-linux) makes sure.
        run("partx", "--update", disk),
        run("udevadm", "settle"),
    ]))

    if encrypt:
        steps.append(Step("encrypt", "Encrypt the root partition (LUKS2, argon2id)", [
            run(
                "cryptsetup", "luksFormat", "--type", "luks2", "--pbkdf", "argon2id",
                "--batch-mode", "--key-file=-", root_part,
                stdin_secret="luks_passphrase",
            ),
            run("blkid", "-s", "UUID", "-o", "value", root_part, capture="LUKS_UUID"),
        ]))
        steps.append(Step("open-luks", "Unlock the encrypted partition", [
            run(
                "cryptsetup", "open", "--key-file=-", root_part, L.LUKS_NAME,
                stdin_secret="luks_passphrase", unless=("test", "-b", rootdev),
            ),
            # Persist TRIM support in the LUKS2 header (no crypttab/cmdline option needed).
            run(
                "cryptsetup", "refresh", "--allow-discards", "--persistent", "--key-file=-",
                L.LUKS_NAME, stdin_secret="luks_passphrase",
            ),
        ], rerun_on_resume=True))

    steps.append(Step("mkfs", "Create filesystems", [
        run("mkfs.fat", "-F", "32", "-n", "EFI", esp_part),
        run("mkfs.btrfs", "--force", "--label", L.BTRFS_LABEL, rootdev),
        run("udevadm", "settle"),
        run("blkid", "-s", "UUID", "-o", "value", esp_part, capture="ESP_UUID"),
        run("blkid", "-s", "UUID", "-o", "value", rootdev, capture="BTRFS_UUID"),
    ]))

    top = L.TOPLEVEL_MNT
    sv_actions: list[Action] = [
        *private_mountpoint(top),
        run("mount", "-o", "subvolid=5", rootdev, top),
        run("btrfs", "subvolume", "create", f"{top}/@"),
        run("btrfs", "subvolume", "create", f"{top}/{L.SNAPSHOTS_SUBVOL}"),
        run("mkdir", f"{top}/{L.SNAPSHOTS_SUBVOL}/1"),
        run("btrfs", "subvolume", "create", f"{top}/{L.ROOT_SUBVOL}"),
        WriteFile(
            f"{top}/{L.SNAPSHOTS_SUBVOL}/1/info.xml",
            L.snapper_info_xml(1, "first root filesystem", "@@NOW_UTC@@"),
        ),
    ]
    for sv in L.subvolumes(swap=swap, flatpak=flatpak):
        if sv.name == L.SNAPSHOTS_SUBVOL:
            continue
        sv_actions.append(run("btrfs", "subvolume", "create", f"{top}/{sv.name}"))
        if sv.nocow:
            sv_actions.append(run("chattr", "+C", f"{top}/{sv.name}"))
    sv_actions += [
        run("btrfs", "subvolume", "set-default", f"{top}/{L.ROOT_SUBVOL}"),
        run("umount", top),
        run("umount", top),  # the private bind under it (see private_mountpoint)
    ]
    steps.append(Step("subvolumes", "Create btrfs subvolumes and the first root snapshot", sv_actions))

    mounts: list[Action] = [
        *private_mountpoint(L.TARGET),
        # `mountpoint -q` cannot tell whether the root is mounted (the private bind is a mount
        # point too), so check for this exact source on this mount point.
        run("mount", "-o", L.BTRFS_OPTS, rootdev, L.TARGET,
            unless=("findmnt", "--source", rootdev, "--mountpoint", L.TARGET)),
    ]
    for sv in L.subvolumes(swap=swap, flatpak=flatpak):
        mp = t(sv.mountpoint)
        mounts += [
            run("mkdir", "-p", mp),
            run("mount", "-o", f"{L.BTRFS_OPTS},subvol=/{sv.name}", rootdev, mp, unless=not_mounted(mp)),
        ]
        if sv.mode is not None:
            mounts.append(run("chmod", f"{sv.mode:o}", mp))
    mounts += [
        run("mkdir", "-p", t(L.ESP_MOUNT)),
        run("mount", "-o", L.ESP_OPTS, esp_part, t(L.ESP_MOUNT), unless=not_mounted(t(L.ESP_MOUNT))),
    ]
    steps.append(Step("mount", "Mount the new system", mounts, rerun_on_resume=True))

    variant = P.STAGE3_VARIANTS[desktop]
    steps.append(Step("stage3", f"Download, verify and unpack {variant}", [
        Call(
            "fetch_stage3",
            (("mirror", cfg.portage.mirror), ("variant", variant), ("dest", t("/var/tmp/emergence"))),
            f"download {variant} and verify its GPG-signed BLAKE2B+SHA512 digests",
            capture="STAGE3_TARBALL",
        ),
        run("tar", "xpf", "@@STAGE3_TARBALL@@", "--xattrs-include=*.*", "--numeric-owner", "-C", L.TARGET),
        run("rm", "-rf", t("/var/tmp/emergence")),
        run("chmod", "1777", t("/var/tmp")),
    ]))

    steps.append(Step("chroot-env", "Prepare the chroot", [
        # DNS inside the chroot. --remove-destination: on --resume the target may already have
        # its final resolv.conf symlink (see finish), which cp would otherwise write through.
        run("cp", "--dereference", "--remove-destination", "/etc/resolv.conf", t("/etc/resolv.conf")),
        run("mount", "--types", "proc", "/proc", t("/proc"), unless=not_mounted(t("/proc"))),
        run("mount", "--rbind", "/sys", t("/sys"), unless=not_mounted(t("/sys"))),
        run("mount", "--make-rslave", t("/sys")),
        run("mount", "--rbind", "/dev", t("/dev"), unless=not_mounted(t("/dev"))),
        run("mount", "--make-rslave", t("/dev")),
        run("mount", "--bind", "/run", t("/run"), unless=not_mounted(t("/run"))),
        run("mount", "--make-slave", t("/run")),
    ], rerun_on_resume=True))

    binhost = P.binhost_variant(cfg.portage.binhost, hw)
    tun = TU.resolve(cfg, hw, binhost)
    steps.append(Step("portage", f"Configure portage (binhost: {binhost})", [
        WriteFile(t("/etc/portage/make.conf"), tun.make_conf(), append=True),
        WriteFile(t("/etc/portage/binrepos.conf/gentoo.conf"), P.binrepos_conf(cfg.portage.mirror, binhost)),
        *(WriteFile(t(path), content) for path, content in tun.package_use_files(encrypt=encrypt).items()),
        *(WriteFile(t(path), content) for path, content in P.desktop_package_use_files(desktop).items()),
        *(WriteFile(t(path), content) for path, content in tun.package_license_files().items()),
        *(WriteFile(t(path), content, mode=mode) for path, content, mode in tun.portage_files()),
        chroot("emerge-webrsync", "--quiet"),
        # getuto has a race: its subkey fallback pipes `echo` into gpg under pipefail + set -e,
        # so it dies with SIGPIPE (exit 141) when gpg exits before echo writes. A rerun skips
        # setup once /etc/portage/gnupg exists, so retry from a clean keyring.
        chroot("sh", "-c", GETUTO_RETRY),
        chroot("eselect", "profile", "set", P.PROFILES[desktop]),
        chroot("systemd-machine-id-setup"),
    ]))

    s = cfg.system
    sysconf: list[Action] = [
        WriteFile(t("/etc/locale.gen"), locale_gen(s.locale, s.extra_locales)),
        chroot("locale-gen"),
        WriteFile(t("/etc/locale.conf"), f"LANG={s.locale}\n"),
        WriteFile(t("/etc/vconsole.conf"), f"KEYMAP={s.keymap}\n"),
        WriteFile(t("/etc/hostname"), f"{s.hostname}\n"),
        Symlink(f"../usr/share/zoneinfo/{s.timezone}", t("/etc/localtime")),
        WriteFile(t("/etc/fstab"), L.fstab(swap=swap, flatpak=flatpak)),
    ]
    if desktop is not Desktop.NONE:
        sysconf.append(WriteFile(
            t("/etc/X11/xorg.conf.d/00-keyboard.conf"), F.XORG_KEYBOARD.format(layout=s.xkb_layout)
        ))
    sysconf.append(chroot("env-update"))
    steps.append(Step("system-config", "Locale, keyboard, timezone, hostname, fstab", sysconf))

    cmdline = [f"root=UUID={L.BTRFS_UUID}", "rw"]
    if encrypt:
        cmdline.insert(0, f"rd.luks.uuid={L.LUKS_UUID}")
    cmdline.append("quiet")
    if cfg.boot.extra_cmdline:
        cmdline.append(cfg.boot.extra_cmdline)
    dracut = F.DRACUT_CONF + (F.DRACUT_CRYPT_CONF if encrypt else "")
    steps.append(Step("boot-prep", "Kernel command line and dracut configuration", [
        WriteFile(t("/etc/kernel/cmdline"), " ".join(cmdline) + "\n"),
        # Handbook (Kernel, systemd-boot): both kernel-install paths read the same command line.
        run("mkdir", "-p", t("/etc/cmdline.d")),
        Symlink("/etc/kernel/cmdline", t("/etc/cmdline.d/00-installkernel.conf")),
        WriteFile(t("/etc/dracut.conf.d/local.conf"), dracut),
    ]))
    # A step of its own: it emerges a hundred or more packages (a few compile, such as systemd),
    # and the install screen shows the step title the whole time.
    steps.append(Step("world", "Update the base system to the new profile and USE flags", [
        # Rebuild what changed with the new profile and package.use (systemd gains boot,
        # cryptsetup), using binary packages wherever USE matches.
        emerge("--update", "--deep", "--newuse", "@world"),
    ]))
    steps.append(Step("bootloader", "Install systemd-boot", [
        # Needs systemd built with USE=boot, which the base system update provides.
        chroot("bootctl", "install", f"--esp-path={L.ESP_MOUNT}"),
        WriteFile(t(f"{L.ESP_MOUNT}/loader/loader.conf"),
                  F.loader_conf(cfg.boot.timeout, lock_editor=tun.is_on("lock_boot_editor"))),
    ]))

    pkgs = P.world_packages(desktop, encrypt=encrypt, hw=hw, hardware_pkgs=tun.packages(),
                            extra=cfg.portage.extra_packages)
    steps.append(Step("packages", f"Install kernel, firmware and {len(pkgs)} packages", [
        # Initramfs prerequisites first: the kernel's postinst runs dracut (see packages.py).
        emerge("--noreplace", *P.initramfs_packages(pkgs)),
        emerge("--noreplace", *pkgs),
        # Handbook (Base): "always depclean after system upgrades".
        chroot("emerge", "--depclean", env=tuple(P.EMERGE_ENV.items())),
    ]))

    setup: list[Action] = [WriteFile(t(path), content, mode=mode)
                           for path, content, mode in tun.setup_files()]
    setup += [chroot(*cmd) for cmd in tun.setup_commands()]
    if cfg.network.address:
        setup.append(WriteFile(t(F.NM_STATIC_PATH), F.nm_static_connection(cfg.network), mode=0o600))
    if setup:
        steps.append(Step("setup", "Set up the installed software (Extras)", setup))

    u = cfg.user
    groups = ",".join(dict.fromkeys(["users", "wheel", "audio", "video", *tun.groups()]))
    user_actions: list[Action] = [
        chroot("useradd", "--create-home", "--groups", groups, "--shell", "/bin/bash",
               *(("--comment", u.full_name) if u.full_name else ()), u.username),
    ]
    if u.password_hash:
        user_actions.append(chroot("usermod", "--password", u.password_hash, u.username))
    else:
        user_actions.append(chroot("chpasswd", stdin_secret="user_chpasswd"))
    user_actions += [
        WriteFile(t("/etc/sudoers.d/10-wheel"), F.SUDOERS_WHEEL, mode=0o440),
        chroot("passwd", "--lock", "root"),
    ]
    if desktop is not Desktop.NONE:  # polkit comes with the desktops
        user_actions.append(WriteFile(t(F.POLKIT_ADMIN_RULE_PATH), F.POLKIT_ADMIN_RULE))
    home = f"/home/{u.username}"
    cache = f"{home}/{L.USER_CACHE_DIR}"
    user_actions += [
        # Nested in @home, so /home snapshots leave the cache out (see layout.USER_CACHE_DIR).
        run("btrfs", "subvolume", "create", t(cache), unless=("test", "-e", t(cache))),
        chroot("chown", f"{u.username}:{u.username}", cache),
        chroot("chmod", "700", cache),
    ]
    # What was set up and how to undo it, plus first steps (owned by the user).
    user_actions += [
        WriteFile(t(f"{home}/{NS.NAME}"), NS.next_steps(cfg, tun)),
        chroot("chown", f"{u.username}:{u.username}", f"{home}/{NS.NAME}"),
    ]
    if tun.is_on("ssh") and u.ssh_keys:
        ssh_dir = f"/home/{u.username}/.ssh"
        user_actions += [
            WriteFile(t(f"{ssh_dir}/authorized_keys"), "".join(k.strip() + "\n" for k in u.ssh_keys),
                      mode=0o600),
            chroot("chmod", "700", ssh_dir),
            chroot("chown", "-R", f"{u.username}:{u.username}", ssh_dir),
        ]
    steps.append(Step("users", f"Create user {u.username} (sudo via wheel), lock root", user_actions))

    services = ["NetworkManager", "systemd-resolved", "systemd-timesyncd", "fstrim.timer",
                "snapper-timeline.timer", "snapper-cleanup.timer"]
    if desktop is not Desktop.NONE:
        services.append(P.DISPLAY_MANAGERS[desktop])
    services += tun.services()
    svc_actions: list[Action] = [WriteFile(t("/etc/systemd/zram-generator.conf"), F.ZRAM_CONF)]
    if swap:
        svc_actions.append(run(
            "btrfs", "filesystem", "mkswapfile", "--size", f"{cfg.disk.swapfile_gib}g", t(L.SWAPFILE)
        ))
    home_config = t("/etc/snapper/configs/home")
    steps.append(Step("snapper", "Snapper: hourly snapshots of /home, manual checkpoints of /", [
        WriteFile(t("/etc/snapper/configs/root"), F.SNAPPER_ROOT_CONFIG, mode=0o640),
        # Snapper's own setup for /home: the /home/.snapshots subvolume and a config from the
        # default template. Skipped once the config exists, so a resumed install neither fails
        # on the existing subvolume nor touches snapshots in it. --no-dbus: no snapperd here.
        chroot("snapper", "--no-dbus", "-c", "home", "create-config", "/home",
               unless=("test", "-e", home_config)),
        chroot("snapper", "--no-dbus", "-c", "home", "set-config",
               *(f"{k}={v}" for k, v in F.SNAPPER_HOME_SETTINGS)),
        # Last: create-config adds "home" to whatever list it finds; this states the whole list.
        WriteFile(t("/etc/conf.d/snapper"), F.SNAPPER_CONFD),
    ]))

    svc_actions += [
        # Handbook (System): enable the distribution's default set of services ...
        chroot("systemctl", "preset-all", "--preset-mode=enable-only"),
        # ... minus systemd-networkd, which the presets enable: NetworkManager manages the
        # network and the Handbook warns against running two network managers.
        chroot("systemctl", "disable", *NETWORKD_UNITS),
    ]
    svc_actions.append(chroot("systemctl", "enable", *services))
    if user_units := tun.user_services():
        # Presets only cover system units: user units are enabled for all users explicitly.
        svc_actions.append(chroot("systemctl", "--global", "enable", *user_units))
    steps.append(Step("services", "Swap and services", svc_actions))

    steps.append(Step("finish", "Save the install log and unmount", [
        # The installed system uses systemd-resolved (NetworkManager feeds it the DNS servers).
        # Replaces the copy of the live system's resolv.conf used during the install.
        Symlink("../run/systemd/resolve/stub-resolv.conf", t("/etc/resolv.conf")),
        # Handbook (Bootloader): verify that a boot entry exists before rebooting.
        chroot("bootctl", f"--esp-path={L.ESP_MOUNT}", "list"),
        run("sh", "-c", f'ls {t(L.ESP_MOUNT)}/loader/entries/*.conf >/dev/null 2>&1 || '
                        '{ echo "no systemd-boot entries were installed" >&2; exit 1; }'),
        *(luks_header_backup(root_part) if encrypt else []),
        Call("copy_log", (("dest", t("/var/log/emergence")),), "copy the install log into the new system"),
        run("sync"),
        # Daemons started in the chroot (GnuPG helpers from binpkg verification) would keep the
        # filesystem busy after the lazy unmount, and `cryptsetup close` would fail.
        Call("stop_chroot_processes", (("root", L.TARGET),),
             "stop processes still running in the new system"),
        # Handbook (Bootloader, "Rebooting the system"): umount -l dev{/shm,/pts,}, then -R.
        *(run("umount", "--lazy", t(p), unless=mounted(t(p))) for p in ("/dev/shm", "/dev/pts", "/dev")),
        run("umount", "--recursive", L.TARGET),
        run("umount", L.TARGET, unless=mounted(L.TARGET)),  # the private bind (see private_mountpoint)
        *([run("cryptsetup", "close", L.LUKS_NAME)] if encrypt else []),
    ]))
    return Plan(steps)
