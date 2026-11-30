"""The guided installer TUI (Textual).

Each wizard screen edits part of the shared InstallConfig and reuses config.validate() for
its section, so the TUI and unattended installs enforce exactly the same rules.
"""

from __future__ import annotations

import subprocess
import zoneinfo

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.suggester import SuggestFromList
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Header,
    Input,
    Label,
    OptionList,
    ProgressBar,
    RadioButton,
    RadioSet,
    RichLog,
    Static,
    Switch,
)
from textual.widgets.option_list import Option

from .. import config as C
from .. import hw
from .. import packages as P
from .. import tuning as TU
from ..executor import Event, Executor
from ..plan import build_plan, plan_secrets

# A plausible laptop for demo mode: Intel CPU + iGPU, NVIDIA RTX dGPU, Wi-Fi, Bluetooth.
DEMO_HARDWARE = hw.Hardware(
    cpu_vendor="intel",
    cpu_model="Demo Intel Core Ultra 7 155H",
    cpu_flags=frozenset(hw.X86_64_V3 | {"mmx", "sse", "sse2", "pni", "aes", "pclmulqdq", "sha_ni"}),
    threads=22,
    mem_bytes=32 * 1024**3,
    gpus=(hw.Gpu("intel", 0x7D55), hw.Gpu("nvidia", 0x28E0)),
    chassis_type=10,
    has_battery=True,
    has_bluetooth=True,
    has_wifi=True,
)

DEMO_DISKS = [
    hw.Disk("/dev/nvme0n1", "nvme0n1", 1_000_204_886_016, "Demo NVMe SSD 1TB", "nvme", False),
    hw.Disk("/dev/sda", "sda", 500_107_862_016, "Demo SATA SSD", "sata", False),
]


class EmergenceApp(App):
    TITLE = "emergence"
    SUB_TITLE = "Gentoo installer"
    CSS_PATH = "app.tcss"
    BINDINGS = [("ctrl+q", "quit", "Quit")]

    def __init__(self, demo: bool = False):
        super().__init__()
        self.demo = demo
        self.cfg = C.InstallConfig()
        self.secrets = C.Secrets()
        self.host = DEMO_HARDWARE if demo else hw.detect_hardware()
        if demo:
            self.sub_title = "Gentoo installer (demo: nothing will be changed)"

    def on_mount(self) -> None:
        self.push_screen(WelcomeScreen())

    def disks(self) -> list[hw.Disk]:
        return DEMO_DISKS if self.demo else hw.list_disks()




# --------------------------------------------------------------------------- base screen


class WizardScreen(Screen):
    HEADING = ""
    SECTION = ""  # config section validated on Next ("disk", "system", ...)
    NEXT_LABEL = "Next"
    BINDINGS = [("escape", "back", "Back")]

    @property
    def wiz(self) -> EmergenceApp:
        return self.app  # type: ignore[return-value]

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="body"):
            yield Static(self.HEADING, classes="heading")
            yield from self.body()
            yield Static("", id="errors")
        with Horizontal(id="nav"):
            yield Button("Back", id="back")
            yield Button(self.NEXT_LABEL, id="next", variant="primary")
        yield Footer()

    def body(self) -> ComposeResult:
        yield from ()

    def save(self) -> list[str]:
        """Copy widget values into the config; return problems (empty = OK)."""
        return []

    def section_errors(self) -> list[str]:
        prefix = f"{self.SECTION}."
        return [e for e in C.validate(self.wiz.cfg) if e.startswith(prefix)]

    def next_screen(self) -> Screen | None:
        return None

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "back":
            self.action_back()
        elif event.button.id == "next":
            errs = self.save()
            self.query_one("#errors", Static).update("\n".join(f"• {e}" for e in errs))
            if not errs and (nxt := self.next_screen()) is not None:
                self.app.push_screen(nxt)

    def action_back(self) -> None:
        if len(self.app.screen_stack) > 2:
            self.app.pop_screen()


# --------------------------------------------------------------------------- screens


class WelcomeScreen(WizardScreen):
    HEADING = "Welcome to emergence"

    def body(self) -> ComposeResult:
        yield Static(
            "This installs Gentoo Linux with:\n\n"
            "  • btrfs with snapper snapshots you can boot from the menu\n"
            "  • optional full-disk encryption (LUKS2)\n"
            "  • binary packages from the official Gentoo binhost (no long compiles)\n"
            "  • KDE Plasma, GNOME, or no desktop\n\n"
            "The selected disk will be [b]completely erased[/b]. You can review every step "
            "before anything is changed.\n\n"
            "An internet connection is required. Wired networks connect automatically; for "
            "Wi-Fi, press Ctrl+Q, run [b]nmtui[/b], then run [b]emergence[/b] again.",
        )

    def on_mount(self) -> None:
        self.query_one("#back", Button).display = False

    def next_screen(self) -> Screen:
        return DiskScreen()


class DiskScreen(WizardScreen):
    HEADING = "Disk"
    SECTION = "disk"

    def body(self) -> ComposeResult:
        yield Label("Install to (this disk will be erased):")
        yield OptionList(id="disks")
        yield Horizontal(Switch(value=self.wiz.cfg.disk.encrypt, id="encrypt"),
                         Label("Encrypt the disk (recommended)"), classes="switch-row")
        yield Input(placeholder="Encryption passphrase (at least 8 characters)", password=True, id="pass1")
        yield Input(placeholder="Repeat the passphrase", password=True, id="pass2")
        yield Label("Swapfile size in GiB (0 = zram only; set ≈ RAM size to allow hibernation):")
        yield Input(str(self.wiz.cfg.disk.swapfile_gib), id="swap", type="integer")

    def on_mount(self) -> None:
        ol = self.query_one("#disks", OptionList)
        try:
            self._disks = self.wiz.disks()
        except Exception as e:  # lsblk missing, etc.
            self._disks = []
            self.query_one("#errors", Static).update(f"• could not list disks: {e}")
        for d in self._disks:
            ol.add_option(Option(d.label(), id=d.path))
        if not self._disks:
            ol.add_option(Option("No suitable disk found (need ≥ 20 GiB)", disabled=True))
        elif self.wiz.cfg.disk.device in [d.path for d in self._disks]:
            ol.highlighted = [d.path for d in self._disks].index(self.wiz.cfg.disk.device)
        else:
            ol.highlighted = 0
        self._toggle_pass(self.wiz.cfg.disk.encrypt)

    def on_switch_changed(self, event: Switch.Changed) -> None:
        self._toggle_pass(event.value)

    def _toggle_pass(self, on: bool) -> None:
        for id_ in ("#pass1", "#pass2"):
            self.query_one(id_, Input).display = on

    def save(self) -> list[str]:
        d = self.wiz.cfg.disk
        ol = self.query_one("#disks", OptionList)
        errs = []
        if not self._disks or ol.highlighted is None:
            errs.append("select a disk")
        else:
            d.device = self._disks[ol.highlighted].path
        d.encrypt = self.query_one("#encrypt", Switch).value
        if d.encrypt:
            p1, p2 = self.query_one("#pass1", Input).value, self.query_one("#pass2", Input).value
            if len(p1) < 8:
                errs.append("the encryption passphrase must be at least 8 characters")
            elif p1 != p2:
                errs.append("the passphrases do not match")
            else:
                self.wiz.secrets.luks_passphrase = p1
        else:
            self.wiz.secrets.luks_passphrase = None
        try:
            d.swapfile_gib = int(self.query_one("#swap", Input).value or 0)
        except ValueError:
            errs.append("swapfile size must be a whole number")
        return errs + self.section_errors()

    def next_screen(self) -> Screen:
        return DesktopScreen()


DESKTOP_CHOICES = [
    (C.Desktop.KDE, "KDE Plasma", "Plasma desktop, SDDM, Konsole, Dolphin, Kate, Firefox"),
    (C.Desktop.GNOME, "GNOME", "GNOME desktop and core apps, GDM, Firefox"),
    (C.Desktop.NONE, "No desktop", "Minimal console system with NetworkManager (servers, DIY)"),
]


class DesktopScreen(WizardScreen):
    HEADING = "Desktop"

    def body(self) -> ComposeResult:
        with RadioSet(id="desktop"):
            for value, name, blurb in DESKTOP_CHOICES:
                yield RadioButton(f"{name}  —  {blurb}", value=value == self.wiz.cfg.desktop)

    def save(self) -> list[str]:
        idx = self.query_one("#desktop", RadioSet).pressed_index
        if idx < 0:
            return ["choose a desktop"]
        self.wiz.cfg.desktop = DESKTOP_CHOICES[idx][0]
        return []

    def next_screen(self) -> Screen:
        return SystemScreen()


class SystemScreen(WizardScreen):
    HEADING = "System"
    SECTION = "system"

    def body(self) -> ComposeResult:
        s = self.wiz.cfg.system
        zones = sorted(zoneinfo.available_timezones())
        yield Label("Hostname:")
        yield Input(s.hostname, id="hostname")
        yield Label("Timezone (e.g. Europe/Berlin, America/New_York):")
        yield Input(s.timezone, id="timezone", suggester=SuggestFromList(zones, case_sensitive=False))
        yield Label("Locale:")
        yield Input(s.locale, id="locale")
        yield Label("Console keymap (e.g. us, de, fr, uk):")
        yield Input(s.keymap, id="keymap")
        yield Label("Desktop keyboard layout (e.g. us, de, fr, gb):")
        yield Input(s.xkb_layout, id="xkb")

    def save(self) -> list[str]:
        s = self.wiz.cfg.system
        s.hostname = self.query_one("#hostname", Input).value.strip()
        s.timezone = self.query_one("#timezone", Input).value.strip()
        s.locale = self.query_one("#locale", Input).value.strip()
        s.keymap = self.query_one("#keymap", Input).value.strip()
        s.xkb_layout = self.query_one("#xkb", Input).value.strip()
        errs = self.section_errors()
        if s.timezone not in zoneinfo.available_timezones():
            errs.append(f"system.timezone: unknown timezone {s.timezone!r}")
        return errs

    def next_screen(self) -> Screen:
        return HardwareScreen()


class HardwareScreen(WizardScreen):
    """Detected hardware, the build settings it leads to, and optional hardware support."""

    HEADING = "Hardware and build settings"
    SECTION = "tuning"

    def _resolve(self) -> TU.Resolved:
        cfg, machine = self.wiz.cfg, self.wiz.host
        return TU.resolve(cfg, machine, P.binhost_variant(cfg.portage.binhost, machine))

    def body(self) -> ComposeResult:
        cfg, machine = self.wiz.cfg, self.wiz.host
        r = self._resolve()
        yield Static(f"Detected: {machine.summary()}\n", id="detected")
        yield Static(
            f"Binary packages: {r.binhost} binhost.  Local builds: -march={r.march} -O2 -pipe, "
            f"MAKEOPTS -j{r.jobs}.\n"
            "[dim]Compiler flags only affect packages compiled on this machine, so optimizing "
            "for your CPU is free.[/dim]",
            id="build",
        )
        if r.cpu_flags_extra:
            yield Label("CPU features (CPU_FLAGS_X86):")
            with RadioSet(id="cpuflags"):
                yield RadioButton("Match the binary packages (recommended: nothing extra to compile)",
                                  value=cfg.tuning.cpu_flags is C.CpuFlags.AUTO)
                yield RadioButton("Use every feature of this CPU (some libraries compile locally)",
                                  value=cfg.tuning.cpu_flags is C.CpuFlags.NATIVE)
            yield Static(f"Extra features: {' '.join(r.cpu_flags_extra)}. With these, "
                         f"{TU.NATIVE_FLAG_COST} compile locally on every update.", classes="hint")
        yield Label("Hardware support:")
        self._shown = [f for f in r.features if f.applicable or f.key == "printing"]
        for f in self._shown:
            yield Checkbox(f.label, value=f.enabled, id=f"feat-{f.key}")
            yield Static(f.reason + (f"; {f.cost}" if f.cost else ""), classes="hint")
        yield Label("Languages for translations and spell checking (L10N, empty = English only):")
        yield Input(" ".join(r.l10n), id="l10n")
        if r.video_cards:
            yield Static(f"Extra graphics drivers: VIDEO_CARDS += {' '.join(r.video_cards)} "
                         "[dim](mesa is compiled locally)[/dim]")

    def save(self) -> list[str]:
        t = self.wiz.cfg.tuning
        radios = self.query("#cpuflags")
        if radios:
            idx = radios.first(RadioSet).pressed_index
            t.cpu_flags = C.CpuFlags.NATIVE if idx == 1 else C.CpuFlags.AUTO
        for f in self._shown:
            on = self.query_one(f"#feat-{f.key}", Checkbox).value
            setattr(t, f.key, C.Toggle.YES if on else C.Toggle.NO)
        l10n = self.query_one("#l10n", Input).value.strip()
        auto = " ".join(TU.l10n_for_locale(self.wiz.cfg.system.locale))
        t.l10n = "auto" if l10n == auto else l10n
        return self.section_errors()

    def next_screen(self) -> Screen:
        return UserScreen()


class UserScreen(WizardScreen):
    HEADING = "Your account"
    SECTION = "user"

    def body(self) -> ComposeResult:
        u = self.wiz.cfg.user
        yield Static("You get sudo through the wheel group. The root account is locked.")
        yield Label("Full name (optional):")
        yield Input(u.full_name, id="fullname")
        yield Label("Username:")
        yield Input(u.username, id="username")
        yield Input(placeholder="Password", password=True, id="pw1")
        yield Input(placeholder="Repeat password", password=True, id="pw2")

    def save(self) -> list[str]:
        u = self.wiz.cfg.user
        u.full_name = self.query_one("#fullname", Input).value.strip()
        u.username = self.query_one("#username", Input).value.strip()
        p1, p2 = self.query_one("#pw1", Input).value, self.query_one("#pw2", Input).value
        errs = self.section_errors()
        if not p1:
            errs.append("enter a password")
        elif p1 != p2:
            errs.append("the passwords do not match")
        else:
            self.wiz.secrets.user_password = p1
        return errs

    def next_screen(self) -> Screen:
        return ReviewScreen()


class ReviewScreen(WizardScreen):
    HEADING = "Review"
    NEXT_LABEL = "Install"

    def body(self) -> ComposeResult:
        cfg = self.wiz.cfg
        plan = build_plan(cfg, self.wiz.host)
        disk_name = cfg.disk.device.rsplit("/", 1)[-1]
        desktop_name = next(n for v, n, _ in DESKTOP_CHOICES if v is cfg.desktop)
        tun = TU.resolve(cfg, self.wiz.host, P.binhost_variant(cfg.portage.binhost, self.wiz.host))
        hardware = ", ".join(f.label.split(" (")[0] for f in tun.enabled() if f.key != "wifi")
        swap = "zram" + (f" + {cfg.disk.swapfile_gib} GiB swapfile" if cfg.disk.swapfile_gib else "")
        summary = (
            f"Disk        {cfg.disk.device}  ([b]will be erased[/b])\n"
            f"Encryption  {'LUKS2 (argon2id)' if cfg.disk.encrypt else 'none'}\n"
            f"Swap        {swap}\n"
            f"Desktop     {desktop_name}\n"
            f"Hostname    {cfg.system.hostname}\n"
            f"Timezone    {cfg.system.timezone}\n"
            f"Locale      {cfg.system.locale}   keymap {cfg.system.keymap}\n"
            f"User        {cfg.user.username} (sudo)\n"
            f"Builds      binhost {tun.binhost}, -march={tun.march}, CPU_FLAGS_X86 "
            f"{'native' if cfg.tuning.cpu_flags is C.CpuFlags.NATIVE else 'matching the binhost'}\n"
            f"Hardware    {hardware or 'nothing extra'}\n"
        )
        yield Static(summary, id="summary")
        yield Label("Steps:")
        yield Static("\n".join(f"{i:2}. {s.title}" for i, s in enumerate(plan.steps, 1)), id="steps")
        yield Label(f"Type [b]{disk_name}[/b] to confirm erasing {cfg.disk.device}:")
        yield Input(id="confirm")

    def save(self) -> list[str]:
        disk_name = self.wiz.cfg.disk.device.rsplit("/", 1)[-1]
        if self.query_one("#confirm", Input).value.strip() != disk_name:
            return [f"type {disk_name} to confirm"]
        return C.validate(self.wiz.cfg, self.wiz.secrets)

    def next_screen(self) -> Screen:
        return InstallScreen()


class InstallScreen(Screen):
    BINDINGS = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("Installing…", id="status", classes="heading")
        yield ProgressBar(id="progress", show_eta=False)
        yield RichLog(id="log", highlight=False, markup=False, wrap=True, max_lines=5000)
        with Horizontal(id="nav"):
            yield Button("Reboot", id="reboot", variant="primary", disabled=True)
            yield Button("Quit", id="quit", disabled=True)
        yield Footer()

    def on_mount(self) -> None:
        app: EmergenceApp = self.app  # type: ignore[assignment]
        self.query_one("#progress", ProgressBar).update(total=len(build_plan(app.cfg, app.host).steps))
        self.install()

    @work(thread=True, exclusive=True)
    def install(self) -> None:
        app: EmergenceApp = self.app  # type: ignore[assignment]
        plan = build_plan(app.cfg, app.host)
        ex = Executor(
            plan,
            plan_secrets(app.cfg, app.secrets),
            dry_run=app.demo,
            require_live=not app.demo,
            listener=lambda e: app.call_from_thread(self.show_install_event, e),
        )
        try:
            ex.run()
        except Exception as e:  # also reported via the "error" event
            app.call_from_thread(self.finished, False, str(e))
        else:
            app.call_from_thread(self.finished, True, "")

    def show_install_event(self, e: Event) -> None:
        log = self.query_one("#log", RichLog)
        if e.kind == "step":
            self.query_one("#status", Static).update(f"[{e.step_index}/{e.step_count}] {e.text}")
            self.query_one("#progress", ProgressBar).update(progress=e.step_index - 1)
            log.write(f"==> {e.text}")
        elif e.kind == "output":
            log.write(e.text)

    def finished(self, ok: bool, error: str) -> None:
        status = self.query_one("#status", Static)
        if ok:
            self.query_one("#progress", ProgressBar).update(progress=self.query_one(ProgressBar).total)
            note = (" Then copy /root/luks-header-backup.img off this disk (see the log)."
                    if self.app.cfg.disk.encrypt else "")
            status.update("Installation complete. Remove the install medium and reboot." + note)
            self.query_one("#reboot", Button).disabled = False
        else:
            # The error can span several lines (preflight lists every problem): show it all in the log.
            first = error.splitlines()[0].rstrip(":") if error else "unknown error"
            status.update(f"Installation failed: {first}. Details below; "
                          "full log: /var/log/emergence/install.log")
            log = self.query_one("#log", RichLog)
            log.write(Text("!!! " + (error or "unknown error"), style="bold red"))
        self.query_one("#quit", Button).disabled = False

    def on_button_pressed(self, event: Button.Pressed) -> None:
        app: EmergenceApp = self.app  # type: ignore[assignment]
        if event.button.id == "reboot" and not app.demo:
            subprocess.run(["systemctl", "reboot"])
        app.exit()
