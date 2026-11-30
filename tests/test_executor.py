import json

import pytest

from emergence.executor import Executor, InstallError
from emergence.plan import Call, Plan, Run, Step, Symlink, WriteFile


def ex_for(plan, tmp_path, **kw):
    events = []
    ex = Executor(plan, kw.pop("secrets", {}), log_path=tmp_path / "log", journal_path=tmp_path / "j.json",
                  listener=events.append, require_live=False, **kw)
    return ex, events


def test_runs_captures_and_substitutes(tmp_path):
    out = tmp_path / "out.txt"
    plan = Plan([
        Step("a", "capture", [Run(("echo", "  UUID-123 "), capture="ID")]),
        Step("b", "use", [WriteFile(str(out), "id=@@ID@@\n", mode=0o600),
                          Symlink("out.txt", str(tmp_path / "link"))]),
    ])
    ex, events = ex_for(plan, tmp_path)
    ex.run()
    assert out.read_text() == "id=UUID-123\n"
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert (tmp_path / "link").resolve() == out
    assert events[-1].kind == "done"
    assert "UUID-123" in (tmp_path / "log").read_text()


def test_secret_goes_to_stdin_and_not_to_log(tmp_path):
    out = tmp_path / "secret.out"
    plan = Plan([Step("s", "secret", [Run(("sh", "-c", f"cat > {out}"), stdin_secret="pw")])])
    ex, _ = ex_for(plan, tmp_path, secrets={"pw": "hunter2"})
    ex.run()
    assert out.read_text() == "hunter2"  # verbatim, no trailing newline
    assert "hunter2" not in (tmp_path / "log").read_text()


def test_missing_secret_fails(tmp_path):
    plan = Plan([Step("s", "secret", [Run(("true",), stdin_secret="nope")])])
    ex, _ = ex_for(plan, tmp_path)
    with pytest.raises(InstallError, match="missing secret"):
        ex.run()


def test_failure_stops_and_resume_skips_done_steps(tmp_path):
    marker = tmp_path / "count"
    flag = tmp_path / "ok"
    plan = Plan([
        Step("one", "first", [Run(("sh", "-c", f"echo x >> {marker}"))]),
        Step("mnt", "remount", [Run(("sh", "-c", f"echo m >> {marker}"))], rerun_on_resume=True),
        Step("two", "flaky", [Run(("test", "-e", str(flag)))]),
    ])
    ex, events = ex_for(plan, tmp_path)
    with pytest.raises(InstallError, match="exit code 1"):
        ex.run()
    assert events[-1].kind == "error"
    assert json.loads((tmp_path / "j.json").read_text())["done"] == ["mnt", "one"]

    flag.write_text("")
    ex2, _ = ex_for(plan, tmp_path)
    ex2.run(resume=True)
    assert marker.read_text() == "x\nm\nm\n"  # "one" not repeated, "mnt" rerun


def test_resume_refuses_different_plan(tmp_path):
    ex, _ = ex_for(Plan([Step("a", "a", [Run(("true",))])]), tmp_path)
    ex.run()
    ex2, _ = ex_for(Plan([Step("b", "b", [Run(("true",))])]), tmp_path)
    with pytest.raises(InstallError, match="plan differs"):
        ex2.run(resume=True)


def test_unless_skips(tmp_path):
    out = tmp_path / "never"
    plan = Plan([Step("u", "u", [Run(("touch", str(out)), unless=("true",))])])
    ex, _ = ex_for(plan, tmp_path)
    ex.run()
    assert not out.exists()


def test_uncaptured_placeholder_is_an_error(tmp_path):
    plan = Plan([Step("x", "x", [Run(("echo", "@@NOPE@@"))])])
    ex, _ = ex_for(plan, tmp_path)
    with pytest.raises(InstallError, match="NOPE"):
        ex.run()


def test_dry_run_touches_nothing(tmp_path):
    out = tmp_path / "f"
    plan = Plan([Step("x", "x", [Run(("touch", str(out))), WriteFile(str(out), "x"),
                                 Call("preflight", (("device", "/dev/null"),), "pf")])])
    ex, events = ex_for(plan, tmp_path, dry_run=True)
    ex.run()
    assert not out.exists() and not (tmp_path / "log").exists()
    assert any("touch" in e.text for e in events)


def test_fix_live_dns_starts_resolved_for_dangling_stub(tmp_path, monkeypatch):
    """Regression: the first live ISO had no systemd-resolved, so its resolv.conf symlink dangled."""
    import emergence.executor as E

    started = []
    monkeypatch.setattr(E.subprocess, "run", lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(E, "resolves", lambda host: bool(started))
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    ex, events = ex_for(Plan([]), tmp_path)

    resolv = tmp_path / "resolv.conf"
    resolv.symlink_to("../run/systemd/resolve/stub-resolv.conf")
    assert E.fix_live_dns(ex, "distfiles.gentoo.org", resolv)
    assert started == [["systemctl", "start", "systemd-resolved"]]
    assert any("systemd-resolved" in e.text for e in events)

    # a regular resolv.conf (or a working symlink) is left alone
    started.clear()
    resolv.unlink()
    resolv.write_text("nameserver 10.0.2.3\n")
    assert not E.fix_live_dns(ex, "distfiles.gentoo.org", resolv)
    assert started == []


def test_preflight_reports_dns_failure(tmp_path, monkeypatch):
    import emergence.executor as E

    monkeypatch.setattr(E, "resolves", lambda host: False)
    monkeypatch.setattr(E.hw, "is_live", lambda: False)
    ex, _ = ex_for(Plan([]), tmp_path)
    with pytest.raises(InstallError, match=r"cannot resolve distfiles\.gentoo\.org"):
        E.call_preflight(ex, "/dev/null", "https://distfiles.gentoo.org")


def test_log_is_mirrored_to_the_vm_port(tmp_path, monkeypatch):
    import emergence.executor as E

    port = tmp_path / "port"
    port.write_text("")
    monkeypatch.setattr(E, "LOG_MIRROR_PORT", port)
    ex, _ = ex_for(Plan([Step("a", "say hi", [Run(("echo", "hello"))])]), tmp_path)
    ex.run()
    mirrored = port.read_text()
    assert "==> say hi" in mirrored and "hello" in mirrored
    assert mirrored in (tmp_path / "log").read_text()


def test_processes_rooted_at_finds_chrooted_processes(tmp_path):
    import emergence.executor as E

    proc = tmp_path / "proc"
    for pid, root, comm in ((101, "/mnt/gentoo", "keyboxd"), (102, "/", "bash"), (103, "/mnt/gentoo", "gpg-agent")):
        d = proc / str(pid)
        d.mkdir(parents=True)
        (d / "root").symlink_to(root)
        (d / "comm").write_text(comm + "\n")
    (proc / "self").mkdir()  # non-numeric entries are skipped
    assert sorted(E.processes_rooted_at("/mnt/gentoo", proc)) == [(101, "keyboxd"), (103, "gpg-agent")]
