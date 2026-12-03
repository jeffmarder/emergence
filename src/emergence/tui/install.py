"""Review the plan, confirm, and run the install."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import Screen
from textual.widgets import Input, RichLog, Static

from .. import config as C
from .. import tuning as TU
from ..executor import Event, Executor
from ..layout import TARGET
from ..monitor import (
    EmergeProgress,
    LogFollower,
    ProcSampler,
    Sample,
    human_duration,
    human_rate,
    is_status_line,
)
from ..plan import build_plan, plan_secrets
from .app import EmergenceApp, TitleBar
from .editors import desktop_name, esc, resolve
from .widgets import Field, bar, grid, muted, progress_bar


class ReviewScreen(Screen):
    BINDINGS = [Binding("escape", "back", "back", show=False)]

    @property
    def wiz(self) -> EmergenceApp:
        return self.app  # type: ignore[return-value]

    def compose(self) -> ComposeResult:
        cfg = self.wiz.cfg
        plan = build_plan(cfg, self.wiz.host)
        tun = resolve(self.wiz)
        hardware = ", ".join(f.label.split(" (")[0] for f in tun.enabled()
                             if f.group == TU.HARDWARE and f.key != "wifi")
        extras = ", ".join(f.label.split(" (")[0] for f in tun.enabled() if f.group == TU.SETUP)
        net = cfg.network
        network = (f"static {net.address}" + (f" via {net.gateway}" if net.gateway else "")
                   if net.address else "DHCP")
        swap = "zram" + (f" + {cfg.disk.swapfile_gib} GiB swapfile" if cfg.disk.swapfile_gib else "")
        cpu = "native" if cfg.tuning.cpu_flags is C.CpuFlags.NATIVE else "matching the binhost"
        disk = Text.assemble((cfg.disk.device, "bold"), "  ", ("will be erased", "bright_red"))
        summary = grid([
            ("Disk", disk),
            ("Encryption", "LUKS2 (argon2id)" if cfg.disk.encrypt else "none"),
            ("Swap", swap),
            ("Snapshots", "/home hourly (snapper); / manual checkpoints only"),
            ("Desktop", desktop_name(cfg.desktop)),
            ("Hostname", cfg.system.hostname),
            ("Time zone", cfg.system.timezone),
            ("Language", " ".join([cfg.system.locale, *cfg.system.extra_locales])),
            ("Keyboard", f"{cfg.system.keymap} (desktop: {cfg.system.xkb_layout})"),
            ("User", f"{cfg.user.username} (sudo)"),
            ("Packages", f"{tun.binhost} binhost, -march={tun.march}, CPU_FLAGS_X86 {cpu}"),
            ("Hardware", hardware or "nothing extra"),
            ("Extras", extras or "none"),
            ("Network", network),
        ], key_width=10, key_style="bright_black")
        steps = grid([(f"{i:2}.", s.title) for i, s in enumerate(plan.steps, 1)],
                     key_width=3, key_style="bright_black")
        disk_name = cfg.disk.device.rsplit("/", 1)[-1]

        yield TitleBar("  ·  review")
        with Horizontal(id="main"):
            with VerticalScroll(id="summary", classes="box"):
                yield Static(summary)
            with VerticalScroll(id="steps", classes="box"):
                yield Static(steps)
        with Vertical(id="confirm-box"):
            yield Static(Content.from_markup(
                f"Type [b]{esc(disk_name)}[/b] and press Enter to erase {esc(cfg.disk.device)} and install."))
            yield Field("Confirm", id="confirm")
            yield Static("", classes="errors")
        yield Static("enter install · esc back to the settings", id="keys")

    def on_mount(self) -> None:
        self.query_one("#summary").border_title = "Summary"
        self.query_one("#steps").border_title = "Steps"
        self.query_one("#confirm", Input).focus()

    @on(Input.Submitted, "#confirm")
    def _confirm(self, event: Input.Submitted) -> None:
        disk_name = self.wiz.cfg.disk.device.rsplit("/", 1)[-1]
        if event.value.strip() != disk_name:
            errs = [f"type {disk_name} to confirm"]
        else:
            errs = self.wiz.install_errors()
        self.query_one(".errors", Static).update(
            Content.from_markup("\n".join(f"[ansi_bright_red]• {esc(e)}[/]" for e in errs)))
        if not errs:
            self.app.switch_screen(InstallScreen())

    def action_back(self) -> None:
        self.app.pop_screen()


# A warning appears after this long without output, busy processes, downloads or disk writes.
STALL_AFTER = 180


class InstallScreen(Screen):
    """Steps on the left; on the right what is happening now (package, CPU, network, disk,
    busiest processes) above the install log, or the build log of a package compiling."""

    BINDINGS = [
        Binding("r", "reboot", "reboot", show=False),
        Binding("r", "retry", "retry", show=False),
        Binding("s", "shell", "shell", show=False),
        Binding("q", "quit", "quit", show=False),
        Binding("b", "toggle_log", "switch log", show=False),
    ]

    @property
    def wiz(self) -> EmergenceApp:
        return self.app  # type: ignore[return-value]

    def compose(self) -> ComposeResult:
        self.plan = build_plan(self.wiz.cfg, self.wiz.host)
        self.current = 0
        self.failed = False
        self.done = False
        self.progress = EmergeProgress()
        disk = "" if self.wiz.demo else self.wiz.cfg.disk.device.rsplit("/", 1)[-1]
        self.sampler = ProcSampler(disk=disk)
        self.sample = Sample()
        self.started = self.step_started = self.last_activity = time.monotonic()
        self.follower: LogFollower | None = None
        self.follower_atom = ""
        self.showing_build = False
        yield TitleBar("  ·  installing")
        with Horizontal(id="main"):
            with VerticalScroll(id="steps", classes="box"):
                yield Static(id="step-list")
            with Vertical(id="right"):
                yield Static(id="now", classes="box")
                with Vertical(id="logs", classes="box"):
                    yield RichLog(id="log", highlight=False, markup=False, wrap=True, max_lines=5000)
                    yield RichLog(id="buildlog", highlight=False, markup=False, wrap=True, max_lines=2000)
        yield Static("Installing…", id="status")
        yield Static(id="progress")
        yield Static(id="keys")

    def on_mount(self) -> None:
        self.query_one("#steps").border_title = "Steps"
        self.query_one("#now").border_title = "Now"
        self.query_one("#buildlog").display = False
        self._set_log_title()
        self._keys()
        self._render_steps()
        self._tick()
        self.ticker = self.set_interval(1.0, self._tick)
        self.install()

    def on_resize(self) -> None:
        self._render_progress()

    # --- rendering

    def _keys(self) -> None:
        if self.done:
            text = "r reboot · q quit"
        elif self.failed:
            shell = "" if self.wiz.demo else "s shell · "
            text = f"{shell}r retry from the failed step · q quit · b switch log"
        else:
            consoles = "" if self.wiz.demo else " · Alt+F2 htop · Alt+F3 full log"
            text = f"b switch log{consoles} · ctrl+q quits (the install stops)"
        self.query_one("#keys", Static).update(text)

    def _render_steps(self) -> None:
        rows = []
        for i, s in enumerate(self.plan.steps, 1):
            if i < self.current or (i == self.current and self.done):
                mark = Text("√", "green")
            elif i == self.current:
                mark = Text("×", "bright_red") if self.failed else Text("►", "bright_magenta")
            else:
                mark = Text("·", "bright_black")
            rows.append((mark, Text(s.title, "bold" if i == self.current else "")))
        self.query_one("#step-list", Static).update(grid(rows, key_width=1))

    def _render_progress(self) -> None:
        total = len(self.plan.steps)
        done = total if self.done else max(self.current - 1, 0)
        label = f" {done}/{total} steps · {human_duration(time.monotonic() - self.started)}"
        bar = self.query_one("#progress", Static)
        width = max(bar.size.width - len(label) - 2, 10)
        bar.update(progress_bar(done, total, width) + Content(label))

    def _render_now(self) -> None:
        now = time.monotonic()
        rows: list[tuple[str, Text]] = []
        title = self.plan.steps[self.current - 1].title if self.current else "Starting"
        rows.append(("Step", Text.assemble((title, "bold"), (f"  {human_duration(now - self.step_started)}",
                                                             "bright_black"))))
        p = self.progress
        if p.total:
            compiled = f" · {p.source_builds} compiled" if p.source_builds else ""
            counts = f"  {p.done} of {p.total}{compiled}"
            rows.append(("Packages", Text.assemble(bar(p.done, p.total, 24), counts)))
        if pkg := p.current:
            phase = {"compiling": "compiling from source"}.get(pkg.phase, pkg.phase)
            style = "bright_red" if pkg.phase == "failed" else "bright_black"
            rows.append(("", Text.assemble((pkg.atom, "bold"),
                                           (f"  {phase} · {human_duration(now - pkg.started)}", style))))
        s = self.sample
        gib = 1024**3
        cpu = f" {s.cpu:4.0%}   load {s.load:.1f}   RAM {s.mem_used / gib:.1f} of {s.mem_total / gib:.0f} GiB"
        rows.append(("CPU", Text.assemble(bar(round(s.cpu * 100), 100, 12), cpu)))
        io = f"network ↓ {human_rate(s.net_rx)}"
        if s.disk_write is not None:
            io += f"   disk writes {human_rate(s.disk_write)}"
        rows.append(("I/O", Text(io)))
        busy = " · ".join(f"{comm} ×{n}" if n > 1 else comm for comm, n in s.busy)
        rows.append(("Busy", Text(busy) if busy else Text("nothing", "bright_black")))
        idle = now - self.last_activity
        if idle > STALL_AFTER and not (self.done or self.failed):
            hint = "Alt+F3 shows the full log" if not self.wiz.demo else "the log may say why"
            rows.append(("", Text(f"No activity for {human_duration(idle)}: no output, busy processes, "
                                  f"downloads or disk writes. It may be stuck; {hint}.", "yellow")))
        self.query_one("#now", Static).update(grid(rows, key_width=8, key_style="bright_black"))

    def _set_log_title(self) -> None:
        logs = self.query_one("#logs")
        if self.showing_build:
            name = self.follower_atom.partition("/")[2]
            logs.border_title = f"Build log: {name}"
        else:
            logs.border_title = "Install log"

    def _show_build(self, on: bool) -> None:
        self.showing_build = on and self.follower is not None
        self.query_one("#log").display = not self.showing_build
        self.query_one("#buildlog").display = self.showing_build
        self._set_log_title()

    def action_toggle_log(self) -> None:
        self._show_build(not self.showing_build)

    # --- updates

    def _tick(self) -> None:
        now = time.monotonic()
        self.sample = self.sampler.sample(now)
        if self.sample.active():
            self.last_activity = now
        if self.follower is not None:
            buildlog = self.query_one("#buildlog", RichLog)
            lines = self.follower.read_new()
            if lines:  # a growing build log is progress, even with a silent install log
                self.last_activity = now
            for line in lines:
                buildlog.write(line)
        self._render_now()
        self._render_progress()

    def _package_changed(self) -> None:
        pkg = self.progress.current
        if pkg is not None and not pkg.binary and pkg.atom != self.follower_atom:
            # A source build started: follow its build log (the install log only says "Emerging").
            self.follower, self.follower_atom = LogFollower(pkg.build_log), pkg.atom
            buildlog = self.query_one("#buildlog", RichLog)
            buildlog.clear()
            buildlog.write(Text(f">>> {pkg.atom}: compiling from source", style="bold"))
            self._show_build(True)
        elif pkg is None or pkg.binary:
            self._show_build(False)

    @work(thread=True, exclusive=True)
    def install(self, resume: bool = False) -> None:
        app = self.wiz
        ex = Executor(
            self.plan,
            plan_secrets(app.cfg, app.secrets),
            dry_run=app.demo,
            require_live=not app.demo,
            listener=lambda e: app.call_from_thread(self.show_install_event, e),
        )
        try:
            # A dry run (demo) keeps no journal to resume from: it starts over.
            ex.run(resume=resume and not app.demo)
        except Exception as e:  # also reported via the "error" event
            app.call_from_thread(self.finished, False, str(e))
        else:
            app.call_from_thread(self.finished, True, "")

    def show_install_event(self, e: Event) -> None:
        now = time.monotonic()
        self.last_activity = now
        log = self.query_one("#log", RichLog)
        if e.kind == "step":
            self.current = e.step_index
            self.step_started = now
            self.progress.reset()
            step = muted(f"step {e.step_index} of {e.step_count}")
            self.query_one("#status", Static).update(Content.from_markup(f"[b]{esc(e.text)}[/b]  {step}"))
            self._render_steps()
            self._render_progress()
            log.write(Text(f"==> {e.text}", style="bold"))
        elif e.kind == "output":
            if self.progress.feed(e.text, now):
                self._package_changed()
            if not is_status_line(e.text):  # repeated several times per package; shown under Now
                log.write(e.text)
        self._render_now()

    def finished(self, ok: bool, error: str) -> None:
        self.ticker.stop()
        status = self.query_one("#status", Static)
        if ok:
            self.done = True
            note = (" Then copy /root/luks-header-backup.img off this disk (see the log)."
                    if self.wiz.cfg.disk.encrypt else "")
            status.update(Content.from_markup(
                f"[ansi_green]Installation complete.[/] Remove the install medium and reboot.{esc(note)}"))
        else:
            # The error can span several lines (preflight lists every problem): show it all in the log.
            self.failed = True
            first = error.splitlines()[0].rstrip(":") if error else "unknown error"
            fix = "" if self.wiz.demo else "S opens a shell to fix it, "
            status.update(Content.from_markup(
                f"[ansi_bright_red]Installation failed:[/] {esc(first)}. Details in the log "
                f"(full log: /var/log/emergence/install.log). {fix}R retries from the failed step."))
            self.query_one("#log", RichLog).write(Text("!!! " + (error or "unknown error"), style="bold red"))
            if self.progress.current is None or self.progress.current.binary:
                self._show_build(False)  # a failed source build keeps its build log in view
        self._keys()
        self._render_steps()
        self._render_progress()
        self._render_now()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "reboot":
            return self.done
        if action == "retry":
            return self.failed
        if action == "shell":
            return self.failed and not self.wiz.demo
        if action == "quit":
            return self.done or self.failed
        return True

    def action_shell(self) -> None:
        """A root shell to fix what failed: in the new system (chroot) once it is set up there,
        else on the live system. The install continues with R afterwards."""
        in_target = (Path(TARGET) / "proc/self").exists()
        if in_target:
            banner = (f"Shell in the new system (chroot {TARGET}). Fix the problem, then type 'exit'"
                      " to return to the installer and press R to retry.")
            cmd = ["chroot", TARGET, "/bin/bash", "--login"]
        else:
            banner = ("Shell on the live system. Fix the problem, then type 'exit' to return to the"
                      " installer and press R to retry.")
            cmd = ["/bin/bash", "--login"]
        with self.app.suspend():
            print(f"\n{banner}\nInstall log: /var/log/emergence/install.log\n", flush=True)
            subprocess.run(cmd, env={"TERM": "linux", "HOME": "/root", "PS1": r"(fix) \w # ",
                                     "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
        self.refresh()

    def action_retry(self) -> None:
        """Run the install again from the step that failed (the executor's journal)."""
        self.failed = False
        self.query_one("#log", RichLog).write(Text("==> retrying from the failed step", style="bold"))
        self.query_one("#status", Static).update("Retrying…")
        self.step_started = self.last_activity = time.monotonic()
        self.ticker = self.set_interval(1.0, self._tick)
        self._keys()
        self._render_steps()
        self.install(resume=True)

    def action_reboot(self) -> None:
        if not self.wiz.demo:
            subprocess.run(["systemctl", "reboot"])
        self.app.exit()

    def action_quit(self) -> None:
        self.app.exit()
