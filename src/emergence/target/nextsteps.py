"""~/gentoo-next-steps.md on the installed system: what the installer set up, how to undo each
part, and the first things people look up on a new Gentoo system.

The one file on the installed system that names the installer: saying what it did is its point
(DESIGN.md, "Vanilla Gentoo").
"""

from __future__ import annotations

from ..config import InstallConfig
from ..tuning import HARDWARE, SETUP, Resolved

NAME = "gentoo-next-steps.md"


def _section(features, title: str, user: str) -> list[str]:
    if not features:
        return []
    lines = [f"### {title}", ""]
    for f in features:
        lines.append(f"- **{f.label}**")
        if f.undo:
            lines.append(f"  Undo: {f.undo.replace('USER', user)}")
    return [*lines, ""]


def next_steps(cfg: InstallConfig, tun: Resolved) -> str:
    on = tun.enabled()
    hardware = [f for f in on if f.group == HARDWARE and f.key != "wifi"]
    setup = [f for f in on if f.group == SETUP]
    desktop = tun.desktop
    lines = [
        "# Next steps",
        "",
        "This system was installed by emergence: plain Gentoo from official packages, set up as",
        "described below. Everything here is ordinary configuration you can change or remove.",
        "",
        "## What the installer set up",
        "",
        "Beyond the Gentoo Handbook's steps, always:",
        "",
        "- Snapper: hourly snapshots of /home, manual checkpoints of / (`/etc/snapper/configs/`).",
        "- sudo for the `wheel` group (`/etc/sudoers.d/10-wheel`); the root account is locked.",
    ]
    if desktop:
        lines.append("- polkit: `wheel` members are the administrators "
                     "(`/etc/polkit-1/rules.d/10-admin.rules`).")
    if cfg.network.address:
        lines.append("- A static wired address: delete "
                     "`/etc/NetworkManager/system-connections/wired-static.nmconnection` for DHCP.")
    lines.append("")
    lines += _section(hardware, "Hardware support", cfg.user.username)
    lines += _section(setup, "Extras", cfg.user.username)
    lines += [
        "## Updating",
        "",
        "```sh",
        "sudo emerge --sync",
        "sudo eselect news read          # read news before updating",
        "sudo emerge -avuDN @world       # update; binary packages where they match",
        "sudo dispatch-conf              # merge changed config files",
        "sudo emerge -a --depclean       # remove what nothing needs any more",
        "```",
        "",
        "In emerge's list, `[binary ...]` is a prebuilt package and `[ebuild ...]` compiles. If a",
        "package you expected prebuilt compiles, emerge explains it under \"The following binary",
        "packages have been ignored\": your USE flags differ from the binhost's build.",
        "",
        "## When emerge stops and asks",
        "",
        "- \"The following USE changes are necessary\": add the line to a file in",
        "  `/etc/portage/package.use/`.",
        "- \"The following keyword changes are necessary\" (testing packages): add the line to a file",
        "  in `/etc/portage/package.accept_keywords/`.",
        "- A masked package: `/etc/portage/package.unmask/`, only if you know why it is masked.",
    ]
    if tun.is_on("autounmask"):
        lines += ["- `emerge --autounmask-write` puts its proposals in the `zz-autounmask` files there;",
                  "  review them with `dispatch-conf`."]
    lines += [
        "",
        "## Services",
        "",
        "Installing a package doesn't start its service: `sudo systemctl enable --now NAME`.",
        "",
        "## Apps",
        "",
    ]
    if tun.is_on("flathub"):
        lines.append("- Big GUI apps: Flathub (`flatpak install flathub org.example.App`, or your "
                     "desktop's software center).")
    lines.append("- Everything else: Portage (`eix NAME` or `emerge --search NAME`, then "
                 "`sudo emerge -av category/name`).")
    if tun.is_on("guru"):
        lines.append("- GURU is enabled: its packages are reviewed less and always compile.")
    lines += [
        "",
        "## Recovery",
        "",
        "- Deleted or changed a file in your home: `sudo snapper -c home list`, then"
        + (" Btrfs Assistant, or" if desktop else "") + " copy it back from",
        "  `/home/.snapshots/N/snapshot/` (as root).",
        "- Before a risky change to the system: `sudo snapper -c root create --description \"before X\"`.",
        "- If the system no longer boots: boot the emergence live ISO and run `emergence rescue`. It",
        "  unlocks and mounts the system and gives you a root shell in it.",
    ]
    if cfg.disk.encrypt:
        lines += ["- Copy `/root/luks-header-backup.img` off this machine (a USB stick), then delete it",
                  "  here. If the LUKS header is damaged, it is the only way to get the data back."]
    lines.append("")
    return "\n".join(lines)
