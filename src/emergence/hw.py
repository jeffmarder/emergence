"""Hardware and live-environment detection.

Everything reads from files under a `root` (default /), so detection can be unit-tested
against a fake sysfs/procfs tree.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Marker file present only on the emergence live ISO.
LIVE_MARKER = Path("/etc/emergence-live")

# /proc/cpuinfo flag names required for each x86-64 micro-architecture level.
# (LZCNT is reported as "abm".)
X86_64_V2 = {"cx16", "lahf_lm", "popcnt", "sse4_1", "sse4_2", "ssse3"}
X86_64_V3 = X86_64_V2 | {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "abm", "movbe", "xsave"}

# DMI chassis types that are portable machines (SMBIOS spec, section 7.4.1).
LAPTOP_CHASSIS = {8, 9, 10, 11, 14, 30, 31, 32}

GPU_VENDORS = {
    "0x8086": "intel",
    "0x1002": "amd",
    "0x10de": "nvidia",
    "0x1af4": "virtio",
    "0x15ad": "vmware",
    "0x1234": "qemu-std",
    "0x1b36": "qxl",
    "0x80ee": "virtualbox",
}


@dataclass(frozen=True)
class Disk:
    path: str
    name: str
    size_bytes: int
    model: str
    transport: str
    removable: bool

    @property
    def size_human(self) -> str:
        return human_bytes(self.size_bytes)

    def label(self) -> str:
        bits = [self.name, self.size_human, self.model or "unknown model"]
        if self.transport:
            bits.append(self.transport)
        if self.removable:
            bits.append("removable")
        return "  ".join(bits)


@dataclass(frozen=True)
class Gpu:
    vendor: str  # see GPU_VENDORS values, or the raw PCI vendor id
    device_id: int
    pci_slot: str = ""

    @property
    def nvidia_open_capable(self) -> bool:
        """Turing (2018) and newer: supported by the open NVIDIA kernel modules."""
        return self.vendor == "nvidia" and self.device_id >= 0x1E00


@dataclass(frozen=True)
class Hardware:
    """Facts about the machine that influence the plan and the recommended defaults."""

    cpu_vendor: str = "other"  # "intel", "amd" or "other"
    cpu_model: str = ""
    cpu_flags: frozenset[str] = frozenset()  # /proc/cpuinfo names
    threads: int = 1
    mem_bytes: int = 0
    gpus: tuple[Gpu, ...] = ()
    virt: str = "none"  # "none", "qemu", "vmware", "virtualbox", "hyperv", "other"
    chassis_type: int = 0
    has_battery: bool = False
    has_bluetooth: bool = False
    has_wifi: bool = False
    has_fingerprint: bool = False
    notes: tuple[str, ...] = field(default=(), compare=False)

    @property
    def x86_64_v3(self) -> bool:
        return self.cpu_flags >= X86_64_V3

    @property
    def mem_gib(self) -> float:
        return self.mem_bytes / 1024**3

    @property
    def is_laptop(self) -> bool:
        return self.chassis_type in LAPTOP_CHASSIS or self.has_battery

    def gpu_vendors(self) -> set[str]:
        return {g.vendor for g in self.gpus}

    def summary(self) -> str:
        bits = [
            self.cpu_model or f"{self.cpu_vendor} CPU",
            f"{self.threads} threads",
            f"{self.mem_gib:.0f} GiB RAM",
            "x86-64-v3" if self.x86_64_v3 else "x86-64 (pre-v3)",
        ]
        if self.gpus:
            bits.append("GPU: " + ", ".join(sorted(self.gpu_vendors())))
        if self.virt != "none":
            bits.append(f"virtual machine ({self.virt})")
        if self.is_laptop:
            bits.append("laptop")
        if self.has_wifi:
            bits.append("Wi-Fi")
        if self.has_bluetooth:
            bits.append("Bluetooth")
        if self.has_fingerprint:
            bits.append("fingerprint reader")
        return " · ".join(bits)


def human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------- disks

MIN_DISK_BYTES = 20 * 1024**3


def parse_lsblk(text: str, exclude: set[str] = frozenset()) -> list[Disk]:
    """Parse `lsblk -J -b -d -o NAME,PATH,SIZE,MODEL,TYPE,TRAN,RM,RO` output into candidate disks."""
    disks = []
    for dev in json.loads(text).get("blockdevices", []):
        if dev.get("type") != "disk" or _truthy(dev.get("ro")):
            continue
        path = dev.get("path") or f"/dev/{dev['name']}"
        if path in exclude or dev["name"].startswith(("zram", "loop", "sr", "ram")):
            continue
        size = int(dev.get("size") or 0)
        if size < MIN_DISK_BYTES:
            continue
        disks.append(
            Disk(
                path=path,
                name=dev["name"],
                size_bytes=size,
                model=(dev.get("model") or "").strip(),
                transport=(dev.get("tran") or "").strip(),
                removable=_truthy(dev.get("rm")),
            )
        )
    return disks


def _truthy(v) -> bool:
    return v in (True, 1, "1", "true")


def list_disks() -> list[Disk]:
    out = subprocess.run(
        ["lsblk", "-J", "-b", "-d", "-o", "NAME,PATH,SIZE,MODEL,TYPE,TRAN,RM,RO"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return parse_lsblk(out, exclude=live_media_disks())


def live_media_disks() -> set[str]:
    """Disks backing the running live system (never offered as install targets)."""
    disks: set[str] = set()
    for mnt in ("/run/initramfs/live", "/run/initramfs/isoscan"):
        src = subprocess.run(
            ["findmnt", "-n", "-o", "SOURCE", mnt], capture_output=True, text=True
        ).stdout.strip()
        if not src:
            continue
        parent = subprocess.run(
            ["lsblk", "-n", "-d", "-o", "PKNAME", src], capture_output=True, text=True
        ).stdout.strip()
        disks.add(f"/dev/{parent}" if parent else src)
    return disks


def partition_path(disk: str, number: int) -> str:
    """/dev/sda + 1 -> /dev/sda1; /dev/nvme0n1 + 1 -> /dev/nvme0n1p1."""
    sep = "p" if re.search(r"\d$", disk) else ""
    return f"{disk}{sep}{number}"


# --------------------------------------------------------------------------- detection


def parse_cpuinfo(text: str) -> tuple[str, str, set[str]]:
    """Return (vendor, model name, flags) from /proc/cpuinfo (first CPU)."""
    vendor, model, flags = "other", "", set()
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "vendor_id" and vendor == "other":
            vendor = {"GenuineIntel": "intel", "AuthenticAMD": "amd"}.get(value, "other")
        elif key == "model name" and not model:
            model = re.sub(r"\s+", " ", value)
        elif key == "flags" and not flags:
            flags = set(value.split())
    return vendor, model, flags


def parse_meminfo(text: str) -> int:
    m = re.search(r"^MemTotal:\s+(\d+)\s+kB", text, re.M)
    return int(m.group(1)) * 1024 if m else 0


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def detect_gpus(root: Path) -> tuple[Gpu, ...]:
    gpus = []
    pci = root / "sys/bus/pci/devices"
    if not pci.is_dir():
        return ()
    for dev in sorted(pci.iterdir()):
        if not _read(dev / "class").startswith("0x03"):  # display controller
            continue
        vendor_id = _read(dev / "vendor").lower()
        try:
            device_id = int(_read(dev / "device"), 16)
        except ValueError:
            device_id = 0
        gpus.append(Gpu(GPU_VENDORS.get(vendor_id, vendor_id), device_id, dev.name))
    return tuple(gpus)


def detect_virt(root: Path, cpu_flags: set[str]) -> str:
    dmi = root / "sys/class/dmi/id"
    ident = " ".join(_read(dmi / f) for f in ("sys_vendor", "product_name", "board_vendor")).lower()
    if "qemu" in ident or "kvm" in ident:
        return "qemu"
    if "vmware" in ident:
        return "vmware"
    if "innotek" in ident or "virtualbox" in ident:
        return "virtualbox"
    if "microsoft" in ident and "virtual" in ident:
        return "hyperv"
    return "other" if "hypervisor" in cpu_flags else "none"


def detect_battery(root: Path) -> bool:
    ps = root / "sys/class/power_supply"
    if not ps.is_dir():
        return False
    # scope=Device marks peripherals (mice, keyboards) that report their own battery.
    return any(
        _read(d / "type") == "Battery" and _read(d / "scope") != "Device" for d in ps.iterdir()
    )


def detect_wifi(root: Path) -> bool:
    net = root / "sys/class/net"
    if not net.is_dir():
        return False
    return any((d / "wireless").exists() or (d / "phy80211").exists() for d in net.iterdir())


# USB vendors whose devices on PCs are fingerprint readers (the vendors libfprint supports).
# Elan also makes touchscreens, so only its fingerprint product range (0x0c..) counts.
FINGERPRINT_USB_VENDORS = {
    "27c6",  # Goodix
    "06cb",  # Synaptics
    "138a",  # Validity
    "147e",  # UPEK
    "08ff",  # AuthenTec
    "1c7a",  # LighTuning / Egis
    "2808",  # FocalTech
    "10a5",  # FPC
}


def detect_fingerprint(root: Path) -> bool:
    usb = root / "sys/bus/usb/devices"
    if not usb.is_dir():
        return False
    for d in usb.iterdir():
        vendor, product = _read(d / "idVendor").lower(), _read(d / "idProduct").lower()
        if vendor in FINGERPRINT_USB_VENDORS or (vendor == "04f3" and product.startswith("0c")):
            return True
    return False


def detect_hardware(root: Path = Path("/")) -> Hardware:
    vendor, model, flags = parse_cpuinfo(_read(root / "proc/cpuinfo"))
    try:
        chassis = int(_read(root / "sys/class/dmi/id/chassis_type") or 0)
    except ValueError:
        chassis = 0
    bt = root / "sys/class/bluetooth"
    return Hardware(
        cpu_vendor=vendor,
        cpu_model=model,
        cpu_flags=frozenset(flags),
        threads=max(1, _count_cpus(root)),
        mem_bytes=parse_meminfo(_read(root / "proc/meminfo")),
        gpus=detect_gpus(root),
        virt=detect_virt(root, flags),
        chassis_type=chassis,
        has_battery=detect_battery(root),
        has_bluetooth=bt.is_dir() and any(bt.iterdir()),
        has_wifi=detect_wifi(root),
        has_fingerprint=detect_fingerprint(root),
    )


def _count_cpus(root: Path) -> int:
    return sum(1 for line in _read(root / "proc/cpuinfo").splitlines() if line.startswith("processor"))


def is_uefi() -> bool:
    return Path("/sys/firmware/efi").is_dir()


def is_live() -> bool:
    return LIVE_MARKER.exists()
