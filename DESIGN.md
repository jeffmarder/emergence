# emergence — a Gentoo TUI installer that actually works

Status (2026-11-29): scaffolded. The installer core, TUI, snapshot boot-entry tool, ISO build
and VM harness are written. Unit tests pass, but no real install or ISO build has run yet; see
"Not yet verified" at the end.

## Code map

| Path | What |
|---|---|
| `src/emergence/config.py` | `InstallConfig` dataclasses, TOML load/dump, validation (shared by TUI and CLI) |
| `src/emergence/plan.py` | `build_plan()`: config → ordered steps of `Run`/`WriteFile`/`Symlink`/`Call` actions (pure) |
| `src/emergence/executor.py` | Runs a plan: logging, secrets on stdin, `@@FACT@@` placeholders, journal + `--resume` |
| `src/emergence/layout.py` | Btrfs subvolumes, fstab, mount options |
| `src/emergence/packages.py` | Profiles, package sets, binhost, the (tiny) package.use |
| `src/emergence/stage3.py` | Stage3 download + GPG/BLAKE2B/SHA512 verification |
| `src/emergence/hw.py` | Disk listing; hardware detection (CPU, RAM, GPUs, VM, laptop, Bluetooth, Wi-Fi) |
| `src/emergence/tuning.py` | Hardware + desktop → make.conf, CPU_FLAGS_X86, L10N, VIDEO_CARDS, hardware packages/services |
| `src/emergence/monitor.py` | Install activity: emerge progress from its output, CPU/network/disk/busy processes from /proc, build-log tailing |
| `src/emergence/tui/` | Textual TUI: settings menu and editors, review, install (`emergence --demo` runs it safely with a dry-run executor) |
| `src/emergence/target/` | Configuration files written into the new system (no scripts or units: see "Vanilla Gentoo") |
| `iso/` | Live ISO build (podman), live overlay, live package list |
| `vm/` | `emvm` test-VM tool (live/boot/auto/test/snapshots), boot check, answer files |

## Goals

- Guided TUI install of Gentoo with good defaults and best practices, and a small set of meaningful choices.
- Reliable: no runtime tool installation, no foreign live ISO, no version mismatches.
- Fast: no compiling by default (official Gentoo binhost and `gentoo-kernel-bin`), with USE flags close to profile defaults.
- Btrfs with snapper snapshots, the ability to **boot into snapshots**, and rollback.
- Full-disk encryption (LUKS2, argon2id).
- Desktop choice: KDE Plasma, GNOME, or none (server/minimal).

## Non-goals for v1

- Dual-boot or installing alongside other systems. v1 always erases the whole target disk.
- BIOS/legacy boot (UEFI only), OpenRC (systemd only), musl, ZFS, RAID.
- Secure Boot (planned later).

## Architecture

1. **Our own live ISO.** A minimal Gentoo live image built from official binpkgs. It ships every tool the installer needs, pinned, and starts the installer automatically on tty1. The installer refuses to run anywhere else, or at least checks its tools up front and fails with a clear message.
2. **Installer in Python with the Textual TUI.** Python is guaranteed on Gentoo because portage is written in it.
3. **Plan, then execute.**
   - The UI collects choices, and a pure function turns them into a `Plan`. The plan is unit-testable, shown for review before anything touches disk, and can be saved and loaded as TOML for unattended installs.
   - The executor runs the plan step by step. It logs every command to a file, and steps are idempotent or journaled so a failed install can resume. The log is copied into the installed system at `/var/log/emergence/`.
4. **Testing.** Unit tests for plan generation, plus full installs in QEMU/OVMF in CI from a TOML answer file, covering KDE/GNOME/none × encrypted/unencrypted.

## Install pipeline (target system)

1. Partition: GPT with a 1 GiB ESP (FAT32) and the rest as LUKS2 → btrfs, or plain btrfs.
2. Create the btrfs layout (see below), extract a desktop-systemd stage3 into the initial root snapshot, and verify the GPG signature and checksums. Do not repeat gentoo-install's BLAKE2B/SHA512 DIGESTS bug.
3. Portage: a snapshot of the `::gentoo` repo, the binhost in `binrepos.conf` (x86-64-v3 variant if the CPU supports it), `FEATURES="getbinpkg binpkg-request-signature"`, and `getuto`. Profile: `desktop/plasma/systemd`, `desktop/gnome/systemd`, or a plain systemd profile.
   - **USE policy:** match what the binhost was built with. Portage uses a binary package only if its USE flags exactly match one of the builds on the binhost. That includes USE_EXPAND variables such as `CPU_FLAGS_X86`, `VIDEO_CARDS` and `L10N`. The only deliberate base changes are `sys-apps/systemd boot cryptsetup` and `sys-kernel/installkernel dracut systemd-boot`, so systemd may be compiled once. See "Hardware detection and tuning" below.

## Hardware detection and tuning (`hw.py`, `tuning.py`)

Detection reads `/proc` and `/sys` (testable against a fake root):
- CPU vendor, model, flags and threads; RAM
- GPUs (PCI class 0x03, vendor and device id)
- virtualization, from DMI strings and the `hypervisor` flag
- laptop: DMI chassis type or a non-peripheral battery
- Bluetooth adapter and Wi-Fi

`emergence hardware` prints the result and the settings it leads to. The TUI shows it under "Hardware" in the settings menu.

Facts measured from the binhost `Packages` index (2026-11-29) that drive the defaults:
- The x86-64-v3 binhost builds with `CPU_FLAGS_X86` = the v3 set (mmx mmxext sse sse2 sse3 ssse3 sse4_1 sse4_2 popcnt avx avx2 f16c fma3). The x86-64 binhost uses `mmx mmxext sse sse2`.
- **With the v3 binhost and the profile-default CPU flags, 66 of 139 packages that have CPU flags in IUSE have no matching binary** (babl, flac, fftw, eigen, …). Setting the v3 set leaves 10, which also have no match with the default flags. So matching `CPU_FLAGS_X86` is required, not optional. The first scaffold got this wrong.
- Flags beyond v3 (aes, sha, pclmul, avx512*) appear only in small libraries (libgcrypt, nettle, libsodium, zlib-ng, json-c, numpy, opencv).
- Mesa is built with `VIDEO_CARDS="intel nouveau radeon radeonsi"`; virgl and vmware are not included.
- Packages are built with empty `L10N`.
- Not on the binhost: firefox-bin (a -bin package, so nothing to compile), libva-intel-media-driver, nvidia-drivers, open-vm-tools, fwupd.

| Setting | Default | Cost |
|---|---|---|
| `COMMON_FLAGS` | `-march=native -O2 -pipe` (+ `RUSTFLAGS=-C target-cpu=native`) | none: CFLAGS never affect binpkg matching |
| `MAKEOPTS` | `-j{min(threads, RAM/2GiB)} -l{threads}` | none |
| `CPU_FLAGS_X86` | the CPU's flags ∩ the binhost's flags; `native` = all of the CPU's flags | native: a few small libraries compile locally on every update |
| `L10N` | from the locale (none for en_US) | a few small packages (hunspell, man-pages, ghostscript) |
| `VIDEO_CARDS` | profile default; `+virgl` in QEMU with virtio-gpu, `+vmware` in VMware (desktops only) | mesa compiles locally |
| NVIDIA | on for Turing+ (device id ≥ 0x1e00) on desktops; nvidia-drivers 620 ships only the open kernel modules, so older cards stay on nouveau | kernel modules built per kernel |
| Intel VA-API | on with Intel graphics on desktops | compiles locally (~5 min) |
| Laptop | power-profiles-daemon (+ thermald on Intel) when a laptop is detected | none |
| Bluetooth | bluez + service when an adapter is present (desktops) | none |
| Printing | CUPS (`cups.socket`) on desktops | none |
| VM guest | qemu-guest-agent (+ spice-vdagent on desktops); open-vm-tools on VMware | open-vm-tools compiles |
| Wi-Fi | wireless-regdb when Wi-Fi is present | none |

**Tuned values for later, written commented out.** The installed system starts on binaries, but the values tuned for the machine are already written and ready to uncomment for a later source build:
- `package.use/00-emergence` gets `#*/* CPU_FLAGS_X86: <all of the CPU's flags>` and, on desktops, `#*/* VIDEO_CARDS: -* <only the detected GPUs' drivers>`. Intel → `intel`; AMD → `amdgpu radeonsi`; NVIDIA → `nvidia` with the driver, otherwise `nouveau`; virtio → `virgl`; VMware → `vmware`.
- These lines go in `package.use`, directly below the active lines, rather than in `make.conf`. `package.use` overrides `make.conf`, so a `make.conf` line would do nothing when uncommented.
- The end of `make.conf` lists the tuned values and the steps: uncomment them, optionally comment out `getbinpkg`, then `emerge --emptytree @world`. Everything appended after `MAKEOPTS` is a comment, so nothing changes until the user acts.

Every setting is `auto` in `[tuning]` by default, so a saved config adapts to the machine. `build_plan()` resolves `auto` from the `Hardware` it is given and stays pure. `TuningError` refuses impossible combinations, such as the v3 binhost on a pre-v3 CPU.
4. Packages:
   - Kernel and boot: `gentoo-kernel-bin`, linux-firmware, sof-firmware, CPU microcode, `installkernel` with dracut.
   - Filesystem and encryption: btrfs-progs, cryptsetup, snapper.
   - Desktop and services: NetworkManager, PipeWire, Bluetooth, the chosen DE and display manager (SDDM or GDM), firefox-bin, Flatpak.
   - Swap: zram-generator, with an optional swapfile in `@swap` for hibernation.
5. System config: locale, keymap, timezone, hostname, a user in `wheel` with sudo, the **root account locked** (never left with an empty password), fstrim timer.
6. Bootloader: systemd-boot plus our snapshot-entry generator (below).

## Btrfs layout (openSUSE-style, needed for `snapper rollback`)

```
@                         (top-level container, never mounted as /)
@/.snapshots              → /.snapshots   (snapper)
@/.snapshots/1/snapshot   → /             (selected via `btrfs subvolume set-default`)
@home                     → /home
@var_log                  → /var/log
@var_tmp                  → /var/tmp      (portage build dir; excluded from snapshots)
@distfiles                → /var/cache/distfiles
@binpkgs                  → /var/cache/binpkgs
@repos                    → /var/db/repos
@swap                     → /swap         (optional, NOCOW swapfile)
```

- `/` is mounted with **no `subvol=` option**: it uses the default subvolume, so rollback only changes the default.
- `/var/db/pkg` stays inside the root snapshot, so a rollback is consistent with the installed-package database.
- Mount options: `noatime,compress=zstd:1`.

## Snapshots and booting from them

- snapper configuration for `/`: stock timeline snapshots (hourly, with timeline/number cleanup).
  No pre/post wrapper around `emerge`: the Gentoo Snapper wiki's portage `bashrc` hook takes a
  pre/post pair per package, and the timeline already covers "before the update".
- Booting a snapshot uses only stock pieces (README, "Booting a snapshot"):
  - In the systemd-boot menu, press `e` and add `rootflags=subvol=@/.snapshots/N/snapshot`. The
    editor is left enabled in `loader.conf`. dracut uses `hostonly_cmdline="no"`, so `root=` and
    `rootflags=` always come from the command line.
  - `snapper rollback` then makes a writable copy the btrfs default subvolume. Because `/` is mounted
    without `subvol=`, every normal boot entry boots the rolled-back system.
  - Kernels live on the ESP (`/efi/<machine-id>/<kver>/`, written by kernel-install), not in
    snapshots. For a snapshot from before a kernel update, pick the older kernel's entry. Gentoo
    keeps it until `emerge --depclean`.
- Considered and rejected:
  - **Our own snapshot boot-entry generator** (the first version shipped one, similar to openSUSE's
    `sdbootutil`, with a 4 GiB ESP holding kernel copies). It worked by layering custom tooling on the
    installed system, which conflicts with the vanilla goal. Removed 2026-11-30.
  - **GRUB with grub-btrfs:** grub-btrfs is not in the Gentoo repository (checked on
    packages.gentoo.org, 2026-11-30). GRUB also can't unlock argon2id LUKS2 keyslots, and with `/boot`
    outside the snapshots it boots old snapshots with the current kernel anyway.

## Vanilla Gentoo

The installed system is plain Gentoo set up the way the Handbook describes: only packages from
the Gentoo repository and configuration files. The installer leaves nothing of its own behind:
no scripts in `/usr/local`, no systemd units, no kernel-install plugins, no branding in config
files. `tests/test_plan.py::test_installed_system_is_vanilla` enforces this. Config files use the
Handbook's names where it names them (`package.use/00cpu-flags`, `00video_cards`, `systemd-boot`,
`installkernel`, `package.license/<name>`).

**Handbook audit (2026-11-30).** wiki.gentoo.org was down, so this used Wayback Machine copies of
the AMD64 Handbook (saved 2026-11-03 to 11-28) and the wiki pages Gentoo Binary Host Quickstart,
Btrfs, Full Disk Encryption From Scratch, Systemd-boot, Snapper and Installkernel.

Changed to follow it:
- binrepos.conf: with x86-64-v3, the baseline x86-64 repository is kept as a fallback ("sometimes a
  package might not yet be available in a x86-64-v3 variant"); `verify-signature = true` on each.
- `USE="dist-kernel"` (the Handbook calls it "highly recommended" with a distribution kernel) and
  `USE="networkmanager"`, plus `net-wireless/wpa_supplicant dbus`. All three match how the binhost
  builds, so they cost no binary packages. No package on the binhost has `dist-kernel` in IUSE.
- `sys-kernel/installkernel systemd systemd-boot` plus `dracut`; `/etc/cmdline.d/00-installkernel.conf`
  is a symlink to `/etc/kernel/cmdline`.
- `systemctl preset-all --preset-mode=enable-only`, then systemd-networkd is disabled again (the
  presets enable it; the Handbook warns against two network managers). The presets also enable
  `systemd-boot-update`, `remote-cryptsetup.target`, `getty@tty1` and others.
- Commands in the chroot run after `. /etc/profile`.
- The ESP is mounted with `umask=0077` and is 1 GiB.
- `emerge --depclean` after installing packages.
- dracut modules for LUKS: `crypt dm rootfs-block` (FDE wiki).
- LUKS header backup to `/root/luks-header-backup.img`; the user is told to move it off the disk.
- `bootctl list` and a check for at least one loader entry before unmounting; the Handbook's
  unmount order (lazy `/dev/shm`, `/dev/pts`, `/dev`, then recursive).
- The user is in `users,wheel,audio,video`; MAKEOPTS load average is threads + 1.

Found by VM tests and fixed (not Handbook issues, but install-time pitfalls):
- `/mnt/gentoo` (and the temporary top-level mount) are made **private mount points** before
  anything is mounted on them. The live system's `/` is shared, so mounts were copied into the
  mount namespaces of sandboxed services (udev, NetworkManager, logind, resolved). The copies
  survived the unmount and kept the LUKS device busy (`cryptsetup close`: "Device or resource busy").
- The emerge that runs before the kernel holds only the tools dracut executes (btrfs-progs,
  cryptsetup). With `USE=dist-kernel`, linux-firmware depends on the kernel and pulled it in early.
- getuto is retried from a clean keyring: its subkey fallback races under `pipefail` (exit 141).
- Processes left running inside the chroot are stopped before unmounting.

Already matched: GPT/UEFI with the ESP at `/efi`, FAT32; stage3 GPG verification and tar flags;
`COMMON_FLAGS="-march=native -O2 -pipe"`, RUSTFLAGS, MAKEOPTS jobs = min(threads, RAM/2 GiB); the
chroot mounts; `emerge-webrsync`; getuto and `binpkg-request-signature`; the `ACCEPT_LICENSE` value;
`emerge -uDN --getbinpkg @world`; timezone and locale setup; linux-firmware, sof-firmware and
microcode; `systemd[boot]` and `bootctl install`; journald, timers, timesyncd, bash-completion and the
filesystem tools; a `wheel` user with sudo and `passwd -l root`; the stage3 tarball removed.

Deliberate deviations:
- **Firmware and microcode** are a hardware feature: installed on real hardware, skipped in a
  virtual machine (the host loads microcode, devices are emulated). Can be forced on.
- **CPU_FLAGS_X86 and VIDEO_CARDS** match the binhost instead of the hardware (the user's choice: a
  fast install from binaries). The hardware-tuned lines are written commented out, with steps at
  the end of make.conf.
- **zram** (min(RAM/2, 8 GiB)) instead of the Handbook's disk swap + small zram. A btrfs swapfile is
  optional (`disk.swapfile_gib`).
- **btrfs + LUKS2** instead of the Handbook's example xfs layout (the user's choices; the Handbook
  covers both as options). The files are written directly instead of with `systemd-firstboot`, with
  the same result.
- `emerge-webrsync` only (no `emerge --sync`), and news items are left for the user to read.

Not adopted yet: `sys-fs/btrfsmaintenance` for scheduled scrub/balance (suggested on the Btrfs wiki).
It is in the Gentoo repository but not on the binhost, and its install layout could not be checked
while gitweb was down.

## TUI

- One settings menu lists every section with its current value (missing ones in yellow); the pane
  beside it explains the highlighted section, and Enter edits it in place. "Install" lists what is
  still missing, or leads to the review screen (summary, every plan step, type the disk name to
  confirm) and then the install screen.
- **Install screen**: steps on the left; on the right a "Now" panel and the log. With
  `--quiet-build`, a source build is silent in the install log for minutes (mesa: 3.5 minutes in
  a VM KDE install), which looks stuck. So the panel shows the package being emerged (n of m,
  binary or compiling, how long), CPU, load, RAM, network and target-disk write rates, and the
  busiest processes (`cc1plus ×8`), sampled from /proc every second (`monitor.py`). While a
  package compiles, the log pane follows its `build.log` in the target (`b` switches back). After
  3 minutes with no output, busy process, download or disk write it says the install may be
  stuck. emerge's `>>> Jobs:` status lines are left out of the log pane (they stay in the file).
- Each editor (`tui/editors.py`) reuses `config.validate()` for its section. Esc restores the config
  as it was when the editor opened, since a failed save has already written into it.
- **Keyboard comes first.** The LUKS passphrase is typed at boot with the chosen console keymap
  (`/etc/vconsole.conf`, in the initramfs through dracut's i18n module), so the installer runs
  `loadkeys` as soon as a keymap is picked, and the passphrase and password are typed with the
  same layout. Changing the keymap after they were typed clears them and asks for them again:
  the same keys would give other characters at boot.
- Long lists (time zones, locales from `/usr/share/i18n/SUPPORTED`, console keymaps from
  `/usr/share/keymaps/i386`) are pickers with a filter field. The live ISO has no X11 layout list,
  so the desktop layout is derived from the console keymap (`uk` -> `gb`) and stays editable.
- **Designed for the Linux console**, where it runs (tty1, Terminus `ter-v20b`, 128x40 under
  QEMU's virtio-vga). Measured on the live ISO:
  - 16 foreground colors but only 8 background colors. Textual's RGB themes are rounded to these,
    and their subtle background shades all become black, so inputs, focus and the highlighted row
    disappeared. The TUI uses an ANSI theme instead, and marks focus with border color and the
    highlighted row with a magenta background.
  - The 512-glyph font has single-line box drawing, `█ ░ ▒`, `• · ► « » … √ ×` and arrows, but no
    half or eighth blocks (`▔▁▊▌▐▀▄`), rounded or heavy corners, `✓ ● ○ ✗ ━` or em dashes. Textual
    draws its tall borders, buttons, checkboxes, switches, scrollbar thumbs and progress bars with
    those, and they showed up as `-` and `#`. So `tui/widgets.py` builds everything from
    OptionList, Input and Static: `[x]`/`(•)` lists, `solid` borders, a background-only scrollbar
    thumb and a `█░` progress bar.
  - `iso/overlay/etc/emergence/vtrgb` is a console palette loaded with `setvtrgb` before the TUI
    starts: Gentoo purple (#54487a, light #a79fd1) for magenta, a real yellow instead of VGA
    brown, and a slightly lighter black. In a terminal emulator the theme uses that terminal's palette.
  - The kernel prints messages such as `BTRFS info (device dm-0): ...` onto the console. They
    scrolled the screen under the TUI, which only redraws what changed, and garbled it. While the
    TUI runs on a virtual console (not in demo mode) it sets the console log level to 3 (critical
    messages only) through `/proc/sys/kernel/printk` and restores it on exit; everything still
    reaches dmesg and the journal.
- Checked by screenshotting tty1 through the QEMU monitor (`screendump`) with keys sent by
  `sendkey`, in addition to the pilot test in `tests/test_tui.py`.

## Live ISO build

- `iso/build.sh` runs `iso/build-in-container.sh` in a privileged podman `gentoo/stage3:systemd` container:
  - verified stage3 (the same `emergence.stage3` code the installer uses)
  - binary packages from `iso/packages.live`
  - emergence installed into a venv at `/opt/emergence`. Textual is **not** in `::gentoo`, so it comes from PyPI at build time.
  - one dracut `--uefi` unified kernel image with `dmsquash-live` as `EFI/BOOT/BOOTX64.EFI` in a FAT image stored inside the ISO9660 volume (El Torito EFI entry plus a GPT ESP entry for USB). An image appended after the volume does not boot in OVMF: it is over El Torito's 16-bit size limit, so the size is recorded as 0, and OVMF then sizes the partition up to the end of the ISO9660 volume, which gives 0 bytes for anything appended after it
  - squashfs root and a hybrid ISO built with xorriso
- The live system logs root in automatically on every virtual console and on the serial console.
  `/root/.bash_profile` starts the TUI on tty1, htop on tty2 and `tail -F` of the install log on
  tty3; tty4 and up are plain shells.
- If a 9p share tagged `emergence-answers` (from `vm/emvm auto/test`) or a FAT volume labelled `EMERGE_ANS` (such as a USB stick) is present, `emergence-auto.service` installs from its `answers.toml`, prints `EMERGENCE-INSTALL-RESULT: <status>` on the serial console and powers off.
- `/usr/local/bin/emergence` is a wrapper. If a 9p share tagged `emergence-src` is present (`vm/emvm` dev mode), it runs the installer from the host checkout's `src/` instead of `/opt/emergence`. Installer changes can then be tested without rebuilding the ISO.

## Test VMs (`vm/emvm`)

- Plain QEMU/KVM, not libvirt: no root, no XML, and VM state is two files in `work/vm/` (qcow2 disk and OVMF variables).
- Boot order uses `bootindex` (ISO first in `live` mode), which OVMF honours even after an install adds its own boot entry.
- The test disk is the only virtio-blk device, so it is always `/dev/vda` (as the answer files expect).
- `test` = reset + unattended install + `boot_check.py`, which boots the installed disk on the serial console, types the LUKS passphrase from the answers file and passes on a login prompt.
- Smoke-tested on the dev machine with a dummy ISO (devices, 9p shares, boot order, serial logging, snapshots). Not yet run against a real ISO.
- CI rebuilds the ISO roughly monthly.

## Lessons from oddlama/gentoo-install (MIT)

Ideas worth reusing: stage3 GPG verification, binhost setup, and LUKS/btrfs dracut kernel parameters.

Its bugs, which we must not repeat:

- DIGESTS now lists both BLAKE2B and SHA512 hashes for the tarball. Feeding both lines to `sha512sum --check` fails. Parse the hash type explicitly.
- `pacman -Sy <pkg>` on the Arch ISO is a partial upgrade and breaks things. This is why we own the ISO.
- Missing required tools are silently ignored when curl is present. Always hard-fail.
- The kernel is copied to the ESP once, so later kernel updates never reach the boot entry. Use installkernel hooks.
- Bash dynamic scoping caused a leaked global `$id` to be used for the LUKS header backup name.
- The root password is left empty if the user declines the final prompt. No microcode is installed.

## Not yet verified (check during the first VM runs)

Verified 2026-11-29: the ISO boots in OVMF as a CD and as a USB disk; dmsquash-live with overlayfs reaches the root autologin; 9p (dev mode) and the virtio-serial log mirror work in the live system.

Verified 2026-11-30: the TUI on tty1 of the live ISO (dev mode), every screen through a demo dry-run install, with the default VGA palette and with the vtrgb palette loaded by hand. Then with a rebuilt ISO: the palette loads at boot, htop runs on tty2, the log on tty3 and shells on tty4+; two real KDE + LUKS installs through the TUI (about 21 minutes each in an 8-CPU VM) with the activity panel following the mesa build (`cc1plus ×7`, its build log) and the kernel console level kept at 3.

- `bootctl install` inside the chroot creates the EFI boot entry.
- installkernel with `systemd-boot` writes `/efi/<machine-id>/<kver>/{linux,initrd}` and a loader entry (the install now fails if no entry exists).
- `systemctl preset-all` in the chroot, and booting a read-only snapshot with `rootflags=subvol=...` from the systemd-boot editor.
- The x86-64-v3 binhost covers the desktop package sets, and how much compiles locally (systemd at least).
- Gentoo's snapper reads `SNAPPER_CONFIGS` from `/etc/conf.d/snapper`.
- `snapper rollback` with this layout, end to end.

## Open questions

- NVIDIA: offer `nvidia-drivers` as an option? Its kernel modules are rebuilt for each kernel.
- A network setup screen in the TUI (currently: wired is automatic, Wi-Fi via `nmtui`).
- Dual-boot and "use free space" partitioning (v2).
- Secure Boot (gentoo-kernel-bin is signed; the locally built initramfs would need signing, e.g. as a UKI).
