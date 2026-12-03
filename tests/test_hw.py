import json
from pathlib import Path

import pytest

from emergence import hw

GIB = 1024**3


def lsblk(*devs):
    return json.dumps({"blockdevices": list(devs)})


def dev(name, size, type_="disk", ro=False, rm=False, model="M", tran="nvme"):
    return {"name": name, "path": f"/dev/{name}", "size": size, "model": model, "type": type_,
            "tran": tran, "rm": rm, "ro": ro}


def test_parse_lsblk_filters():
    text = lsblk(
        dev("nvme0n1", 512 * GIB),
        dev("sda", 8 * GIB, rm=True),  # too small
        dev("sr0", 1 * GIB, type_="rom"),
        dev("zram0", 64 * GIB),
        dev("loop0", 64 * GIB, type_="loop"),
        dev("sdb", 100 * GIB, ro=True),
        dev("sdc", 64 * GIB, rm=True, tran="usb"),
    )
    disks = hw.parse_lsblk(text, exclude={"/dev/sdc"})
    assert [d.path for d in disks] == ["/dev/nvme0n1"]


def test_disk_label():
    d = hw.parse_lsblk(lsblk(dev("sda", 500 * GIB, rm="1", tran="usb", model=" Stick ")))[0]
    assert d.removable and d.model == "Stick"
    assert d.label() == "sda  500.0 GiB  Stick  usb  removable"


V3_FLAGS = "fpu mmx sse sse2 pni ssse3 cx16 sse4_1 sse4_2 popcnt lahf_lm avx avx2 bmi1 bmi2 f16c fma abm movbe xsave"


def fake_root(tmp_path: Path, *, vendor="AuthenticAMD", flags=V3_FLAGS, cpus=2, mem_kib=16 * 1024 * 1024,
              gpus=(), dmi=None, battery=None, bluetooth=False, wifi=False) -> Path:
    """Build a minimal fake /proc + /sys tree."""
    root = tmp_path / "root"
    (root / "proc").mkdir(parents=True)
    cpu = "".join(
        f"processor\t: {i}\nvendor_id\t: {vendor}\nmodel name\t: Test   CPU 9000\nflags\t\t: {flags}\n\n"
        for i in range(cpus)
    )
    (root / "proc/cpuinfo").write_text(cpu)
    (root / "proc/meminfo").write_text(f"MemTotal:       {mem_kib} kB\nMemFree: 1 kB\n")
    for i, (cls, ven, devid) in enumerate(gpus):
        d = root / f"sys/bus/pci/devices/0000:0{i}:00.0"
        d.mkdir(parents=True)
        (d / "class").write_text(cls + "\n")
        (d / "vendor").write_text(ven + "\n")
        (d / "device").write_text(devid + "\n")
    dmi_dir = root / "sys/class/dmi/id"
    dmi_dir.mkdir(parents=True)
    for k, v in (dmi or {}).items():
        (dmi_dir / k).write_text(v + "\n")
    if battery:
        b = root / "sys/class/power_supply/BAT0"
        b.mkdir(parents=True)
        (b / "type").write_text("Battery\n")
        if battery == "device":
            (b / "scope").write_text("Device\n")
    if bluetooth:
        (root / "sys/class/bluetooth/hci0").mkdir(parents=True)
    if wifi:
        (root / "sys/class/net/wlan0/wireless").mkdir(parents=True)
    (root / "sys/class/net/lo").mkdir(parents=True, exist_ok=True)
    return root


def test_detect_desktop_amd(tmp_path):
    root = fake_root(tmp_path, cpus=16, gpus=[("0x030000", "0x1002", "0x744c")], dmi={"chassis_type": "3"})
    h = hw.detect_hardware(root)
    assert h.cpu_vendor == "amd" and h.cpu_model == "Test CPU 9000"
    assert h.threads == 16 and round(h.mem_gib) == 16
    assert h.x86_64_v3
    assert h.gpu_vendors() == {"amd"}
    assert h.virt == "none" and not h.is_laptop and not h.has_wifi and not h.has_bluetooth


def test_detect_laptop_intel_nvidia(tmp_path):
    root = fake_root(
        tmp_path, vendor="GenuineIntel",
        gpus=[("0x030000", "0x8086", "0x7d55"), ("0x030200", "0x10de", "0x28e0"), ("0x020000", "0x8086", "0x1")],
        battery=True, bluetooth=True, wifi=True,
    )
    h = hw.detect_hardware(root)
    assert h.cpu_vendor == "intel"
    assert [g.vendor for g in h.gpus] == ["intel", "nvidia"]  # the network card is not a GPU
    assert h.gpus[1].nvidia_open_capable
    assert h.is_laptop and h.has_bluetooth and h.has_wifi
    assert "laptop" in h.summary() and "Bluetooth" in h.summary()


def test_peripheral_battery_is_not_a_laptop(tmp_path):
    h = hw.detect_hardware(fake_root(tmp_path, battery="device"))
    assert not h.is_laptop


def test_chassis_type_laptop(tmp_path):
    assert hw.detect_hardware(fake_root(tmp_path, dmi={"chassis_type": "10"})).is_laptop


@pytest.mark.parametrize(
    "dmi, flags, expected",
    [
        ({"sys_vendor": "QEMU", "product_name": "Standard PC (Q35 + ICH9, 2009)"}, V3_FLAGS + " hypervisor", "qemu"),
        ({"sys_vendor": "VMware, Inc."}, V3_FLAGS + " hypervisor", "vmware"),
        ({"sys_vendor": "innotek GmbH", "product_name": "VirtualBox"}, V3_FLAGS, "virtualbox"),
        ({"sys_vendor": "Microsoft Corporation", "product_name": "Virtual Machine"}, V3_FLAGS, "hyperv"),
        ({"sys_vendor": "Example Computer Inc."}, V3_FLAGS + " hypervisor", "other"),
        ({"sys_vendor": "Example Computer Inc."}, V3_FLAGS, "none"),
    ],
)
def test_detect_virt(tmp_path, dmi, flags, expected):
    assert hw.detect_hardware(fake_root(tmp_path, dmi=dmi, flags=flags)).virt == expected


def test_old_cpu_is_not_v3(tmp_path):
    assert not hw.detect_hardware(fake_root(tmp_path, flags=V3_FLAGS.replace(" avx2", ""))).x86_64_v3


def test_empty_root_does_not_crash(tmp_path):
    h = hw.detect_hardware(tmp_path)
    assert h.cpu_vendor == "other" and h.threads == 1 and h.gpus == ()


@pytest.mark.parametrize(
    "disk, n, expected",
    [
        ("/dev/sda", 1, "/dev/sda1"),
        ("/dev/vda", 2, "/dev/vda2"),
        ("/dev/nvme0n1", 1, "/dev/nvme0n1p1"),
        ("/dev/mmcblk0", 2, "/dev/mmcblk0p2"),
    ],
)
def test_partition_path(disk, n, expected):
    assert hw.partition_path(disk, n) == expected


def test_fingerprint_reader_detection(tmp_path):
    def usb(name, vendor, product):
        d = tmp_path / "sys/bus/usb/devices" / name
        d.mkdir(parents=True)
        (d / "idVendor").write_text(vendor + "\n")
        (d / "idProduct").write_text(product + "\n")

    usb("1-1", "1d6b", "0002")  # root hub
    usb("1-2", "04f3", "2a2b")  # Elan touchscreen
    assert not hw.detect_fingerprint(tmp_path)
    usb("1-3", "27c6", "609c")  # Goodix
    assert hw.detect_fingerprint(tmp_path)
