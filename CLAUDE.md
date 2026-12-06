# emergence

A guided TUI installer for Gentoo (Python, Textual). Read DESIGN.md before changing behaviour: it
has the code map and the reasons behind each choice. CONTRIBUTING.md has the rules for what fits.

## Session notes

`docs/private/` is gitignored: notes between the maintainer and their coding agent. If it
exists:

- **Starting a session:** read `docs/private/handoff.md` first. It is the starting prompt for
  a fresh session: where things stand, what to do first, the test environment.
- **Sprints:** work that spans more than one session gets a doc in `docs/private/sprints/`:
  goal, decisions, and a checklist. Tick items as they're done and record decisions as
  they're made. When a sprint is finished, move it to `docs/private/sprints/archive/` and
  carry anything left open to the next sprint or the handoff's open items. The sprints'
  `README.md` lists the active ones.
- **Ending a session** (or before the context is cleared): rewrite the handoff so a fresh
  session can start from it alone. Current state first, settled decisions, what's next.
  Leave history to Git and the sprint archive.

Nothing from `docs/private/` belongs in a commit, a public doc or a commit message.

## Commands

```sh
uv run pytest                                   # unit tests
uv run ruff check                               # lint (ruff format is not enforced)
uv run emergence --demo                         # TUI with fake disks and a dry-run executor
uv run emergence plan vm/answers/kde-luks.toml  # print an install plan
vm/emvm test vm/answers/kde-luks.toml           # full install + boot check in QEMU (needs a built ISO)
```

Never run `emergence install` or `emergence rescue` on the host: install erases the target disk.

## Rules

emergence is a shortcut past the low-level start of the Gentoo Handbook. It leaves a minimal,
vanilla Gentoo system as close to the Handbook's result as possible, with a working desktop,
network and browser. It is not a remix: heavy install-time customization belongs in a fork.

- **Binary packages from the official binhost come first.** Anything the installer adds must be
  prebuilt there with the binhost's USE flags. Compiling is acceptable only for something that
  must be installed and has no prebuilt alternative; such an option states its `cost` and is off
  by default unless a working system needs it. Customizing that compiles is for the user after first boot.
- **No option for arbitrary extra packages, USE flags, keywords or overlays.** This is deliberate.
  Options install a fixed set of packages for their purpose.
- **The installed system is vanilla Gentoo.** No scripts, wrappers or services of emergence's own
  are left in it, only official packages and their configuration (`target/` writes config files only).
  `test_plan.py::test_installed_system_is_vanilla` enforces part of this.
- **Follow the Handbook**: its commands and file names. Every deviation is justified under
  "Deliberate deviations" in DESIGN.md.
- **`build_plan()` is pure.** Config in, steps out, no side effects. Test changes by building a plan
  and checking its steps; bug fixes come with a failing-then-passing test.
- **Every setting works in answers files**: a field in `config.py` with validation and TOML
  load/dump, so the TUI and unattended installs stay equal.
- **Every `Feature`** (`tuning.py`) has a `reason` and an `undo`.
- **The TUI runs on the Linux console**: 8 background colors, and no half blocks, rounded corners,
  `✓ ● ━` or em dashes in the font. Build widgets as `tui/widgets.py` does (see "TUI" in DESIGN.md).
- Facts about Gentoo (package names, USE flags, profiles, paths) must be checked against Gentoo,
  not recalled. Say what was verified and how (unit tests, VM install, real hardware).
- When behaviour changes, update README.md (for users) and DESIGN.md (how and why).
