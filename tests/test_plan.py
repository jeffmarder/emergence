import re

import pytest

from emergence import config as C
from emergence import layout as L
from emergence import tuning as TU
from emergence.hw import X86_64_V3, Hardware
from emergence.plan import Call, Run, Symlink, WriteFile, build_plan, locale_gen_line, plan_secrets

GIB = 1024**3
BASE_FLAGS = {"mmx", "sse", "sse2", "pni"}
INTEL_V3 = Hardware(cpu_vendor="intel", cpu_flags=frozenset(X86_64_V3 | BASE_FLAGS), threads=8, mem_bytes=16 * GIB)
AMD_V2 = Hardware(cpu_vendor="amd", cpu_flags=frozenset(BASE_FLAGS | {"ssse3"}), threads=4, mem_bytes=8 * GIB)


def cfg_for(desktop=C.Desktop.KDE, encrypt=True, swap=0, device="/dev/nvme0n1") -> C.InstallConfig:
    cfg = C.InstallConfig()
    cfg.disk.device = device
    cfg.disk.encrypt = encrypt
    cfg.disk.swapfile_gib = swap
    cfg.desktop = desktop
    cfg.user.username = "alice"
    return cfg


def actions(plan):
    return [a for s in plan.steps for a in s.actions]


def runs(plan):
    return [a for a in actions(plan) if isinstance(a, Run)]


def files(plan):
    return {a.path: a for a in actions(plan) if isinstance(a, WriteFile)}


def step_ids(plan):
    return [s.id for s in plan.steps]


def test_step_ids_unique_and_ordered():
    plan = build_plan(cfg_for(), INTEL_V3)
    ids = step_ids(plan)
    assert len(ids) == len(set(ids))
    assert ids[0] == "preflight" and ids[-1] == "finish"
    assert ids.index("partition") < ids.index("encrypt") < ids.index("mkfs") < ids.index("stage3")
    # systemd-boot needs the systemd that the base system update rebuilds with USE=boot
    assert ids.index("portage") < ids.index("world") < ids.index("bootloader") < ids.index("packages")


def test_nvme_partition_names_and_luks():
    plan = build_plan(cfg_for(), INTEL_V3)
    argvs = [a.argv for a in runs(plan)]
    assert any(a[:2] == ("cryptsetup", "luksFormat") and a[-1] == "/dev/nvme0n1p2" for a in argvs)
    assert ("mkfs.fat", "-F", "32", "-n", "EFI", "/dev/nvme0n1p1") in argvs
    assert any(a[0] == "mkfs.btrfs" and a[-1] == "/dev/mapper/cryptroot" for a in argvs)


def test_luks_uses_argon2id_and_secret_stdin():
    fmt = next(a for a in runs(build_plan(cfg_for(), INTEL_V3)) if a.argv[:2] == ("cryptsetup", "luksFormat"))
    assert "argon2id" in fmt.argv and "luks2" in fmt.argv
    assert fmt.stdin_secret == "luks_passphrase"
    assert "secret:luks_passphrase" in fmt.describe()


def test_unencrypted_plan_has_no_luks():
    plan = build_plan(cfg_for(encrypt=False), INTEL_V3)
    assert "encrypt" not in step_ids(plan) and "open-luks" not in step_ids(plan)
    assert not any("cryptsetup" in a.argv for a in runs(plan))
    cmdline = files(plan)[L.TARGET + "/etc/kernel/cmdline"].content
    assert "rd.luks" not in cmdline
    assert any(a[0] == "mkfs.btrfs" and a[-1] == "/dev/nvme0n1p2" for a in (r.argv for r in runs(plan)))


def test_root_is_default_subvolume_snapshot_1():
    plan = build_plan(cfg_for(), INTEL_V3)
    argvs = [a.argv for a in runs(plan)]
    assert ("btrfs", "subvolume", "set-default", f"{L.TOPLEVEL_MNT}/@/.snapshots/1/snapshot") in argvs
    fstab = files(plan)[L.TARGET + "/etc/fstab"].content
    root_line = next(ln for ln in fstab.splitlines() if not ln.startswith("#") and re.search(r"\s/\s", ln))
    assert "subvol=" not in root_line  # follows the default subvolume
    assert "subvol=/@home" in fstab and "subvol=/@/.snapshots" in fstab
    info = files(plan)[f"{L.TOPLEVEL_MNT}/@/.snapshots/1/info.xml"].content
    assert "<num>1</num>" in info and "@@NOW_UTC@@" in info


def test_fstab_comment_names_no_snapshot():
    """After a rollback / is another snapshot: the comment must not name snapshot 1."""
    fstab = files(build_plan(cfg_for(), INTEL_V3))[L.TARGET + "/etc/fstab"].content
    comments = [ln for ln in fstab.splitlines() if ln.startswith("#")]
    assert comments and not any(".snapshots/" in ln for ln in comments)


def fstab_mountpoints(plan):
    fstab = files(plan)[L.TARGET + "/etc/fstab"].content
    return [ln.split()[1] for ln in fstab.splitlines() if ln.strip() and not ln.startswith("#")]


def test_flatpak_gets_its_own_subvolume_when_installed():
    for desktop in C.Desktop:
        plan = build_plan(cfg_for(desktop=desktop), INTEL_V3)
        argvs = [a.argv for a in runs(plan)]
        installs_flatpak = any("sys-apps/flatpak" in a for a in argvs)
        assert installs_flatpak == (desktop is not C.Desktop.NONE)
        created = ("btrfs", "subvolume", "create", f"{L.TOPLEVEL_MNT}/@flatpak") in argvs
        mounted = any(a[0] == "mount" and a[-1] == L.TARGET + "/var/lib/flatpak"
                      and "subvol=/@flatpak" in a[2] for a in argvs)
        in_fstab = "/var/lib/flatpak" in fstab_mountpoints(plan)
        assert created == mounted == in_fstab == installs_flatpak, desktop


def test_portage_paths_stay_in_the_root_subvolume():
    """Nothing Portage depends on is split off from / (nor a directory above it, like /var/lib)."""
    assert {"/var/db/pkg", "/var/lib/portage", "/var/cache/edb", "/opt", "/usr/local"} <= set(L.ROOT_ONLY_PATHS)
    for desktop in (C.Desktop.KDE, C.Desktop.NONE):
        mountpoints = fstab_mountpoints(build_plan(cfg_for(desktop=desktop, swap=4), INTEL_V3))
        mountpoints += [sv.mountpoint for sv in L.subvolumes(swap=True, flatpak=True)]
        for mp in set(mountpoints) - {"/", "none"}:
            for path in L.ROOT_ONLY_PATHS:
                assert not (path == mp or path.startswith(mp + "/") or mp.startswith(path + "/")), (mp, path)


def test_user_cache_is_a_nested_subvolume():
    plan = build_plan(cfg_for(), INTEL_V3)
    users = next(s for s in plan.steps if s.id == "users")
    acts = [a for a in users.actions if isinstance(a, Run)]
    argvs = [a.argv for a in acts]
    cache = "/home/alice/.cache"
    create = argvs.index(("btrfs", "subvolume", "create", L.TARGET + cache))
    assert create > next(i for i, a in enumerate(argvs) if "useradd" in a)  # the home exists by then
    assert argvs[create + 1][-2:] == ("alice:alice", cache)
    assert argvs[create + 2][-2:] == ("700", cache)
    assert not any(cache in mp for mp in fstab_mountpoints(plan))  # nested in @home, no mount of its own
    assert acts[create].unless == ("test", "-e", L.TARGET + cache)  # safe to run again on --resume


def test_cmdline_has_no_rootflags():
    cmdline = files(build_plan(cfg_for(), INTEL_V3))[L.TARGET + "/etc/kernel/cmdline"].content
    assert "rootflags" not in cmdline
    assert cmdline.startswith(f"rd.luks.uuid={L.LUKS_UUID} root=UUID={L.BTRFS_UUID}")


def test_extra_cmdline_appended():
    cfg = cfg_for()
    cfg.boot.extra_cmdline = "console=ttyS0"
    cmdline = files(build_plan(cfg, INTEL_V3))[L.TARGET + "/etc/kernel/cmdline"].content
    assert cmdline.strip().endswith("console=ttyS0")


def test_placeholders_are_captured_before_use():
    plan = build_plan(cfg_for(swap=4), INTEL_V3)
    captured = {"NOW_UTC"}
    for a in actions(plan):
        text = " ".join(a.argv) if isinstance(a, Run) else a.content if isinstance(a, WriteFile) else ""
        for name in re.findall(r"@@([A-Z0-9_]+)@@", text):
            assert name in captured, f"@@{name}@@ used before capture in {a.describe()}"
        if getattr(a, "capture", None):
            captured.add(a.capture)


def test_mount_steps_rerun_on_resume():
    plan = build_plan(cfg_for(), INTEL_V3)
    rerun = {s.id for s in plan.steps if s.rerun_on_resume}
    assert rerun == {"open-luks", "mount", "chroot-env"}


@pytest.mark.parametrize(
    "desktop, profile, dm, stage3",
    [
        (C.Desktop.KDE, "desktop/plasma/systemd", "sddm", "stage3-amd64-desktop-systemd"),
        (C.Desktop.GNOME, "desktop/gnome/systemd", "gdm", "stage3-amd64-desktop-systemd"),
        (C.Desktop.NONE, "23.0/systemd", None, "stage3-amd64-systemd"),
    ],
)
def test_desktop_choices(desktop, profile, dm, stage3):
    plan = build_plan(cfg_for(desktop=desktop), AMD_V2)
    argvs = [a.argv for a in runs(plan)]
    assert any(a[:3] == ("eselect", "profile", "set") and a[3].endswith(profile) for a in argvs)
    enable = next(a for a in argvs if a[:2] == ("systemctl", "enable"))
    if dm:
        assert dm in enable
    else:
        assert "sddm" not in enable and "gdm" not in enable
    # Btrfs Assistant (snapshot browser, a Qt GUI) on desktops only
    main_emerge = [a for a in argvs if "--noreplace" in a][-1]
    assert ("app-admin/btrfs-assistant" in main_emerge) == (dm is not None)
    fetch = next(a for a in actions(plan) if isinstance(a, Call) and a.name == "fetch_stage3")
    assert dict(fetch.kwargs)["variant"] == stage3


def test_microcode_and_binhost_follow_host():
    intel = build_plan(cfg_for(), INTEL_V3)
    amd = build_plan(cfg_for(), AMD_V2)
    emerge_intel = [a for a in runs(intel) if "--noreplace" in a.argv][-1]  # the main package emerge
    emerge_amd = [a for a in runs(amd) if "--noreplace" in a.argv][-1]
    assert "sys-firmware/intel-microcode" in emerge_intel.argv
    assert "sys-firmware/intel-microcode" not in emerge_amd.argv
    binrepos = L.TARGET + "/etc/portage/binrepos.conf/gentoo.conf"
    assert "/x86-64-v3/" in files(intel)[binrepos].content
    assert "/x86-64/" in files(intel)[binrepos].content  # baseline fallback for the v3 binhost
    assert "/x86-64/" in files(amd)[binrepos].content and "x86-64-v3" not in files(amd)[binrepos].content


def test_signatures_verified_per_binhost_not_for_local_builds():
    """Regression: FEATURES=binpkg-request-signature demands a signature on every binary package,
    so the user's own FEATURES=buildpkg binaries were refused ("GnuPG verification failed").
    Each binhost has verify-signature = true instead, which Portage applies per repository."""
    plan = build_plan(cfg_for(), INTEL_V3)
    make_conf = files(plan)[L.TARGET + "/etc/portage/make.conf"].content
    assert "getbinpkg" in make_conf
    assert "binpkg-request-signature" not in make_conf
    binrepos = files(plan)[L.TARGET + "/etc/portage/binrepos.conf/gentoo.conf"].content
    sections = binrepos.count("[")
    assert sections == 2 and binrepos.count("verify-signature = true") == sections


def test_binhost_override():
    cfg = cfg_for()
    cfg.portage.binhost = C.Binhost.X86_64
    content = files(build_plan(cfg, INTEL_V3))[L.TARGET + "/etc/portage/binrepos.conf/gentoo.conf"].content
    assert "/x86-64/" in content


def test_use_flags_stay_minimal():
    """Active package.use rules, in Handbook-named files, are only what the setup needs."""
    plan = build_plan(cfg_for(), INTEL_V3)
    pu = L.TARGET + "/etc/portage/package.use/"
    found = {path[len(pu):]: [ln for ln in w.content.splitlines() if ln and not ln.startswith("#")]
             for path, w in files(plan).items() if path.startswith(pu)}
    assert found == {
        "00cpu-flags": ["*/* CPU_FLAGS_X86: avx avx2 f16c fma3 mmx mmxext popcnt sse sse2 sse3 sse4_1 sse4_2 ssse3"],
        "systemd-boot": ["sys-apps/systemd boot", "sys-kernel/installkernel systemd systemd-boot"],
        "installkernel": ["sys-kernel/installkernel dracut"],
        "networkmanager": ["net-wireless/wpa_supplicant dbus"],
        "cryptsetup": ["sys-apps/systemd cryptsetup"],
        # Extras on by default with a desktop: the binhost's QtWebEngine; autounmask's own file
        "qtwebengine_bindist": ["dev-qt/qtwebengine bindist"],
        "zz-autounmask": [],
    }
    assert "cryptsetup" not in {p.rsplit("/", 1)[-1] for p in files(build_plan(cfg_for(encrypt=False), INTEL_V3))}

    # GNOME only: what emerge asks for to install it, matching a binhost build (see packages.py)
    gnome = files(build_plan(cfg_for(desktop=C.Desktop.GNOME), INTEL_V3))[pu + "gnome"].content
    assert [ln for ln in gnome.splitlines() if not ln.startswith("#")] == ["net-libs/ngtcp2 gnutls"]
    for desktop in (C.Desktop.KDE, C.Desktop.NONE):
        assert pu + "gnome" not in files(build_plan(cfg_for(desktop=desktop), INTEL_V3))
    make_conf = files(plan)[L.TARGET + "/etc/portage/make.conf"]
    assert make_conf.append
    assert "CPU_FLAGS_X86=" not in make_conf.content and "VIDEO_CARDS=" not in make_conf.content
    assert 'USE="${USE} dist-kernel networkmanager"' in make_conf.content


def test_swapfile_only_when_requested():
    no_swap = build_plan(cfg_for(swap=0), INTEL_V3)
    swap = build_plan(cfg_for(swap=8), INTEL_V3)
    assert not any("mkswapfile" in a.argv for a in runs(no_swap))
    mk = next(a for a in runs(swap) if "mkswapfile" in a.argv)
    assert "8g" in mk.argv
    assert any(a.argv[:2] == ("chattr", "+C") for a in runs(swap))
    assert "/swap/swapfile" in files(swap)[L.TARGET + "/etc/fstab"].content


def test_user_password_paths():
    cfg = cfg_for()
    plan = build_plan(cfg, INTEL_V3)
    chpasswd = next(a for a in runs(plan) if a.argv == ("chpasswd",))
    assert chpasswd.chroot and chpasswd.stdin_secret == "user_chpasswd"
    cfg.user.password_hash = "$6$abc$def"
    plan = build_plan(cfg, INTEL_V3)
    assert ("usermod", "--password", "$6$abc$def", "alice") in [a.argv for a in runs(plan)]
    assert any(a.argv == ("passwd", "--lock", "root") for a in runs(plan))


def test_plan_secrets():
    cfg = cfg_for()
    s = plan_secrets(cfg, C.Secrets(luks_passphrase="pass phrase", user_password="pw"))
    assert s == {"luks_passphrase": "pass phrase", "user_chpasswd": "alice:pw\n"}


def test_installed_system_is_vanilla():
    """No scripts, wrappers or programs of ours on the installed system: configuration only.
    A systemd unit may only run programs from installed packages (in /usr/bin or /usr/sbin)."""
    paths = files(build_plan(cfg_for(), INTEL_V3))
    for path, w in paths.items():
        assert "/usr/local/" not in path, path
        if "/systemd/" in path and path.endswith((".service", ".timer", ".socket")):
            for cmd in re.findall(r"^Exec\w*=[-@:+!]*(\S+)", w.content, re.M):
                assert cmd.startswith(("/usr/bin/", "/usr/sbin/")), f"{path} runs {cmd}"
        assert "/etc/kernel/install.d/" not in path, path
        assert not w.content.startswith("#!"), f"{path} is a script"
        # The next-steps file says what the installer did, so it is the one that names it.
        if not path.endswith("/gentoo-next-steps.md"):
            assert "emergence" not in w.content.lower(), f"{path} mentions the installer"
    assert paths[L.TARGET + "/etc/sudoers.d/10-wheel"].mode == 0o440
    dracut = paths[L.TARGET + "/etc/dracut.conf.d/local.conf"].content
    assert 'hostonly_cmdline="no"' in dracut and 'add_dracutmodules+=" crypt dm rootfs-block "' in dracut
    # The boot menu editor is left at systemd-boot's default, not configured for snapshot booting
    assert "editor" not in paths[L.TARGET + "/efi/loader/loader.conf"].content


def test_handbook_steps():
    plan = build_plan(cfg_for(), INTEL_V3)
    argvs = [a.argv for a in runs(plan)]
    # chroot commands run through /etc/profile (Handbook: chroot, then source /etc/profile)
    # -- see test_executor; here: presets, then networkd off, then our services
    preset = argvs.index(("systemctl", "preset-all", "--preset-mode=enable-only"))
    disable = next(i for i, a in enumerate(argvs) if a[:2] == ("systemctl", "disable"))
    enable = next(i for i, a in enumerate(argvs) if a[:2] == ("systemctl", "enable"))
    assert preset < disable < enable and "systemd-networkd.service" in argvs[disable]
    assert "NetworkManager" in argvs[enable]
    assert ("emerge", "--depclean") in argvs
    useradd = next(a for a in argvs if a[0] == "useradd")
    assert "users,wheel,audio,video,lpadmin" in useradd  # lpadmin: printing (on with a desktop)
    links = {a.path: a.target for a in actions(plan) if isinstance(a, Symlink)}
    assert links[L.TARGET + "/etc/cmdline.d/00-installkernel.conf"] == "/etc/kernel/cmdline"
    # verify a boot entry before unmounting; Handbook unmount order
    finish = [a.argv for a in next(s for s in plan.steps if s.id == "finish").actions if isinstance(a, Run)]
    assert ("bootctl", "--esp-path=/efi", "list") in finish
    lazy = [a for a in finish if a[:2] == ("umount", "--lazy")]
    assert [a[2] for a in lazy] == [L.TARGET + "/dev/shm", L.TARGET + "/dev/pts", L.TARGET + "/dev"]
    assert finish.index(lazy[-1]) < finish.index(("umount", "--recursive", L.TARGET))
    calls = [a.name for a in next(s for s in plan.steps if s.id == "finish").actions if isinstance(a, Call)]
    assert "stop_chroot_processes" in calls  # regression: a leftover daemon kept cryptroot busy
    fstab = files(plan)[L.TARGET + "/etc/fstab"].content
    assert "umask=0077" in fstab


def test_luks_header_backup_only_when_encrypted():
    enc = [a.argv for a in runs(build_plan(cfg_for(encrypt=True), INTEL_V3))]
    assert any(a[:2] == ("cryptsetup", "luksHeaderBackup") for a in enc)
    plain = [a.argv for a in runs(build_plan(cfg_for(encrypt=False), INTEL_V3))]
    assert not any(a[:2] == ("cryptsetup", "luksHeaderBackup") for a in plain)


def test_describe_never_leaks_secrets():
    text = build_plan(cfg_for(), INTEL_V3).describe()
    assert "secret:luks_passphrase" in text


@pytest.mark.parametrize(
    "locale, line",
    [("en_US.UTF-8", "en_US.UTF-8 UTF-8"), ("de_DE.UTF-8@euro", "de_DE.UTF-8@euro UTF-8"),
     ("ja_JP", "ja_JP UTF-8")],
)
def test_locale_gen_line(locale, line):
    assert locale_gen_line(locale) == line


def test_make_conf_optimizes_local_builds():
    content = files(build_plan(cfg_for(), INTEL_V3))[L.TARGET + "/etc/portage/make.conf"].content
    assert 'COMMON_FLAGS="-march=native -O2 -pipe"' in content
    # CFLAGS must be re-set after COMMON_FLAGS: make.conf expands variables where they are used.
    assert content.index("COMMON_FLAGS=") < content.index('CFLAGS="${COMMON_FLAGS}"')
    assert 'MAKEOPTS="-j8 -l9"' in content  # Handbook: load slightly above the thread count


def test_hardware_features_add_packages_services_and_licenses():
    laptop = Hardware(cpu_vendor="intel", cpu_flags=INTEL_V3.cpu_flags, threads=8, mem_bytes=16 * GIB,
                      gpus=(hw_gpu("nvidia", 0x2684),), has_battery=True, has_bluetooth=True)
    plan = build_plan(cfg_for(), laptop)
    emerge = [a for a in runs(plan) if "--noreplace" in a.argv][-1].argv  # the main package emerge
    enable = next(a for a in runs(plan) if a.argv[:2] == ("systemctl", "enable")).argv
    for pkg in ("x11-drivers/nvidia-drivers", "sys-power/power-profiles-daemon", "sys-power/thermald",
                "net-wireless/bluez", "net-print/cups"):
        assert pkg in emerge
    for svc in ("power-profiles-daemon", "thermald", "bluetooth", "cups.socket"):
        assert svc in enable
    assert "NVIDIA-2025" in files(plan)[L.TARGET + "/etc/portage/package.license/nvidia"].content


def test_plain_desktop_has_no_optional_hardware():
    plan = build_plan(cfg_for(desktop=C.Desktop.NONE), AMD_V2)
    emerge = [a for a in runs(plan) if "--noreplace" in a.argv][-1].argv  # the main package emerge
    assert "net-wireless/bluez" not in emerge and "net-print/cups" not in emerge
    assert L.TARGET + "/etc/portage/package.license" not in files(plan)


def test_v3_binhost_on_old_cpu_is_rejected():
    from emergence.tuning import TuningError

    cfg = cfg_for()
    cfg.portage.binhost = C.Binhost.X86_64_V3
    with pytest.raises(TuningError, match="x86-64-v3"):
        build_plan(cfg, AMD_V2)


def hw_gpu(vendor, device):
    from emergence.hw import Gpu

    return Gpu(vendor, device)


def test_target_uses_systemd_resolved():
    plan = build_plan(cfg_for(), INTEL_V3)
    finish = next(s for s in plan.steps if s.id == "finish")
    links = [a for a in finish.actions if isinstance(a, Symlink)]
    assert [(a.path, a.target) for a in links] == [
        (L.TARGET + "/etc/resolv.conf", "../run/systemd/resolve/stub-resolv.conf")]
    enable = next(a for a in actions(plan) if isinstance(a, Run) and a.argv[:2] == ("systemctl", "enable"))
    assert "systemd-resolved" in enable.argv
    # on --resume, chroot-env must not write through that (dangling) symlink
    cp = next(a for a in actions(plan) if isinstance(a, Run) and a.argv[0] == "cp" and "/etc/resolv.conf" in a.argv)
    assert "--remove-destination" in cp.argv


def test_initramfs_prerequisites_install_before_the_kernel():
    """Regression: in one emerge, portage merged the kernel before btrfs-progs and dracut failed."""
    plan = build_plan(cfg_for(), INTEL_V3)  # encrypted, Intel CPU
    step = next(s for s in plan.steps if s.id == "packages")
    first, main = [a.argv for a in step.actions if isinstance(a, Run) and "--noreplace" in a.argv]
    pre = set(first[first.index("--noreplace") + 1:])
    # Only what dracut executes. Regression (2nd VM run): with USE=dist-kernel, linux-firmware
    # depends on virtual/dist-kernel, so listing firmware here pulled the kernel in again.
    assert pre == {"sys-fs/btrfs-progs", "sys-fs/cryptsetup"}
    assert "sys-kernel/gentoo-kernel-bin" not in pre and "sys-kernel/gentoo-kernel-bin" in main
    assert pre <= set(main)  # still recorded in @world by the main emerge


def test_getuto_is_retried_from_a_clean_keyring():
    """Regression: getuto's subkey fallback can die with SIGPIPE (exit 141) intermittently."""
    from emergence.plan import GETUTO_RETRY

    argvs = [a.argv for a in runs(build_plan(cfg_for(), INTEL_V3))]
    assert ("sh", "-c", GETUTO_RETRY) in argvs
    assert "rm -rf /etc/portage/gnupg" in GETUTO_RETRY and "getuto && exit 0" in GETUTO_RETRY


def test_target_mounts_are_private():
    """Regression: mounts propagated into sandboxed services' namespaces kept cryptroot busy."""
    argvs = [a.argv for a in runs(build_plan(cfg_for(), INTEL_V3))]
    for path in (L.TARGET, L.TOPLEVEL_MNT):
        bind = argvs.index(("mount", "--bind", path, path))
        private = argvs.index(("mount", "--make-private", path))
        first_real = next(i for i, a in enumerate(argvs) if a[:2] == ("mount", "-o") and a[-1] == path)
        assert bind < private < first_real


def snapper_step(plan):
    return next(s for s in plan.steps if s.id == "snapper")


def snapper_config(text: str) -> dict[str, str]:
    return dict(re.findall(r'^([A-Z_]+)="(.*)"$', text, re.M))


def test_home_gets_timeline_snapshots_root_only_manual_checkpoints():
    plan = build_plan(cfg_for(), INTEL_V3)
    root = snapper_config(files(plan)[L.TARGET + "/etc/snapper/configs/root"].content)
    assert root["SUBVOLUME"] == "/"
    assert root["TIMELINE_CREATE"] == "no" and root["TIMELINE_CLEANUP"] == "no"
    assert root["NUMBER_CLEANUP"] == "yes"  # for checkpoints created with --cleanup-algorithm number

    step = [a for a in snapper_step(plan).actions if isinstance(a, Run)]
    create = next(a for a in step if "create-config" in a.argv)
    assert create.chroot and create.argv == ("snapper", "--no-dbus", "-c", "home", "create-config", "/home")
    set_config = next(a for a in step if "set-config" in a.argv)
    home = dict(arg.split("=", 1) for arg in set_config.argv[set_config.argv.index("set-config") + 1:])
    assert home["TIMELINE_CREATE"] == "yes" and home["TIMELINE_CLEANUP"] == "yes"
    assert [home[f"TIMELINE_LIMIT_{k}"] for k in ("HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY")] == \
        ["24", "7", "4", "3", "0"]

    assert files(plan)[L.TARGET + "/etc/conf.d/snapper"].content == 'SNAPPER_CONFIGS="root home"\n'
    enable = next(a.argv for a in runs(plan) if a.argv[:2] == ("systemctl", "enable"))
    assert "snapper-timeline.timer" in enable and "snapper-cleanup.timer" in enable
    # No pre/post snapshots around emerge: nothing hooks into portage
    assert not any("bashrc" in path for path in files(plan))


def test_only_root_can_use_snapper():
    """An allowed user could delete snapshots and undo changes as root without a password."""
    plan = build_plan(cfg_for(), INTEL_V3)
    root = snapper_config(files(plan)[L.TARGET + "/etc/snapper/configs/root"].content)
    set_config = next(a for a in runs(plan) if "set-config" in a.argv).argv
    for settings in (root, dict(arg.split("=", 1) for arg in set_config if "=" in arg)):
        assert settings["ALLOW_USERS"] == "" and settings["ALLOW_GROUPS"] == ""
        assert settings["SYNC_ACL"] == "no"


def test_snapper_step_is_safe_to_resume():
    """A resumed install skips create-config (it would fail on the existing /home/.snapshots),
    and everything else in the step can run twice."""
    plan = build_plan(cfg_for(), INTEL_V3)
    step = snapper_step(plan).actions
    create = next(a for a in step if isinstance(a, Run) and "create-config" in a.argv)
    assert create.unless == ("test", "-e", L.TARGET + "/etc/snapper/configs/home")
    others = [a for a in step if a is not create]
    assert all(isinstance(a, WriteFile) or "set-config" in a.argv for a in others)
    # the full config list is written after create-config, which appends to the list it finds
    confd = next(i for i, a in enumerate(step) if isinstance(a, WriteFile) and a.path.endswith("conf.d/snapper"))
    assert confd > step.index(create)
    # snapper is installed (packages step) before it is configured
    ids = step_ids(plan)
    assert ids.index("packages") < ids.index("snapper") < ids.index("services")


def test_home_snapshots_keep_snappers_permissions():
    """/home/.snapshots stays root:root 0750 as snapper creates it: the one barrier in front of
    the snapshots, whose own directories are world-readable. Nothing in the plan changes its mode
    or ACLs, or /home's. Homes themselves are private (HOME_MODE, an Extra); the plan only
    hands the user the files it writes into their home."""
    plan = build_plan(cfg_for(), INTEL_V3)
    for a in runs(plan):
        if a.argv[0] in ("chmod", "chown", "setfacl"):
            for arg in a.argv:
                assert not arg.startswith(("/home/.snapshots", L.TARGET + "/home/.snapshots")), a.argv
                assert arg not in ("/home", L.TARGET + "/home"), a.argv
                if arg.startswith("/home/"):
                    assert arg.startswith("/home/alice/") and a.argv[0] != "setfacl", a.argv


def test_no_snapshot_boot_promises():
    plan = build_plan(cfg_for(), INTEL_V3)
    for path, w in files(plan).items():
        assert "rootflags" not in w.content and "rollback" not in w.content, path
    assert not any(a.argv[:2] == ("snapper", "rollback") for a in runs(plan))


def test_wheel_members_are_polkit_admins_on_desktops():
    """Root is locked, so polkit's default admin (root) could never authenticate: Btrfs
    Assistant and the desktops' system settings ask for a wheel member's own password instead."""
    path = L.TARGET + "/etc/polkit-1/rules.d/10-admin.rules"
    for desktop in (C.Desktop.KDE, C.Desktop.GNOME):
        rule = files(build_plan(cfg_for(desktop=desktop), INTEL_V3))[path].content
        assert 'return ["unix-group:wheel"];' in rule and "addAdminRule" in rule
    assert path not in files(build_plan(cfg_for(desktop=C.Desktop.NONE), INTEL_V3))


# --------------------------------------------------------------------------- extras (setup features)


def step(plan, id_):
    return next(s for s in plan.steps if s.id == id_)


def chroot_argvs(plan, id_):
    return [a.argv for a in step(plan, id_).actions if isinstance(a, Run) and a.chroot]


def test_desktop_extras_on_by_default():
    plan = build_plan(cfg_for(), INTEL_V3)
    setup = chroot_argvs(plan, "setup")
    assert ("flatpak", "remote-add", "--if-not-exists", "flathub",
            "https://dl.flathub.org/repo/flathub.flatpakrepo") in setup
    assert ("sed", "-i", "s/^ENABLED=.*/ENABLED=yes/", "/etc/ufw/ufw.conf") in setup
    # printing's mDNS through the firewall, written into ufw's files (the ufw command would
    # touch the live kernel's netfilter); ufw is switched on last
    assert TU.ufw_allow("5353/udp") in setup and not any(a[0] == "ufw" for a in setup)
    enable = setup.index(TU.UFW_ENABLE)
    assert enable == len(setup) - 1 and setup.index(TU.ufw_allow("5353/udp")) < enable
    assert ("eix-update", "--quiet") in setup
    assert any(a[0] == "sed" and "mdns_minimal" in a[2] and a[3] == "/etc/nsswitch.conf" for a in setup)
    f = files(plan)
    assert "MulticastDNS=no" in f[L.TARGET + "/etc/systemd/resolved.conf.d/mdns.conf"].content
    assert "INSTALL_MASK" in f[L.TARGET + "/etc/portage/env/avahi-no-ssh-services.conf"].content
    assert f[L.TARGET + "/etc/portage/package.env/avahi"].content == "net-dns/avahi avahi-no-ssh-services.conf\n"
    for d in ("package.use", "package.accept_keywords"):
        assert L.TARGET + f"/etc/portage/{d}/zz-autounmask" in f
    services = [a.argv for a in runs(plan) if a.argv[:2] == ("systemctl", "enable")][0]
    assert {"ufw", "avahi-daemon", "cups.socket"} <= set(services)
    pkgs = " ".join(a.argv[-1] for a in runs(plan) if a.argv[0] == "emerge")
    world = next(a.argv for a in runs(plan) if a.argv[0] == "emerge" and "app-portage/eix" in a.argv)
    assert {"sys-auth/rtkit", "net-firewall/ufw", "sys-auth/nss-mdns", "net-dns/avahi",
            "app-portage/portage-utils"} <= set(world), pkgs


def test_sound_enables_pipewire_for_every_user():
    """Bug: presets only enable system units, so PipeWire never started and there was no sound."""
    plan = build_plan(cfg_for(), INTEL_V3)
    argvs = [a.argv for a in runs(plan)]
    glob = next(a for a in argvs if a[:3] == ("systemctl", "--global", "enable"))
    assert set(glob[3:]) == {"pipewire.socket", "pipewire-pulse.socket", "wireplumber.service"}
    assert argvs.index(("systemctl", "preset-all", "--preset-mode=enable-only")) < argvs.index(glob)
    none = build_plan(cfg_for(desktop=C.Desktop.NONE), INTEL_V3)
    assert not any(a.argv[:2] == ("systemctl", "--global") for a in runs(none))


def test_private_home_is_set_before_the_user_is_created():
    plan = build_plan(cfg_for(desktop=C.Desktop.NONE), INTEL_V3)
    ids = step_ids(plan)
    assert ids.index("packages") < ids.index("setup") < ids.index("users")
    assert any("HOME_MODE" in " ".join(a) for a in chroot_argvs(plan, "setup"))
    cfg = cfg_for(desktop=C.Desktop.NONE)
    cfg.setup.private_home = C.Toggle.NO
    assert not any("HOME_MODE" in a.describe() for a in actions(build_plan(cfg, INTEL_V3)))


def test_no_desktop_extras_without_a_desktop():
    plan = build_plan(cfg_for(desktop=C.Desktop.NONE), INTEL_V3)
    text = plan.describe()
    for absent in ("flathub", "ufw", "qtwebengine", "rtkit", "lpadmin", "avahi"):
        assert absent not in text, absent
    assert "eix-update" in text  # portage tools and private homes apply everywhere


def test_extras_can_all_be_turned_off():
    cfg = cfg_for()
    for name in C.SetupConfig.__dataclass_fields__:
        setattr(cfg.setup, name, C.Toggle.NO)
    cfg.tuning.printing = C.Toggle.NO
    plan = build_plan(cfg, INTEL_V3)
    assert "setup" not in step_ids(plan)
    assert not any(a.argv[:2] == ("systemctl", "--global") for a in runs(plan))
    assert next(a.argv for a in runs(plan) if a.argv[0] == "useradd")[3] == "users,wheel,audio,video"


def test_opt_in_extras():
    cfg = cfg_for(desktop=C.Desktop.NONE)
    for name in ("guru", "cli_tools", "lock_boot_editor", "fwupd", "firewall"):
        setattr(cfg.setup, name, C.Toggle.YES)
    plan = build_plan(cfg, INTEL_V3)
    f = files(plan)
    assert "sync-type = git" in f[L.TARGET + "/etc/portage/repos.conf/guru.conf"].content
    assert ("emaint", "sync", "--repo", "guru") in chroot_argvs(plan, "setup")
    assert "editor no" in f[L.TARGET + "/efi/loader/loader.conf"].content
    world = next(a.argv for a in runs(plan) if a.argv[0] == "emerge" and "app-portage/eix" in a.argv)
    assert {"dev-vcs/git", "sys-apps/ripgrep", "sys-apps/fwupd", "net-firewall/ufw"} <= set(world)
    assert not any("ufw-user-input" in " ".join(a) for a in chroot_argvs(plan, "setup"))  # nothing to open


def test_mesa_vaapi_is_opt_in_for_amd():
    amd = Hardware(cpu_vendor="amd", cpu_flags=INTEL_V3.cpu_flags, threads=8, mem_bytes=16 * GIB,
                   gpus=(hw_gpu("amd", 0x15BF),))
    pu = L.TARGET + "/etc/portage/package.use/mesa_vaapi"
    assert pu not in files(build_plan(cfg_for(), amd))
    cfg = cfg_for()
    cfg.setup.mesa_vaapi = C.Toggle.YES
    assert files(build_plan(cfg, amd))[pu].content == "media-libs/mesa vaapi\n"


def test_ssh_with_keys_turns_off_passwords():
    cfg = cfg_for(desktop=C.Desktop.NONE)
    cfg.setup.ssh = C.Toggle.YES
    cfg.setup.firewall = C.Toggle.YES
    cfg.user.ssh_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample alice@laptop"]
    plan = build_plan(cfg, INTEL_V3)
    f = files(plan)
    dropin = f[L.TARGET + "/etc/ssh/sshd_config.d/10-local.conf"].content
    assert "PasswordAuthentication no" in dropin and "PermitRootLogin no" in dropin
    keys = f[L.TARGET + "/home/alice/.ssh/authorized_keys"]
    assert keys.mode == 0o600 and keys.content == "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample alice@laptop\n"
    users = chroot_argvs(plan, "users")
    assert ("chown", "-R", "alice:alice", "/home/alice/.ssh") in users
    assert TU.ufw_allow("22/tcp") in chroot_argvs(plan, "setup")
    assert "sshd" in next(a.argv for a in runs(plan) if a.argv[:2] == ("systemctl", "enable"))


def test_ssh_without_keys_keeps_passwords():
    cfg = cfg_for(desktop=C.Desktop.NONE)
    cfg.setup.ssh = C.Toggle.YES
    plan = build_plan(cfg, INTEL_V3)
    dropin = files(plan)[L.TARGET + "/etc/ssh/sshd_config.d/10-local.conf"].content
    settings = [ln for ln in dropin.splitlines() if not ln.startswith("#")]
    assert settings == ["PermitRootLogin no"]
    assert not any(p.endswith("authorized_keys") for p in files(plan))


def test_static_network_address():
    cfg = cfg_for(desktop=C.Desktop.NONE)
    cfg.network.address, cfg.network.gateway = "10.0.2.15/24", "10.0.2.2"
    cfg.network.dns = ["10.0.2.3", "9.9.9.9"]
    conn = files(build_plan(cfg, INTEL_V3))[L.TARGET + "/etc/NetworkManager/system-connections/wired-static.nmconnection"]
    assert conn.mode == 0o600
    assert "method=manual\naddress1=10.0.2.15/24,10.0.2.2\ndns=10.0.2.3;9.9.9.9;\n" in conn.content
    assert not any("NetworkManager/system-connections" in p for p in files(build_plan(cfg_for(), INTEL_V3)))


def test_extra_locales_are_generated():
    cfg = cfg_for()
    cfg.system.extra_locales = ["de_DE.UTF-8", "en_US.UTF-8", "ja_JP.UTF-8"]
    gen = files(build_plan(cfg, INTEL_V3))[L.TARGET + "/etc/locale.gen"].content
    assert gen == "en_US.UTF-8 UTF-8\nde_DE.UTF-8 UTF-8\nja_JP.UTF-8 UTF-8\nC.UTF-8 UTF-8\n"
    assert "L10N" not in files(build_plan(cfg, INTEL_V3))[L.TARGET + "/etc/portage/make.conf"].content


def test_next_steps_file_lists_what_was_set_up_and_how_to_undo_it():
    cfg = cfg_for()
    cfg.setup.guru = C.Toggle.YES
    plan = build_plan(cfg, INTEL_V3)
    f = files(plan)[L.TARGET + "/home/alice/gentoo-next-steps.md"]
    assert "Flathub for Flatpak apps" in f.content and "flatpak remote-delete flathub" in f.content
    assert "Firewall (ufw)" in f.content and "GURU is enabled" in f.content
    assert "emergence rescue" in f.content and "luks-header-backup.img" in f.content
    assert ("chown", "alice:alice", "/home/alice/gentoo-next-steps.md") in chroot_argvs(plan, "users")
    none = files(build_plan(cfg_for(desktop=C.Desktop.NONE, encrypt=False), INTEL_V3))
    text = none[L.TARGET + "/home/alice/gentoo-next-steps.md"].content
    assert "Flathub" not in text and "polkit" not in text and "luks-header" not in text


def test_ufw_rules_are_written_as_ufw_writes_them(tmp_path):
    """Run the generated command on ufw 0.36's stock rules files (twice: a resumed install)."""
    import subprocess
    stock4 = ("*filter\n:ufw-user-input - [0:0]\n### RULES ###\n"
              "-A ufw-user-limit-accept -j ACCEPT\nCOMMIT\n")
    stock6 = "*filter\n:ufw6-user-input - [0:0]\n### RULES ###\nCOMMIT\n"
    (tmp_path / "user.rules").write_text(stock4)
    (tmp_path / "user6.rules").write_text(stock6)
    cmd = TU.ufw_allow("22/tcp")[2].replace("/etc/ufw/", f"{tmp_path}/")
    for _ in range(2):
        subprocess.run(["sh", "-c", cmd], check=True)
    assert (tmp_path / "user.rules").read_text() == (
        "*filter\n:ufw-user-input - [0:0]\n### RULES ###\n\n"
        "### tuple ### allow tcp 22 0.0.0.0/0 any 0.0.0.0/0 in\n"
        "-A ufw-user-input -p tcp --dport 22 -j ACCEPT\n"
        "-A ufw-user-limit-accept -j ACCEPT\nCOMMIT\n")
    assert (tmp_path / "user6.rules").read_text() == (
        "*filter\n:ufw6-user-input - [0:0]\n### RULES ###\n\n"
        "### tuple ### allow tcp 22 ::/0 any ::/0 in\n"
        "-A ufw6-user-input -p tcp --dport 22 -j ACCEPT\nCOMMIT\n")
