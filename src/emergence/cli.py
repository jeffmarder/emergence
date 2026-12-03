"""Command line entry point.

    emergence                         start the TUI
    emergence --demo                  TUI with fake disks; installs are dry runs (safe anywhere)
    emergence disks                   list candidate target disks
    emergence hardware [CONFIG.toml]  show detected hardware and the build settings it leads to
    emergence plan CONFIG.toml        print the install plan for a config
    emergence install CONFIG.toml     unattended install (needs --yes)
    emergence rescue [DISK]           unlock and mount an installed system, and chroot into it
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from . import config as C
from . import hw
from . import packages as P
from . import tuning as TU
from .executor import Event, Executor, InstallError
from .plan import build_plan, plan_secrets

ZONEINFO = Path("/usr/share/zoneinfo")


def _hardware() -> hw.Hardware:
    return hw.detect_hardware()


def _print_event(e: Event) -> None:
    if e.kind == "step":
        print(f"\n==> [{e.step_index}/{e.step_count}] {e.text}", flush=True)
    elif e.kind == "error":
        print(f"\n!!! {e.text}", file=sys.stderr, flush=True)
    else:
        print(e.text, flush=True)


def cmd_disks(_args) -> int:
    disks = hw.list_disks()
    if not disks:
        print("no suitable disks found (need at least 20 GiB, not the live medium)")
        return 1
    for d in disks:
        print(f"{d.path:<16} {d.label()}")
    return 0


def cmd_hardware(args) -> int:
    cfg = C.load(Path(args.config), allow_secrets=True)[0] if args.config else C.InstallConfig()
    machine = _hardware()
    resolved = TU.resolve(cfg, machine, P.binhost_variant(cfg.portage.binhost, machine))
    print(f"(for desktop: {cfg.desktop.value}, locale: {cfg.system.locale})\n")
    print(TU.describe(resolved, machine))
    return 0


def cmd_plan(args) -> int:
    cfg, _ = C.load(Path(args.config), allow_secrets=True)
    errs = C.validate(cfg)
    if errs:
        print("config problems:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 2
    print(build_plan(cfg, _hardware()).describe())
    return 0


def _prompt_secrets(cfg: C.InstallConfig, secrets: C.Secrets) -> None:
    if cfg.disk.encrypt and not secrets.luks_passphrase:
        secrets.luks_passphrase = os.environ.get("EMERGENCE_LUKS_PASSPHRASE") or _ask_twice(
            "Disk encryption passphrase"
        )
    if not cfg.user.password_hash and not secrets.user_password:
        secrets.user_password = os.environ.get("EMERGENCE_USER_PASSWORD") or _ask_twice(
            f"Password for {cfg.user.username}"
        )


def _ask_twice(what: str) -> str:
    while True:
        a = getpass.getpass(f"{what}: ")
        if a and a == getpass.getpass(f"{what} (again): "):
            return a
        print("empty or mismatched, try again")


def cmd_install(args) -> int:
    cfg, secrets = C.load(Path(args.config), allow_secrets=args.allow_secrets_in_config)
    _prompt_secrets(cfg, secrets)
    errs = C.validate(cfg, secrets, zoneinfo=ZONEINFO if ZONEINFO.is_dir() else None)
    if errs:
        print("config problems:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 2
    if not args.yes and not args.dry_run:
        print(f"This will ERASE ALL DATA on {cfg.disk.device}. Re-run with --yes to proceed.")
        return 2
    plan = build_plan(cfg, _hardware())
    ex = Executor(
        plan,
        plan_secrets(cfg, secrets),
        dry_run=args.dry_run,
        listener=_print_event,
        require_live=not args.not_live,
    )
    try:
        ex.run(resume=args.resume)
    except InstallError:
        print(f"\nInstall log: {ex.log_path}  (fix the problem, then re-run with --resume)",
              file=sys.stderr)
        return 1
    return 0


def cmd_rescue(args) -> int:
    from . import rescue

    return rescue.main(args.device)


def cmd_tui(args) -> int:
    from .tui.app import EmergenceApp, quiet_kernel_console  # lazily: only the TUI needs textual

    if args.demo:  # changes nothing on the system, not even the console log level
        EmergenceApp(demo=True).run()
    else:
        with quiet_kernel_console():
            EmergenceApp().run()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="emergence", description="Guided Gentoo installer")
    ap.add_argument("--demo", action="store_true", help="TUI demo: fake disks, dry-run install")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("disks", help="list candidate target disks").set_defaults(fn=cmd_disks)
    p = sub.add_parser("hardware", help="show detected hardware and recommended build settings")
    p.add_argument("config", nargs="?", help="use the desktop/locale/tuning from this config")
    p.set_defaults(fn=cmd_hardware)
    p = sub.add_parser("plan", help="print the install plan for a config")
    p.add_argument("config")
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("install", help="unattended install from a config")
    p.add_argument("config")
    p.add_argument("--yes", action="store_true", help="confirm erasing the target disk")
    p.add_argument("--dry-run", action="store_true", help="print actions without running them")
    p.add_argument("--resume", action="store_true", help="resume an interrupted install")
    p.add_argument("--allow-secrets-in-config", action="store_true",
                   help="accept a [secrets] table in the config (automated VM tests only)")
    p.add_argument("--not-live", action="store_true",
                   help="allow running outside the emergence live ISO (at your own risk)")
    p.set_defaults(fn=cmd_install)
    p = sub.add_parser("rescue", help="unlock and mount an installed system, and chroot into it")
    p.add_argument("device", nargs="?", help="the disk (or root partition) to open, if there are several")
    p.set_defaults(fn=cmd_rescue)
    args = ap.parse_args(argv)
    try:
        return args.fn(args) if args.cmd else cmd_tui(args)
    except (C.ConfigError, TU.TuningError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
