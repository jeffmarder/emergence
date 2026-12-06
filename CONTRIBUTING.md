# Contributing to emergence

Bug fixes and new features are welcome. emergence started as what I wanted on my own machine plus
a few switches that seemed like common sense. Gentoo is about choice, and those defaults won't
suit everyone. If you want a switch, a filesystem, another desktop environment or a setup step
that isn't here, add it and send a pull request: I'm happy to merge it.

## What emergence is for

emergence is a shortcut past the low-level start of the
[Gentoo Handbook](https://wiki.gentoo.org/wiki/Handbook:AMD64): partitioning, encryption, the
stage3, Portage setup and the boot loader. What it leaves behind is **vanilla Gentoo**, as close to
what the Handbook produces as possible: a minimal system, with a working graphical desktop,
network and browser, to learn Gentoo on from there. It is not a remix or a derivative
distribution, and it doesn't try to be the system you'll end up with. You build that yourself,
the Gentoo way, after first boot.

That direction won't suit every idea. If you'd like an installer that customizes heavily at
install time, or makes a different set of choices, that's a perfectly good project too. A fork
may serve it better than this one: the MIT license means you're welcome to take emergence as a
starting point and make it your own.

## What fits

A working system, quickly, means binary packages from the official Gentoo binhost. Customizing
that triggers compiles is left to the user, with Portage, after first boot. These rules keep it
that way, whatever options get added:

- **Binary packages from the official binhost come first.** Everything an option installs should
  be available prebuilt there, with the USE flags the binhost built it with. Compiling is
  acceptable only for something that has to be installed and has no prebuilt alternative.
- **No "extra packages" option.** emergence deliberately has no setting for installing arbitrary
  additional packages, or for USE flags, keywords or overlays of the user's choosing. Those are
  what make an install compile for hours, and the user can add them after first boot. An option
  installs a fixed, chosen set of packages that serves its purpose (a desktop, a filesystem's
  tools, a hardware feature), not whatever the user lists.
- **Defaults stay fast, choices are opt-in.** New behaviour should come in as a setting, off by
  default unless it fixes a bug or is clearly what nearly everyone wants. To change an existing
  default, open an issue first.
- **The installed system stays vanilla Gentoo.** Nothing of emergence is left behind: no scripts,
  wrappers or services of its own, only official packages and their configuration. A user should
  be able to maintain the result with the Handbook and the wiki alone.
- **Follow the Handbook.** Do things the way the Handbook and the Gentoo wiki do them, with the
  same file names and commands. Where emergence has to differ, say why under "Deliberate
  deviations" in DESIGN.md.
- **Say what it costs.** In the rare case an option does compile something, it says so
  (`Feature.cost` in `tuning.py`), and it is off by default unless a working system needs it. Check what compiles with a VM install and
  say so in the pull request (see "USE policy" in [DESIGN.md](DESIGN.md)).
- **Say why, and how to undo it.** Every hardware feature and Extra has a `reason` shown in the
  TUI and an `undo` explaining how to reverse it on the installed system with ordinary tools.
- **Answers files keep working.** Anything you add to the TUI also goes in the TOML config
  (`config.py`), with validation, so unattended installs can use it. Existing answers files should
  still load.

The "Non-goals for v1" in DESIGN.md (OpenRC, BIOS boot, dual-boot, musl, ZFS, RAID, Secure Boot)
describe what I built, not what I'll refuse. They are big changes, though, so open an issue to talk
through the approach before writing a lot of code. A new desktop environment is welcome if its
profile and packages come prebuilt from the binhost; check that before you start.

## Getting started

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync                        # create .venv with the dev dependencies
uv run pytest                  # unit tests
uv run ruff check              # lint
uv run emergence --demo        # the TUI, with a dry-run executor: touches nothing
uv run emergence plan vm/answers/kde-luks.toml   # print every step an install would run
```

Don't run `emergence install` on your own machine: **it erases the target disk.**

[DESIGN.md](DESIGN.md) starts with a code map. In short: the TUI and answers files fill an
`InstallConfig` (`config.py`), `build_plan()` (`plan.py`) turns it into a list of steps without
touching anything, and the executor (`executor.py`) runs them.

### Adding a switch

Most new options are a hardware feature or an Extra:

1. Add a field to `TuningConfig` (hardware) or `SetupConfig` (Extras) in `config.py`, with
   validation and TOML loading and dumping.
2. Add a `Feature` in `tuning.py`, with its packages, services, `package.use` lines, files or
   commands, and its `reason`, `cost` and `undo`. The TUI lists features automatically.
3. Add tests in `tests/test_tuning.py` and `tests/test_plan.py` that show what the plan contains
   with the option on and off.

Options that don't fit a `Feature`, such as a new desktop, filesystem layout or boot method, go in
`packages.py`, `layout.py` or `plan.py`, with an editor in `tui/editors.py`.

## Testing

- **Unit tests are required.** `build_plan()` has no side effects, so most changes can be tested by
  building a plan from a config and checking its steps. Bug fixes should come with a test that
  fails without the fix.
- **VM testing, for anything that changes the install.** `vm/emvm` runs installs in QEMU/KVM
  without root (see the top of the script, and "Test VMs" in DESIGN.md). Build the ISO once with
  `iso/build.sh` (needs podman). After that, `vm/emvm` runs the installer from your checkout, so
  you don't rebuild it after every change:

  ```sh
  vm/emvm test vm/answers/kde-luks.toml    # fresh disk, unattended install, boot check
  vm/emvm live                             # the live ISO in a window, to use the TUI
  ```

  Add an answers file to `vm/answers/` and, if needed, a check to `vm/checks/` for a new option.
  If you can't run a VM install, say so in the pull request, and I or someone else will.
- **Real hardware** reports are valuable: most testing is in VMs. Say what machine you used.

## Pull requests

- Keep each pull request to one fix or feature.
- Describe what changed, why, and how you tested it (unit tests, which VM installs, any hardware).
- Update the docs your change affects: README.md for users, DESIGN.md for how and why.
- Make sure `uv run pytest` and `uv run ruff check` pass.

## Using AI

Using AI tools is fine: emergence was written with them. But you are the author of what you
submit, and you're responsible for it. That means:

- You've read and understood every line, and can explain and defend it in review.
- You've run it. Don't submit code that you, or the tool on your behalf, only believe works.
  Say how it was tested.
- Claims in the description, comments and docs are true. Check package names, USE flags, file
  paths and command options against Gentoo itself rather than taking a model's word for them.

You don't need to say whether you used AI. A pull request that looks like unreviewed generated
output will be closed whether it was written by hand or not.

## License

emergence is MIT licensed. By contributing, you agree your contribution is licensed the same way.
