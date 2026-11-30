import pytest

from emergence import config as C
from emergence import tuning as TU
from emergence.hw import X86_64_V3, Gpu, Hardware

GIB = 1024**3
V3 = frozenset(X86_64_V3 | {"mmx", "sse", "sse2", "pni"})
ZEN5 = V3 | {"aes", "pclmulqdq", "sha_ni", "avx512f", "avx512bw", "vpclmulqdq"}


def machine(**kw) -> Hardware:
    base = dict(cpu_vendor="amd", cpu_flags=V3, threads=16, mem_bytes=32 * GIB)
    base.update(kw)
    return Hardware(**base)


def cfg(desktop=C.Desktop.KDE, locale="en_US.UTF-8") -> C.InstallConfig:
    c = C.InstallConfig()
    c.desktop = desktop
    c.system.locale = locale
    return c


def all_use(r: TU.Resolved) -> str:
    """All package.use files concatenated."""
    return "".join(r.package_use_files().values())


def feature(r: TU.Resolved, key: str) -> TU.Feature:
    return next(f for f in r.features if f.key == key)


def test_cpu_flag_mapping():
    flags = TU.cpu_flags_for(machine(cpu_flags=ZEN5))
    assert {"sse3", "fma3", "pclmul", "sha", "avx512f", "mmxext"} <= flags
    assert "pni" not in flags and "fma" not in flags


def test_auto_cpu_flags_match_v3_binhost_exactly():
    """Regression: the profile default would leave ~half the cpu-flag packages without a binary."""
    r = TU.resolve(cfg(), machine(cpu_flags=ZEN5), "x86-64-v3")
    assert set(r.cpu_flags) == TU.BINHOST_CPU_FLAGS["x86-64-v3"]
    assert {"aes", "avx512f", "sha"} <= set(r.cpu_flags_extra)


def test_auto_cpu_flags_on_baseline_binhost():
    r = TU.resolve(cfg(), machine(cpu_flags=ZEN5), "x86-64")
    assert set(r.cpu_flags) == {"mmx", "mmxext", "sse", "sse2"}


def test_native_cpu_flags_use_everything():
    c = cfg()
    c.tuning.cpu_flags = C.CpuFlags.NATIVE
    r = TU.resolve(c, machine(cpu_flags=ZEN5), "x86-64-v3")
    assert {"aes", "avx512f", "avx2"} <= set(r.cpu_flags)


def test_v3_binhost_requires_v3_cpu():
    with pytest.raises(TU.TuningError):
        TU.resolve(cfg(), machine(cpu_flags=frozenset({"mmx", "sse", "sse2"})), "x86-64-v3")


@pytest.mark.parametrize(
    "threads, mem_gib, jobs",
    [(16, 32, 16), (24, 16, 8), (8, 3, 1), (2, 64, 2)],
)
def test_jobs_limited_by_ram(threads, mem_gib, jobs):
    assert TU.default_jobs(machine(threads=threads, mem_bytes=mem_gib * GIB)) == jobs


def test_explicit_jobs_and_march():
    c = cfg()
    c.tuning.jobs = 4
    c.tuning.march = "x86-64-v3"
    r = TU.resolve(c, machine(), "x86-64-v3")
    assert r.jobs == 4
    assert 'COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"' in r.make_conf()
    assert "RUSTFLAGS" not in r.make_conf()  # target-cpu=native only with -march=native


@pytest.mark.parametrize(
    "locale, l10n",
    [
        ("en_US.UTF-8", ()),
        ("C.UTF-8", ()),
        ("en_GB.UTF-8", ("en-GB",)),
        ("de_DE.UTF-8", ("de", "de-DE")),
        ("pt_BR.UTF-8", ("pt", "pt-BR")),
        ("de_DE.UTF-8@euro", ("de", "de-DE")),
        ("ja", ("ja",)),
    ],
)
def test_l10n_from_locale(locale, l10n):
    assert TU.l10n_for_locale(locale) == l10n


def test_l10n_override_and_package_use():
    c = cfg(locale="de_DE.UTF-8")
    r = TU.resolve(c, machine(), "x86-64-v3")
    assert 'L10N="de de-DE"' in r.make_conf()  # L10N lives in make.conf, as usual
    c.tuning.l10n = ""
    assert "L10N" not in TU.resolve(c, machine(), "x86-64-v3").make_conf()


def test_qemu_vm_gets_guest_tools_and_virgl():
    vm = machine(virt="qemu", gpus=(Gpu("virtio", 0x1050),))
    r = TU.resolve(cfg(), vm, "x86-64-v3")
    guest = feature(r, "vm_guest")
    assert guest.enabled and "app-emulation/spice-vdagent" in guest.packages
    assert r.video_cards == ("virgl",)
    assert "*/* VIDEO_CARDS: virgl" in all_use(r)
    # no desktop: no spice agent, no virgl
    r = TU.resolve(cfg(C.Desktop.NONE), vm, "x86-64-v3")
    assert feature(r, "vm_guest").packages == ("app-emulation/qemu-guest-agent",)
    assert r.video_cards == ()


def test_nvidia_recommendation_depends_on_generation():
    turing = machine(gpus=(Gpu("nvidia", 0x1E87),))
    pascal = machine(gpus=(Gpu("nvidia", 0x1B80),))
    assert feature(TU.resolve(cfg(), turing, "x86-64-v3"), "nvidia").enabled
    f = feature(TU.resolve(cfg(), pascal, "x86-64-v3"), "nvidia")
    assert not f.enabled and "nouveau" in f.reason and f.applicable
    assert not feature(TU.resolve(cfg(), machine(), "x86-64-v3"), "nvidia").applicable
    assert not feature(TU.resolve(cfg(C.Desktop.NONE), turing, "x86-64-v3"), "nvidia").enabled


def test_toggles_override_recommendations():
    c = cfg()
    c.tuning.printing = C.Toggle.NO
    c.tuning.bluetooth = C.Toggle.YES
    r = TU.resolve(c, machine(), "x86-64-v3")
    assert not feature(r, "printing").enabled
    assert feature(r, "bluetooth").enabled and "net-wireless/bluez" in r.packages()


def test_laptop_intel_gets_thermald_and_vaapi():
    laptop = machine(cpu_vendor="intel", has_battery=True, gpus=(Gpu("intel", 0x7D55),), has_wifi=True)
    r = TU.resolve(cfg(), laptop, "x86-64-v3")
    assert "sys-power/thermald" in r.packages()
    assert "media-libs/libva-intel-media-driver" in r.packages()
    assert "net-wireless/wireless-regdb" in r.packages()
    assert "thermald" in r.services()


def test_describe_mentions_everything():
    text = TU.describe(TU.resolve(cfg(), machine(cpu_flags=ZEN5, has_battery=True), "x86-64-v3"),
                       machine(cpu_flags=ZEN5, has_battery=True))
    assert "CPU_FLAGS_X86" in text and "native would add" in text and "[x] Laptop" in text


def test_tuned_values_are_written_commented_out():
    """Binhost-matching values are active; this machine's tuned values are ready but commented."""
    hw = machine(cpu_flags=ZEN5, gpus=(Gpu("amd", 0x150E),))
    r = TU.resolve(cfg(), hw, "x86-64-v3")
    use = all_use(r).splitlines()
    active = [ln for ln in use if ln.startswith("*/*")]
    assert active == ["*/* CPU_FLAGS_X86: " + " ".join(sorted(TU.BINHOST_CPU_FLAGS["x86-64-v3"]))]
    tuned_cpu = next(ln for ln in use if ln.startswith("#*/* CPU_FLAGS_X86:"))
    assert set(tuned_cpu.split(":", 1)[1].split()) == TU.cpu_flags_for(hw)
    # -* resets the profile default, and the line comes after any active VIDEO_CARDS line
    assert "#*/* VIDEO_CARDS: -* amdgpu radeonsi" in use
    mc = r.make_conf()
    assert TU.PACKAGE_USE_DIR in mc and "00cpu-flags" in mc and "00video_cards" in mc and "--emptytree @world" in mc
    assert "avx512f" in mc and max(len(ln) for ln in mc.splitlines()) <= 100
    # every make.conf line we add after MAKEOPTS is a comment: nothing changes until uncommented
    tail = mc.split("MAKEOPTS=", 1)[1].splitlines()[1:]
    assert all(ln == "" or ln.startswith("#") for ln in tail)


def test_tuned_video_cards_per_gpu():
    laptop = machine(gpus=(Gpu("intel", 0x7D55), Gpu("nvidia", 0x28E0)))
    assert TU.resolve(cfg(), laptop, "x86-64-v3").native_video_cards == ("intel", "nvidia")
    c = cfg()
    c.tuning.nvidia = C.Toggle.NO
    assert TU.resolve(c, laptop, "x86-64-v3").native_video_cards == ("intel", "nouveau")
    vm = machine(virt="qemu", gpus=(Gpu("virtio", 0x1050),))
    assert "#*/* VIDEO_CARDS: -* virgl" in all_use(TU.resolve(cfg(), vm, "x86-64-v3"))
    # no desktop: no VIDEO_CARDS suggestion
    r = TU.resolve(cfg(C.Desktop.NONE), laptop, "x86-64-v3")
    assert "VIDEO_CARDS" not in all_use(r) and "VIDEO_CARDS" not in r.make_conf()


def test_no_tuned_cpu_line_when_already_native():
    c = cfg()
    c.tuning.cpu_flags = C.CpuFlags.NATIVE
    r = TU.resolve(c, machine(cpu_flags=ZEN5), "x86-64-v3")
    assert "#*/* CPU_FLAGS_X86" not in all_use(r)
    assert r.tuned_cpu_flags() == ()


def test_firmware_only_on_real_hardware():
    metal = TU.resolve(cfg(), machine(cpu_vendor="intel"), "x86-64-v3")
    assert {"sys-kernel/linux-firmware", "sys-firmware/sof-firmware",
            "sys-firmware/intel-microcode"} <= set(metal.packages())
    assert "sys-firmware/intel-microcode" not in TU.resolve(cfg(), machine(cpu_vendor="amd"), "x86-64-v3").packages()
    vm = TU.resolve(cfg(), machine(virt="qemu"), "x86-64-v3")
    assert not feature(vm, "firmware").enabled and "sys-kernel/linux-firmware" not in vm.packages()
    c = cfg()
    c.tuning.firmware = C.Toggle.YES  # can be forced on (e.g. PCI passthrough)
    assert "sys-kernel/linux-firmware" in TU.resolve(c, machine(virt="qemu"), "x86-64-v3").packages()
