"""The guided installer TUI (Textual).

One menu lists every setting with its current value; Enter edits the highlighted one in the
pane on the right. "Install" leads to a review of the plan, then the install itself.

The TUI is designed for the Linux console it runs on (see widgets.py): an ANSI theme, so the
16 console colors are used as they are, and only glyphs the console font has.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .. import config as C
from .. import hw
from .editors import SECTIONS, Editor, esc
from .widgets import muted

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

# ANSI colors only: on the Linux console, Textual's RGB themes are rounded to 16 colors and their
# subtle background shades all become black. Magenta is Gentoo purple when the live ISO's console
# palette is loaded (iso/overlay/etc/emergence/vtrgb).
THEME = Theme(
    name="emergence",
    ansi=True,
    dark=True,
    primary="ansi_magenta",
    secondary="ansi_cyan",
    accent="ansi_bright_magenta",
    warning="ansi_yellow",
    error="ansi_bright_red",
    success="ansi_green",
    foreground="ansi_default",
    background="ansi_default",
    surface="ansi_default",
    panel="ansi_default",
    boost="ansi_default",
    variables={
        "ansi-background": "ansi_black",  # referenced by Textual's built-in widget CSS
        "ansi-foreground": "ansi_white",
        "block-cursor-foreground": "ansi_bright_white",
        "block-cursor-background": "ansi_magenta",
        "block-cursor-text-style": "bold",
        "block-cursor-blurred-foreground": "ansi_bright_magenta",
        "block-cursor-blurred-background": "ansi_default",
        "block-cursor-blurred-text-style": "bold",
        "block-hover-background": "ansi_default",
        "border": "ansi_bright_magenta",
        "border-blurred": "ansi_bright_black",
        "input-cursor-background": "ansi_bright_white",
        "input-cursor-foreground": "ansi_black",
        "input-cursor-text-style": "none",
        "input-selection-background": "ansi_magenta",
        "input-selection-foreground": "ansi_bright_white",
        "scrollbar": "ansi_bright_black",
        "scrollbar-hover": "ansi_magenta",
        "scrollbar-active": "ansi_magenta",
        "scrollbar-background": "ansi_default",
        "scrollbar-background-hover": "ansi_default",
        "scrollbar-background-active": "ansi_default",
        "scrollbar-corner-color": "ansi_default",
    },
)


PRINTK = Path("/proc/sys/kernel/printk")
VT_RE = re.compile(r"/dev/tty\d+$")


def _ttyname() -> str:
    try:
        return os.ttyname(sys.stdout.fileno())
    except OSError:
        return ""


@contextmanager
def quiet_kernel_console(printk: Path = PRINTK, tty: str | None = None) -> Iterator[None]:
    """Keep routine kernel messages off the virtual console while the TUI draws on it.

    The kernel prints messages such as "BTRFS info (device dm-0): ..." straight onto the
    console. They scroll the screen under the TUI, which only redraws what it changed, so the
    display ends up garbled. Only critical messages (level < 3) still reach the console; all of
    them stay in dmesg and the journal. The previous level is restored afterwards.
    """
    if tty is None:
        tty = _ttyname()
    saved = None
    if VT_RE.match(tty):
        try:
            saved = printk.read_text().split()[0]
            printk.write_text("3\n")  # a single value sets only the console level
        except (OSError, IndexError):
            saved = None
    try:
        yield
    finally:
        if saved is not None:
            with suppress(OSError):
                printk.write_text(f"{saved}\n")


class EmergenceApp(App):
    TITLE = "emergence"
    CSS_PATH = "app.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [Binding("ctrl+q", "quit", "Quit", priority=True)]

    def __init__(self, demo: bool = False):
        super().__init__()
        self.demo = demo
        self.cfg = C.InstallConfig()
        self.secrets = C.Secrets()
        self.host = DEMO_HARDWARE if demo else hw.detect_hardware()
        self._disks: list[hw.Disk] | None = None
        # Running on a Linux virtual console (the live ISO's tty1), where loadkeys applies.
        self.on_console = not demo and bool(VT_RE.match(_ttyname()))
        # Set when a keymap change made earlier passphrases and passwords invalid.
        self.retype_secrets = False

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = THEME.name
        self.push_screen(MainScreen())

    def disks(self) -> list[hw.Disk]:
        return DEMO_DISKS if self.demo else hw.list_disks()

    def cached_disks(self, refresh: bool = False) -> list[hw.Disk]:
        """The disk list, read once (lsblk) and again whenever the disk editor opens."""
        if self._disks is None or refresh:
            try:
                self._disks = self.disks()
            except Exception:  # lsblk missing, etc.: the disk editor says no disk was found
                self._disks = []
        return self._disks

    def load_keymap(self, keymap: str) -> str | None:
        """Switch the console to the chosen keymap, so the encryption passphrase and the
        password are typed with the layout they are typed with at boot and at login.
        Returns an error message, or None."""
        if not self.on_console:
            return None
        try:
            r = subprocess.run(["loadkeys", keymap], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"could not switch the keyboard layout: {e}"
        if r.returncode != 0:
            return f"could not switch the keyboard layout: {(r.stderr or r.stdout).strip()}"
        return None

    def install_errors(self) -> list[str]:
        return C.validate(self.cfg, self.secrets)


class TitleBar(Horizontal):
    def __init__(self, subtitle: str = ""):
        super().__init__(id="titlebar")
        self.subtitle = subtitle

    def compose(self) -> ComposeResult:
        yield Static(Content.from_markup(f"[b]emergence[/b]  Gentoo installer{esc(self.subtitle)}"))
        if self.app.demo:  # type: ignore[attr-defined]
            yield Static("demo: nothing will be changed", id="demo")


# --------------------------------------------------------------------------- main menu


class MainScreen(Screen):
    """Menu on the left, the highlighted section (or its editor) on the right."""

    MENU_KEYS = "↑↓ move · enter change · ctrl+q quit"

    @property
    def wiz(self) -> EmergenceApp:
        return self.app  # type: ignore[return-value]

    def compose(self) -> ComposeResult:
        yield TitleBar()
        yield Static(Content.from_markup(
            "Installs Gentoo with btrfs snapshots, optional full-disk encryption and binary packages. "
            "Nothing is changed until you confirm on the review screen.\n"
            + muted("Needs internet: wired networks connect automatically. For Wi-Fi, press Ctrl+Q, "
                    "run nmtui, then run emergence again.")), id="intro")
        with Horizontal(id="main"):
            yield OptionList(id="menu")
            with Vertical(id="pane"):
                yield VerticalScroll(Static(id="preview"), id="preview-scroll")
        yield Static(id="keys")

    def on_mount(self) -> None:
        menu = self.query_one("#menu", OptionList)
        menu.border_title = "Settings"
        self.editor: Editor | None = None
        self._editors = {e.KEY: e for e in SECTIONS if e is not None}
        options: list[Option | None] = []
        for e in SECTIONS:
            options.append(None if e is None else Option(self._menu_prompt(e), id=e.KEY))
        options.append(Option(self._install_prompt(), id="install"))
        menu.add_options(options)
        menu.highlighted = 0
        menu.focus()
        self._keys(self.MENU_KEYS)

    # --- menu

    def _menu_prompt(self, e: type[Editor]) -> Content:
        value, ok = e.summary(self.wiz)
        value = esc(value) if ok else f"[ansi_yellow]{esc(value)}[/]"
        return Content.from_markup(f"{esc(e.LABEL.ljust(12))}{value}")

    def _install_prompt(self) -> Content:
        return Content.from_markup("[b]Install ►[/b]")

    def refresh_menu(self) -> None:
        menu = self.query_one("#menu", OptionList)
        for key, e in self._editors.items():
            menu.replace_option_prompt(key, self._menu_prompt(e))

    def _keys(self, text: str) -> None:
        self.query_one("#keys", Static).update(text)

    @on(OptionList.OptionHighlighted, "#menu")
    async def _menu_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.editor is not None:  # clicked another entry while editing: drop the edit
            self.editor.restore()
            await self.close_editor()
            self.refresh_menu()
        self.show_preview(event.option.id or "")

    @on(OptionList.OptionSelected, "#menu")
    async def _menu_selected(self, event: OptionList.OptionSelected) -> None:
        key = event.option.id or ""
        if key == "install":
            if self.wiz.install_errors():
                self.show_preview("install")
            else:
                from .install import ReviewScreen

                self.app.push_screen(ReviewScreen())
        else:
            await self.open_editor(key)

    # --- right-hand pane

    def show_preview(self, key: str) -> None:
        pane = self.query_one("#pane")
        if key == "install":
            pane.border_title = "Install"
            text = self._install_preview()
        else:
            e = self._editors[key]
            pane.border_title = e.LABEL
            text = e.preview(self.wiz)
        self.query_one("#preview", Static).update(Content.from_markup(text))

    def _install_preview(self) -> str:
        errs = self.wiz.install_errors()
        if not errs:
            return ("[ansi_green]Everything is set.[/]\n\n"
                    "Press Enter to review the install plan. Nothing is written to disk until you "
                    "confirm there.")
        return ("Still needed before installing:\n\n"
                + "\n".join(f"[ansi_yellow]•[/] {esc(_friendly(e))}" for e in errs))

    async def open_editor(self, key: str) -> None:
        await self.close_editor()
        editor = self._editors[key](self.wiz)
        self.editor = editor
        self.query_one("#preview-scroll").display = False
        await self.query_one("#pane").mount(editor)
        self.query_one("#pane").add_class("editing")
        editor.focus_first()
        self._keys(editor.KEYS)

    async def close_editor(self) -> None:
        if self.editor is not None:
            editor, self.editor = self.editor, None
            await editor.remove()
        self.query_one("#pane").remove_class("editing")
        self.query_one("#preview-scroll").display = True
        self._keys(self.MENU_KEYS)

    @on(Editor.Done)
    async def _editor_done(self, event: Editor.Done) -> None:
        event.stop()
        await self.close_editor()
        self.refresh_menu()
        menu = self.query_one("#menu", OptionList)
        self.show_preview(menu.get_option_at_index(menu.highlighted or 0).id or "")
        menu.focus()


def _friendly(error: str) -> str:
    """'user.username: must ...' -> 'Account: must ...' for the install checklist."""
    names = {"disk.device": "Disk", "disk.swapfile_gib": "Swap", "system.hostname": "Hostname",
             "system.timezone": "Time zone", "system.locale": "Language", "system.keymap": "Keyboard",
             "system.xkb_layout": "Keyboard", "system.extra_locales": "Language",
             "user.ssh_keys": "SSH", "user.": "Account", "tuning.": "Hardware", "setup.": "Extras",
             "network.": "Network"}
    field, _, msg = error.partition(": ")
    if field == "secrets":
        return ("Encryption: " if "encryption" in msg else "Account: ") + msg
    for prefix, name in names.items():
        if field.startswith(prefix):
            return f"{name}: {msg}"
    return error
