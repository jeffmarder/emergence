from pathlib import Path

from emergence import monitor as M

# From a real KDE install in the test VM (timestamps removed).
EMERGE_RUN = """\
>>> Jobs: 39 of 105 complete                                             Load avg: 2.10, 1.10, 0.50
>>> Jobs: 40 of 105 complete, 1 running                                  Load avg: 2.10, 1.10, 0.50
>>> Emerging (41 of 105) dev-util/spirv-llvm-translator-22.1.8::gentoo
>>> Jobs: 40 of 105 complete, 1 running                                  Load avg: 2.10, 1.10, 0.50
>>> Installing (41 of 105) dev-util/spirv-llvm-translator-22.1.8::gentoo
>>> Jobs: 40 of 105 complete, 1 merge wait                               Load avg: 7.80, 4.10, 1.90
>>> Completed (41 of 105) dev-util/spirv-llvm-translator-22.1.8::gentoo
>>> Jobs: 41 of 105 complete                                             Load avg: 7.80, 4.10, 1.90
>>> Emerging binary (43 of 105) dev-libs/libical-3.0.20-r2::gentoo
""".splitlines()


def test_emerge_progress_follows_a_source_build():
    p = M.EmergeProgress()
    p.feed(EMERGE_RUN[0], 0)
    assert (p.done, p.total, p.current) == (39, 105, None)

    p.feed(EMERGE_RUN[2], 10)
    pkg = p.current
    assert pkg.atom == "dev-util/spirv-llvm-translator-22.1.8"
    assert not pkg.binary and pkg.phase == "compiling" and pkg.started == 10
    assert (pkg.index, pkg.total, p.done, p.source_builds) == (41, 105, 40, 1)
    assert pkg.build_log == Path("/mnt/gentoo/var/tmp/portage/dev-util/spirv-llvm-translator-22.1.8/temp/build.log")

    p.feed(EMERGE_RUN[4], 50)
    assert pkg.phase == "installing"
    p.feed(EMERGE_RUN[6], 51)
    assert p.current is None and p.done == 41

    p.feed(EMERGE_RUN[8], 52)
    assert p.current.binary and p.current.phase == "binary package"
    assert p.source_builds == 1


def test_emerge_progress_resets_for_a_new_run_and_ignores_other_lines():
    p = M.EmergeProgress()
    for line in EMERGE_RUN:
        p.feed(line, 0)
    assert not p.feed("checking for gcc... gcc", 1)
    p.feed(">>> Emerging binary (1 of 16) sys-fs/btrfs-progs-7.1-r1::gentoo", 2)
    assert (p.done, p.total, p.source_builds) == (0, 16, 0)


def test_emerge_progress_marks_a_failed_package():
    p = M.EmergeProgress()
    p.feed(">>> Emerging (3 of 9) media-libs/mesa-26.2.7::gentoo", 0)
    p.feed(">>> Failed to emerge media-libs/mesa-26.2.7, Log file:", 1)
    assert p.current.phase == "failed"


def test_status_lines():
    assert M.is_status_line(EMERGE_RUN[0])
    assert not M.is_status_line(EMERGE_RUN[2])


def write(root: Path, name: str, text: str) -> None:
    path = root / "proc" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fake_proc(root: Path, *, cpu: tuple[int, int], rx: int, written_sectors: int, cc1_ticks: int,
              new_cc1: bool = False) -> None:
    busy, idle = cpu
    write(root, "stat", f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 2 3 4\ncpu1 1 2 3 4\n")
    write(root, "loadavg", "7.80 4.10 1.90 9/700 1234\n")
    write(root, "meminfo", "MemTotal:       16000000 kB\nMemFree:  1 kB\nMemAvailable:   12000000 kB\n")
    write(root, "net/dev", "Inter-|   Receive\n face |bytes\n    lo: 999999 0 0 0\n  eth0: "
                           f"{rx} 10 0 0 0 0 0 0 0 0\n")
    write(root, "diskstats", f"   8       0 vda 100 0 2000 50 300 0 {written_sectors} 90 0 0 0\n"
                             "   8       1 vda1 1 0 1 1 1 0 999999 1 0 0 0\n")
    # Two compilers, a kernel thread (ppid 2) and an idle shell.
    fields = "S 500 1 1 0 -1 0 0 0 0 0 {t} 0 0 0"
    write(root, "101/stat", f"101 (cc1plus) {fields.format(t=cc1_ticks)}\n")
    write(root, "102/stat", f"102 (cc1plus) {fields.format(t=cc1_ticks)}\n")
    write(root, "103/stat", "103 (kworker/0:1) S 2 0 0 0 -1 0 0 0 0 0 5000 0 0 0\n")
    write(root, "104/stat", "104 (bash (login)) S 1 1 1 0 -1 0 0 0 0 0 10 0 0 0\n")
    if new_cc1:  # started since the last sample: a compiler job lasting a second or two
        write(root, "105/stat", f"105 (cc1) {fields.format(t=150)}\n")


def test_proc_sampler_rates(tmp_path):
    s = M.ProcSampler(tmp_path, disk="vda", ignore_pids=frozenset())
    s.ticks = 100
    fake_proc(tmp_path, cpu=(1000, 9000), rx=1_000_000, written_sectors=10_000, cc1_ticks=100)
    first = s.sample(10.0)
    assert first.cpu == 0 and first.net_rx == 0 and first.busy == []
    assert first.mem_used == 4_000_000 * 1024 and first.load == 7.8

    fake_proc(tmp_path, cpu=(1750, 9250), rx=3_000_000, written_sectors=30_000, cc1_ticks=300, new_cc1=True)
    second = s.sample(12.0)
    assert second.cpu == 0.75  # 750 busy of 1000 jiffies
    assert second.cores == 1.5  # of 2 CPUs
    assert second.net_rx == 1_000_000  # 2 MB in 2 s; lo is not counted
    assert second.disk_write == 20_000 * 512 / 2  # vda only, not its partition
    assert second.busy == [("cc1plus", 2), ("cc1", 1)]  # kernel thread and idle shell left out
    assert second.active()


def test_proc_sampler_without_target_disk(tmp_path):
    s = M.ProcSampler(tmp_path, disk="")
    fake_proc(tmp_path, cpu=(0, 100), rx=0, written_sectors=0, cc1_ticks=0)
    s.sample(1.0)
    fake_proc(tmp_path, cpu=(0, 200), rx=0, written_sectors=0, cc1_ticks=0)
    idle = s.sample(2.0)
    assert idle.disk_write is None and not idle.active()


def test_log_follower(tmp_path):
    log = tmp_path / "build.log"
    f = M.LogFollower(log)
    assert f.read_new() == []
    log.write_text("\x1b[32m>>>\x1b[0m Compiling source\n[1/9] cc -c a.c\n[2/9] cc -c")
    assert f.read_new() == [">>> Compiling source", "[1/9] cc -c a.c"]
    with log.open("a") as fh:
        fh.write(" b.c\n")
    assert f.read_new() == ["[2/9] cc -c b.c"]
    assert f.read_new() == []


def test_log_follower_skips_ahead_when_far_behind(tmp_path):
    log = tmp_path / "build.log"
    log.write_text("".join(f"line {i}\n" for i in range(100_000)))
    lines = M.LogFollower(log).read_new()
    assert lines[0] == "…" and lines[-1] == "line 99999" and len(lines) < 3000


def test_human_units():
    assert M.human_rate(950) == "950 B/s"
    assert M.human_rate(12_345) == "12 KB/s"
    assert M.human_rate(3_400_000) == "3.4 MB/s"
    assert M.human_duration(42) == "42s"
    assert M.human_duration(161) == "2m 41s"
    assert M.human_duration(3 * 3600 + 120) == "3h 02m"
