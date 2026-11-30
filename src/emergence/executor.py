"""Carry out a Plan: run actions, log everything, journal progress so installs can resume."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import hw, stage3
from .layout import LUKS_NAME, TARGET
from .plan import Action, Call, Plan, Run, Step, Symlink, WriteFile

DEFAULT_LOG = Path("/var/log/emergence/install.log")
DEFAULT_JOURNAL = Path("/run/emergence/journal.json")
# In test VMs started by vm/emvm, a virtio-serial port with this name mirrors the install log
# to work/vm/install.log on the host while the install runs.
LOG_MIRROR_PORT = Path("/dev/virtio-ports/org.emergence.log")
PLACEHOLDER = re.compile(r"@@([A-Z0-9_]+)@@")
CHROOT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
REQUIRED_TOOLS = [
    "sgdisk", "wipefs", "partx", "udevadm", "blkid", "lsblk", "findmnt", "mountpoint",
    "mkfs.fat", "mkfs.btrfs", "btrfs", "chattr", "cryptsetup", "tar", "xz", "gpg", "chroot",
]


class InstallError(RuntimeError):
    pass


@dataclass
class Event:
    kind: str  # "step" | "output" | "done" | "error"
    text: str
    step_index: int = 0
    step_count: int = 0


Listener = Callable[[Event], None]


class Executor:
    def __init__(
        self,
        plan: Plan,
        secrets: dict[str, str],
        *,
        log_path: Path = DEFAULT_LOG,
        journal_path: Path = DEFAULT_JOURNAL,
        dry_run: bool = False,
        listener: Listener | None = None,
        require_live: bool = True,
    ):
        self.plan = plan
        self.secrets = secrets
        self.log_path = log_path
        self.journal_path = journal_path
        self.dry_run = dry_run
        self.listener = listener or (lambda e: None)
        self.require_live = require_live
        self.facts: dict[str, str] = {}
        self.done: set[str] = set()
        self._log = None
        self._mirror = None

    # ------------------------------------------------------------------ public

    def run(self, *, resume: bool = False) -> None:
        if not self.dry_run:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = None if self.dry_run else self.log_path.open("a", buffering=1)
        if self._log and LOG_MIRROR_PORT.exists():
            try:
                self._mirror = LOG_MIRROR_PORT.open("w", buffering=1)
            except OSError:
                self._mirror = None
        if self._log:
            # The log is appended to across attempts: mark where each one starts.
            stamp = dt.datetime.now().isoformat(timespec="seconds")
            self._write_log(f"\n===== emergence install {'resumed' if resume else 'started'} {stamp}"
                            f" (installer code: {Path(__file__).parent}) =====\n")
        try:
            if resume:
                self._load_journal()
            total = len(self.plan.steps)
            for i, step in enumerate(self.plan.steps, 1):
                if step.id in self.done and not step.rerun_on_resume:
                    self._emit(Event("step", f"Skipping (already done): {step.title}", i, total))
                    continue
                self._emit(Event("step", step.title, i, total))
                self._run_step(step)
                self.done.add(step.id)
                self._save_journal()
            self._emit(Event("done", "Installation complete.", total, total))
        except Exception as e:
            self._emit(Event("error", str(e)))
            raise
        finally:
            if self._log:
                self._log.close()
            if self._mirror:
                self._mirror.close()
                self._mirror = None

    # ------------------------------------------------------------------ steps/actions

    def _run_step(self, step: Step) -> None:
        for action in step.actions:
            self._run_action(action)

    def _run_action(self, action: Action) -> None:
        self._emit(Event("output", f"$ {action.describe()}"))
        if self.dry_run:
            if getattr(action, "capture", None):
                self.facts[action.capture] = f"<{action.capture}>"
            return
        match action:
            case Run():
                self._run_cmd(action)
            case WriteFile():
                self._write_file(action)
            case Symlink():
                path = Path(action.path)
                if path.is_symlink() or path.exists():
                    path.unlink()
                path.symlink_to(action.target)
            case Call():
                fn = CALLS[action.name]
                value = fn(self, **{k: self._subst(v) if isinstance(v, str) else v for k, v in action.kwargs})
                if action.capture:
                    self.facts[action.capture] = str(value)
            case _:  # pragma: no cover
                raise InstallError(f"unknown action {action!r}")

    def _subst(self, text: str) -> str:
        def repl(m: re.Match) -> str:
            name = m.group(1)
            if name == "NOW_UTC":
                return dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M:%S")
            if name not in self.facts:
                raise InstallError(f"internal error: @@{name}@@ used before it was captured")
            return self.facts[name]

        return PLACEHOLDER.sub(repl, text)

    def _run_cmd(self, action: Run) -> None:
        argv = [self._subst(a) for a in action.argv]
        if action.unless and subprocess.run(list(action.unless), capture_output=True).returncode == 0:
            self._emit(Event("output", "  (skipped: already done)"))
            return
        env = dict(os.environ)
        if action.chroot:
            env = {"HOME": "/root", "TERM": os.environ.get("TERM", "linux"), "PATH": CHROOT_PATH,
                   "LANG": "C.UTF-8"}
            # Handbook: "chroot /mnt/gentoo /bin/bash; source /etc/profile". /etc/profile loads
            # what env-update generates (/etc/profile.env). `;` rather than `&&`: a profile.d
            # script ending in a false test must not stop the command.
            argv = ["chroot", TARGET, "/bin/bash", "-c", '. /etc/profile; exec "$@"', "bash", *argv]
        env.update(dict(action.env))

        stdin_data = None
        if action.stdin_secret:
            if action.stdin_secret not in self.secrets:
                raise InstallError(f"missing secret {action.stdin_secret!r}")
            stdin_data = self.secrets[action.stdin_secret].encode()

        stdin = subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL
        if action.capture:
            r = subprocess.run(argv, input=stdin_data, stdin=None if stdin_data else stdin,
                               capture_output=True, env=env)
            for line in r.stderr.decode(errors="replace").splitlines():
                self._emit(Event("output", line))
            if r.returncode != 0:
                raise InstallError(f"command failed with exit code {r.returncode}: {action.describe()}")
            value = r.stdout.decode(errors="replace").strip()
            if not value:
                raise InstallError(f"command produced no output for @@{action.capture}@@")
            self.facts[action.capture] = value
            self._emit(Event("output", f"  @@{action.capture}@@ = {value}"))
            return

        proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=env)
        if stdin_data is not None:
            assert proc.stdin is not None
            proc.stdin.write(stdin_data)
            proc.stdin.close()
        assert proc.stdout is not None
        for raw in proc.stdout:
            self._emit(Event("output", raw.decode(errors="replace").rstrip("\n")))
        rc = proc.wait()
        if rc != 0:
            raise InstallError(f"command failed with exit code {rc}: {action.describe()}")

    def _write_file(self, action: WriteFile) -> None:
        path = Path(action.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        content = self._subst(action.content)
        if action.append:
            with path.open("a") as f:
                f.write(content)
        else:
            tmp = path.with_name(path.name + ".emergence-tmp")
            tmp.write_text(content)
            os.chmod(tmp, action.mode)
            os.replace(tmp, path)

    # ------------------------------------------------------------------ journal/log

    def _plan_hash(self) -> str:
        return hashlib.sha256(self.plan.describe().encode()).hexdigest()

    def _save_journal(self) -> None:
        if self.dry_run:
            return
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"plan": self._plan_hash(), "done": sorted(self.done), "facts": self.facts}
        tmp = self.journal_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, self.journal_path)

    def _load_journal(self) -> None:
        if not self.journal_path.exists():
            raise InstallError("nothing to resume: no journal found")
        data = json.loads(self.journal_path.read_text())
        if data.get("plan") != self._plan_hash():
            raise InstallError("cannot resume: the plan differs from the interrupted install")
        self.done = set(data.get("done", []))
        self.facts = dict(data.get("facts", {}))

    def _emit(self, event: Event) -> None:
        if self._log:
            prefix = {"step": "==> ", "error": "!!! ", "done": "==> "}.get(event.kind, "")
            stamp = dt.datetime.now().strftime("%H:%M:%S")
            self._write_log(f"{stamp} {prefix}{event.text}\n")
        self.listener(event)

    def _write_log(self, text: str) -> None:
        self._log.write(text)
        if self._mirror:
            try:
                self._mirror.write(text)
            except OSError:  # the mirror is a convenience: never let it break the install
                self._mirror = None


# --------------------------------------------------------------------------- Python calls


def resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return True
    except OSError:
        return False


RESOLVED_STUB = "/run/systemd/resolve/stub-resolv.conf"


def fix_live_dns(ex: Executor, host: str, resolv_conf: Path = Path("/etc/resolv.conf")) -> bool:
    """Live ISO only: start systemd-resolved if resolv.conf points at its stub but it isn't running.

    Live ISOs built before 2026-11-30 did not enable systemd-resolved, so DNS did not work at all.
    """
    if not (resolv_conf.is_symlink() and os.readlink(resolv_conf).endswith(RESOLVED_STUB.lstrip("/"))
            and not resolv_conf.exists()):
        return False
    ex._emit(Event("output", "DNS: /etc/resolv.conf points at systemd-resolved, which is not running;"
                             " starting it"))
    subprocess.run(["systemctl", "start", "systemd-resolved"], check=False)
    for _ in range(15):  # NetworkManager hands it the DNS servers shortly after it starts
        if resolves(host):
            return True
        time.sleep(1)
    return False


def call_preflight(ex: Executor, device: str, mirror: str = "") -> None:
    problems = []
    if os.geteuid() != 0:
        problems.append("the installer must run as root")
    if not hw.is_uefi():
        problems.append("this machine did not boot in UEFI mode (legacy BIOS is not supported)")
    if ex.require_live and not hw.is_live():
        problems.append(f"not running on the emergence live ISO ({hw.LIVE_MARKER} missing)")
    missing = [t for t in REQUIRED_TOOLS if shutil.which(t) is None]
    if missing:
        problems.append("missing required tools: " + " ".join(missing))
    if Path(f"/dev/mapper/{LUKS_NAME}").exists():
        # A leftover mapping would be reused by the open-luks step instead of the new volume.
        problems.append(f"/dev/mapper/{LUKS_NAME} is already open (run: cryptsetup close {LUKS_NAME})")
    if not Path(device).is_block_device():
        problems.append(f"{device} is not a block device")
    else:
        lsblk = subprocess.run(
            ["lsblk", "-n", "-r", "-o", "TYPE,MOUNTPOINTS", device], capture_output=True, text=True
        ).stdout.splitlines()
        mounted = [mp for line in lsblk for mp in line.split()[1:]]
        holders = {line.split()[0] for line in lsblk if line} - {"disk", "part"}
        if mounted:
            problems.append(f"{device} has mounted filesystems: {' '.join(mounted)}")
        if holders:
            problems.append(f"{device} is in use by {', '.join(sorted(holders))} devices (close them first)")
        if device in hw.live_media_disks():
            problems.append(f"{device} holds the running live system")
    host = urlparse(mirror).hostname if mirror else None
    if host and not resolves(host) and not (hw.is_live() and fix_live_dns(ex, host)):
        problems.append(f"cannot resolve {host} (no network or no DNS; check with: nmcli device,"
                        " and for Wi-Fi run nmtui)")
    if problems:
        raise InstallError("preflight failed:\n  - " + "\n  - ".join(problems))
    ex._emit(Event("output", "preflight OK"))


def call_fetch_stage3(ex: Executor, mirror: str, variant: str, dest: str) -> str:
    last = [-1]

    def progress(done: int, total: int) -> None:
        if total:
            pct = done * 100 // total
            if pct >= last[0] + 5:
                last[0] = pct
                ex._emit(Event("output", f"  {pct}% of {total // (1024 * 1024)} MiB"))

    path = stage3.fetch_and_verify(
        mirror, variant, Path(dest), progress=progress, log=lambda m: ex._emit(Event("output", m))
    )
    return str(path)


def call_copy_log(ex: Executor, dest: str) -> None:
    d = Path(dest)
    d.mkdir(parents=True, exist_ok=True)
    if ex._log:
        ex._log.flush()
    shutil.copyfile(ex.log_path, d / "install.log")
    os.chmod(d / "install.log", 0o600)


def processes_rooted_at(root: str, proc: Path = Path("/proc")) -> list[tuple[int, str]]:
    """(pid, command name) of processes whose root directory is `root` (i.e. inside the chroot)."""
    found = []
    for d in proc.iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            if os.readlink(d / "root") == root:
                found.append((int(d.name), (d / "comm").read_text().strip()))
        except OSError:  # the process exited, or is not ours to inspect
            continue
    return found


def call_stop_chroot_processes(ex: Executor, root: str) -> None:
    """Stop daemons left running inside the new system before unmounting it.

    Binary package signature checks start GnuPG helpers (keyboxd, gpg-agent) in the chroot
    that keep running; they keep the filesystem busy, so `cryptsetup close` fails with
    "Device or resource busy" (seen in a VM test run).
    """
    subprocess.run(["chroot", root, "gpgconf", "--homedir", "/etc/portage/gnupg", "--kill", "all"],
                   capture_output=True)
    for sig, label in ((15, "SIGTERM"), (9, "SIGKILL")):
        procs = processes_rooted_at(root)
        if not procs:
            return
        ex._emit(Event("output", f"  stopping processes still running in {root} ({label}): "
                                 + ", ".join(f"{name}[{pid}]" for pid, name in procs)))
        for pid, _ in procs:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sig)
        for _ in range(50):  # up to 5 s
            if not processes_rooted_at(root):
                return
            time.sleep(0.1)
    if procs := processes_rooted_at(root):
        raise InstallError("processes still running in the new system: "
                           + ", ".join(f"{name}[{pid}]" for pid, name in procs))


CALLS: dict[str, Callable[..., object]] = {
    "preflight": call_preflight,
    "fetch_stage3": call_fetch_stage3,
    "copy_log": call_copy_log,
    "stop_chroot_processes": call_stop_chroot_processes,
}
