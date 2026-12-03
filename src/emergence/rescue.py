"""`emergence rescue`: open an installed system from the live ISO and get a shell in it.

Finds an emergence install (the GPT partition names the installer gives the root partition),
unlocks it if it is encrypted (cryptsetup asks for the passphrase), mounts it the way the
installed system mounts itself (its own /etc/fstab, under the target prefix), chroots into it,
and unmounts and locks it again when the shell exits.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass

from . import layout as L
from .plan import Run, not_mounted, private_mountpoint, run


@dataclass(frozen=True)
class Install:
    part: str  # the root partition (LUKS container or btrfs)
    encrypted: bool
    disk: str


# The partition names build_plan gives the root partition (sgdisk --change-name).
ROOT_PARTLABELS = {"cryptroot": True, "root": False}


def find_installs(lsblk_json: str) -> list[Install]:
    """Root partitions of emergence installs in `lsblk -J -o PATH,PARTLABEL,FSTYPE,PKNAME` output."""
    found = []

    def walk(devs, disk=""):
        for d in devs:
            label, fstype = d.get("partlabel") or "", d.get("fstype") or ""
            if label in ROOT_PARTLABELS and fstype in ("crypto_LUKS", "btrfs"):
                found.append(Install(d["path"], fstype == "crypto_LUKS", disk or d.get("pkname") or ""))
            walk(d.get("children", []), disk or (d["path"] if d.get("type") == "disk" else ""))

    walk(json.loads(lsblk_json).get("blockdevices", []))
    return found


def open_actions(inst: Install) -> list[Run]:
    """Unlock `inst` and mount its root at layout.TARGET (then: fstab_mounts, chroot_mounts)."""
    rootdev = f"/dev/mapper/{L.LUKS_NAME}" if inst.encrypted else inst.part
    t = L.TARGET
    acts: list[Run] = []
    if inst.encrypted:
        acts.append(run("cryptsetup", "open", inst.part, L.LUKS_NAME, unless=("test", "-b", rootdev)))
    acts += [a for a in private_mountpoint(t) if isinstance(a, Run)]
    acts.append(run("mount", "-o", L.BTRFS_OPTS, rootdev, t,
                    unless=("findmnt", "--source", rootdev, "--mountpoint", t)))
    return acts


def fstab_mounts(fstab: str) -> list[Run]:
    """The installed system's own mounts from its fstab, under layout.TARGET (not / or swap)."""
    acts = []
    for line in fstab.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[0].startswith("#") or fields[1] in ("/", "none") or fields[2] == "swap":
            continue
        source, mountpoint, fstype, opts = fields[:4]
        mp = L.TARGET + mountpoint
        acts.append(run("mount", "--types", fstype, "-o", opts, source, mp, unless=not_mounted(mp)))
    return acts


def chroot_mounts() -> list[Run]:
    t = L.TARGET
    return [
        run("mount", "--types", "proc", "/proc", f"{t}/proc", unless=not_mounted(f"{t}/proc")),
        run("mount", "--rbind", "/sys", f"{t}/sys", unless=not_mounted(f"{t}/sys")),
        run("mount", "--make-rslave", f"{t}/sys"),
        run("mount", "--rbind", "/dev", f"{t}/dev", unless=not_mounted(f"{t}/dev")),
        run("mount", "--make-rslave", f"{t}/dev"),
        run("mount", "--bind", "/run", f"{t}/run", unless=not_mounted(f"{t}/run")),
        run("mount", "--make-slave", f"{t}/run"),
    ]


def close_actions(inst: Install) -> list[Run]:
    t = L.TARGET
    acts = [run("umount", "--lazy", f"{t}{p}") for p in ("/dev/shm", "/dev/pts", "/dev")]
    acts += [run("umount", "--recursive", t), run("umount", t)]  # the private bind
    if inst.encrypted:
        acts.append(run("cryptsetup", "close", L.LUKS_NAME))
    return acts


def _do(action: Run, *, check: bool = True) -> bool:
    if action.unless and subprocess.run(list(action.unless), capture_output=True).returncode == 0:
        return True
    print(f"$ {action.describe()}", flush=True)
    r = subprocess.run(list(action.argv))
    if check and r.returncode != 0:
        raise SystemExit(f"rescue: failed: {action.describe()}")
    return r.returncode == 0


def _choose(installs: list[Install]) -> Install:
    if len(installs) == 1:
        return installs[0]
    for i, inst in enumerate(installs, 1):
        print(f"  {i}. {inst.part} on {inst.disk}{' (encrypted)' if inst.encrypted else ''}")
    while True:
        answer = input(f"Which one (1-{len(installs)})? ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(installs):
            return installs[int(answer) - 1]


def main(device: str | None = None) -> int:
    lsblk = subprocess.run(["lsblk", "-J", "-o", "PATH,PARTLABEL,FSTYPE,PKNAME,TYPE"],
                           capture_output=True, text=True, check=True).stdout
    installs = [i for i in find_installs(lsblk) if device in (None, i.disk, i.part)]
    if not installs:
        print("rescue: no emergence install found" + (f" on {device}" if device else ""), file=sys.stderr)
        return 1
    inst = _choose(installs)
    print(f"Opening {inst.part}{' (encrypted: enter its passphrase)' if inst.encrypted else ''}")
    try:
        for a in open_actions(inst):
            _do(a)
        with open(f"{L.TARGET}/etc/fstab") as f:
            fstab = f.read()
        for a in fstab_mounts(fstab) + chroot_mounts():
            _do(a)
        print(f"\nShell in the installed system ({L.TARGET}). Type 'exit' when done: it is then "
              "unmounted" + (" and locked again." if inst.encrypted else "."), flush=True)
        subprocess.run(["chroot", L.TARGET, "/bin/bash", "--login"],
                       env={"TERM": "linux", "HOME": "/root", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    finally:
        subprocess.run(["chroot", L.TARGET, "gpgconf", "--homedir", "/etc/portage/gnupg", "--kill", "all"],
                       capture_output=True)
        for a in close_actions(inst):
            _do(a, check=False)
    return 0
