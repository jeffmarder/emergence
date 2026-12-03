"""Drive the TUI in demo mode (fake disks, dry-run install) with Textual's pilot."""

import io

from rich.console import Console
from textual.widgets import Input, OptionList, RichLog, Static

from emergence import config as C
from emergence.tui.app import EmergenceApp, MainScreen
from emergence.tui.editors import xkb_for_keymap
from emergence.tui.install import InstallScreen, ReviewScreen
from emergence.tui.widgets import ChoiceList, Picker


async def open_section(pilot, key):
    """Highlight a menu entry and press Enter on it."""
    menu = pilot.app.screen.query_one("#menu", OptionList)
    menu.focus()
    menu.highlighted = menu.get_option_index(key)
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()


async def type_(pilot, text):
    await pilot.press(*text)


def errors(app) -> str:
    return " ".join(str(w.render()) for w in app.screen.query(".errors").results(Static))


async def toggle(pilot, selector, key):
    """Toggle one entry of a ChoiceList with the space bar."""
    cl = pilot.app.screen.query_one(selector, ChoiceList)
    cl.focus()
    cl.highlighted = cl.get_option_index(key)
    await pilot.pause()
    await pilot.press("space")


async def test_full_walkthrough_demo():
    app = EmergenceApp(demo=True)
    async with app.run_test(size=(128, 40)) as pilot:
        assert isinstance(app.screen, MainScreen)

        # Keyboard first (it comes before any secret is typed): picking a keymap suggests the matching desktop layout
        await open_section(pilot, "keyboard")
        await type_(pilot, "uk")
        await pilot.pause()
        assert app.screen.query_one("#xkb", Input).value == "gb"
        await pilot.press("enter")
        await pilot.pause()

        # Disk: Enter picks the highlighted (first) disk
        await open_section(pilot, "disk")
        await pilot.press("enter")
        await pilot.pause()
        assert app.cfg.disk.device == "/dev/nvme0n1"

        # Encryption: mismatched passphrases are rejected
        await open_section(pilot, "encryption")
        await pilot.press("tab")
        await type_(pilot, "correct horse")
        await pilot.press("tab")
        await type_(pilot, "wrong horse")
        await pilot.press("enter")
        await pilot.pause()
        assert "do not match" in errors(app)
        app.screen.query_one("#pass2", Input).value = "correct horse"
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen.editor is None

        # Desktop: choose GNOME
        await open_section(pilot, "desktop")
        await pilot.press("down", "enter")
        await pilot.pause()

        # Time zone: filter, then pick
        await open_section(pilot, "timezone")
        await type_(pilot, "berlin")
        await pilot.press("enter")
        await pilot.pause()

        # Hostname
        await open_section(pilot, "hostname")
        app.screen.query_one("#hostname", Input).value = "box"
        await pilot.press("enter")
        await pilot.pause()

        # Hardware (demo laptop: Intel + NVIDIA RTX): recommendations are pre-checked
        await open_section(pilot, "hardware")
        features = app.screen.query_one("#features", ChoiceList)
        assert features.value("nvidia") and features.value("laptop")
        await toggle(pilot, "#features", "printing")
        await toggle(pilot, "#cpuflags", "native")
        app.screen.query_one("#l10n", Input).value = "de"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.screen.editor is None

        # Install is refused while the account is missing
        await open_section(pilot, "install")
        assert isinstance(app.screen, MainScreen)
        assert "Account" in str(app.screen.query_one("#preview", Static).render())

        # Account: bad username rejected
        await open_section(pilot, "account")
        await pilot.press("tab")
        await type_(pilot, "Bad Name")
        await pilot.press("tab")
        await type_(pilot, "pw")
        await pilot.press("tab")
        await type_(pilot, "pw")
        await pilot.press("enter")
        await pilot.pause()
        assert "Username" in errors(app)
        app.screen.query_one("#username", Input).value = "alice"
        await pilot.press("ctrl+s")
        await pilot.pause()

        # Review: must type the disk name
        await open_section(pilot, "install")
        assert isinstance(app.screen, ReviewScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert "type nvme0n1" in errors(app)
        await type_(pilot, "nvme0n1")
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, InstallScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.screen.done
        assert "complete" in str(app.screen.query_one("#status", Static).render())

    cfg = app.cfg
    assert cfg.disk.device == "/dev/nvme0n1" and cfg.disk.encrypt
    assert cfg.desktop is C.Desktop.GNOME
    assert cfg.system.timezone == "Europe/Berlin"
    assert (cfg.system.keymap, cfg.system.xkb_layout) == ("uk", "gb")
    assert cfg.system.hostname == "box"
    assert cfg.user.username == "alice"
    assert cfg.tuning.cpu_flags is C.CpuFlags.NATIVE
    assert cfg.tuning.printing is C.Toggle.NO and cfg.tuning.nvidia is C.Toggle.YES
    assert cfg.tuning.l10n == "de"
    assert app.secrets == C.Secrets(luks_passphrase="correct horse", user_password="pw")


async def test_extras_network_ssh_and_languages():
    app = EmergenceApp(demo=True)
    async with app.run_test(size=(128, 40)) as pilot:
        # Extras: desktop defaults are pre-checked; turn Flathub off and GURU on
        await open_section(pilot, "extras")
        extras = app.screen.query_one("#extras", ChoiceList)
        assert extras.value("flathub") and extras.value("firewall") and not extras.value("guru")
        await toggle(pilot, "#extras", "flathub")
        await toggle(pilot, "#extras", "guru")
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.screen.editor is None
        assert (app.cfg.setup.flathub, app.cfg.setup.guru) == (C.Toggle.NO, C.Toggle.YES)

        # Network: a gateway outside the subnet is refused, then a valid static address saves
        await open_section(pilot, "network")
        await toggle(pilot, "#mode", "static")
        app.screen.query_one("#address", Input).value = "192.168.1.20/24"
        app.screen.query_one("#gateway", Input).value = "10.0.0.1"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert "Gateway" in errors(app)
        app.screen.query_one("#gateway", Input).value = "192.168.1.1"
        app.screen.query_one("#dns", Input).value = "192.168.1.1, 9.9.9.9"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.screen.editor is None
        assert app.cfg.network == C.NetworkConfig("192.168.1.20/24", "192.168.1.1", ["192.168.1.1", "9.9.9.9"])

        # SSH: a private key pasted by mistake is refused
        await open_section(pilot, "ssh")
        await toggle(pilot, "#ssh", "yes")
        app.screen.query_one("#sshkey", Input).value = "-----BEGIN OPENSSH PRIVATE KEY-----"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert "Ssh keys" in errors(app)
        app.screen.query_one("#sshkey", Input).value = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE me@laptop"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.cfg.setup.ssh is C.Toggle.YES
        assert app.cfg.user.ssh_keys == ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE me@laptop"]

        # Language: extra locales next to the main one
        await open_section(pilot, "language")
        app.screen.query_one("#extra-locales", Input).value = "de_DE.UTF-8 en_US.UTF-8"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.cfg.system.extra_locales == ["de_DE.UTF-8"]  # the main locale isn't repeated

        # Back to DHCP clears the static settings
        await open_section(pilot, "network")
        await toggle(pilot, "#mode", "dhcp")
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.cfg.network == C.NetworkConfig()


async def test_escape_restores_config_after_failed_save():
    app = EmergenceApp(demo=True)
    async with app.run_test(size=(128, 40)) as pilot:
        await open_section(pilot, "hostname")
        app.screen.query_one("#hostname", Input).value = "not a hostname!"
        await pilot.press("enter")
        await pilot.pause()
        assert "Hostname" in errors(app)
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen.editor is None
        assert app.cfg.system.hostname == "gentoo"
        assert C.validate(app.cfg) == ["disk.device: no target disk selected",
                                       "user.username: must start with a letter or _, then a-z 0-9 _ - (max 32)"]


def test_xkb_for_keymap():
    assert xkb_for_keymap("us") == "us"
    assert xkb_for_keymap("uk") == "gb"
    assert xkb_for_keymap("de-latin1-nodeadkeys") == "de"
    assert xkb_for_keymap("fr_CH-latin1") == "ch"
    assert xkb_for_keymap("se-lat6") == "se"
    assert xkb_for_keymap("dvorak") == "us"


def test_picker_ranks_exact_then_prefix_then_substring():
    rank = Picker._rank
    assert rank("uk", "uk") == 0
    assert rank("Europe/Berlin", "berlin") == 0
    assert rank("America/New_York", "new") == 1
    assert rank("dvorak-uk", "uk") == 2
    assert rank("us", "uk") == 3


async def test_install_screen_follows_packages_and_build_logs(tmp_path, monkeypatch):
    """Recorded emerge output drives the "Now" panel, and a source build shows its build log."""
    from emergence import monitor
    from emergence.executor import Event

    monkeypatch.setattr(monitor, "TARGET", str(tmp_path))
    monkeypatch.setattr(InstallScreen, "install", lambda self: None)  # events come from the test
    build_log = tmp_path / "var/tmp/portage/media-libs/mesa-26.2.7/temp/build.log"
    build_log.parent.mkdir(parents=True)
    build_log.write_text("[812/1430] Compiling C++ object src/gallium/foo.cpp.o\n")

    app = EmergenceApp(demo=True)
    async with app.run_test(size=(128, 40)) as pilot:
        app.cfg.disk.device = "/dev/nvme0n1"
        app.cfg.user.username = "alice"
        await app.push_screen(InstallScreen())
        screen = app.screen

        def now() -> str:
            console = Console(width=120, record=True, file=io.StringIO())
            console.print(screen.query_one("#now", Static).content)
            return console.export_text()


        screen.show_install_event(Event("step", "Install kernel, firmware and 35 packages", 13, 17))
        for line in [">>> Jobs: 93 of 105 complete, 1 running      Load avg: 7.80",
                     ">>> Emerging (94 of 105) media-libs/mesa-26.2.7::gentoo"]:
            screen.show_install_event(Event("output", line))
        screen._tick()
        await pilot.pause()
        assert "93 of 105 · 1 compiled" in now()
        assert "media-libs/mesa-26.2.7" in now() and "compiling from source" in now()
        assert screen.showing_build and screen.query_one("#logs").border_title == "Build log: mesa-26.2.7"
        assert any("Compiling C++ object" in line.text for line in screen.query_one("#buildlog", RichLog).lines)
        # emerge's status lines are summarized under Now, not repeated in the log
        assert not any("Jobs:" in line.text for line in screen.query_one("#log", RichLog).lines)

        await pilot.press("b")
        assert not screen.showing_build
        await pilot.press("b")
        assert screen.showing_build

        screen.show_install_event(Event("output", ">>> Completed (94 of 105) media-libs/mesa-26.2.7::gentoo"))
        screen.show_install_event(Event("output", ">>> Emerging binary (95 of 105) kde-plasma/kwin-6.7.6::gentoo"))
        await pilot.pause()
        assert not screen.showing_build and "binary package" in now()

        # Nothing at all happening for a while: say it may be stuck
        screen.sample = monitor.Sample()
        screen.last_activity -= 600
        screen._render_now()
        assert "No activity for 10m" in now()


def test_quiet_kernel_console(tmp_path):
    from emergence.tui.app import quiet_kernel_console

    printk = tmp_path / "printk"
    printk.write_text("7\t4\t1\t7\n")
    with quiet_kernel_console(printk, tty="/dev/tty1"):
        assert printk.read_text() == "3\n"
    assert printk.read_text() == "7\n"  # the kernel keeps the other three values

    printk.write_text("7\t4\t1\t7\n")
    with quiet_kernel_console(printk, tty="/dev/pts/3"):  # a terminal emulator: leave it alone
        assert printk.read_text() == "7\t4\t1\t7\n"


async def test_changing_the_keymap_asks_for_secrets_again(monkeypatch):
    """Secrets typed with one layout give other characters at boot with another."""
    loaded = []
    app = EmergenceApp(demo=True)
    app.on_console = True  # as on the live ISO's tty1
    monkeypatch.setattr(app, "load_keymap", lambda keymap: loaded.append(keymap))
    async with app.run_test(size=(128, 40)) as pilot:
        menu = app.screen.query_one("#menu", OptionList)
        assert menu.get_option_at_index(0).id == "keyboard"  # first, before any secret is typed
        app.secrets = C.Secrets(luks_passphrase="correct horse", user_password="pw")

        await open_section(pilot, "keyboard")  # Enter on the current keymap: no change
        await pilot.press("enter")
        await pilot.pause()
        assert loaded == [] and app.secrets.luks_passphrase == "correct horse"

        await open_section(pilot, "keyboard")
        await type_(pilot, "uk")
        await pilot.press("enter")
        await pilot.pause()
        assert loaded == ["uk"]
        assert app.secrets == C.Secrets()
        prompt = str(menu.get_option("encryption").prompt)
        assert "retype: keyboard changed" in prompt


async def test_failed_install_can_be_retried(monkeypatch):
    """After a failure, R runs the install again (resuming from the failed step on the live ISO)."""
    from emergence.executor import Executor, InstallError

    calls = []

    def run(self, *, resume=False):
        calls.append(resume)
        if len(calls) == 1:
            self.listener(Event_("step", "Install kernel", 13, 17))
            raise InstallError("command failed with exit code 1: emerge ...")
        self.listener(Event_("done", "Installation complete.", 17, 17))

    from emergence.executor import Event as Event_

    monkeypatch.setattr(Executor, "run", run)
    app = EmergenceApp(demo=True)
    async with app.run_test(size=(128, 40)) as pilot:
        app.cfg.disk.device = "/dev/nvme0n1"
        app.cfg.user.username = "alice"
        await app.push_screen(InstallScreen())
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert screen.failed and "R retries" in str(screen.query_one("#status", Static).render())
        assert "s shell" not in str(screen.query_one("#keys", Static).render())  # no shell in demo
        await pilot.press("r")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert screen.done and not screen.failed
        assert calls == [False, False]  # the demo's dry run keeps no journal: it starts over
