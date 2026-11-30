"""Live activity during an install, so a long quiet stretch is visibly busy (or visibly stuck).

- EmergeProgress follows emerge's output: which package is being built or installed, binary
  or from source, and how many of the run are done.
- ProcSampler reads CPU, memory, network, disk writes and the busiest processes from /proc.
- LogFollower tails a package's build log, which --quiet-build keeps out of the install log.

All three take their input as arguments (lines, a root directory, a path), so they are tested
against recorded emerge output and a fake /proc.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .layout import TARGET

# >>> Emerging binary (12 of 105) dev-libs/libgcrypt-1.12.4::gentoo
EMERGING_RE = re.compile(r">>> Emerging (binary )?\((\d+) of (\d+)\) (\S+?)(?:::\S+)?\s*$")
INSTALLING_RE = re.compile(r">>> Installing \((\d+) of (\d+)\) (\S+?)(?:::\S+)?\s*$")
COMPLETED_RE = re.compile(r">>> Completed \((\d+) of (\d+)\) (\S+?)(?:::\S+)?\s*$")
# >>> Jobs: 93 of 105 complete, 1 running     Load avg: ...  (emerge's status line)
JOBS_RE = re.compile(r">>> Jobs: (\d+) of (\d+) complete")
FAILED_RE = re.compile(r">>> Failed to emerge (\S+?)(?:::\S+)?[,\s]")


def is_status_line(line: str) -> bool:
    """emerge's "Jobs: n of m complete" status line, repeated several times per package."""
    return line.startswith(">>> Jobs: ")


@dataclass
class Package:
    atom: str  # category/name-version
    binary: bool
    index: int
    total: int
    started: float
    phase: str = ""  # "binary package", "compiling", "installing", "failed"

    @property
    def build_log(self) -> Path:
        """Where portage writes this package's build output (inside the target)."""
        category, _, pf = self.atom.partition("/")
        return Path(TARGET) / "var/tmp/portage" / category / pf / "temp/build.log"


@dataclass
class EmergeProgress:
    current: Package | None = None
    done: int = 0
    total: int = 0
    source_builds: int = 0  # started in this run

    def reset(self) -> None:
        self.current, self.done, self.total, self.source_builds = None, 0, 0, 0

    def feed(self, line: str, now: float) -> bool:
        """Update from one line of output. Returns True if something changed."""
        if not line.startswith(">>> "):
            return False
        if m := EMERGING_RE.match(line):
            binary = bool(m[1])
            index, total = int(m[2]), int(m[3])
            if index == 1 or total != self.total:  # a new emerge run
                self.reset()
            self.current = Package(m[4], binary, index, total, now,
                                   "binary package" if binary else "compiling")
            self.total = total
            self.done = max(self.done, index - 1)
            if not binary:
                self.source_builds += 1
            return True
        if (m := INSTALLING_RE.match(line)) and self.current and self.current.atom == m[3]:
            self.current.phase = "installing"
            return True
        if (m := COMPLETED_RE.match(line)):
            self.done, self.total = max(self.done, int(m[1])), int(m[2])
            if self.current and self.current.atom == m[3]:
                self.current = None
            return True
        if (m := FAILED_RE.match(line)) and self.current and self.current.atom == m[1]:
            self.current.phase = "failed"
            return True
        if m := JOBS_RE.match(line):
            done, total = int(m[1]), int(m[2])
            changed = (done, total) != (self.done, self.total)
            self.done, self.total = max(self.done, done) if total == self.total else done, total
            return changed
        return False


# --------------------------------------------------------------------------- /proc


@dataclass
class Sample:
    cpu: float = 0.0  # busy fraction of all CPUs, 0..1
    cores: float = 0.0  # the same in CPUs' worth: 2.0 = two CPUs fully busy
    load: float = 0.0
    mem_used: int = 0
    mem_total: int = 0
    net_rx: float = 0.0  # bytes/s received
    disk_write: float | None = None  # bytes/s written to the target disk (None: unknown)
    busy: list[tuple[str, int]] = field(default_factory=list)  # (command, process count)

    def active(self) -> bool:
        """Anything happening at all: a busy process (compiling), downloading or writing.

        Busy processes, not overall CPU: one compiler on a 24-thread machine is only 4% of it."""
        return (bool(self.busy) or self.cores >= 0.5 or self.net_rx > 20_000
                or (self.disk_write is not None and self.disk_write > 500_000))


class ProcSampler:
    """Rates between consecutive calls of sample(). The first call returns zero rates."""

    def __init__(self, root: Path = Path("/"), disk: str = "", ignore_pids: frozenset[int] = frozenset()):
        self.proc = root / "proc"
        self.disk = disk  # e.g. "nvme0n1": only writes to the install target count
        self.ignore = ignore_pids | {os.getpid()}
        self.ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self._prev: dict | None = None

    def _read(self, name: str) -> str:
        try:
            return (self.proc / name).read_text()
        except OSError:
            return ""

    def _cpu(self) -> tuple[int, int, int]:
        """(busy, total) jiffies over all CPUs, and the number of CPUs."""
        busy = total = 0
        ncpu = 0
        for line in self._read("stat").splitlines():
            if line.startswith("cpu "):
                v = [int(x) for x in line.split()[1:]]
                idle = v[3] + (v[4] if len(v) > 4 else 0)  # idle + iowait
                total = sum(v[:8])  # guest time is already counted in user
                busy = total - idle
            elif line.startswith("cpu"):
                ncpu += 1
        return busy, total, max(ncpu, 1)

    def _net_rx(self) -> int:
        total = 0
        for line in self._read("net/dev").splitlines()[2:]:
            name, _, rest = line.partition(":")
            if name.strip() != "lo" and rest.split():
                total += int(rest.split()[0])
        return total

    def _disk_written(self) -> int | None:
        if not self.disk:
            return None
        for line in self._read("diskstats").splitlines():
            f = line.split()
            if len(f) > 9 and f[2] == self.disk:
                return int(f[9]) * 512  # sectors written
        return None

    def _mem(self) -> tuple[int, int]:
        info = {}
        for line in self._read("meminfo").splitlines():
            key, _, value = line.partition(":")
            if value.split():
                info[key] = int(value.split()[0]) * 1024
        total = info.get("MemTotal", 0)
        return total - info.get("MemAvailable", total), total

    def _processes(self) -> dict[int, tuple[str, int]]:
        """pid -> (command, utime + stime) for user-space processes."""
        out = {}
        try:
            entries = os.listdir(self.proc)
        except OSError:
            return out
        for entry in entries:
            if not entry.isdigit() or int(entry) in self.ignore:
                continue
            try:
                stat = (self.proc / entry / "stat").read_text()
            except OSError:
                continue  # exited meanwhile
            head, _, tail = stat.rpartition(")")
            comm = head.partition("(")[2]
            f = tail.split()
            if len(f) < 13 or f[1] in ("0", "2"):  # f[1] = ppid; 2 = kthreadd (kernel threads)
                continue
            out[int(entry)] = (comm, int(f[11]) + int(f[12]))
        return out

    def sample(self, now: float) -> Sample:
        cur = {"t": now, "cpu": self._cpu(), "net": self._net_rx(), "disk": self._disk_written(),
               "procs": self._processes()}
        used, total = self._mem()
        load = self._read("loadavg").split()
        s = Sample(load=float(load[0]) if load else 0.0, mem_used=used, mem_total=total)
        prev, self._prev = self._prev, cur
        if prev is None or now <= prev["t"]:
            return s
        dt = now - prev["t"]
        busy_d = cur["cpu"][0] - prev["cpu"][0]
        total_d = cur["cpu"][1] - prev["cpu"][1]
        s.cpu = busy_d / total_d if total_d > 0 else 0.0
        s.cores = s.cpu * cur["cpu"][2]
        s.net_rx = max(cur["net"] - prev["net"], 0) / dt
        if cur["disk"] is not None and prev["disk"] is not None:
            s.disk_write = max(cur["disk"] - prev["disk"], 0) / dt
        # Busiest commands: CPU time used since the last sample, grouped by command name. A
        # process that is new since then (a compiler runs for a second or two) counts with all
        # of its CPU time.
        usage: dict[str, list[float]] = {}
        for pid, (comm, ticks) in cur["procs"].items():
            before = prev["procs"].get(pid)
            used = ticks - before[1] if before is not None and before[0] == comm else ticks
            cores = used / self.ticks / dt
            if cores >= 0.2:
                usage.setdefault(comm, []).append(cores)
        ranked = sorted(usage.items(), key=lambda kv: -sum(kv[1]))
        s.busy = [(comm, len(v)) for comm, v in ranked[:4]]
        return s


# --------------------------------------------------------------------------- build logs

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


class LogFollower:
    """New lines of a growing file. If it grows faster than shown, skip ahead to the end."""

    MAX_READ = 256 * 1024
    TAIL_ON_SKIP = 16 * 1024

    def __init__(self, path: Path):
        self.path = path
        self.pos = 0
        self.partial = ""

    def read_new(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:  # replaced
            self.pos, self.partial = 0, ""
        if size - self.pos > self.MAX_READ:
            self.pos, self.partial = size - self.TAIL_ON_SKIP, ""
            skipped = True
        else:
            skipped = False
        try:
            with self.path.open("rb") as f:
                f.seek(self.pos)
                data = f.read(size - self.pos)
        except OSError:
            return []
        self.pos += len(data)
        text = self.partial + data.decode(errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        if skipped and lines:
            lines[0] = "…"  # the first line after a skip is cut off
        return [ANSI_RE.sub("", ln).rstrip("\r") for ln in lines]


def human_rate(n: float) -> str:
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if n < 1000 or unit == "GB/s":
            return f"{n:.0f} {unit}" if unit in ("B/s", "KB/s") else f"{n:.1f} {unit}"
        n /= 1000
    raise AssertionError  # pragma: no cover


def human_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"
