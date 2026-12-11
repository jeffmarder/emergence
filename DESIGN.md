# emergence — a Gentoo TUI installer that actually works

Status: the installer core, TUI, ISO build and VM harness work. Installs are tested mostly in
QEMU; emergence has also been installed on real hardware. See "Verification" at the end.

## Code map

| Path | What |
|---|---|
| `src/emergence/config.py` | `InstallConfig` dataclasses, TOML load/dump, validation (shared by TUI and CLI) |
| `src/emergence/plan.py` | `build_plan()`: config → ordered steps of `Run`/`WriteFile`/`Symlink`/`Call` actions (pure) |
| `src/emergence/executor.py` | Runs a plan: logging, secrets on stdin, `@@FACT@@` placeholders, journal + `--resume` |
| `src/emergence/layout.py` | Btrfs subvolumes, fstab, mount options |
| `src/emergence/packages.py` | Profiles, package sets, binhost, the (tiny) package.use |
| `src/emergence/stage3.py` | Stage3 download + GPG/BLAKE2B/SHA512 verification |
| `src/emergence/hw.py` | Disk listing; hardware detection (CPU, RAM, GPUs, VM, laptop, Bluetooth, Wi-Fi, fingerprint reader) |
| `src/emergence/tuning.py` | Hardware + desktop → make.conf, CPU_FLAGS_X86, L10N, VIDEO_CARDS; the `Feature`s: hardware support and Extras (setup of installed software), each with its reason, cost and undo |
| `src/emergence/rescue.py` | `emergence rescue`: unlock, mount and chroot into an installed system from the live ISO |
| `src/emergence/monitor.py` | Install activity: emerge progress from its output, CPU/network/disk/busy processes from /proc, build-log tailing |
| `src/emergence/tui/` | Textual TUI: settings menu and editors, review, install (`emergence --demo` runs it safely with a dry-run executor) |
| `src/emergence/target/` | Configuration files written into the new system (no code of our own: see "Vanilla Gentoo"), and `~/gentoo-next-steps.md` |
| `iso/` | Live ISO build (podman), live overlay, live package list |
| `vm/` | `emvm` test-VM tool (live/boot/auto/test/snapshots), boot check, checks run inside the installed system (`vm/checks/`), answer files |

## Goals

emergence is a shortcut past the low-level start of the Gentoo Handbook (partitioning, encryption,
the stage3, Portage setup, the boot loader), not a remix. The result is a minimal, vanilla Gentoo
system as close to the Handbook's as possible, with a working graphical desktop, network and
browser, for the user to learn on and customize from there (see "Vanilla Gentoo"). Heavy
install-time customization is outside that aim; a fork is the natural home for it.

- Guided TUI install of Gentoo with good defaults and best practices, and a small set of meaningful choices.
- Reliable: no runtime tool installation, no foreign live ISO, no version mismatches.
- Fast: no compiling by default (official Gentoo binhost and `gentoo-kernel-bin`), with USE flags close to profile defaults.
  emergence is an easy installer, not a Gentoo customizer: prebuilt packages are the quickest way to a
  working system. Compiling is acceptable only for something that must be installed and has no prebuilt
  alternative; an option that compiles says so, and is off by default unless a working system needs it. Customizing (`~amd64`, a
  source-built kernel, more compiled features) is for the user after first boot, not for the installer.
- Btrfs with snapper snapshots of `/home` for everyday file recovery, and manual checkpoints of `/`
  (no bootable snapshots or rollback; see "Snapshots and recovery").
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
4. **Testing.** Unit tests for plan generation, plus full installs in QEMU/OVMF from a TOML answer file (`vm/emvm test`), run by hand: there is no CI.

## Install pipeline (target system)

1. Partition: GPT with a 1 GiB ESP (FAT32) and the rest as LUKS2 → btrfs, or plain btrfs.
2. Create the btrfs layout (see below), extract the stage3 (`stage3-amd64-desktop-systemd`, or `stage3-amd64-systemd` without a desktop) into the initial root snapshot, and verify the GPG signature and checksums. Do not repeat gentoo-install's BLAKE2B/SHA512 DIGESTS bug.
3. Portage: a snapshot of the `::gentoo` repo, the binhost in `binrepos.conf` (x86-64-v3 variant if the CPU supports it), `FEATURES="getbinpkg"` with `verify-signature = true` on each binhost, and `getuto`. Profile: `desktop/plasma/systemd`, `desktop/gnome/systemd`, or a plain systemd profile.
   - **USE policy:** match what the binhost was built with. Portage uses a binary package only if its USE flags exactly match one of the builds on the binhost. That includes USE_EXPAND variables such as `CPU_FLAGS_X86`, `VIDEO_CARDS` and `L10N`. The only deliberate base changes are `sys-apps/systemd boot cryptsetup` and `sys-kernel/installkernel dracut systemd-boot`, so systemd may be compiled once. A desktop gets USE beyond its profile only where emerge itself stops and asks for it, set to a build the binhost has (`DESKTOP_PACKAGE_USE` in `packages.py`). Today that is GNOME's `net-libs/ngtcp2 gnutls`: `gdm` pulls in `gnome-control-center`, which pulls in the binary `samba`, built against `ngtcp2[gnutls]`. The gnome profile leaves `gnutls` off, so without the line emerge fails with "there are no ebuilds built with USE flags to satisfy `>=net-libs/ngtcp2-1.12.0[gnutls]`". The binhost has ngtcp2 built both ways, so the line picks the other binary. See "Hardware detection and tuning" below.
4. Packages:
   - Kernel and boot: `gentoo-kernel-bin`, linux-firmware, sof-firmware, CPU microcode, `installkernel` with dracut.
   - Filesystem and encryption: btrfs-progs, cryptsetup, snapper.
   - Desktop and services: NetworkManager, PipeWire, Bluetooth, the chosen DE and display manager (SDDM or GDM), firefox-bin, Flatpak.
   - Swap: zram-generator, with an optional swapfile in `@swap` for hibernation.
5. System config: locale, keymap, timezone, hostname, a user in `wheel` with sudo, the **root account locked** (never left with an empty password), fstrim timer.
6. Bootloader: systemd-boot, with kernels installed by installkernel/kernel-install.

## Hardware detection and tuning (`hw.py`, `tuning.py`)

Detection reads `/proc` and `/sys` (testable against a fake root):
- CPU vendor, model, flags and threads; RAM
- GPUs (PCI class 0x03, vendor and device id)
- virtualization, from DMI strings and the `hypervisor` flag
- laptop: DMI chassis type or a non-peripheral battery
- Bluetooth adapter and Wi-Fi
- fingerprint reader (USB devices from the vendors libfprint supports)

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
| Printing | CUPS (`cups.socket`), avahi and nss-mdns for network printers and `.local` names, on desktops | none |
| Fingerprint | fprintd, off by default, offered when a reader is detected | none |
| VM guest | qemu-guest-agent (+ spice-vdagent on desktops); open-vm-tools on VMware | open-vm-tools compiles |
| Wi-Fi | wireless-regdb when Wi-Fi is present | none |

**Tuned values for later, written commented out.** The installed system starts on binaries, but the values tuned for the machine are already written and ready to uncomment for a later source build:
- `package.use/00-emergence` gets `#*/* CPU_FLAGS_X86: <all of the CPU's flags>` and, on desktops, `#*/* VIDEO_CARDS: -* <only the detected GPUs' drivers>`. Intel → `intel`; AMD → `amdgpu radeonsi`; NVIDIA → `nvidia` with the driver, otherwise `nouveau`; virtio → `virgl`; VMware → `vmware`.
- These lines go in `package.use`, directly below the active lines, rather than in `make.conf`. `package.use` overrides `make.conf`, so a `make.conf` line would do nothing when uncommented.
- The end of `make.conf` lists the tuned values and the steps: uncomment them, optionally comment out `getbinpkg`, then `emerge --emptytree @world`. Everything appended after `MAKEOPTS` is a comment, so nothing changes until the user acts.

Every setting is `auto` in `[tuning]` by default, so a saved config adapts to the machine. `build_plan()` resolves `auto` from the `Hardware` it is given and stays pure. `TuningError` refuses impossible combinations, such as the v3 binhost on a pre-v3 CPU.

## Btrfs layout (openSUSE-style)

```
@                         (top-level container, never mounted as /)
@/.snapshots              → /.snapshots   (snapper checkpoints of /)
@/.snapshots/1/snapshot   → /             (selected via `btrfs subvolume set-default`)
@home                     → /home
@home/.snapshots          → /home/.snapshots  (created by `snapper create-config /home`)
@home/<user>/.cache       (nested, no mount of its own: left out of /home snapshots)
@var_log                  → /var/log
@var_tmp                  → /var/tmp      (portage build dir; excluded from snapshots)
@distfiles                → /var/cache/distfiles
@binpkgs                  → /var/cache/binpkgs
@repos                    → /var/db/repos
@flatpak                  → /var/lib/flatpak  (with a desktop, which brings Flatpak)
@swap                     → /swap         (optional, NOCOW swapfile)
```

- `/` is mounted with **no `subvol=` option**: it uses the default subvolume. The layout was chosen
  for `snapper rollback`, which is no longer offered (see below). It stays: changing how `/` is
  found is a boot-chain change with nothing to gain, and snapper's root config expects
  `/.snapshots` to be a subvolume.
- fstab's comment on `/` points to `btrfs subvolume get-default /` and names no snapshot: after
  a `snapper rollback` by the user, `/` is another snapshot.
- **What gets its own subvolume:** data that stands on its own and should not change or
  disappear with `/`. **What stays in `/`:** whatever is built against `/usr` or that Portage
  depends on, which must stay in step with the installed system. `layout.ROOT_ONLY_PATHS` lists
  them, and `test_portage_paths_stay_in_the_root_subvolume` keeps every subvolume off them and off
  the directories above them:
  - `/var/db/pkg`, Portage's record of installed packages (`portage.const.VDB_PATH`);
  - `/var/lib/portage`, the world file (`PRIVATE_PATH`, `WORLD_FILE`). So never all of
    `/var/lib`: only a service's own directory, like Flatpak's;
  - `/var/cache/edb`, the package counter and the `--resume` list (`CACHE_PATH`). So never all of
    `/var/cache`: only distfiles and binpkgs;
  - `/opt`, where Portage installs packages too (openSUSE leaves it out of snapshots; that is
    wrong on Gentoo);
  - `/usr/local`, since what is built there links against `/usr`.

  The Portage paths were checked in Portage's `portage/const.py` (2026-12-10).
- **`@flatpak`.** Flatpak apps bring their own runtimes and are updated by Flatpak, not Portage. In
  `/` they are in every checkpoint, and each Flatpak update leaves the old runtimes held by the
  checkpoints (a desktop with a few apps is several GB). Created only with a desktop:
  `sys-apps/flatpak` comes with every desktop and only with one
  (`test_flatpak_gets_its_own_subvolume_when_installed`).
- **The user's `~/.cache` is a subvolume nested in `@home`.** A snapshot doesn't include nested
  subvolumes, so `/home` snapshots get an empty directory there. Caches change all the time; in
  `/home` the hourly snapshots would keep their old contents for up to 3 months (a desktop's
  cache is easily several GB). Created in the users step after `useradd`, owned by the user,
  mode 700; no fstab line (a nested subvolume is reached through its parent). Users added later
  don't get one; README.md says how.
- Container storage (`/var/lib/containers`) and libvirt images would get the same treatment, but
  emergence installs neither: README.md says how for those who do.
- Verified 2026-12-10: unit tests (`test_plan.py`), and `vm/emvm test vm/answers/kde-luks.toml`
  with the layout checks in `vm/checks/snapshots.sh` (fstab comment, the paths above in `/`,
  `~/.cache` a 700 subvolume left empty in a home snapshot, Flathub's remote in `@flatpak`): PASS.
- Mount options: `noatime,compress=zstd:1`.

## Snapshots and recovery

Changed 2026-12-01 (from hourly snapshots of `/` that could be booted from the systemd-boot
editor and kept with `snapper rollback`). That promised something Gentoo does not give: a
timeline snapshot of `/` can be taken in the middle of an `emerge`, so it need not be a
consistent system, and the kernels and initramfs on the ESP are outside every snapshot and are
removed independently of them. Booting an arbitrary old root is not a dependable rollback.
Snapshots of `/home` are what helps day to day: deleted documents, overwritten files, a broken
application config, and they need nothing from the boot loader.

- **`/home`: timeline snapshots.** `snapper create-config /home` in the chroot (`--no-dbus`, no
  snapperd there) creates `/home/.snapshots` and the config from snapper's default template; the
  plan then applies `SNAPPER_HOME_SETTINGS` (`target/files.py`) with `snapper set-config`:
  hourly snapshots, 24 hourly / 7 daily / 4 weekly / 3 monthly kept. Retention is by count, a
  policy and not a disk-space limit: snapper only cleans up by space when the limits are ranges
  (`10-20`), and `SPACE_LIMIT` also needs btrfs quotas (snapper(8), "cleanup"), which stay off
  (quota accounting slows btrfs down, snapshot deletion in particular; not measured here). `snapper-timeline.timer` and `snapper-cleanup.timer` are
  enabled in the target.
- **`/`: manual checkpoints only.** The root config is written by hand (`/` already is snapshot 1
  of `/.snapshots`, so `create-config /` would refuse), with `TIMELINE_CREATE` and
  `TIMELINE_CLEANUP` off. Number cleanup stays on for checkpoints created with
  `--cleanup-algorithm number`. Checkpoints are for comparing and copying files back, not for
  booting or restoring the whole system. No pre/post snapshots around `emerge`: the Gentoo Snapper
  wiki's portage `bashrc` hook takes a pair per package, and transaction-aware snapshots are out of
  scope.
- **Only root uses snapper.** `ALLOW_USERS`/`ALLOW_GROUPS` are empty in both configs (openSUSE's
  default too). An allowed user talks to snapperd, which runs as root: anything running as that
  user, malware included, could delete every snapshot or `undochange` files (system files, in
  the root config) without a password. The first version allowed `wheel`.
- **`/home/.snapshots` stays as snapper creates it, `root:root 0750`**, and the homes keep Gentoo's
  modes. That directory is the one barrier: the snapshot directories, `info.xml` and each
  snapshot's root under it are world-readable, and files inside keep their owners and modes. So a
  privileged helper that opens one `<N>/snapshot` and hands the descriptor to a process running
  as the user gives that user their own history with their own permissions as they stood then,
  without opening `.snapshots` to everyone (checked in QEMU, see below). With Gentoo's `0755`
  homes such a process can also read other users' world-readable old files, as it could live
  ones, so a browser built this way restricts itself to the caller's home. Opening
  `.snapshots` itself (`0755`) was considered and rejected: every user could then read every
  home's past and deleted files unless homes were made private, a change to Gentoo's defaults.
- **Recovery** is `sudo cp -a` from the snapshot, `sudo snapper undochange`, or Btrfs Assistant: its GUI runs as the user, read-only until "Unlock", which starts a root helper
  (`/usr/lib/btrfs-assistant/btrfs-assistant-helper`) after a polkit admin prompt.
- **polkit admins are the wheel group** (`/etc/polkit-1/rules.d/10-admin.rules`, desktops only,
  as in the Gentoo wiki's Polkit page). Gentoo's default admin rule returns `unix-user:0`, and
  root is locked, so that prompt asked for root's password and could never succeed; that broke
  every admin prompt on the desktop, not just Btrfs Assistant (found 2026-12-01). wheel can use
  sudo already, with the user's own password; polkit now asks for the same.
- **Btrfs Assistant** (`app-admin/btrfs-assistant`) is installed on KDE and GNOME installs: stable
  on amd64 (3.0.0; 3.1.0 is `~amd64`), not on the binhost, a small Qt 6 build whose Qt
  dependencies are on the binhost. Not on installs without a desktop.
- **Resuming** an install reruns the whole snapper step: `create-config` is skipped once
  `/etc/snapper/configs/home` exists (it would fail on the existing subvolume, and must never
  touch snapshots), `set-config` and the file writes are idempotent, and
  `/etc/conf.d/snapper` is written last with the full list (`create-config` appends to it).
- **Boot loader.** No snapshot entries. The menu editor is left at systemd-boot's default
  (enabled) instead of being configured for snapshot booting: it is how kernel parameters are
  added for recovery (`systemd.unit=emergency.target`, `nomodeset`), and it does not get past
  LUKS. dracut keeps `hostonly_cmdline="no"`, so `root=` comes only from `/etc/kernel/cmdline`.
- **Kernels.** Kernels are on the ESP, outside all snapshots; nothing of ours manages them.
  Measured in the test VM with `vm/checks/kernels.sh` (gentoo-kernel-bin 6.18.65 installed,
  6.12.119 added): each kernel gets its own installkernel boot entry and the newest is the
  default; `emerge --depclean` removes every kernel package but the newest unless one is in
  @world by slot (`sys-kernel/gentoo-kernel-bin:6.12.119`; SLOT is the version); after
  depclean the old kernel's ESP entry, kernel and initramfs remain (the eclass's `pkg_postrm`
  only cleans `/usr/src`) and so do its modules, 571 MB, because Portage's `make.globals` has
  `UNINSTALL_IGNORE="/lib/modules/*"`. `kernel-install remove <kver>` removes the ESP part. The
  README documents keeping a known-good kernel and cleaning up; no automatic retention is
  promised.
- Existing installs are not migrated; the README lists the commands for doing it by hand.
- Considered and rejected earlier: our own snapshot boot-entry generator (like openSUSE's
  `sdbootutil`, removed 2026-11-30: custom tooling on the installed system), and GRUB with
  grub-btrfs (not in the Gentoo repository; GRUB can't unlock argon2id LUKS2 keyslots).

Checked in QEMU by `vm/checks/snapshots.sh`, which `vm/emvm test` and `vm/emvm check` run as root
after logging in over the serial console: configs and timers, a timer run (a new `/home`
snapshot, none of `/`), recovering a deleted file (`cp -a`) and an overwritten one
(`snapper undochange`), permissions with a second user (`.snapshots` locked; through a snapshot
descriptor handed over by root, each reads their own old files and not the other's private
ones; snapshots read-only), root checkpoints, and configuring again
as a resumed install does.

Verified 2026-12-01 in QEMU (snapper 0.13.1, kernel 6.18.65, fresh installs from this code):

- KDE, GNOME and no desktop, LUKS: install, reboot, `snapshots.sh` PASS (52, 52 and 48 checks).
  On both desktops also the polkit rule loading cleanly and Btrfs Assistant's helper. GNOME
  needed `net-libs/ngtcp2 gnutls` (see "USE policy"); ngtcp2 then came from the binhost as a
  binary. In an earlier KDE run with the rule in place, Btrfs Assistant found both configs and
  Restore File brought back a deleted file with its owner and mode (done by hand through the
  GUI, not automated).
- The hourly timer created a `/home` snapshot and none of `/`; a second, older kernel next to
  the current one booted from the menu, and depclean behaved as described under Kernels.
- Migration of an older install was simulated on a fresh one (old root config put back by
  hand), not run on a real older install.

Not yet verified: Btrfs Assistant's GUI on GNOME (only its helper and polkit were checked); a
real kernel update (only an older kernel was added); a real older install migrated.

## Vanilla Gentoo

The installed system is plain Gentoo set up the way the Handbook describes: only official packages
from the Gentoo repository, not a derivative distribution with packages or tools of its own. The
installer sets up what it installs the way a careful admin would (a firewall's default policy, a
Flatpak remote, a timer that runs a package's own command), but leaves no code of its own behind:
no scripts or wrappers, nothing in `/usr/local`, no kernel-install plugins, no branding in config
files. A systemd unit is fine when it only runs a program from an installed package.
`tests/test_plan.py::test_installed_system_is_vanilla` enforces this. Config files use the
Handbook's names where it names them (`package.use/00cpu-flags`, `00video_cards`, `systemd-boot`,
`installkernel`, `package.license/<name>`).

What the installer sets up is never hidden. Each change beyond the Handbook appears in the review
screen with its reason, and the user can turn it off there. Each one can also be undone later
with ordinary tools: removing a package, disabling a unit, deleting or editing a config file. The
docs say how. A change the user couldn't undo without knowing installer internals is the wrong
design.

In code, each such change is a `Feature` (`tuning.py`) with a `reason`, a `cost` (set only when it
compiles) and an `undo` line. Hardware support is under Hardware in the TUI (`[tuning]` in an
answers file); the setup of installed software is under Extras (`[setup]`): sound for every user,
private homes, zz-autounmask files, portage tools, Flathub, the ufw firewall and the prebuilt
QtWebEngine are on by default (the desktop ones only with a desktop); Mesa VA-API, fwupd, GURU,
command-line tools, a locked boot menu editor and the SSH server are off. The installed system
gets `~/gentoo-next-steps.md`, listing what was set up and each undo line. It is the one file
that names the installer: saying what it did is its point.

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
chroot mounts; `emerge-webrsync`; getuto and `verify-signature = true`; the `ACCEPT_LICENSE` value;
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
- **No `FEATURES=binpkg-request-signature`** (the Handbook sets it beside `verify-signature = true`
  in binrepos.conf). It demands a signature on every binary package, the user's own included, so
  `FEATURES=buildpkg` or `emerge --buildpkg` failed on the first package: "binpkg appears
  unsigned", "GnuPG verification failed". Since Portage 3.0.74 `verify-signature` applies per
  binary repository and overrides FEATURES when set, and the trust helper (getuto) runs when any
  repository has it (Portage 3.0.83, `gpkg.py`, `dbapi/bintree.py`); the Gentoo news item
  2026-05-03-portage-binpkg-changes says the feature is no longer needed for the official binhost.
  Packages from a binhost are still verified: checked in a VM, where a test binhost serving an
  unsigned package was refused and a locally built package installed.
- **User services:** `systemctl preset-all` only applies presets to system units, so PipeWire's
  user units (`pipewire.socket`, `pipewire-pulse.socket`, `wireplumber.service`) were never enabled
  and desktops had no sound. With a desktop they are enabled for all users
  (`systemctl --global enable`), the Sound Extra.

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
- **When a step fails**, S opens a shell (in the new system once it exists) to fix the problem and
  R retries from the failed step, as `emergence install --resume` does from the command line.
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
- After the boot check, `test` and `check` log in and run a script from `vm/checks/` as root (see "Snapshots and recovery" for what `snapshots.sh` covers).

## Lessons from oddlama/gentoo-install (MIT)

Ideas worth reusing: stage3 GPG verification, binhost setup, and LUKS/btrfs dracut kernel parameters.

Its bugs, which we must not repeat:

- DIGESTS now lists both BLAKE2B and SHA512 hashes for the tarball. Feeding both lines to `sha512sum --check` fails. Parse the hash type explicitly.
- `pacman -Sy <pkg>` on the Arch ISO is a partial upgrade and breaks things. This is why we own the ISO.
- Missing required tools are silently ignored when curl is present. Always hard-fail.
- The kernel is copied to the ESP once, so later kernel updates never reach the boot entry. Use installkernel hooks.
- Bash dynamic scoping caused a leaked global `$id` to be used for the LUKS header backup name.
- The root password is left empty if the user declines the final prompt. No microcode is installed.

## Verification

Testing is mostly in QEMU/OVMF, through `vm/emvm`. emergence also sets up test VMs for other
projects, so VM installs run regularly. It has also been installed on real hardware.

Verified 2026-11-29: the ISO boots in OVMF as a CD and as a USB disk; dmsquash-live with overlayfs reaches the root autologin; 9p (dev mode) and the virtio-serial log mirror work in the live system.

Verified 2026-11-30: the TUI on tty1 of the live ISO (dev mode), every screen through a demo dry-run install, with the default VGA palette and with the vtrgb palette loaded by hand. Then with a rebuilt ISO: the palette loads at boot, htop runs on tty2, the log on tty3 and shells on tty4+; two real KDE + LUKS installs through the TUI (about 21 minutes each in an 8-CPU VM) with the activity panel following the mesa build (`cc1plus ×7`, its build log) and the kernel console level kept at 3.

Verified 2026-12-01: KDE, GNOME and no-desktop LUKS installs boot and pass `vm/checks/snapshots.sh`.
That covers `bootctl install` and the boot entry, installkernel's loader entries (one per kernel),
`systemctl preset-all` in the chroot, and snapper reading `SNAPPER_CONFIGS` from
`/etc/conf.d/snapper`. Details under "Snapshots and recovery".

Not yet verified:
- Wider real hardware coverage: other vendors, NVIDIA, GNOME, Wi-Fi-only installs.
- How much of each desktop's package set compiles locally with the x86-64-v3 binhost (systemd,
  mesa with VIDEO_CARDS changes and Btrfs Assistant are known to).
- The Extras, printing, SSH and static address (`vm/checks/setup.sh`): no run recorded yet.
- Btrfs Assistant's GUI on GNOME, a real kernel update, and migrating a real older install (see
  "Snapshots and recovery").

## Open questions

- Wi-Fi setup in the TUI (currently: wired is automatic or a static address in the Network section; Wi-Fi via `nmtui` on the live ISO).
- Dual-boot and "use free space" partitioning (v2).
- Secure Boot (gentoo-kernel-bin is signed; the locally built initramfs would need signing, e.g. as a UKI).
