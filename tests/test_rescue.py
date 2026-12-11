import json

from test_plan import INTEL_V3, cfg_for

from emergence import layout as L
from emergence import rescue
from emergence.plan import WriteFile, build_plan

LSBLK = json.dumps({"blockdevices": [
    {"path": "/dev/nvme0n1", "type": "disk", "partlabel": None, "fstype": None, "children": [
        {"path": "/dev/nvme0n1p1", "type": "part", "partlabel": "EFI", "fstype": "vfat", "pkname": "nvme0n1"},
        {"path": "/dev/nvme0n1p2", "type": "part", "partlabel": "cryptroot", "fstype": "crypto_LUKS",
         "pkname": "nvme0n1"},
    ]},
    {"path": "/dev/sda", "type": "disk", "children": [
        {"path": "/dev/sda1", "type": "part", "partlabel": "root", "fstype": "btrfs", "pkname": "sda"},
        {"path": "/dev/sda2", "type": "part", "partlabel": "root", "fstype": "ext4", "pkname": "sda"},
    ]},
]})


def test_finds_encrypted_and_plain_installs():
    assert rescue.find_installs(LSBLK) == [
        rescue.Install("/dev/nvme0n1p2", True, "/dev/nvme0n1"),
        rescue.Install("/dev/sda1", False, "/dev/sda"),
    ]


def test_partition_names_match_the_installer():
    """rescue finds installs by the GPT names build_plan gives the root partition."""
    for encrypt, label in ((True, "cryptroot"), (False, "root")):
        argvs = [a.argv for s in build_plan(cfg_for(encrypt=encrypt), INTEL_V3).steps for a in s.actions
                 if not isinstance(a, WriteFile) and hasattr(a, "argv")]
        sgdisk = next(a for a in argvs if a[0] == "sgdisk" and any(x.startswith("--new=2") for x in a))
        assert f"--change-name=2:{label}" in sgdisk
        assert rescue.ROOT_PARTLABELS[label] is encrypt


def test_mounts_follow_the_installed_fstab():
    fstab = L.fstab(swap=True, flatpak=True).replace(L.BTRFS_UUID, "abc").replace(L.ESP_UUID, "1234-ABCD")
    mounts = rescue.fstab_mounts(fstab)
    targets = [a.argv[-1] for a in mounts]
    assert L.TARGET + "/home" in targets and L.TARGET + "/efi" in targets
    assert L.TARGET + "/var/lib/flatpak" in targets
    assert L.TARGET + "/" not in targets and not any("swap" in a.argv for a in mounts)
    home = next(a for a in mounts if a.argv[-1] == L.TARGET + "/home")
    assert home.argv[:6] == ("mount", "--types", "btrfs", "-o", f"{L.BTRFS_OPTS},subvol=/@home", "UUID=abc")


def test_open_and_close_luks():
    inst = rescue.Install("/dev/nvme0n1p2", True, "/dev/nvme0n1")
    assert rescue.open_actions(inst)[0].argv == ("cryptsetup", "open", "/dev/nvme0n1p2", L.LUKS_NAME)
    assert rescue.close_actions(inst)[-1].argv == ("cryptsetup", "close", L.LUKS_NAME)
    plain = rescue.Install("/dev/sda1", False, "/dev/sda")
    assert not any(a.argv[0] == "cryptsetup" for a in rescue.open_actions(plain) + rescue.close_actions(plain))
