"""Install configuration: everything the user chose, plus TOML (de)serialization and validation.

Secrets (LUKS passphrase, user password) are deliberately *not* part of InstallConfig, so a
saved config never contains them. Unattended test installs may carry them in a [secrets]
table, which is only honoured when explicitly allowed.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import re
import tomllib
import typing
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Desktop(StrEnum):
    KDE = "kde"
    GNOME = "gnome"
    NONE = "none"


class Binhost(StrEnum):
    AUTO = "auto"  # x86-64-v3 if the CPU supports it, else x86-64
    X86_64 = "x86-64"
    X86_64_V3 = "x86-64-v3"


@dataclass
class DiskConfig:
    device: str = ""
    encrypt: bool = True
    esp_size_mib: int = 1024  # Handbook: 1 GiB (kernels + initramfs for systemd-boot live here)
    swapfile_gib: int = 0  # 0 = zram only; >0 adds a btrfs swapfile (needed for hibernation)


@dataclass
class SystemConfig:
    hostname: str = "gentoo"
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    keymap: str = "us"  # console keymap
    xkb_layout: str = "us"  # graphical keyboard layout
    # More locales to generate besides `locale` (locale.gen only: L10N follows `locale`).
    extra_locales: list[str] = field(default_factory=list)


@dataclass
class UserConfig:
    username: str = ""
    full_name: str = ""
    # Optional crypt(3) hash (e.g. from `openssl passwd -6`), for unattended installs.
    # If empty, the plaintext password must be supplied as a secret at install time.
    password_hash: str = ""
    # Public keys for ~/.ssh/authorized_keys (used when setup.ssh is on). With keys, SSH logins
    # need one of them; without, the password works over SSH too.
    ssh_keys: list[str] = field(default_factory=list)


@dataclass
class PortageConfig:
    mirror: str = "https://distfiles.gentoo.org"
    binhost: Binhost = Binhost.AUTO
    extra_packages: list[str] = field(default_factory=list)


class Toggle(StrEnum):
    AUTO = "auto"  # decided from the detected hardware and desktop choice
    YES = "yes"
    NO = "no"


class CpuFlags(StrEnum):
    AUTO = "auto"  # this CPU's features that the chosen binhost was built with (no extra compiling)
    NATIVE = "native"  # every feature this CPU has (a few libraries then compile locally)


@dataclass
class TuningConfig:
    """Build settings and hardware support. "auto" values are resolved by tuning.resolve()."""

    march: str = "native"  # -march for packages compiled locally (does not affect binary packages)
    jobs: int = 0  # MAKEOPTS -j; 0 = auto (min(threads, RAM/2GiB))
    cpu_flags: CpuFlags = CpuFlags.AUTO
    l10n: str = "auto"  # "auto" (from locale), "" (none) or space-separated values like "de fr"
    video_cards: str = "auto"  # extra VIDEO_CARDS: "auto", "" or e.g. "virgl"
    nvidia: Toggle = Toggle.AUTO  # proprietary NVIDIA driver (open kernel modules, Turing+)
    video_acceleration: Toggle = Toggle.AUTO  # Intel VA-API driver for hardware video decoding
    laptop: Toggle = Toggle.AUTO  # power-profiles-daemon (+ thermald on Intel)
    bluetooth: Toggle = Toggle.AUTO
    printing: Toggle = Toggle.AUTO  # CUPS
    vm_guest: Toggle = Toggle.AUTO  # guest agents when running in a VM
    firmware: Toggle = Toggle.AUTO  # linux-firmware, sof-firmware, CPU microcode (not needed in a VM)
    fingerprint: Toggle = Toggle.AUTO  # fprintd, when a fingerprint reader is detected (off by default)


@dataclass
class SetupConfig:
    """Setup of installed software beyond the Handbook (see tuning.setup_features). "auto" is the
    default for the chosen desktop; each one can be turned off, and undone later."""

    sound: Toggle = Toggle.AUTO  # PipeWire user services for every user, rtkit (desktops)
    private_home: Toggle = Toggle.AUTO  # home directories readable only by their owner
    autounmask: Toggle = Toggle.AUTO  # zz-autounmask files for portage's proposals
    portage_tools: Toggle = Toggle.AUTO  # eix, portage-utils
    flathub: Toggle = Toggle.AUTO  # the Flathub remote for flatpak (desktops)
    firewall: Toggle = Toggle.AUTO  # ufw, incoming connections denied (desktops)
    qtwebengine_bindist: Toggle = Toggle.AUTO  # use the prebuilt QtWebEngine (desktops)
    mesa_vaapi: Toggle = Toggle.AUTO  # hardware video decoding in Mesa (off: Mesa then compiles)
    fwupd: Toggle = Toggle.AUTO  # firmware updates (off: compiles)
    guru: Toggle = Toggle.AUTO  # enable the GURU repository (off)
    cli_tools: Toggle = Toggle.AUTO  # git, ripgrep, rsync, ... (off)
    lock_boot_editor: Toggle = Toggle.AUTO  # systemd-boot `editor no` (off)
    ssh: Toggle = Toggle.AUTO  # OpenSSH server (off)


@dataclass
class NetworkConfig:
    """Wired network. An empty address means DHCP (the default)."""

    address: str = ""  # static IPv4 address with prefix, e.g. "192.168.1.20/24"
    gateway: str = ""
    dns: list[str] = field(default_factory=list)


@dataclass
class BootConfig:
    timeout: int = 3
    extra_cmdline: str = ""  # appended to the kernel command line (e.g. "console=ttyS0")


@dataclass
class InstallConfig:
    disk: DiskConfig = field(default_factory=DiskConfig)
    system: SystemConfig = field(default_factory=SystemConfig)
    user: UserConfig = field(default_factory=UserConfig)
    desktop: Desktop = Desktop.KDE
    portage: PortageConfig = field(default_factory=PortageConfig)
    tuning: TuningConfig = field(default_factory=TuningConfig)
    setup: SetupConfig = field(default_factory=SetupConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    boot: BootConfig = field(default_factory=BootConfig)


@dataclass
class Secrets:
    luks_passphrase: str | None = None
    user_password: str | None = None

    def as_dict(self) -> dict[str, str]:
        return {k: v for k, v in dataclasses.asdict(self).items() if v is not None}


class ConfigError(ValueError):
    pass


# --------------------------------------------------------------------------- TOML input


def _build(cls: type, data: object, where: str):
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a table")
    hints = typing.get_type_hints(cls)
    known = {f.name for f in dataclasses.fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
    kwargs = {}
    for name, value in data.items():
        kwargs[name] = _coerce(hints[name], value, f"{where}.{name}" if where else name)
    return cls(**kwargs)


def _coerce(tp, value, where: str):
    args = typing.get_args(tp)
    if type(None) in args:  # Optional[X]: TOML has no null, so a present value must be X
        (tp,) = [a for a in args if a is not type(None)]
    if dataclasses.is_dataclass(tp):
        return _build(tp, value, where)
    if isinstance(tp, type) and issubclass(tp, StrEnum):
        try:
            return tp(value)
        except ValueError:
            choices = ", ".join(m.value for m in tp)
            raise ConfigError(f"{where}: must be one of {choices}") from None
    if typing.get_origin(tp) is list:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{where}: expected a list of strings")
        return list(value)
    # bool must be checked before int (bool is a subclass of int)
    if tp is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{where}: expected true/false")
        return value
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where}: expected an integer")
        return value
    if tp is str:
        if not isinstance(value, str):
            raise ConfigError(f"{where}: expected a string")
        return value
    raise ConfigError(f"{where}: unsupported type {tp!r}")  # pragma: no cover


def loads(text: str, *, allow_secrets: bool = False) -> tuple[InstallConfig, Secrets]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"invalid TOML: {e}") from None
    raw_secrets = data.pop("secrets", None)
    if raw_secrets is not None and not allow_secrets:
        raise ConfigError(
            "config contains a [secrets] table; refusing unless secrets in config are allowed "
            "(--allow-secrets-in-config, meant for automated VM tests only)"
        )
    cfg = _build(InstallConfig, data, "")
    secrets = _build(Secrets, raw_secrets, "secrets") if raw_secrets else Secrets()
    return cfg, secrets


def load(path: Path, *, allow_secrets: bool = False) -> tuple[InstallConfig, Secrets]:
    return loads(path.read_text(), allow_secrets=allow_secrets)


# --------------------------------------------------------------------------- TOML output


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        # Basic string with the escapes TOML requires.
        esc = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return f'"{esc}"'
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"cannot serialize {type(v)}")


def dumps(cfg: InstallConfig) -> str:
    """Serialize a config (never secrets) to TOML."""
    top: list[str] = ["# emergence install configuration"]
    tables: list[str] = []
    for f in dataclasses.fields(cfg):
        value = getattr(cfg, f.name)
        if dataclasses.is_dataclass(value):
            lines = [f"\n[{f.name}]"]
            for sub in dataclasses.fields(value):
                lines.append(f"{sub.name} = {_toml_value(_plain(getattr(value, sub.name)))}")
            tables.append("\n".join(lines))
        else:
            top.append(f"{f.name} = {_toml_value(_plain(value))}")
    return "\n".join(top) + "\n" + "\n".join(tables) + "\n"


def _plain(v):
    return v.value if isinstance(v, StrEnum) else v


# --------------------------------------------------------------------------- validation

HOSTNAME_RE = re.compile(r"^(?=.{1,63}$)[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$")
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(_[A-Z]{2})?(\.[A-Za-z0-9-]+)?(@[A-Za-z]+)?$")
KEYMAP_RE = re.compile(r"^[A-Za-z0-9._-]+$")
TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$")
ATOM_RE = re.compile(r"^[A-Za-z0-9+_.-]+/[A-Za-z0-9+_.-]+(:[A-Za-z0-9+_.-]+)?$")
DEVICE_RE = re.compile(r"^/dev/[A-Za-z0-9/_.-]+$")
MARCH_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
USE_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_@.+-]*$")
SSH_KEY_RE = re.compile(
    r"^(ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp\d+|sk-[a-z0-9.@-]+) [A-Za-z0-9+/=]+( [^\n]*)?$")
RESERVED_USERS = {"root", "portage", "nobody", "daemon", "bin", "sys", "adm", "wheel"}


def validate(
    cfg: InstallConfig, secrets: Secrets | None = None, *, zoneinfo: Path | None = None
) -> list[str]:
    """Return a list of human-readable problems; empty means valid.

    If `secrets` is given, also check that the secrets the config needs are present.
    """
    errs: list[str] = []
    d, s, u, p, b = cfg.disk, cfg.system, cfg.user, cfg.portage, cfg.boot

    if not d.device:
        errs.append("disk.device: no target disk selected")
    elif not DEVICE_RE.match(d.device):
        errs.append(f"disk.device: {d.device!r} is not a /dev path")
    if not 1024 <= d.esp_size_mib <= 16384:
        errs.append("disk.esp_size_mib: must be between 1024 and 16384")
    if not 0 <= d.swapfile_gib <= 256:
        errs.append("disk.swapfile_gib: must be between 0 and 256")

    for loc in s.extra_locales:
        if not LOCALE_RE.match(loc):
            errs.append(f"system.extra_locales: {loc!r} is not a valid locale (e.g. de_DE.UTF-8)")
    if not HOSTNAME_RE.match(s.hostname):
        errs.append(f"system.hostname: {s.hostname!r} is not a valid hostname")
    if not TIMEZONE_RE.match(s.timezone) or ".." in s.timezone:
        errs.append(f"system.timezone: {s.timezone!r} is not a valid timezone name")
    elif zoneinfo is not None and not (zoneinfo / s.timezone).is_file():
        errs.append(f"system.timezone: unknown timezone {s.timezone!r}")
    if not LOCALE_RE.match(s.locale):
        errs.append(f"system.locale: {s.locale!r} is not a valid locale (e.g. en_US.UTF-8)")
    if not KEYMAP_RE.match(s.keymap):
        errs.append(f"system.keymap: {s.keymap!r} is not a valid keymap name")
    if not KEYMAP_RE.match(s.xkb_layout):
        errs.append(f"system.xkb_layout: {s.xkb_layout!r} is not a valid layout name")

    if not USERNAME_RE.match(u.username):
        errs.append("user.username: must start with a letter or _, then a-z 0-9 _ - (max 32)")
    elif u.username in RESERVED_USERS:
        errs.append(f"user.username: {u.username!r} is reserved")
    if any(c in u.full_name for c in ":\n,"):
        errs.append("user.full_name: must not contain ':', ',' or newlines")
    if u.password_hash and not u.password_hash.startswith("$"):
        errs.append("user.password_hash: must be a crypt(3) hash such as $6$... or $y$...")
    for key in u.ssh_keys:
        if not SSH_KEY_RE.match(key.strip()):
            errs.append(f"user.ssh_keys: {key[:24]!r}... is not an OpenSSH public key line")

    if not p.mirror.startswith("https://"):
        errs.append("portage.mirror: must be an https:// URL")
    for atom in p.extra_packages:
        if not ATOM_RE.match(atom):
            errs.append(f"portage.extra_packages: {atom!r} is not a category/package atom")

    tu = cfg.tuning
    if not MARCH_RE.match(tu.march):
        errs.append(f"tuning.march: {tu.march!r} is not a valid -march value")
    if not 0 <= tu.jobs <= 1024:
        errs.append("tuning.jobs: must be between 0 (auto) and 1024")
    for name in ("l10n", "video_cards"):
        value = getattr(tu, name)
        if value != "auto" and not all(USE_VALUE_RE.match(v) for v in value.split()):
            errs.append(f"tuning.{name}: {value!r} must be 'auto' or space-separated values")

    errs += _network_errors(cfg.network)

    if not 0 <= b.timeout <= 60:
        errs.append("boot.timeout: must be between 0 and 60")
    if "\n" in b.extra_cmdline:
        errs.append("boot.extra_cmdline: must be a single line")

    if secrets is not None:
        if d.encrypt:
            if not secrets.luks_passphrase:
                errs.append("secrets: an encryption passphrase is required")
            elif len(secrets.luks_passphrase) < 8:
                errs.append("secrets: the encryption passphrase must be at least 8 characters")
        if not u.password_hash and not secrets.user_password:
            errs.append("secrets: a user password is required")
    return errs


def _network_errors(n: NetworkConfig) -> list[str]:
    if not n.address:
        if n.gateway or n.dns:
            return ["network.address: a gateway or DNS servers need a static address"]
        return []
    errs = []
    try:
        iface = ipaddress.IPv4Interface(n.address)
        if "/" not in n.address:
            errs.append("network.address: add the prefix length, e.g. 192.168.1.20/24")
    except ValueError:
        return [f"network.address: {n.address!r} is not an IPv4 address with prefix (192.168.1.20/24)"]
    if n.gateway:
        try:
            if ipaddress.IPv4Address(n.gateway) not in iface.network:
                errs.append(f"network.gateway: {n.gateway} is not in {iface.network}")
        except ValueError:
            errs.append(f"network.gateway: {n.gateway!r} is not an IPv4 address")
    for d in n.dns:
        try:
            ipaddress.ip_address(d)
        except ValueError:
            errs.append(f"network.dns: {d!r} is not an IP address")
    return errs
