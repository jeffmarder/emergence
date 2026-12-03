"""One editor per menu entry. Each edits part of the shared InstallConfig and reuses
config.validate() for its section, so the TUI and unattended installs enforce the same rules.

An editor also describes its section for the menu: summary() is the short value shown next to
the entry, preview() the text in the right-hand pane while the entry is highlighted.
"""

from __future__ import annotations

import copy
import math
import re
import zoneinfo
from pathlib import Path
from typing import TYPE_CHECKING

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import Input, Label, Static

from .. import config as C
from .. import packages as P
from .. import tuning as TU
from .widgets import Choice, ChoiceList, Field, Picker, muted

if TYPE_CHECKING:
    from .app import EmergenceApp


def esc(text: object) -> str:
    """Escape text for Content markup."""
    return Content(str(text)).markup


def section_errors(cfg: C.InstallConfig, *prefixes: str) -> list[str]:
    return [e for e in C.validate(cfg) if e.startswith(prefixes)]


def humanize(error: str) -> str:
    """'user.username: must ...' -> 'Username: must ...'"""
    field, sep, msg = error.partition(": ")
    if not sep or "." not in field:
        return error
    return f"{field.rsplit('.', 1)[1].replace('_', ' ').capitalize()}: {msg}"


def resolve(app: EmergenceApp) -> TU.Resolved:
    cfg = app.cfg
    return TU.resolve(cfg, app.host, P.binhost_variant(cfg.portage.binhost, app.host))


class Editor(Vertical):
    """Base class. Picker editors save as soon as a value is picked; forms save on Enter in
    their last field or Ctrl+S."""

    KEY = ""
    LABEL = ""
    PICKER = False
    KEYS = "tab next field · enter save · esc cancel"

    BINDINGS = [
        Binding("escape", "cancel", "cancel", show=False),
        Binding("ctrl+s", "submit", "save", show=False),
    ]

    class Done(Message):
        def __init__(self, saved: bool):
            super().__init__()
            self.saved = saved

    def __init__(self, app: EmergenceApp):
        super().__init__(id=f"edit-{self.KEY}", classes="editor")
        self.wiz = app
        # save() writes into the config before validating it; Esc restores this copy.
        self._before = copy.deepcopy((app.cfg, app.secrets))

    # --- describing the section (class level: no editor is open)

    @classmethod
    def summary(cls, app: EmergenceApp) -> tuple[str, bool]:
        """Short value for the menu, and whether the section is complete."""
        return "", True

    @classmethod
    def preview(cls, app: EmergenceApp) -> str:
        """Markup for the right-hand pane while the menu entry is highlighted."""
        return ""

    # --- editing

    def compose(self) -> ComposeResult:
        yield from self.body()
        yield Static("", classes="errors")

    def body(self) -> ComposeResult:
        yield from ()

    def save(self) -> list[str]:
        """Copy widget values into the config; return problems (empty = saved)."""
        return []

    def focus_first(self) -> None:
        if pickers := self.query(Picker):
            pickers.first().focus_input()
        elif first := next((w for w in self.query("Input, OptionList") if w.focusable), None):
            first.focus()

    def action_submit(self) -> None:
        errs = self.save()
        self.query_one(".errors", Static).update(
            Content.from_markup("\n".join(f"[ansi_bright_red]• {esc(humanize(e))}[/]" for e in errs)))
        if not errs:
            self.post_message(self.Done(True))

    def restore(self) -> None:
        """Undo whatever a failed save() left in the config."""
        self.wiz.cfg, self.wiz.secrets = self._before

    def action_cancel(self) -> None:
        self.restore()
        self.post_message(self.Done(False))

    @on(Picker.Picked)
    def _picked(self, event: Picker.Picked) -> None:
        if self.PICKER:
            self.pick(event.value)
            self.action_submit()

    def pick(self, value: str) -> None:
        pass

    @on(Input.Submitted)
    def _input_submitted(self, event: Input.Submitted) -> None:
        if "filter" in event.input.classes:
            return
        inputs = [i for i in self.query(Input) if i.display and "filter" not in i.classes]
        if event.input is inputs[-1]:
            self.action_submit()
        else:
            self.screen.focus_next()


# --------------------------------------------------------------------------- disk


class DiskEditor(Editor):
    KEY, LABEL, PICKER = "disk", "Disk", True
    KEYS = "↑↓ choose · enter select · esc cancel"

    @classmethod
    def summary(cls, app):
        d = app.cfg.disk.device
        disk = next((x for x in app.cached_disks() if x.path == d), None)
        if not d:
            return "not selected", False
        return (f"{disk.name} · {disk.size_human}" if disk else d), True

    @classmethod
    def preview(cls, app):
        d = app.cfg.disk.device
        disk = next((x for x in app.cached_disks() if x.path == d), None)
        current = (f"[b]{esc(d)}[/b]  {esc(disk.model or 'unknown model')}, {esc(disk.size_human)}"
                   if disk else "[ansi_yellow]no disk selected[/]")
        return (f"Install to   {current}\n\n"
                "[b]The whole disk is erased.[/b] It gets a 1 GiB EFI system partition and btrfs "
                "on the rest (inside LUKS2 when encrypted), with hourly snapper snapshots of /home "
                "for getting back deleted or changed files.\n\n"
                "Dual boot and installing next to another system are not supported.")

    def body(self):
        disks = self.wiz.cached_disks(refresh=True)
        yield Label("Install to (this disk will be erased):", classes="section")
        if not disks:
            yield Static(Content.from_markup(
                "[ansi_yellow]No suitable disk found.[/] The installer needs a disk of at least "
                "20 GiB that is not the live medium."))
            return
        w_name = max(len(d.name) for d in disks)
        w_size = max(len(d.size_human) for d in disks)
        choices = []
        for d in disks:
            extra = " ".join(x for x in (d.transport, "removable" if d.removable else "") if x)
            choices.append((d.path, f"[b]{esc(d.name.ljust(w_name))}[/b]  {esc(d.size_human.rjust(w_size))}"
                                    f"  {esc(d.model or 'unknown model')}  {esc(extra)}"))
        yield Picker(choices, self.wiz.cfg.disk.device, id="disks")

    def pick(self, value):
        self.wiz.cfg.disk.device = value

    def save(self):
        return section_errors(self.wiz.cfg, "disk.device")


# --------------------------------------------------------------------------- encryption


class EncryptionEditor(Editor):
    KEY, LABEL = "encryption", "Encryption"
    KEYS = "space choose · tab next field · enter save · esc cancel"

    @classmethod
    def summary(cls, app):
        if not app.cfg.disk.encrypt:
            return "off", True
        if not app.secrets.luks_passphrase:
            return ("retype: keyboard changed" if app.retype_secrets else "passphrase needed"), False
        return "LUKS2", True

    @classmethod
    def preview(cls, app):
        state = ("[b]on[/b] (LUKS2, argon2id)" if app.cfg.disk.encrypt else "[b]off[/b]")
        return (f"Encryption   {state}\n\n"
                "Full-disk encryption protects your data if the computer is lost or stolen. You type "
                "the passphrase at every boot, with the console keymap chosen under Keyboard.\n\n"
                "A backup of the LUKS header is left in /root/luks-header-backup.img: copy it off "
                "the machine after installing.")

    def body(self):
        on = self.wiz.cfg.disk.encrypt
        pw = self.wiz.secrets.luks_passphrase or ""
        yield ChoiceList([Choice("yes", "Encrypt the disk (recommended)", on=on),
                          Choice("no", "Don't encrypt", on=not on)], radio=True, id="encrypt")
        yield Field("Passphrase", pw, id="pass1", password=True, placeholder="at least 8 characters")
        yield Field("Repeat", pw, id="pass2", password=True)

    def on_mount(self):
        self._toggle(self.wiz.cfg.disk.encrypt)

    @on(ChoiceList.Changed, "#encrypt")
    def _changed(self, event):
        self._toggle(event.choice_list.selected() == "yes")

    def _toggle(self, on: bool):
        for id_ in ("#pass1-field", "#pass2-field"):
            self.query_one(id_).display = on

    def save(self):
        encrypt = self.query_one("#encrypt", ChoiceList).selected() == "yes"
        if not encrypt:
            self.wiz.cfg.disk.encrypt = False
            self.wiz.secrets.luks_passphrase = None
            return []
        p1, p2 = self.query_one("#pass1", Input).value, self.query_one("#pass2", Input).value
        if len(p1) < 8:
            return ["the encryption passphrase must be at least 8 characters"]
        if p1 != p2:
            return ["the passphrases do not match"]
        self.wiz.cfg.disk.encrypt = True
        self.wiz.secrets.luks_passphrase = p1
        return []


# --------------------------------------------------------------------------- swap


class SwapEditor(Editor):
    KEY, LABEL, PICKER = "swap", "Swap", True
    KEYS = "↑↓ choose · enter select · esc cancel"

    @classmethod
    def summary(cls, app):
        n = app.cfg.disk.swapfile_gib
        return (f"zram + {n} GiB file" if n else "zram"), True

    @classmethod
    def preview(cls, app):
        return (f"Swap   [b]{esc(cls.summary(app)[0])}[/b]\n\n"
                "zram (compressed swap in RAM) is always on, and is all most systems need. "
                "A swapfile on disk is only needed to hibernate; it should be about the size "
                "of your RAM.")

    def body(self):
        ram = min(256, math.ceil(self.wiz.host.mem_bytes / 1024**3))
        sizes = {0: "zram only (recommended)",
                 ram: f"zram + {ram} GiB swapfile (the size of your RAM: allows hibernation)"}
        current = self.wiz.cfg.disk.swapfile_gib
        sizes.setdefault(current, f"zram + {current} GiB swapfile")
        yield Picker([(str(n), esc(text)) for n, text in sizes.items()], str(current), id="swap")

    def pick(self, value):
        self.wiz.cfg.disk.swapfile_gib = int(value)

    def save(self):
        return section_errors(self.wiz.cfg, "disk.swapfile")


# --------------------------------------------------------------------------- desktop


DESKTOP_CHOICES = [
    (C.Desktop.KDE, "KDE Plasma", "Plasma desktop, SDDM, Konsole, Dolphin, Kate, Firefox"),
    (C.Desktop.GNOME, "GNOME", "GNOME desktop and core apps, GDM, Firefox"),
    (C.Desktop.NONE, "No desktop", "Minimal console system with NetworkManager (servers, DIY)"),
]


def desktop_name(desktop: C.Desktop) -> str:
    return next(n for v, n, _ in DESKTOP_CHOICES if v is desktop)


class DesktopEditor(Editor):
    KEY, LABEL, PICKER = "desktop", "Desktop", True
    KEYS = "↑↓ choose · enter select · esc cancel"

    @classmethod
    def summary(cls, app):
        return desktop_name(app.cfg.desktop), True

    @classmethod
    def preview(cls, app):
        blurb = next(b for v, _, b in DESKTOP_CHOICES if v is app.cfg.desktop)
        return (f"Desktop   [b]{esc(desktop_name(app.cfg.desktop))}[/b]\n{muted(blurb)}\n\n"
                "Desktops come from the official Gentoo binary packages, so nothing big is "
                "compiled. The hardware support offered under Hardware depends on this choice.")

    def body(self):
        choices = [(v.value, f"[b]{esc(name)}[/b]\n  {muted(blurb)}") for v, name, blurb in DESKTOP_CHOICES]
        yield Picker(choices, self.wiz.cfg.desktop.value, id="desktop")

    def pick(self, value):
        self.wiz.cfg.desktop = C.Desktop(value)


# --------------------------------------------------------------------------- hardware and builds


class HardwareEditor(Editor):
    KEY, LABEL = "hardware", "Hardware"
    KEYS = "space toggle · tab next · enter or ctrl+s save · esc cancel"

    @classmethod
    def summary(cls, app):
        try:
            r = resolve(app)
        except TU.TuningError:
            return "check settings", False
        n = len([f for f in r.enabled() if f.group == TU.HARDWARE])
        return f"{r.binhost} · {n} extra{'s' if n != 1 else ''}", True

    @classmethod
    def preview(cls, app):
        try:
            r = resolve(app)
        except TU.TuningError as e:
            return f"[ansi_bright_red]{esc(e)}[/]"
        enabled = [f.label for f in r.enabled() if f.group == TU.HARDWARE]
        native = app.cfg.tuning.cpu_flags is C.CpuFlags.NATIVE
        return (f"Detected   {esc(app.host.summary())}\n\n"
                f"Packages   binary packages from the {esc(r.binhost)} binhost\n"
                f"Compiling  -march={esc(r.march)} -O2 -pipe, MAKEOPTS -j{r.jobs}\n"
                f"CPU flags  {'every feature of this CPU' if native else 'matching the binary packages'}\n"
                f"L10N       {esc(' '.join(r.l10n) or 'none (English)')}\n\n"
                "Hardware support:\n" + "".join(f"  • {esc(x)}\n" for x in enabled))

    def body(self):
        r = resolve(self.wiz)
        cfg = self.wiz.cfg
        with VerticalScroll():
            if r.cpu_flags_extra:
                yield Label("CPU features (CPU_FLAGS_X86):", classes="section")
                native = cfg.tuning.cpu_flags is C.CpuFlags.NATIVE
                yield ChoiceList([
                    Choice("auto", "Match the binary packages (recommended: nothing extra to compile)",
                           on=not native),
                    Choice("native", "Use every feature of this CPU",
                           hint=f"adds {' '.join(r.cpu_flags_extra)}; {TU.NATIVE_FLAG_COST} then "
                                "compile locally on every update", on=native),
                ], radio=True, id="cpuflags")
            yield Label("Hardware support:", classes="section")
            self._shown = [f for f in r.features
                           if f.group == TU.HARDWARE and (f.applicable or f.key == "printing")]
            yield ChoiceList([Choice(f.key, f.label, f.reason + (f"; {f.cost}" if f.cost else ""), f.enabled)
                              for f in self._shown], id="features")
            if r.video_cards:
                yield Static(Content.from_markup(
                    f"Extra graphics drivers: VIDEO_CARDS += {esc(' '.join(r.video_cards))} "
                    + muted("(mesa is compiled locally)")), classes="note")
            yield Label("Translations and spell checking (L10N):", classes="section")
            yield Field("Languages", " ".join(r.l10n), id="l10n", placeholder="empty = English only")

    def save(self):
        t = self.wiz.cfg.tuning
        if radios := self.query("#cpuflags"):
            native = radios.first(ChoiceList).selected() == "native"
            t.cpu_flags = C.CpuFlags.NATIVE if native else C.CpuFlags.AUTO
        features = self.query_one("#features", ChoiceList)
        for f in self._shown:
            setattr(t, f.key, C.Toggle.YES if features.value(f.key) else C.Toggle.NO)
        l10n = self.query_one("#l10n", Input).value.strip()
        auto = " ".join(TU.l10n_for_locale(self.wiz.cfg.system.locale))
        t.l10n = "auto" if l10n == auto else l10n
        return section_errors(self.wiz.cfg, "tuning.")


class ExtrasEditor(Editor):
    """Setup of the installed software beyond the Handbook (tuning.setup_features)."""

    KEY, LABEL = "extras", "Extras"
    KEYS = "space toggle · enter or ctrl+s save · esc cancel"

    @classmethod
    def _features(cls, app) -> list[TU.Feature]:
        try:
            r = resolve(app)
        except TU.TuningError:
            return []
        # SSH has a section of its own (with the public key).
        return [f for f in r.features if f.group == TU.SETUP and f.key != "ssh"]

    @classmethod
    def summary(cls, app):
        on = [f for f in cls._features(app) if f.enabled]
        return f"{len(on)} on", True

    @classmethod
    def preview(cls, app):
        feats = cls._features(app)
        lines = []
        for f in feats:
            if not (f.applicable or f.enabled):
                continue
            mark = "[ansi_green]on[/] " if f.enabled else muted("off")
            cost = " · [ansi_yellow]compiles[/]" if f.cost and f.enabled else ""
            lines.append(f"  {mark} {esc(f.label)}{cost}")
        return ("Setup of the installed software beyond a stock install: on by default where it makes "
                "a desktop work, off where it's optional or compiles.\n\n" + "\n".join(lines)
                + "\n\n" + muted("How to undo each one later is in ~/gentoo-next-steps.md on the new "
                                   "system."))

    def body(self):
        self._shown = [f for f in self._features(self.wiz) if f.applicable or f.enabled]
        with VerticalScroll():
            yield Label("Set up on the new system:", classes="section")
            yield ChoiceList([Choice(f.key, f.label, f.reason + (f"; {f.cost}" if f.cost else ""), f.enabled)
                              for f in self._shown], id="extras")

    def save(self):
        extras = self.query_one("#extras", ChoiceList)
        for f in self._shown:
            setattr(self.wiz.cfg.setup, f.key, C.Toggle.YES if extras.value(f.key) else C.Toggle.NO)
        return section_errors(self.wiz.cfg, "setup.")


# --------------------------------------------------------------------------- network and SSH


class NetworkEditor(Editor):
    KEY, LABEL = "network", "Network"
    KEYS = "space choose · tab next field · enter save · esc cancel"

    @classmethod
    def summary(cls, app):
        n = app.cfg.network
        return (n.address if n.address else "automatic (DHCP)"), True

    @classmethod
    def preview(cls, app):
        n = app.cfg.network
        if n.address:
            state = (f"[b]static[/b] {esc(n.address)}" + (f", gateway {esc(n.gateway)}" if n.gateway else "")
                     + (f", DNS {esc(' '.join(n.dns))}" if n.dns else ""))
        else:
            state = "[b]automatic[/b] (DHCP)"
        return (f"Wired network   {state}\n\n"
                "NetworkManager configures the network. Wired connections use DHCP unless you give "
                "a static address here (servers, mostly). Wi-Fi is set up after installing, in the "
                "desktop or with nmtui.\n\n"
                + muted("A static address is saved as /etc/NetworkManager/system-connections/"
                        "wired-static.nmconnection; delete it to go back to DHCP."))

    def body(self):
        n = self.wiz.cfg.network
        yield ChoiceList([Choice("dhcp", "Automatic (DHCP, recommended)", on=not n.address),
                          Choice("static", "Static address", on=bool(n.address))], radio=True, id="mode")
        yield Field("Address", n.address, id="address", placeholder="192.168.1.20/24")
        yield Field("Gateway", n.gateway, id="gateway", placeholder="192.168.1.1")
        yield Field("DNS", " ".join(n.dns), id="dns", placeholder="e.g. 192.168.1.1 9.9.9.9")

    def on_mount(self):
        self._toggle(bool(self.wiz.cfg.network.address))

    @on(ChoiceList.Changed, "#mode")
    def _changed(self, event):
        self._toggle(event.choice_list.selected() == "static")

    def _toggle(self, static: bool):
        for id_ in ("#address-field", "#gateway-field", "#dns-field"):
            self.query_one(id_).display = static

    def save(self):
        n = self.wiz.cfg.network
        if self.query_one("#mode", ChoiceList).selected() == "dhcp":
            n.address, n.gateway, n.dns = "", "", []
            return []
        n.address = self.query_one("#address", Input).value.strip()
        n.gateway = self.query_one("#gateway", Input).value.strip()
        n.dns = self.query_one("#dns", Input).value.replace(",", " ").split()
        if not n.address:
            return ["network.address: enter an address such as 192.168.1.20/24"]
        return section_errors(self.wiz.cfg, "network.")


class SshEditor(Editor):
    KEY, LABEL = "ssh", "SSH"
    KEYS = "space choose · tab next field · enter save · esc cancel"

    @classmethod
    def summary(cls, app):
        if app.cfg.setup.ssh is not C.Toggle.YES:
            return "off", True
        n = len(app.cfg.user.ssh_keys)
        return (f"on · {n} key{'s' if n != 1 else ''}" if n else "on · password"), True

    @classmethod
    def preview(cls, app):
        on = app.cfg.setup.ssh is C.Toggle.YES
        keys = app.cfg.user.ssh_keys
        state = "[b]off[/b]" if not on else (
            f"[b]on[/b], {len(keys)} public key(s), no password logins" if keys
            else "[b]on[/b], password logins (no key given)")
        return (f"SSH server   {state}\n\n"
                "OpenSSH, so you can log in to this machine from others as your user. Root can't log "
                "in (its account is locked). With a public key, only that key works; without one, "
                "your password does, until you add a key to ~/.ssh/authorized_keys.\n\n"
                "Paste one public key here (the line from ~/.ssh/id_ed25519.pub). More keys can be "
                "listed in an answers file (user.ssh_keys). With the firewall on, port 22 is opened.")

    def body(self):
        on = self.wiz.cfg.setup.ssh is C.Toggle.YES
        keys = self.wiz.cfg.user.ssh_keys
        yield ChoiceList([Choice("no", "No SSH server", on=not on),
                          Choice("yes", "SSH server (OpenSSH)", on=on)], radio=True, id="ssh")
        yield Field("Public key", keys[0] if keys else "", id="sshkey",
                    placeholder="ssh-ed25519 AAAA... (optional)")

    def on_mount(self):
        self._toggle(self.wiz.cfg.setup.ssh is C.Toggle.YES)

    @on(ChoiceList.Changed, "#ssh")
    def _changed(self, event):
        self._toggle(event.choice_list.selected() == "yes")

    def _toggle(self, on: bool):
        self.query_one("#sshkey-field").display = on

    def save(self):
        cfg = self.wiz.cfg
        on = self.query_one("#ssh", ChoiceList).selected() == "yes"
        cfg.setup.ssh = C.Toggle.YES if on else C.Toggle.NO
        if on:
            key = self.query_one("#sshkey", Input).value.strip()
            cfg.user.ssh_keys = [key, *cfg.user.ssh_keys[1:]] if key else cfg.user.ssh_keys[1:]
        return section_errors(cfg, "user.ssh_keys")


# --------------------------------------------------------------------------- keyboard, language, time zone


KEYMAP_DIRS = [Path("/usr/share/keymaps/i386"), Path("/usr/share/kbd/keymaps/i386")]
FALLBACK_KEYMAPS = ["us", "uk", "de", "de-latin1", "de-latin1-nodeadkeys", "fr", "fr-latin1", "es",
                    "it", "pl", "ru", "se-lat6", "no", "dk", "fi", "br-abnt2", "dvorak", "colemak"]

# Console keymap -> X11 layout, where the names differ (otherwise the part before "-" is used).
XKB_ALIASES = {"uk": "gb", "sv": "se", "sg": "ch", "cf": "ca", "jp106": "jp", "et": "ee",
               "la": "latam", "slovene": "si", "croat": "hr", "trq": "tr", "trf": "tr",
               "dvorak": "us", "colemak": "us", "ko": "kr", "ua": "ua", "gr": "gr", "bg": "bg"}


def available_keymaps() -> list[str]:
    for base in KEYMAP_DIRS:
        if base.is_dir():
            names = {p.name.split(".map")[0] for p in base.rglob("*.map*") if "include" not in p.parts}
            return sorted((n for n in names if C.KEYMAP_RE.match(n)), key=str.casefold)
    return FALLBACK_KEYMAPS


def xkb_for_keymap(keymap: str) -> str:
    if "_CH" in keymap:
        return "ch"
    base = re.split(r"[-_.]", keymap, maxsplit=1)[0]
    return XKB_ALIASES.get(keymap, XKB_ALIASES.get(base, base))


FALLBACK_LOCALES = ["en_US.UTF-8", "en_GB.UTF-8", "de_DE.UTF-8", "fr_FR.UTF-8", "es_ES.UTF-8",
                    "it_IT.UTF-8", "pt_BR.UTF-8", "nl_NL.UTF-8", "pl_PL.UTF-8", "ru_RU.UTF-8",
                    "sv_SE.UTF-8", "ja_JP.UTF-8", "zh_CN.UTF-8"]


def available_locales() -> list[str]:
    try:
        lines = Path("/usr/share/i18n/SUPPORTED").read_text().splitlines()
    except OSError:
        return FALLBACK_LOCALES
    names = [ln.split()[0] for ln in lines if ln.split()[1:] == ["UTF-8"]]
    return sorted(n for n in names if C.LOCALE_RE.match(n)) or FALLBACK_LOCALES


class KeyboardEditor(Editor):
    KEY, LABEL = "keyboard", "Keyboard"
    KEYS = "type to filter · ↑↓ choose · tab desktop layout · enter save · esc cancel"

    @classmethod
    def summary(cls, app):
        s = app.cfg.system
        return (s.keymap if s.keymap == s.xkb_layout else f"{s.keymap} · desktop {s.xkb_layout}"), True

    @classmethod
    def preview(cls, app):
        s = app.cfg.system
        return (f"Console keymap   [b]{esc(s.keymap)}[/b]\nDesktop layout   [b]{esc(s.xkb_layout)}[/b]\n\n"
                "The console keymap is used on text consoles and at the encryption passphrase "
                "prompt during boot. The desktop layout is the X11/Wayland layout for KDE or GNOME.\n\n"
                "Choose it first: the installer switches to it right away, so the passphrase and "
                "password are typed the way they will be typed at boot. Changing it later asks "
                "for them again.")

    def body(self):
        s = self.wiz.cfg.system
        yield Picker([(k, esc(k)) for k in available_keymaps()], s.keymap, filter=True, id="keymap")
        yield Field("Desktop layout", s.xkb_layout, id="xkb")

    @on(Picker.Moved, "#keymap")
    def _moved(self, event: Picker.Moved):
        s = self.wiz.cfg.system
        xkb = s.xkb_layout if event.value == s.keymap else xkb_for_keymap(event.value)
        self.query_one("#xkb", Input).value = xkb

    @on(Picker.Picked, "#keymap")
    def _keymap_picked(self, event: Picker.Picked):
        self.action_submit()

    def save(self):
        s = self.wiz.cfg.system
        keymap = self.query_one("#keymap", Picker).highlighted_value()
        if keymap is None:
            return ["no keymap matches the filter"]
        old = s.keymap
        s.keymap = keymap
        s.xkb_layout = self.query_one("#xkb", Input).value.strip()
        if errs := section_errors(self.wiz.cfg, "system.keymap", "system.xkb_layout"):
            return errs
        if keymap != old:
            if err := self.wiz.load_keymap(keymap):
                return [err]
            # Typed with the old layout: the same keys give other characters at boot now.
            secrets = self.wiz.secrets
            if secrets.luks_passphrase or secrets.user_password:
                secrets.luks_passphrase = secrets.user_password = None
                self.wiz.retype_secrets = True
        return []


class LanguageEditor(Editor):
    KEY, LABEL, PICKER = "language", "Language", True
    KEYS = "type to filter · ↑↓ choose · enter select · esc cancel"

    @classmethod
    def summary(cls, app):
        return app.cfg.system.locale, True

    @classmethod
    def preview(cls, app):
        extra = app.cfg.system.extra_locales
        also = f"\nAlso          {esc(' '.join(extra))}" if extra else ""
        return (f"Locale   [b]{esc(app.cfg.system.locale)}[/b]{also}\n\n"
                "The system language and formats (LANG). Translations and spell checking for it "
                "are set under Hardware (L10N).\n\n"
                "Other languages people on this computer use can be added under \"Also\": they are "
                "generated too (locale.gen), so each user can pick them, without extra compiling.")

    def body(self):
        yield Picker([(x, esc(x)) for x in available_locales()], self.wiz.cfg.system.locale,
                     filter=True, id="locale")
        yield Field("Also", " ".join(self.wiz.cfg.system.extra_locales), id="extra-locales",
                    placeholder="optional, e.g. de_DE.UTF-8 fr_FR.UTF-8")

    def pick(self, value):
        self.wiz.cfg.system.locale = value

    def save(self):
        s = self.wiz.cfg.system
        s.extra_locales = [x for x in self.query_one("#extra-locales", Input).value.replace(",", " ").split()
                           if x != s.locale]
        return section_errors(self.wiz.cfg, "system.locale", "system.extra_locales")


class TimezoneEditor(Editor):
    KEY, LABEL, PICKER = "timezone", "Time zone", True
    KEYS = "type to filter · ↑↓ choose · enter select · esc cancel"

    @classmethod
    def summary(cls, app):
        return app.cfg.system.timezone, True

    @classmethod
    def preview(cls, app):
        return (f"Time zone   [b]{esc(app.cfg.system.timezone)}[/b]\n\n"
                "Type part of a city or region to find it, for example \"berlin\" or \"new_york\".")

    def body(self):
        zones = sorted(zoneinfo.available_timezones())
        yield Picker([(z, esc(z)) for z in zones], self.wiz.cfg.system.timezone, filter=True, id="timezone")

    def pick(self, value):
        self.wiz.cfg.system.timezone = value

    def save(self):
        return section_errors(self.wiz.cfg, "system.timezone")


# --------------------------------------------------------------------------- hostname, account


class HostnameEditor(Editor):
    KEY, LABEL = "hostname", "Hostname"
    KEYS = "enter save · esc cancel"

    @classmethod
    def summary(cls, app):
        return app.cfg.system.hostname, True

    @classmethod
    def preview(cls, app):
        return (f"Hostname   [b]{esc(app.cfg.system.hostname)}[/b]\n\n"
                "The name of this computer on the network: letters, digits and hyphens.")

    def body(self):
        yield Field("Hostname", self.wiz.cfg.system.hostname, id="hostname")

    def save(self):
        self.wiz.cfg.system.hostname = self.query_one("#hostname", Input).value.strip()
        return section_errors(self.wiz.cfg, "system.hostname")


class AccountEditor(Editor):
    KEY, LABEL = "account", "Account"

    @classmethod
    def summary(cls, app):
        u = app.cfg.user
        if not u.username:
            return "not set", False
        if not (u.password_hash or app.secrets.user_password):
            return ("retype: keyboard changed" if app.retype_secrets else "password needed"), False
        return u.username, True

    @classmethod
    def preview(cls, app):
        u = app.cfg.user
        who = (f"[b]{esc(u.username)}[/b]" + (f" ({esc(u.full_name)})" if u.full_name else "")
               if u.username else "[ansi_yellow]not set[/]")
        return (f"User   {who}\n\n"
                "Your everyday account. You get sudo through the wheel group; the root account "
                "is locked.")

    def body(self):
        u = self.wiz.cfg.user
        pw = self.wiz.secrets.user_password or ""
        yield Field("Full name", u.full_name, id="fullname", placeholder="optional")
        yield Field("Username", u.username, id="username")
        yield Field("Password", pw, id="pw1", password=True)
        yield Field("Repeat", pw, id="pw2", password=True)

    def save(self):
        u = self.wiz.cfg.user
        u.full_name = self.query_one("#fullname", Input).value.strip()
        u.username = self.query_one("#username", Input).value.strip()
        p1, p2 = self.query_one("#pw1", Input).value, self.query_one("#pw2", Input).value
        errs = section_errors(self.wiz.cfg, "user.")
        if not p1:
            errs.append("enter a password")
        elif p1 != p2:
            errs.append("the passwords do not match")
        else:
            self.wiz.secrets.user_password = p1
        return errs


# Menu order; None draws a separator after the previous entry. Keyboard comes first: the
# passphrase and password must be typed with the layout used at boot (see KeyboardEditor).
SECTIONS: list[type[Editor] | None] = [
    KeyboardEditor, None,
    DiskEditor, EncryptionEditor, SwapEditor, None,
    DesktopEditor, HardwareEditor, ExtrasEditor, None,
    LanguageEditor, TimezoneEditor, HostnameEditor, NetworkEditor, SshEditor, None,
    AccountEditor, None,
]
