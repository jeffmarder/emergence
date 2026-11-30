"""Turn detected hardware + the desktop choice into build settings and hardware support.

Guiding rule: binary packages from the Gentoo binhost are only used when a package's USE
flags (including USE_EXPAND variables like CPU_FLAGS_X86, VIDEO_CARDS and L10N) exactly match
one of the builds on the binhost. So:

* CFLAGS/-march and MAKEOPTS are free: they only affect packages compiled locally.
* CPU_FLAGS_X86 defaults to exactly the flags the chosen binhost was built with. This is
  *required* for the x86-64-v3 binhost: with the profile default (mmx mmxext sse sse2), about
  half of all packages that have CPU_FLAGS_X86 (babl, flac, fftw, gtk4, ...) would have no
  matching binary and would compile locally.
* Everything else that changes USE is opt-in or limited to small packages, and the UI shows
  what it costs.

Binhost facts below were measured from the binhost Packages index (2026-11-29); see
tests/test_tuning.py and DESIGN.md.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field

from .config import CpuFlags, Desktop, InstallConfig, Toggle
from .hw import Hardware

# /proc/cpuinfo flag -> CPU_FLAGS_X86 value (same mapping as app-portage/cpuid2cpuflags).
CPUINFO_TO_CPU_FLAGS = {
    "3dnow": "3dnow", "3dnowext": "3dnowext", "aes": "aes", "avx": "avx", "avx2": "avx2",
    "avx512f": "avx512f", "avx512bw": "avx512bw", "avx512cd": "avx512cd", "avx512dq": "avx512dq",
    "avx512er": "avx512er", "avx512ifma": "avx512ifma", "avx512pf": "avx512pf",
    "avx512vbmi": "avx512vbmi", "avx512vl": "avx512vl", "avx512_4fmaps": "avx512_4fmaps",
    "avx512_4vnniw": "avx512_4vnniw", "avx512_bf16": "avx512_bf16",
    "avx512_bitalg": "avx512_bitalg", "avx512_fp16": "avx512_fp16",
    "avx512_vbmi2": "avx512_vbmi2", "avx512_vnni": "avx512_vnni",
    "avx512_vpopcntdq": "avx512_vpopcntdq", "bmi1": "bmi1", "bmi2": "bmi2", "f16c": "f16c",
    "fma": "fma3", "fma4": "fma4", "mmx": "mmx", "mmxext": "mmxext", "pclmulqdq": "pclmul",
    "popcnt": "popcnt", "rdrand": "rdrand", "sha_ni": "sha", "sse": "sse", "sse2": "sse2",
    "pni": "sse3", "sse4_1": "sse4_1", "sse4_2": "sse4_2", "sse4a": "sse4a", "ssse3": "ssse3",
    "vpclmulqdq": "vpclmulqdq", "xop": "xop",
}

# CPU_FLAGS_X86 the official binhosts were built with (measured from their Packages index).
BINHOST_CPU_FLAGS = {
    "x86-64": frozenset({"mmx", "mmxext", "sse", "sse2"}),
    "x86-64-v3": frozenset({
        "mmx", "mmxext", "sse", "sse2", "sse3", "ssse3", "sse4_1", "sse4_2", "popcnt",
        "avx", "avx2", "f16c", "fma3",
    }),
}

# Packages on the binhost whose IUSE has CPU flags beyond the v3 set (measured). With
# cpu_flags = "native" these compile locally on every update; they are all small libraries.
NATIVE_FLAG_COST = "libgcrypt, nettle, libsodium, zlib-ng, json-c, numpy and a few others"

VM_GUEST = {
    "qemu": (["app-emulation/qemu-guest-agent"], ["qemu-guest-agent"]),
    "vmware": (["app-emulation/open-vm-tools"], ["vmtoolsd"]),
}


# GPU vendor (hw.GPU_VENDORS) -> VIDEO_CARDS values for exactly that hardware.
GPU_VIDEO_CARDS = {
    "intel": ("intel",),
    "amd": ("amdgpu", "radeonsi"),
    "virtio": ("virgl",),
    "vmware": ("vmware",),
}

# package.use/package.license files, named as in the Handbook where it names them.
PACKAGE_USE_DIR = "/etc/portage/package.use"
CPU_FLAGS_FILE = f"{PACKAGE_USE_DIR}/00cpu-flags"
VIDEO_CARDS_FILE = f"{PACKAGE_USE_DIR}/00video_cards"


class TuningError(ValueError):
    pass


def cpu_flags_for(hw: Hardware) -> frozenset[str]:
    """CPU_FLAGS_X86 values supported by this CPU."""
    flags = {CPUINFO_TO_CPU_FLAGS[f] for f in hw.cpu_flags if f in CPUINFO_TO_CPU_FLAGS}
    if "sse" in hw.cpu_flags:
        flags.add("mmxext")  # SSE implies the MMX extensions (cpuid2cpuflags does the same)
    return frozenset(flags)


def video_cards_for(hw: Hardware, *, nvidia_driver: bool) -> tuple[str, ...]:
    """VIDEO_CARDS for only this machine's GPUs (used for the commented-out tuned line)."""
    cards: list[str] = []
    for vendor in sorted(hw.gpu_vendors()):
        if vendor == "nvidia":
            values: tuple[str, ...] = ("nvidia",) if nvidia_driver else ("nouveau",)
        else:
            values = GPU_VIDEO_CARDS.get(vendor, ())
        cards += [v for v in values if v not in cards]
    return tuple(cards)


def default_jobs(hw: Hardware) -> int:
    """Parallel compile jobs: one per thread, but at least ~2 GiB of RAM per job."""
    by_mem = int(hw.mem_gib // 2) if hw.mem_bytes else hw.threads
    return max(1, min(hw.threads, by_mem))


def l10n_for_locale(locale: str) -> tuple[str, ...]:
    """L10N values for a locale. en_US needs none (and matches the binhost)."""
    base = locale.split(".", 1)[0].split("@", 1)[0]
    lang, _, region = base.partition("_")
    if lang in ("", "C", "POSIX") or (lang == "en" and region in ("", "US")):
        return ()
    if lang == "en":
        return (f"en-{region}",)
    return (lang, f"{lang}-{region}") if region else (lang,)


@dataclass(frozen=True)
class Feature:
    key: str  # matches the TuningConfig field name
    label: str
    enabled: bool
    reason: str  # why it is (or isn't) recommended
    cost: str = ""  # extra local compiling, if any
    applicable: bool = True  # False: hidden in the TUI unless forced on in the config
    packages: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    package_use: tuple[str, ...] = ()
    package_license: tuple[str, ...] = ()


@dataclass(frozen=True)
class Resolved:
    binhost: str
    march: str
    desktop: bool  # a graphical desktop is installed
    jobs: int
    load: int
    cpu_flags: tuple[str, ...]
    cpu_flags_extra: tuple[str, ...]  # what "native" would add beyond the binhost set
    l10n: tuple[str, ...]
    video_cards: tuple[str, ...]
    features: tuple[Feature, ...] = field(default=())
    # Tuned for this machine instead of the binhost; written commented out (see package_use).
    native_cpu_flags: tuple[str, ...] = ()
    native_video_cards: tuple[str, ...] = ()

    def tuned_cpu_flags(self) -> tuple[str, ...]:
        """The native CPU_FLAGS_X86 line, if it differs from the active one."""
        return self.native_cpu_flags if set(self.native_cpu_flags) != set(self.cpu_flags) else ()

    def tuned_video_cards(self) -> tuple[str, ...]:
        """VIDEO_CARDS for exactly this machine's GPUs, if there is a desktop to use them."""
        return self.native_video_cards if self.desktop else ()

    def enabled(self) -> list[Feature]:
        return [f for f in self.features if f.enabled]

    def packages(self) -> list[str]:
        return [p for f in self.enabled() for p in f.packages]

    def services(self) -> list[str]:
        return [s for f in self.enabled() for s in f.services]

    def make_conf(self) -> str:
        rust = '\nRUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"' if self.march == "native" else ""
        l10n = f'\n# Translations and spell checking for your language.\nL10N="{" ".join(self.l10n)}"' \
            if self.l10n else ""
        return f"""
# Accept free software plus redistributable firmware/binaries (linux-firmware, microcode).
ACCEPT_LICENSE="-* @FREE @BINARY-REDISTRIBUTABLE"
# Signed binary packages from the Gentoo binhost ({self.binhost}, see binrepos.conf).
FEATURES="${{FEATURES}} getbinpkg binpkg-request-signature"

# dist-kernel: rebuild external kernel modules and the initramfs on kernel upgrades.
# networkmanager: NetworkManager integration. (The binhost builds with both enabled.)
USE="${{USE}} dist-kernel networkmanager"{l10n}

# Compiler settings for packages built locally. They do not affect which binary packages
# match, so optimizing for this CPU is free. CFLAGS etc. are re-set because make.conf
# expands ${{COMMON_FLAGS}} where it is used.
COMMON_FLAGS="-march={self.march} -O2 -pipe"
CFLAGS="${{COMMON_FLAGS}}"
CXXFLAGS="${{COMMON_FLAGS}}"
FCFLAGS="${{COMMON_FLAGS}}"
FFLAGS="${{COMMON_FLAGS}}"{rust}
MAKEOPTS="-j{self.jobs} -l{self.load}"
{self._tuned_make_conf()}"""

    def _tuned_make_conf(self) -> str:
        """Commented guide to building everything tuned for this machine, for later."""
        cpu, cards = self.tuned_cpu_flags(), self.tuned_video_cards()
        lines = [
            "",
            "# --- Later: compiling everything tuned for this machine (optional) ---",
            "# To use binary packages, a few USE_EXPAND values are set to match the binhost instead",
            "# of this hardware. (-march above already applies to everything compiled locally.)",
        ]
        if cpu or cards:
            lines.append(f"# Tuned values are ready, commented out, in {PACKAGE_USE_DIR}/:")
        if cpu:
            extra = sorted(set(cpu) - set(self.cpu_flags))
            lines += textwrap.wrap(
                f"every instruction set of this CPU (adds {' '.join(extra)})", width=88,
                initial_indent="#   00cpu-flags    ", subsequent_indent="#                  ",
                break_on_hyphens=False,
            )
        if cards:
            lines.append(f"#   00video_cards  only this machine's graphics drivers: {' '.join(cards)}")
        lines += [
            "# When you are ready:",
            "#   1. Uncomment the \"Tuned\" lines in those files.",
            "#   2. To compile everything instead of using binaries, comment out the FEATURES",
            "#      line with getbinpkg above.",
            "#   3. emerge --ask --emptytree @world   (many hours, especially with a desktop)",
            "# Keeping getbinpkg and running `emerge --ask -uDN @world` instead rebuilds only the",
            "# packages whose USE changed and keeps binaries for everything else.",
        ]
        return "\n".join(lines) + "\n"

    def package_use_files(self, *, encrypt: bool = True) -> dict[str, str]:
        """/etc/portage/package.use/<name> -> content. Every value that differs from what the
        binhost was built with makes the affected packages compile locally."""
        cpu = [f"# CPU features (matches the {self.binhost} binhost unless set to native).",
               f"*/* CPU_FLAGS_X86: {' '.join(self.cpu_flags)}"]
        if tuned := self.tuned_cpu_flags():
            cpu += ["# Tuned: all CPU features of this machine (what cpuid2cpuflags prints).",
                    "# Uncomment when you are ready to compile (see the end of make.conf).",
                    f"#*/* CPU_FLAGS_X86: {' '.join(tuned)}"]
        files = {
            f"{PACKAGE_USE_DIR}/00cpu-flags": cpu,
            # Handbook (Kernel, Bootloader): systemd-boot via systemd's kernel-install.
            f"{PACKAGE_USE_DIR}/systemd-boot": ["sys-apps/systemd boot",
                                                "sys-kernel/installkernel systemd systemd-boot"],
            # Handbook (Kernel): generate an initramfs on each kernel installation.
            f"{PACKAGE_USE_DIR}/installkernel": ["sys-kernel/installkernel dracut"],
            # Handbook (System): NetworkManager on non-desktop profiles needs wpa_supplicant[dbus].
            f"{PACKAGE_USE_DIR}/networkmanager": ["net-wireless/wpa_supplicant dbus"],
        }
        if encrypt:
            files[f"{PACKAGE_USE_DIR}/cryptsetup"] = [
                "# systemd-cryptsetup unlocks the LUKS volume in the initramfs.",
                "sys-apps/systemd cryptsetup"]
        video: list[str] = []
        if self.video_cards:
            video += ["# Extra graphics drivers on top of the profile default (rebuilds mesa locally).",
                      f"*/* VIDEO_CARDS: {' '.join(self.video_cards)}"]
        if tuned := self.tuned_video_cards():
            video += ["# Tuned: only the graphics drivers this machine needs (the profile default",
                      "# builds drivers for every common GPU). Uncomment when you are ready to compile.",
                      f"#*/* VIDEO_CARDS: -* {' '.join(tuned)}"]
        if video:
            files[VIDEO_CARDS_FILE] = video
        for f in self.enabled():
            if f.package_use:
                files[f"{PACKAGE_USE_DIR}/{f.key}"] = list(f.package_use)
        return {path: "\n".join(lines) + "\n" for path, lines in files.items()}

    def package_license_files(self) -> dict[str, str]:
        """/etc/portage/package.license/<name> -> content (per-package license acceptance)."""
        return {f"/etc/portage/package.license/{f.key}": "\n".join(f.package_license) + "\n"
                for f in self.enabled() if f.package_license}


def _choose(toggle: Toggle, recommended: bool) -> bool:
    return recommended if toggle is Toggle.AUTO else toggle is Toggle.YES


def features(cfg: InstallConfig, hw: Hardware) -> tuple[Feature, ...]:
    t, desktop = cfg.tuning, cfg.desktop
    gui = desktop is not Desktop.NONE
    out: list[Feature] = []

    nv = [g for g in hw.gpus if g.vendor == "nvidia"]
    nv_ok = any(g.nvidia_open_capable for g in nv)
    if not nv:
        nv_reason = "no NVIDIA GPU detected"
    elif not nv_ok:
        nv_reason = "this NVIDIA GPU predates Turing; the open-source nouveau driver is used"
    elif not gui:
        nv_reason = "NVIDIA GPU detected; enable it if you need CUDA or GPU compute"
    else:
        nv_reason = "NVIDIA GPU (Turing or newer) detected"
    out.append(Feature(
        "nvidia", "NVIDIA driver (open kernel modules)", _choose(t.nvidia, nv_ok and gui), nv_reason,
        cost="kernel modules are compiled for each kernel (a few minutes)",
        applicable=bool(nv),
        packages=("x11-drivers/nvidia-drivers",),
        package_license=("x11-drivers/nvidia-drivers NVIDIA-2025",),
    ))

    intel_gpu = "intel" in hw.gpu_vendors()
    out.append(Feature(
        "video_acceleration", "Hardware video decoding (Intel VA-API driver)",
        _choose(t.video_acceleration, intel_gpu and gui),
        "Intel graphics detected" if intel_gpu else "only needed for Intel graphics "
        "(AMD and NVIDIA decoding work out of the box)",
        cost="not on the binhost: compiled locally (~5 minutes)",
        applicable=intel_gpu,
        packages=("media-libs/libva-intel-media-driver",),
    ))

    # Handbook (Kernel): "Suggested: Linux Firmware", SOF firmware, "Suggested: Microcode".
    # AMD microcode ships in linux-firmware; Intel's is a separate package. A virtual machine
    # needs none of it: the host loads microcode and the devices are emulated.
    in_vm = hw.virt != "none"
    out.append(Feature(
        "firmware", "Firmware and CPU microcode", _choose(t.firmware, not in_vm),
        f"not needed in a virtual machine ({hw.virt})" if in_vm else "needed by most Wi-Fi, GPUs and audio",
        packages=("sys-kernel/linux-firmware", "sys-firmware/sof-firmware")
        + (("sys-firmware/intel-microcode",) if hw.cpu_vendor == "intel" else ()),
    ))

    out.append(Feature(
        "laptop", "Laptop power management (power-profiles-daemon"
        + (", thermald)" if hw.cpu_vendor == "intel" else ")"),
        _choose(t.laptop, hw.is_laptop),
        "laptop detected (battery or portable chassis)" if hw.is_laptop else "not a laptop",
        applicable=hw.is_laptop,
        packages=("sys-power/power-profiles-daemon",)
        + (("sys-power/thermald",) if hw.cpu_vendor == "intel" else ()),
        services=("power-profiles-daemon",) + (("thermald",) if hw.cpu_vendor == "intel" else ()),
    ))

    out.append(Feature(
        "bluetooth", "Bluetooth", _choose(t.bluetooth, hw.has_bluetooth and gui),
        "Bluetooth adapter detected" if hw.has_bluetooth else "no Bluetooth adapter detected",
        applicable=hw.has_bluetooth,
        packages=("net-wireless/bluez",), services=("bluetooth",),
    ))

    out.append(Feature(
        "printing", "Printing (CUPS)", _choose(t.printing, gui),
        "standard on desktops" if gui else "not needed on a system without a desktop",
        packages=("net-print/cups",), services=("cups.socket",),
    ))

    guest = VM_GUEST.get(hw.virt)
    if guest:
        pkgs, svcs = guest
        if hw.virt == "qemu" and gui:
            pkgs, svcs = pkgs + ["app-emulation/spice-vdagent"], svcs + ["spice-vdagentd"]
        vm_cost = "not on the binhost: compiled locally" if hw.virt == "vmware" else ""
    else:
        pkgs, svcs, vm_cost = [], [], ""
    out.append(Feature(
        "vm_guest", f"Virtual machine guest tools ({hw.virt})" if guest else "Virtual machine guest tools",
        _choose(t.vm_guest, bool(guest)) and bool(guest),
        f"running under {hw.virt}" if guest else "not running in a supported virtual machine",
        cost=vm_cost, applicable=bool(guest), packages=tuple(pkgs), services=tuple(svcs),
    ))

    if hw.has_wifi:
        out.append(Feature("wifi", "Wi-Fi regulatory database", True, "Wi-Fi adapter detected",
                           applicable=False, packages=("net-wireless/wireless-regdb",)))
    return tuple(out)


def resolve(cfg: InstallConfig, hw: Hardware, binhost: str) -> Resolved:
    t = cfg.tuning
    host_flags = cpu_flags_for(hw)
    binhost_flags = BINHOST_CPU_FLAGS[binhost]
    if binhost == "x86-64-v3" and not hw.x86_64_v3:
        raise TuningError("the x86-64-v3 binhost was selected, but this CPU does not support x86-64-v3")
    cpu_flags = host_flags if t.cpu_flags is CpuFlags.NATIVE else host_flags & binhost_flags
    extra = host_flags - binhost_flags

    if t.video_cards == "auto":
        video_cards: tuple[str, ...] = ()
        if cfg.desktop is not Desktop.NONE:
            if hw.virt == "qemu" and "virtio" in hw.gpu_vendors():
                video_cards = ("virgl",)
            elif hw.virt == "vmware" and "vmware" in hw.gpu_vendors():
                video_cards = ("vmware",)
    else:
        video_cards = tuple(t.video_cards.split())

    jobs = t.jobs or default_jobs(hw)
    feats = features(cfg, hw)
    nvidia_driver = any(f.key == "nvidia" and f.enabled for f in feats)
    return Resolved(
        binhost=binhost,
        march=t.march,
        desktop=cfg.desktop is not Desktop.NONE,
        jobs=jobs,
        load=max(1, hw.threads) + 1,  # Handbook: load average slightly above the thread count
        cpu_flags=tuple(sorted(cpu_flags)),
        cpu_flags_extra=tuple(sorted(extra)),
        l10n=l10n_for_locale(cfg.system.locale) if t.l10n == "auto" else tuple(t.l10n.split()),
        video_cards=video_cards,
        features=feats,
        native_cpu_flags=tuple(sorted(host_flags)),
        native_video_cards=video_cards_for(hw, nvidia_driver=nvidia_driver),
    )


def describe(r: Resolved, hw: Hardware) -> str:
    """Human-readable summary (used by `emergence hardware` and the TUI)."""
    lines = [
        f"Detected: {hw.summary()}",
        "",
        "Build settings",
        f"  binhost        {r.binhost}",
        f"  CFLAGS         -march={r.march} -O2 -pipe   (only affects locally compiled packages)",
        f"  MAKEOPTS       -j{r.jobs} -l{r.load}",
        f"  CPU_FLAGS_X86  {' '.join(r.cpu_flags)}",
    ]
    if r.cpu_flags_extra:
        lines.append(f"                 (native would add: {' '.join(r.cpu_flags_extra)};"
                     f" then {NATIVE_FLAG_COST} compile locally)")
    lines.append(f"  VIDEO_CARDS    profile default{' + ' + ' '.join(r.video_cards) if r.video_cards else ''}"
                 + ("   (mesa compiles locally)" if r.video_cards else ""))
    lines.append(f"  L10N           {' '.join(r.l10n) or '(none: English)'}")
    lines += ["", "Hardware support"]
    for f in r.features:
        mark = "x" if f.enabled else " "
        cost = f"  [{f.cost}]" if f.cost and f.enabled else ""
        lines.append(f"  [{mark}] {f.label} — {f.reason}{cost}")
    return "\n".join(lines)
