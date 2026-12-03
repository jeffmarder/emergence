# emergence: bugs and improvement proposal

From setting up a KDE desktop on an AMD laptop (24 threads) right after an
emergence install, 2026-12-01/02. File references are to emergence `src/emergence/` as
of 2026-12-01.

**Status (2026-12-02):** Groups 0-4 are implemented, with unit tests (`tests/test_plan.py`,
`test_tuning.py`, `test_config.py`, `test_tui.py`, `test_rescue.py`) and a VM check
(`vm/checks/setup.sh`) that hasn't been run yet. Implementation notes below the proposal say
what differs from this plan. The Extras are under Extras in the TUI and `[setup]` in answers
files.

## The gap

emergence produces a correct, bootable, binhost-based Plasma system. Between that and
a minimum viable desktop, these were done by hand on the first day:

| Problem on first boot | Kind |
|---|---|
| No sound | bug |
| Flatpak installed, but no Flathub, so it can't install anything | gap |
| No firewall | gap |
| Printers: settings ask for root's password; no network printer discovery | gap |
| `.local` names don't resolve (no avahi or nss-mdns) | gap |
| Browsers decode video on the CPU (prebuilt Mesa is `-vaapi`) | trade-off |
| Installing calibre started a 1-2 h qtwebengine compile (prebuilt is `bindist`) | trade-off |
| No GURU, and no safe pattern for using it | gap |
| Autounmask proposals landed in `package.use/systemd-boot` | papercut |
| Laptop hardware: no fingerprint reader support or fwupd | hardware |
| Home directory created 755 (readable by every account) | security default |

Each fix was small. Together they took a day, mostly spent finding out what was
missing. The goal isn't a curated desktop. It's for the first boot to *work*, and for
the next steps to be one choice each.

## Proposal

### Principles

- **Binary first.** emergence is an easy installer, not a Gentoo customizer: the
  quickest way to a working system is prebuilt packages. Compiling is acceptable only
  for something that must be installed and has no prebuilt alternative. Options that
  compile are off by default and show their cost (`Feature.cost`). Customizing
  (`~amd64`, a source kernel, more compiled features) is for the user after first boot.
- **No app curation.** Infrastructure only: sound, printing, firewall, app sources.
  The user picks apps afterwards, from Flathub or Portage.
- **Visible, optional, undoable.** Everything appears in the review screen with its
  reason and can be turned off there, like the existing features. Each item says how to
  undo it later with ordinary tools (see DESIGN.md, "Vanilla Gentoo").

### Group 0: fixes (on by default, shown in the review screen)

1. **Enable PipeWire user services globally.** See Bug 1.
2. **Install `sys-auth/rtkit`** with any desktop (`DESKTOP_COMMON`, `packages.py:39`).
   Not on the binhost: a small local compile, accepted because PipeWire needs it for
   real-time audio and there is no prebuilt alternative.
3. **Create empty `zz-autounmask` files** in `/etc/portage/package.use/` and
   `/etc/portage/package.accept_keywords/` (near `tuning.py:71`), so autounmask
   proposals don't land in the Handbook-named files.
4. **Private home directories.** `/etc/login.defs` has `UMASK 022` and no `HOME_MODE`,
   so `useradd --create-home` (`plan.py:405`) makes `/home/<user>` 755: readable by
   every account, including service users like `avahi`, `cups` and `portage`. Set
   `HOME_MODE 0700` in `login.defs` (also covers users added later), and
   `chmod 700` the home created at install. NixOS (`homeMode = "700"`), Fedora and
   Ubuntu already default to private homes. Add a VM check: `stat -c %a /home/<user>`
   is `700`.

   **umask:** keep `022`, as modern distros do. The private home is what keeps others
   out: files inside can be 644 because nobody else can enter the directory. On the
   installed system the session umask isn't set anywhere (no `pam_umask`, nothing in
   `/etc/profile`), so it's the systemd/kernel default `022`, and `login.defs`'s
   `UMASK` only affects `useradd`. Don't go to `077`: `sudo` combines the user's umask
   with its own, so files root creates through `sudo` (in `/etc`, units, config
   drop-ins) would become root-only and unreadable to the users and service accounts
   that need them. If a stricter default is wanted, `027` via `pam_umask` is the
   furthest that's safe, and it isn't needed with 700 homes.
5. **Portage tools:** add `app-portage/portage-utils` and `app-portage/eix` to `BASE`
   (`gentoolkit` is already there), and run `eix-update` in the chroot so `eix` works at
   first boot. Both are on the binhost.

### Group 1: desktop defaults (on when a desktop is chosen; can be turned off)

| Feature | Does | Cost |
|---|---|---|
| **Flathub** | `flatpak remote-add --if-not-exists flathub …` in the chroot | none |
| **Firewall** | `net-firewall/ufw`, enable `ufw.service`, `ufw default deny incoming`, `ufw enable`. ufw because the prebuilt `plasma-firewall` only has the ufw backend | none |
| **Printing, complete** (extends `printing`, `tuning.py:332`) | + `lpadmin` for the user, avahi + nss-mdns, the `hosts:` line, resolved `MulticastDNS=no`, keep avahi's ssh/sftp service files out with `INSTALL_MASK`, `ufw allow 5353/udp` | none (`sys-auth/nss-mdns` is on the binhost) |
| **Prebuilt qtwebengine** | `dev-qt/qtwebengine bindist` | *saves* a 1-2 h compile per Qt update; no H.264/AAC in apps that embed it |

### Group 2: opt-in extras (off by default, except where noted)

| Feature | Does | Cost |
|---|---|---|
| **Hardware video decoding** | `media-libs/mesa vaapi` | **Requires compiling:** Mesa compiles on every Mesa update (minutes). Probably one of the first things people turn on, so offered here, off by default |
| **Enable GURU** | `/etc/portage/repos.conf/guru.conf` and a sync. Nothing is installed from it. Written as a file so `eselect-repository` (not on the binhost) isn't needed | none until used; GURU packages always compile |
| **Firmware updates** | `sys-apps/fwupd` | Not on the binhost: compiles. Off by default for that reason |
| **Basic command-line tools** | git, ripgrep, fd, jq, htop, wget, unzip, zip, rsync, lsof, pciutils, usbutils, smartmontools: all prebuilt | none |
| **Lock the boot menu editor** | `editor no` in `loader.conf` (currently left at the default on purpose, `target/files.py:11`) | none |
| **Fingerprint reader** (shown when one is detected) | `sys-auth/fprintd` | none |

### Group 3: options from gentoo-install

[gentoo-install](https://github.com/oddlama/gentoo-install) offers several things
emergence doesn't. These fit the binary-first rule (all prebuilt or configuration only):

| Option | Does | Cost |
|---|---|---|
| **SSH server** (off by default) | `net-misc/openssh`, a hardened `sshd_config` (keys only, no passwords, modern ciphers), the created user's `authorized_keys` from the install config, `sshd.service` enabled, `ufw allow 22/tcp` when the firewall is on | none |
| **Static network address** (DHCP stays the default) | Address/prefix, gateway and DNS from the install config, written as a NetworkManager keyfile in `/etc/NetworkManager/system-connections/` (mode 600) | none |
| **Extra locales** | More lines in `/etc/locale.gen` besides the main locale. `L10N` stays derived from the main locale only, so no extra compiles | none |

And two installer features (on the ISO, not the installed system):

- **Rescue chroot.** An ISO menu entry: pick the disk, unlock LUKS, mount the subvolumes
  (and the ESP), bind-mount `/dev`, `/proc`, `/sys`, `/run`, chroot. Like
  `./install --chroot` in gentoo-install, but aware of our btrfs layout.
- **Shell on failure.** When an install step fails, offer a shell (in the chroot where
  the step runs there), then retry or abort. Builds on the existing resume support.

Not adopted, by the binary-first rule or as out of scope: `~amd64`, a source-built
kernel, OpenRC, filesystems other than btrfs, BIOS boot, RAID, ZFS, mirrorselect, git
sync, hooks, remote LUKS unlock (`dracut-crypt-ssh` and `dropbear` aren't on the binhost).

### Group 4: a next-steps file

Write `~/emergence-next-steps.md` (or `/root/…`) describing what was set up and how to
continue:
- The update routine: sync, news, `-avuDN @world`, `dispatch-conf`, depclean.
- How to read `[binary` vs `[ebuild`, and the "binary packages ignored" block.
- Which file fixes which emerge error (`package.use`, `package.accept_keywords`,
  `package.unmask`).
- Services aren't enabled on install.
- Where to get apps: Flathub for big GUI apps, Portage otherwise, GURU with the
  allow-list.

It also lists what the installer set up and how to undo each item (from each
feature's `undo` text). It's cheap, and it covers most of the first-day questions. It
names the installer, so `test_installed_system_is_vanilla` needs an exception for this
one file. `gentoo-tips.md` and
`gentoo-emerge-tutorial.md` next to this file are drafts for it.

### Implementation notes

- **`Feature` (`tuning.py:118`)** has `packages`, `services`, `package_use`,
  `package_license`. The proposal also needs:
  - `groups`: extra groups for the created user (`lpadmin`). Applied in the `useradd`
    at `plan.py:405`.
  - `user_services`: units for `systemctl --global enable`.
  - `files`: path → content (nsswitch line, resolved drop-in, `zz-autounmask`).
  - `commands`: chroot commands (`flatpak remote-add`, `ufw default …`,
    `eselect repository enable guru`).
  - `firewall`: ports to open, so printing can add `5353/udp` (and SSH `22/tcp`) only
    when the firewall feature is on.
  - `undo`: how to reverse it with ordinary tools, shown in the review screen and
    written to the next-steps file.
- **Hardware (`hw.py`):** add a fingerprint-reader check (USB devices matching libfprint's supported IDs, or
  `fprintd-list` from the live ISO, if the ISO ships it).
- **ufw in a chroot:** the `ufw` command can't run there at all: as root it first probes
  netfilter by creating test chains in the running kernel (the live system's), and fails, even
  while ufw is disabled. So the rules are written into `/etc/ufw/user.rules` and `user6.rules`
  exactly as `ufw allow PORT/PROTO` writes them, then `ENABLED=yes` goes into
  `/etc/ufw/ufw.conf` and `ufw.service` is enabled; the first boot loads them, and `ufw status`
  shows them as its own (checked in the VM).
- **VM checks (`vm/checks/`):** assert
  `/etc/systemd/user/sockets.target.wants/pipewire.socket`, `flatpak remotes` lists
  flathub, `systemctl is-enabled ufw`, the `hosts:` line contains `mdns_minimal`, and the
  user is in `lpadmin`; with SSH on, `sshd -T` shows `passwordauthentication no`; with a
  static address, `nmcli` shows it; `eix` runs.

### As implemented (2026-12-02)

Where the code differs from the plan above:

- **Feature groups:** a `Feature` has `group` (hardware or setup) and `cost` is set only when
  it compiles. Hardware features stay under Hardware (`[tuning]`), the rest are under a new
  Extras section (`[setup]`). Printing and fingerprint stay hardware features.
- **Sound:** explicit `systemctl --global enable` of the three PipeWire units rather than
  `--global preset-all`, which would enable every user unit that has a preset.
- **Private homes:** `HOME_MODE 0700` is set before `useradd`, so the home is created 700; no
  separate `chmod`.
- **Fingerprint reader:** detected by USB vendor (Goodix, Synaptics, Validity, UPEK, AuthenTec,
  Egis, FocalTech, FPC, and Elan's fingerprint product range). Off by default, as planned.
- **SSH:** with no public key given, password logins stay on (pasting a key on the console is
  impractical); with keys, passwords are off. Root login is always off. No cipher lists:
  OpenSSH's defaults are current, and pinned lists go stale.
- **Command-line tools:** only the prebuilt ones. `fd`, `jq`, `htop` and `lsof` aren't on the
  binhost, so they were dropped.
- **Mesa VA-API:** offered when there's an AMD or NVIDIA GPU (Intel has its own driver under
  Hardware).
- **Shell on failure:** S opens a shell (chroot into the new system once it has one), R retries
  from the failed step through the executor's journal.
- **Rescue:** `emergence rescue [DISK]` finds the root partition by its GPT name, opens LUKS,
  mounts from the installed fstab, chroots, and unmounts and locks again on exit.
- **Next-steps file:** `~/gentoo-next-steps.md`, generated from the enabled features and their
  `undo` lines. `test_installed_system_is_vanilla` exempts it from the no-installer-name rule.
- **Verified in the VM (2026-12-03):** `kde-luks.toml` and `none-plain.toml` install, boot and
  pass `snapshots.sh` and `setup.sh`: sound for every user, Flathub, bindist QtWebEngine,
  printing discovery (avahi, the `hosts:` line, `.local` resolves), the firewall with its
  rules, private homes and `HOME_MODE`, SSH keys-only, and the static address.

---

# Details

## Flathub

- **Now:** `sys-apps/flatpak` is installed (`packages.py:44`, `DESKTOP_COMMON`), but
  `flatpak remotes` is empty.
- **Note:** on the test machine the Fastly address for `dl.flathub.org` from the router's DNS
  (`151.101.17.91`) gave ~35 KB/s, while other Fastly addresses gave 14-23 MB/s. That's
  an ISP routing issue, not emergence's. It's worth a line in the next-steps file
  (pin a fast address in `/etc/hosts` as a workaround).

## `lpadmin`

- **Now:** the user is created with `users,wheel,audio,video` (`plan.py:405`). Gentoo's
  CUPS only allows `root lpadmin` to manage printers (`--with-system-groups`), so
  System Settings → Printers asks for root's password.
- **Workaround:** `sudo gpasswd -a <user> lpadmin`, then log out and in.

## Network printer discovery (mDNS)

- **Now:** the `printing` feature installs only `net-print/cups`.
- **Notes:**
  - Gentoo's resolved defaults to `+mDNS`; with avahi too, they fight over port 5353.
  - `net-print/hplip` needs `net-dns/avahi[python]`. The binhost's avahi is `-python`,
    so it compiles (small), so don't make hplip a default.
  - The binhost's CUPS is `-zeroconf`, so CUPS itself doesn't auto-discover printers;
    `cups zeroconf` would be another small compile.

## `zz-autounmask`

- **Now:** Portage writes autounmask proposals into the last file in `package.use/`
  alphabetically, which after install is `systemd-boot`. An hplip install proposed
  `net-dns/avahi python` there (as `._cfg0000_systemd-boot`).

## VA-API

- **Now:** the binhost's `media-libs/mesa` is `-vaapi`, so there's no
  `radeonsi_drv_video.so`. Browsers and players decode video on the CPU.
- **Cost measured:** the Mesa compile took a few minutes on 24 threads.

## qtwebengine `bindist`

- **Now:** the binhost builds with `USE=bindist`; a fresh system has it off. Installing
  `app-text/calibre` (or anything else needing qtwebengine) compiles qtwebengine:
  Chromium-sized, 1-2 h on a 24-thread laptop CPU, again on every Qt update.
- With `dev-qt/qtwebengine bindist`, the prebuilt package is used. On a KDE install only
  qtwebengine and linux-firmware have a `bindist` flag at all, so a per-package line is
  enough. A global `USE=bindist` isn't needed.

## Firewall

- **Now:** none.
- **Gotcha seen:** after `systemctl enable --now ufw` and toggling the firewall in
  System Settings, `systemctl is-enabled ufw` was still `disabled`. It would have been
  gone after a reboot. Install-time enabling avoids this.

## `VIDEO_CARDS` (no change needed)

The commented-out tuned `VIDEO_CARDS` line in `package.use/00video_cards` was
uncommented by mistake. Mesa and the X drivers then needed local compiles, and leftover
`xf86-video-ati` caused a libdrm "dependency conflict" warning. The installer's comment
is right. If it should be clearer, say "narrowing this makes Mesa compile on every
update" in the comment itself.

---

# Bugs

## Bug 1: no sound after install: PipeWire user services never enabled

- **Seen:** 2026-12-01, AMD laptop (KDE profile, systemd)
- **Symptom:** No sound. The kernel and sound devices were fine (`/proc/asound/cards`
  lists all three cards), but no `pipewire`/`wireplumber` processes were running.
  `systemctl --user status pipewire.socket` showed `disabled; preset: enabled`.
- **Cause:** `plan.py:446` runs `systemctl preset-all --preset-mode=enable-only`, which
  applies presets to **system** units only. User units (`pipewire.socket`,
  `pipewire-pulse.socket`, `wireplumber.service`) need the global (all users) form,
  which is never run.
- **Workaround on an installed system:**
  ```sh
  sudo systemctl --global enable pipewire.socket pipewire-pulse.socket wireplumber.service
  systemctl --user enable --now pipewire.socket pipewire-pulse.socket wireplumber.service
  ```
- **Fix:** next to the existing preset call, add
  `chroot("systemctl", "--global", "preset-all", "--preset-mode=enable-only")`,
  or explicitly `--global enable` the three units when a desktop is installed. Add a VM
  check for `/etc/systemd/user/sockets.target.wants/pipewire.socket`.
- **Related:** `sys-auth/rtkit` isn't installed, so PipeWire logs
  `mod.rt: RTKit error: org.freedesktop.DBus.Error.ServiceUnknown` and audio threads get
  no real-time priority (Group 0, item 2).
- **Status:** open, not reported upstream yet.
