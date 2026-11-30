"""Drive the whole TUI in demo mode (fake disks, dry-run install) with Textual's pilot."""

from textual.widgets import Checkbox, Input, ProgressBar, RadioSet, Static

from emergence import config as C
from emergence.tui.app import EmergenceApp, InstallScreen


async def fill(pilot, selector, text):
    widget = pilot.app.screen.query_one(selector, Input)
    widget.value = text
    await pilot.pause()


async def next_(pilot):
    await pilot.click("#next")
    # Textual buttons ignore presses during their ~0.2 s "active" animation.
    await pilot.pause(0.3)


async def test_full_walkthrough_demo():
    app = EmergenceApp(demo=True)
    async with app.run_test(size=(110, 50)) as pilot:
        await next_(pilot)  # welcome

        # Disk: mismatched passphrases are rejected
        await fill(pilot, "#pass1", "correct horse")
        await fill(pilot, "#pass2", "wrong horse")
        await next_(pilot)
        assert "do not match" in str(app.screen.query_one("#errors", Static).render())
        await fill(pilot, "#pass2", "correct horse")
        await next_(pilot)

        # Desktop: choose GNOME
        app.screen.query_one(RadioSet)._nodes[1].value = True
        await pilot.pause()
        await next_(pilot)

        # System
        await fill(pilot, "#hostname", "box")
        await fill(pilot, "#timezone", "Europe/Berlin")
        await next_(pilot)

        # Hardware (demo laptop: Intel + NVIDIA RTX): recommendations are pre-checked
        assert "Demo Intel Core Ultra" in str(app.screen.query_one("#detected", Static).render())
        assert app.screen.query_one("#feat-nvidia", Checkbox).value
        assert app.screen.query_one("#feat-laptop", Checkbox).value
        app.screen.query_one("#feat-printing", Checkbox).value = False
        app.screen.query_one("#cpuflags", RadioSet)._nodes[1].value = True  # native
        await fill(pilot, "#l10n", "de")
        await next_(pilot)

        # User: bad username rejected
        await fill(pilot, "#username", "Bad Name")
        await fill(pilot, "#pw1", "pw")
        await fill(pilot, "#pw2", "pw")
        await next_(pilot)
        assert "username" in str(app.screen.query_one("#errors", Static).render())
        await fill(pilot, "#username", "alice")
        await next_(pilot)

        # Review: must type the disk name
        await next_(pilot)
        assert "type nvme0n1" in str(app.screen.query_one("#errors", Static).render())
        await fill(pilot, "#confirm", "nvme0n1")
        await next_(pilot)

        assert isinstance(app.screen, InstallScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        bar = app.screen.query_one(ProgressBar)
        assert bar.progress == bar.total
        assert "complete" in str(app.screen.query_one("#status", Static).render())

    cfg = app.cfg
    assert cfg.disk.device == "/dev/nvme0n1" and cfg.disk.encrypt
    assert cfg.desktop is C.Desktop.GNOME
    assert cfg.system.timezone == "Europe/Berlin"
    assert cfg.user.username == "alice"
    assert cfg.tuning.cpu_flags is C.CpuFlags.NATIVE
    assert cfg.tuning.printing is C.Toggle.NO and cfg.tuning.nvidia is C.Toggle.YES
    assert cfg.tuning.l10n == "de"
    assert app.secrets == C.Secrets(luks_passphrase="correct horse", user_password="pw")
