# emergence

A guided TUI installer for Gentoo Linux that aims to just work: pick a disk, a desktop and a
few basics, review the plan, install.

It skips the low-level start of the Handbook (partitioning, encryption, the stage3, the boot
loader) and leaves you with a minimal, vanilla Gentoo system with a working desktop, network
and browser. The idea is to get up and running quickly and then continue with the Handbook or however you like.
It's not a remix: learning and customizing Gentoo from there is up to you. It takes about 20 minutes
for a KDE desktop on my hardware.

> **Status: experimental, provided as-is.** It is tested most thoroughly in QEMU virtual
> machines, where it also sets up test systems for other projects of mine. It has also been
> installed on real hardware. **It erases the target disk.** There is no support, but pull
> requests for bug fixes and new options are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
> What still needs real-world testing is listed under "Verification" in [DESIGN.md](DESIGN.md).

![The settings menu on the live ISO's console, with the detected hardware beside it](docs/screenshots/menu.png)

## What you get

**A vanilla Gentoo system**, installed the way the [Gentoo Handbook](https://wiki.gentoo.org/wiki/Handbook:AMD64)
describes, with a few choices made for you. Nothing of the installer stays behind: no scripts,
wrappers or programs of its own, only official Gentoo packages and their configuration. Where it
deviates from the Handbook, DESIGN.md says why.

- **Btrfs** with hourly **snapper** snapshots of `/home`, for getting back deleted or
  overwritten files, and optional manual checkpoints of `/` (see "Snapshots and recovery")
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
| Any desktop | `pipewire`, `wireplumber`, `firefox-bin`, `flatpak`, `noto`, `noto-emoji`, `btrfs-assistant` |
| KDE Plasma | `plasma-meta`, `sddm`, `konsole`, `dolphin`, `kate`, `ark`, `spectacle`, `gwenview`, `okular` |
| GNOME | `gnome`, `gdm` |
| Depending on the hardware | `linux-firmware` and `sof-firmware` (and `intel-microcode`) except in VMs; `nvidia-drivers` for Turing or newer; `libva-intel-media-driver` for Intel graphics; `power-profiles-daemon` (and `thermald`) on laptops; `bluez`; `cups`, `avahi` and `nss-mdns` with a desktop; `fprintd` if chosen for a detected fingerprint reader; `qemu-guest-agent`, `spice-vdagent` or `open-vm-tools` in VMs; `wireless-regdb` with Wi-Fi |
| Extras, on by default | `eix`, `portage-utils`; with a desktop: `rtkit`, `ufw` |
| Extras, if chosen | `fwupd`; `git` (for GURU); `git`, `ripgrep`, `wget`, `zip`, `unzip`, `rsync`, `pciutils`, `usbutils`, `smartmontools`; `openssh` |

The lists are in [`src/emergence/packages.py`](src/emergence/packages.py), and the hardware
rules and Extras in `features()` and `setup_features()` in
[`src/emergence/tuning.py`](src/emergence/tuning.py). The installer's Hardware and Extras sections
show each option with the reason for its default, and you can switch it on or off. Options that
compile say so and are off by default; the exceptions are `rtkit` (sound) and `btrfs-assistant`,
small builds for things a desktop needs. To see exactly what an install would run, including every `emerge`
command, use `emergence plan my.toml`. An answers file can add packages with `extra_packages`
under `[portage]`.

### What's set up beyond a stock install

Everything else is Gentoo's defaults. These are the deliberate additions, all plain
configuration you can change or remove:

- **Snapshots**: snapper configs for `/home` (hourly, cleaned up by count) and `/` (manual
  checkpoints only), and snapper's timers enabled. Permissions are snapper's defaults:
  `/home/.snapshots` is root's, and only root runs snapper. See "Snapshots and recovery".
- **Btrfs Assistant** on desktops: a window for the snapshots we set up.
- **Admins are the `wheel` group**: your user is in `wheel`, which may use sudo
  (`/etc/sudoers.d/10-wheel`), and the root account is locked. On desktops, polkit is told the
  same thing (`/etc/polkit-1/rules.d/10-admin.rules`): its default admin on Gentoo is root, so
  with root locked, every "authenticate as administrator" prompt (Btrfs Assistant, system
  settings) could never succeed. With the rule, those prompts ask for your own password, as
  sudo does.
- **Extras** (the Extras section; each can be turned off there, and undone later as
  `~/gentoo-next-steps.md` on the new system describes):
  - **Sound for every user** (desktops): PipeWire's user services enabled for all users
    (`systemctl --global enable`; presets only cover system services, so there was no sound),
    and `rtkit` for real-time audio.
  - **Private home directories**: `HOME_MODE 0700` in `/etc/login.defs`, so homes are 700 instead
    of 755 and other accounts (including services) can't read your files.
  - **`zz-autounmask`** files in `package.use/` and `package.accept_keywords/`, where
    `--autounmask-write` then puts its proposals.
  - **Portage tools**: `eix` (with its database built) and `portage-utils`.
  - **Flathub** (desktops): the remote `flatpak` needs to install anything.
  - **Firewall** (desktops): `ufw` enabled with its defaults (incoming connections blocked);
    printing opens mDNS (5353/udp), SSH opens 22/tcp.
  - **Prebuilt QtWebEngine** (desktops): `dev-qt/qtwebengine bindist`, as the binhost builds it,
    so apps that embed it don't start a 1-2 hour compile. It can't play H.264/AAC.
  - Off by default: hardware video decoding in Mesa (`media-libs/mesa vaapi`: Mesa then compiles
    on every update), `fwupd` (compiles), GURU (enabled only: `repos.conf/guru.conf`), command-line
    tools, `editor no` for systemd-boot, and the SSH server.
- **Printing** (with a desktop): your user is in `lpadmin`, so managing printers doesn't ask for
  root's password; `avahi` and `nss-mdns` find network printers and `.local` names
  (`mdns_minimal` on the `hosts:` line), systemd-resolved's own mDNS is off
  (`/etc/systemd/resolved.conf.d/mdns.conf`), and `INSTALL_MASK` keeps avahi from advertising SSH.
- **SSH server** (if chosen under SSH): a drop-in `/etc/ssh/sshd_config.d/10-local.conf` with no
  root login and, when you give public keys, no password logins; the keys go in
  `~/.ssh/authorized_keys`.
- **Network** (if you give a static address): a NetworkManager connection,
  `/etc/NetworkManager/system-connections/wired-static.nmconnection`. DHCP otherwise.
- **More languages** (if you add them under Language): extra lines in `/etc/locale.gen`.
- **GNOME: `net-libs/ngtcp2 gnutls`** (`/etc/portage/package.use/gnome`). GNOME's settings pull
  in samba, which needs ngtcp2 built with gnutls, and the gnome profile doesn't enable that, so
  `emerge gnome` stops and asks for it. Installing GNOME by hand, you'd add the same line. The
  binhost has ngtcp2 built this way, so nothing compiles because of it.

## Screenshots

![Extras: what the installer sets up beyond a stock install, each on or off, with what compiles marked](docs/screenshots/extras.png)

![Time zone picker filtered by "new"](docs/screenshots/timezone.png)

![Review screen with the summary and all the steps](docs/screenshots/review.png)

![Install screen while mesa compiles](docs/screenshots/installing.png)

**Obligatory post-install fastfetch**
<img width="1611" height="968" alt="fastfetch" src="https://github.com/user-attachments/assets/df101f0b-3e3a-46be-bb6e-b386964af43d" />


## Design

See [DESIGN.md](DESIGN.md). In short: the TUI builds a config, `build_plan()` turns it into a
reviewable list of steps (pure and unit-tested), and the executor runs them with full logging
and `--resume` support. The installer runs on its own live ISO (`iso/`), so it never installs
tools at runtime and never runs into version mismatches with a foreign live system.

## Trying it on a real machine

There is no ISO to download: you build it on a Linux computer, write it to a USB stick and boot
the test machine from that. The build runs in a container and takes everything from Gentoo's
official stage3 and binary packages, so all your computer needs is podman and git.

### What you need

- **A test machine you can erase**: an x86-64 PC with UEFI firmware (anything from the last
  decade or so). emergence erases the whole disk you install to. Use a spare machine or a spare
  disk, and back up anything you care about first.
- **A USB stick** of 2 GB or more. Writing the ISO erases it.
- **A Linux computer to build on** (x86-64), with about 10 GB of free disk space and an internet
  connection. The ISO itself is about 1.5 GB; the rest is a download cache in `work/`.

### 1. Install podman and git

| Distribution | Command |
|---|---|
| Gentoo | `sudo emerge --ask app-containers/podman dev-vcs/git` |
| Arch | `sudo pacman -S podman git` |
| Fedora | `sudo dnf install podman git` |
| Debian, Ubuntu | `sudo apt install podman git uidmap` |

The build runs podman as your own user (rootless). That needs a range of subordinate user and
group IDs for your account. Fedora, Debian and Ubuntu set them up when the account is created;
on Gentoo and Arch you may need to add them. Check:

```sh
grep "^$USER:" /etc/subuid /etc/subgid
```

If either file has no line for you, add one and let podman pick it up:

```sh
sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$USER"
podman system migrate
```

### 2. Build the ISO

```sh
git clone https://github.com/jeffmarder/emergence.git
cd emergence
iso/build.sh
```

The result is `out/emergence-YYYYMMDD.iso` (today's date), with a checksum file next to it.
To check that the file is intact:

```sh
cd out && sha256sum -c emergence-*.iso.sha256 && cd ..
```

Downloads stay cached in `work/`, so later builds are much faster. To free the space, delete it
with `podman unshare rm -rf work` (some of its files belong to podman's subordinate IDs, so a
plain `rm` can't remove them).

### 3. Write it to the USB stick

Write the ISO as a whole-disk image. Tools that copy files onto the stick instead (Ventoy, or
Rufus in its "ISO mode") won't make it bootable.

- **With a graphical tool:** GNOME Disks ("Restore Disk Image…" in the stick's menu), KDE's ISO
  Image Writer, or Fedora Media Writer ("Select .iso file"). On Windows, Rufus works if you choose
  **DD image mode** when it asks.
- **From the command line:** plug in the stick and find its device name with `lsblk` (by its
  size; for example `/dev/sdb`, not a partition like `/dev/sdb1`). Double-check it: `dd` erases
  whatever device you give it, without asking.

  ```sh
  sudo dd if=out/emergence-YYYYMMDD.iso of=/dev/sdX bs=4M status=progress oflag=sync
  ```

### 4. Boot the test machine from it

- **Turn off Secure Boot** in the firmware settings (usually F2 or Del at power-on). The live ISO
  and the installed system aren't set up for Secure Boot, so it would refuse to start them.
- Open the **boot menu** (often F12, F11, F8 or Esc at power-on; it differs between makers) and
  pick the USB stick's **UEFI** entry. There is no legacy BIOS boot.
- Connect **network**: wired connects automatically. For Wi-Fi, press Ctrl+Q in the installer,
  run `nmtui` to connect, then run `emergence` again.

The installer starts on its own. Go through the settings, check the review screen, and type the
disk's name to confirm. Nothing is written to the disk before that. When it's done, remove the
stick and reboot into your new Gentoo system.

If something goes wrong, see "Using it" below: a failed step can be retried, and
`emergence rescue` gets you into an installed system from the stick. Most testing is in
virtual machines, so a report of how it went on your machine, good or bad, is very welcome
as a GitHub issue.

## Using it (on the live ISO)

```sh
emergence                          # guided TUI (starts automatically on tty1)
emergence disks                    # list candidate disks
emergence hardware                 # detected hardware and the build settings it leads to
emergence plan my.toml             # show exactly what an install would do
emergence install my.toml --yes    # unattended install
emergence install my.toml --resume # continue after fixing a failure
emergence rescue                   # unlock and mount an installed system, and get a shell in it
```

If an install step fails in the TUI, **S** opens a shell (in the new system once it exists there)
to fix the problem, and **R** retries from the failed step.

**Rescue:** `emergence rescue` on the live ISO finds the installed system, asks for the encryption
passphrase, mounts it as its own fstab says, and gives you a root shell in it (a chroot). When
you exit, it unmounts and locks it again. With several installs, pass the disk:
`emergence rescue /dev/nvme0n1`.

During an install, Alt+F2 shows htop and Alt+F3 the full install log (Alt+F1 returns to the
installer); Alt+F4 and up are root shells.

After installing, it is plain Gentoo: update with `emerge -avuDN @world` as usual.

**Encrypted installs:** copy `/root/luks-header-backup.img` to a USB stick or another machine,
then delete it from the disk. If the LUKS header is ever damaged, that backup is the only way
to recover the data.

### Snapshots and recovery

Three different things, for three different jobs:

| | What | Protects against |
|---|---|---|
| **Home snapshots** | automatic, hourly, read-only copies of `/home` | deleted or overwritten files, a broken app config |
| **System checkpoints** | optional copies of `/` that you take by hand | a change to `/etc` you want to compare or undo by hand |
| **Backups** | copies on another device (your job) | a dead disk, theft, a damaged filesystem |

**How the disk is laid out.** The root partition holds one btrfs filesystem, divided into
subvolumes. A snapshot copies one subvolume and never the subvolumes inside it or beside it, so
the layout decides what each kind of snapshot holds:

| Subvolume | Mounted at | Snapshotted | Why it's separate |
|---|---|---|---|
| `@/.snapshots/1/snapshot` | `/` | only when you take a checkpoint | the system itself: programs, `/etc`, and Portage's list of what is installed |
| `@/.snapshots` | `/.snapshots` | no | where the checkpoints of `/` are kept |
| `@home` | `/home` | hourly | your files |
| `@home/<you>/.cache` | `~/.cache` | no | caches change all the time and are rebuilt when missing |
| `@var_log` | `/var/log` | no | logs should stay complete whatever you copy back from a checkpoint |
| `@var_tmp` | `/var/tmp` | no | Portage builds packages there |
| `@distfiles`, `@binpkgs` | `/var/cache/distfiles`, `/var/cache/binpkgs` | no | downloads and binary packages, fetched again when needed |
| `@repos` | `/var/db/repos` | no | the Gentoo repository, synced from the network |
| `@flatpak` | `/var/lib/flatpak` | no | desktops: Flatpak apps and their runtimes are updated by Flatpak, not Portage |
| `@swap` | `/swap` | no | only with a swapfile: btrfs can't snapshot a subvolume holding an active one |

The odd name of the first row comes from snapper: the running system counts as snapshot 1, the
first entry in `sudo snapper -c root list`.

The rule behind it: what belongs to the installed system stays in `/`, so that a checkpoint holds
all of it from the same moment. That includes Portage's records (`/var/db/pkg`, the world file in
`/var/lib/portage`, `/var/cache/edb`), `/opt`, where Portage installs too, and `/usr/local`, whose
programs are built against `/usr`. Data that stands on its own gets its own subvolume.
`/` has no `subvol=` in `/etc/fstab`: it is the btrfs default subvolume
(`sudo btrfs subvolume get-default /` shows which).

**Home snapshots.** snapper snapshots `/home` every hour and keeps 24 hourly, 7 daily, 4 weekly
and 3 monthly ones, deleting older ones automatically. That is a count, not a disk-space limit
(see "Disk space"). They are in `/home/.snapshots`, which only root can open, so getting a file
back takes sudo:

```sh
sudo snapper -c home list                                    # snapshots and when they were taken
sudo ls /home/.snapshots/42/snapshot/alice/Documents          # look inside snapshot 42
sudo cp -a /home/.snapshots/42/snapshot/alice/Documents/report.odt ~/Documents/report-old.odt
sudo snapper -c home undochange 42..0 /home/alice/Documents/report.odt   # put it back in place
```

`cp -a` keeps the file's owner and permissions. `undochange 42..0` replaces the current file with
the version from snapshot 42 (and brings it back if it was deleted). On KDE and GNOME, **Btrfs
Assistant** does the same in a window: Unlock (it asks for your password), then Snapper,
Browse/Restore, target `@home`, pick a snapshot, Browse, pick the file and Restore File (or Save a
Copy). Use Browse for files: the Restore button next to it replaces the whole subvolume with the
snapshot, the kind of rollback this setup does not support for `/`.

Who sees what: `/home/.snapshots` (root only) is the one lock. The snapshots inside it are
readable by everyone, as snapper makes them, and keep every file's owner and permissions as they
were when they were taken. So a program that root opens one snapshot for can show a user their
own old files with that user's permissions. That's how a snapshot browser can let users browse
their own history without sudo. Only root runs snapper: snapper can let chosen users or groups
use it without sudo, but its daemon runs as root, so anything running as such a user, malware
included, could delete all snapshots or undo changes without a password.

**System checkpoints.** Nothing snapshots `/` automatically: a snapshot can land in the middle of
an `emerge`, and the kernels and initramfs on the EFI partition are not in it, so an old copy of
`/` is not a dependable restore point. Before a big change you can take one by hand:

```sh
sudo snapper -c root create --description 'Before major system change'
sudo snapper -c root create --cleanup-algorithm number --description '...'   # deleted once there are more than 10
sudo snapper -c root list
sudo snapper -c root status 5..0          # what changed since checkpoint 5
sudo snapper -c root delete 5
```

A checkpoint is a read-only copy of `/` without `/home`, `/var/log`, the Portage tree, caches
and Flatpak apps (`/var/lib/flatpak` is a subvolume of its own on desktops).
Use it to see what changed and to copy single files back (`/.snapshots/5/snapshot/etc/...`). It
is not a bootable or atomic system restore: it is not guaranteed to be consistent, it does not
include the kernels, and restoring all of `/` from one is expert recovery work, done offline from
a live system. `snapper rollback` is not supported. Snapshot 1 ("first root filesystem") is the
running system itself and cannot be deleted.

**Kernels.** Kernels and their initramfs live on the EFI partition, outside every snapshot, so
no snapshot can bring back an old kernel. What Gentoo does with them (checked in a test VM):

- A kernel update installs the new version next to the old one, each with its own boot menu
  entry; the newest is the default. If a new kernel doesn't work, pick the previous one in the
  boot menu.
- `emerge --depclean` uninstalls every kernel but the newest. Portage never deletes kernel
  modules, and nothing removes boot entries, so the old kernel's entry, its files on the EFI
  partition and `/lib/modules/<version>` stay behind: it still boots, but no package owns it
  any more.
- To keep a known-good kernel installed, add its slot (its version) to @world:
  `sudo emerge --noreplace sys-kernel/gentoo-kernel-bin:6.12.119`. Later,
  `sudo emerge --deselect sys-kernel/gentoo-kernel-bin:6.12.119` lets depclean remove it.
- To clean up an uninstalled kernel: `bootctl list` shows the entries;
  `sudo kernel-install remove 6.12.119-gentoo-dist-bin` removes one from the EFI partition, then
  `sudo rm -r /lib/modules/6.12.119-gentoo-dist-bin`. Never the running kernel (`uname -r`).

**Disk space.** Snapshots share unchanged data with your files and only take space for what has
changed or been deleted since they were taken. Big files that change or get deleted (VM images,
game libraries, downloaded models) can stay in snapshots for up to 3 months. snapper
does not clean up by space here (that needs btrfs quotas, which are off), so if the disk fills,
delete snapshots: `sudo snapper -c home delete 10-20`. A directory that is its own btrfs subvolume
is not part of `/home` snapshots (snapshots don't include nested subvolumes). The installer makes
your `~/.cache` one, so caches stay out of them, and `btrfs subvolume create ~/VMs` on an empty
path is a deliberate way to keep big data of your own out too. For a user you add later, create
their cache before they first log in:

```sh
sudo btrfs subvolume create /home/bob/.cache
sudo chown bob:bob /home/bob/.cache && sudo chmod 700 /home/bob/.cache
```

Container and VM storage you install later (podman's `/var/lib/containers`, libvirt's
`/var/lib/libvirt/images`) would be in every system checkpoint. To keep it out, give it a
subvolume of its own before first use, next to the installer's:

```sh
sudo mount -o subvolid=5 UUID=$(findmnt -no UUID /) /mnt       # the top of the btrfs filesystem
sudo btrfs subvolume create /mnt/@containers
sudo umount /mnt
echo "UUID=$(findmnt -no UUID /)  /var/lib/containers  btrfs  noatime,compress=zstd:1,subvol=/@containers  0 0" \
  | sudo tee -a /etc/fstab
sudo mkdir -p /var/lib/containers && sudo systemctl daemon-reload && sudo mount /var/lib/containers
```

For VM images, also run `sudo chattr +C /mnt/@libvirt_images` right after creating it: VM images
are rewritten in place, and copy-on-write off avoids fragmenting them (such files lose btrfs
checksums and compression). Never give a subvolume of its own to all of `/var/lib` or
`/var/cache`, or to `/opt` or `/usr/local`: Portage keeps its records there or installs there, and
they must stay in step with the rest of `/`.

**Backups.** Snapshots are on the same disk as your files. They don't help if the disk dies, is
lost, or the filesystem is damaged. Keep backups somewhere else.

**Installs made before December 2026** had hourly snapshots of `/` instead, and nothing changes
on them automatically. To switch by hand (existing snapshots are kept):

```sh
sudo snapper -c home create-config /home
sudo snapper -c home set-config TIMELINE_LIMIT_HOURLY=24 TIMELINE_LIMIT_DAILY=7 \
    TIMELINE_LIMIT_WEEKLY=4 TIMELINE_LIMIT_MONTHLY=3 TIMELINE_LIMIT_YEARLY=0
sudo snapper -c root set-config TIMELINE_CREATE=no ALLOW_GROUPS= SYNC_ACL=no
sudo setfacl -b /.snapshots                # snapper leaves the old ACL for wheel behind
sudo snapper -c root list                  # old timeline snapshots stay until you delete them
```

## Development

```sh
uv sync
uv run pytest
uv run emergence --demo            # try the TUI safely: fake disks, dry-run install
uv run emergence plan vm/answers/kde-luks.toml
```

- `iso/build.sh` builds the live ISO in a privileged podman container (see "Trying it on a real machine").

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
vm/emvm check vm/answers/none-luks.toml kernels.sh   # what happens to an older kernel (needs network)
vm/emvm auto vm/answers/kde-luks.toml     # unattended install only (watch it on the serial console)
vm/emvm snap save installed          # snapshot the powered-off VM; `snap load installed` to go back
vm/emvm reset                        # start over with an empty disk
```

The boot check logs in over the serial console and runs `vm/checks/snapshots.sh` as root:
snapshot configs and timers, recovering deleted and overwritten files, permissions with a second
user, root checkpoints. It changes the test system. `vm/emvm check ANSWERS setup.sh` checks the
Extras instead (read-only): private homes, eix, and with a desktop sound, Flathub, the firewall
and printing; SSH and the static address where the answers file asks for them
(`none-plain.toml` does).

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
