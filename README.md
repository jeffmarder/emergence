# emergence

A guided TUI installer for Gentoo Linux that aims to just work: pick a disk, a desktop and a
few basics, review the plan, install.

> **Status: unmaintained, provided as-is.** This was built as an experiment and has only been
> tested in QEMU virtual machines. **It erases the target disk.** There is no support, and issues
> and pull requests may not get a response. Fork it freely: the parts that still need
> real-world testing are listed under "Not yet verified" in [DESIGN.md](DESIGN.md).

![The settings menu on the live ISO's console, with the detected hardware beside it](docs/screenshots/menu.png)

## What you get

**A vanilla Gentoo system**, installed the way the [Gentoo Handbook](https://wiki.gentoo.org/wiki/Handbook:AMD64)
describes, with a few choices made for you. Nothing of the installer stays behind: no scripts,
wrappers or services of its own, only standard packages and configuration files. Where it
deviates from the Handbook, DESIGN.md says why.

- **Btrfs** with an openSUSE-style layout and stock **snapper** timeline snapshots, so
  `snapper rollback` works and any snapshot can be booted (see "Booting a snapshot")
- **Full-disk encryption**: LUKS2 with argon2id, unlocked in the initramfs
- **Binary packages** from the official Gentoo binhost (x86-64-v3 when your CPU supports it)
  and `gentoo-kernel-bin`, so installs and updates don't compile for hours
- **Hardware detection**: `-march=native` and a MAKEOPTS value sized to your CPU and RAM for anything compiled
  locally, CPU_FLAGS_X86 matched to the binhost, plus NVIDIA, Intel video decoding, laptop power
  management, Bluetooth and VM guest tools when the hardware calls for them
- **Ready for a source build later**: the CPU_FLAGS_X86 and VIDEO_CARDS tuned for your exact hardware
  are written commented out in `package.use`, with the steps at the end of `make.conf`
- **USE flags kept at what the binhost was built with**, so binary packages match (every
  deviation is shown with what it costs)
- **KDE Plasma, GNOME or no desktop**
- Sensible basics: NetworkManager, PipeWire, firmware and microcode, zram swap, fstrim, a sudo
  user, the root account locked, and a LUKS header backup to copy off the machine

## What gets installed

A Gentoo stage3 (`stage3-amd64-desktop-systemd`, or `stage3-amd64-systemd` without a desktop),
switched to the matching 23.0 systemd profile (`desktop/plasma/systemd`, `desktop/gnome/systemd`
or plain `systemd`), plus these packages and their dependencies:

| When | Packages |
|---|---|
| Always | `gentoo-kernel-bin`, `btrfs-progs`, `dosfstools`, `snapper`, `sudo`, `networkmanager`, `zram-generator`, `gentoolkit`, `bash-completion`; `cryptsetup` if encrypted |
| Any desktop | `pipewire`, `wireplumber`, `firefox-bin`, `flatpak`, `noto`, `noto-emoji` |
| KDE Plasma | `plasma-meta`, `sddm`, `konsole`, `dolphin`, `kate`, `ark`, `spectacle`, `gwenview`, `okular` |
| GNOME | `gnome`, `gdm` |
| Depending on the hardware | `linux-firmware` and `sof-firmware` (and `intel-microcode`) except in VMs; `nvidia-drivers` for Turing or newer; `libva-intel-media-driver` for Intel graphics; `power-profiles-daemon` (and `thermald`) on laptops; `bluez`; `cups` with a desktop; `qemu-guest-agent`, `spice-vdagent` or `open-vm-tools` in VMs; `wireless-regdb` with Wi-Fi |

The lists are in [`src/emergence/packages.py`](src/emergence/packages.py), and the hardware
rules in `features()` in [`src/emergence/tuning.py`](src/emergence/tuning.py). The installer's
Hardware section shows each of the hardware options with the reason for its default, and you
can switch it on or off. To see exactly what an install would run, including every `emerge`
command, use `emergence plan my.toml`. An answers file can add packages with `extra_packages`
under `[portage]`.

## Screenshots

These are the real Linux console of the live ISO (in QEMU), not a terminal emulator.

Long lists are pickers with a filter:

![Time zone picker filtered by "new"](docs/screenshots/timezone.png)

The review screen lists every step before anything is changed. Type the disk name to start:

![Review screen with the summary and all 19 steps](docs/screenshots/review.png)

During the install, the "Now" panel shows what is happening: the package being built, CPU, disk
and network activity, and the busiest processes. While a package compiles from source, the log
pane follows its build log, so a long build looks busy instead of stuck:

![Install screen while mesa compiles](docs/screenshots/installing.png)

## Design

See [DESIGN.md](DESIGN.md). In short: the TUI builds a config, `build_plan()` turns it into a
reviewable list of steps (pure and unit-tested), and the executor runs them with full logging
and `--resume` support. The installer runs on its own live ISO (`iso/`), so it never installs
tools at runtime and never runs into version mismatches with a foreign live system.

## Using it (on the live ISO)

```sh
emergence                          # guided TUI (starts automatically on tty1)
emergence disks                    # list candidate disks
emergence hardware                 # detected hardware and the build settings it leads to
emergence plan my.toml             # show exactly what an install would do
emergence install my.toml --yes    # unattended install
emergence install my.toml --resume # continue after fixing a failure
```

During an install, Alt+F2 shows htop and Alt+F3 the full install log (Alt+F1 returns to the
installer); Alt+F4 and up are root shells.

After installing, it is plain Gentoo: update with `emerge -avuDN @world` as usual.

**Encrypted installs:** copy `/root/luks-header-backup.img` to a USB stick or another machine,
then delete it from the disk. If the LUKS header is ever damaged, that backup is the only way
to recover the data.

### Booting a snapshot

snapper takes timeline snapshots of `/` (hourly, cleaned up automatically); `snapper list`
shows them. If an update breaks the system:

1. In the systemd-boot menu, select an entry and press `e`. Add
   `rootflags=subvol=@/.snapshots/N/snapshot` to the command line, where `N` is the snapshot
   number, and press Enter. The snapshot boots read-only.
2. If it works, run `sudo snapper rollback` and reboot. snapper makes a writable copy of the
   snapshot the new default, and every normal boot uses it from then on.

Kernels live on the ESP, not inside snapshots. For a snapshot taken before a kernel update,
pick the older kernel's boot entry in step 1 (Gentoo keeps the previous kernel until you
`emerge --depclean`), so the snapshot has the kernel's modules.

## Development

```sh
uv sync
uv run pytest
uv run emergence --demo            # try the TUI safely: fake disks, dry-run install
uv run emergence plan vm/answers/kde-luks.toml
```

- `iso/build.sh` builds the live ISO in a privileged podman container.

### Test VMs (`vm/emvm`)

QEMU/KVM with UEFI, no root or libvirt needed. VM state lives in `work/vm/` (or `$EMVM_DIR`).
VMs are sized from the host (3/4 of the threads, half the RAM) and get the host CPU model, so
the installer's hardware detection tunes the build for them.

```sh
iso/build.sh                         # once (and when the live environment changes)
vm/emvm live                         # boot the ISO in a window, with an empty 60G test disk
vm/emvm boot                         # boot what you installed
vm/emvm test vm/answers/none-luks.toml    # quickest full test: fresh disk, unattended install, boot check
vm/emvm check vm/answers/none-luks.toml   # boot check only, on the disk from the last install
vm/emvm auto vm/answers/kde-luks.toml     # unattended install only (watch it on the serial console)
vm/emvm snap save installed          # snapshot the powered-off VM; `snap load installed` to go back
vm/emvm reset                        # start over with an empty disk
```

While an install runs in a test VM, its log is mirrored live to `work/vm/install.log` on the host
(the serial console goes to `work/vm/serial-live.log`).

The passwords in `vm/answers/*.toml` are throwaway values for test VMs. Never reuse them.

**Dev mode is on by default:** your checkout's `src/` is shared into the live VM, and the
`emergence` command there runs it. Edit code on the host, quit and re-run `emergence` in the
VM; no ISO rebuild needed. Use `--no-dev` to test the copy built into the ISO.

Other options: `--serial` (headless, serial console in your terminal, where root is logged in
automatically), `--gl` (3D acceleration for testing KDE/GNOME), `--iso PATH`. Sizing: `EMVM_CPUS`,
`EMVM_MEM`, `EMVM_DISK_SIZE`. Guest port 22 is forwarded to `localhost:2222`.

## License

MIT, see [LICENSE](LICENSE). This covers the code in this repository only. A built live ISO
contains third-party software (the Linux kernel, systemd, Gentoo packages) under its own licenses.
If you redistribute ISOs, you also take on those licenses' obligations, for example the GPL's
requirement to make source code available.
