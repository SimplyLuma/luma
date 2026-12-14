# SPDX-License-Identifier: Apache-2.0
# Phase 1 of ADR-054. In the image from 0.2.1-1.luma.2, inert until the person
# turns Sync on: the service makes no Hub request (no network) before that.
Name:           luma-connect-sync
Version:        0.2.1
Release:        1.luma.49%{?dist}
Summary:        Luma Connect Sync: end-to-end encrypted sync of apps and app state
License:        Apache-2.0
BuildArch:      noarch
Source0:        luma-connect-sync.tar.gz

BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
# HPKE (RFC 9180) arrived in python-cryptography's hpke module.
BuildRequires:  python3dist(cryptography) >= 50
BuildRequires:  libsodium
BuildRequires:  python3-gobject-base
# luma-coeditd's WebSocket to the Hub's live relay.
BuildRequires:  libsoup3
BuildRequires:  dbus-daemon
# The apps API tests sign test commits and verify them with gpgv.
BuildRequires:  gnupg2
Requires:       python3
Requires:       python3dist(cryptography) >= 50
Requires:       libsodium
Requires:       python3-gobject-base
Requires:       libsoup3
Requires:       libsecret
# Device keys are sealed with systemd-creds --user (systemd 256 and later).
Requires:       systemd >= 256
# An app's publisher is its Flatpak remote's URL and signing keys; the apps API
# verifies deployed commits with gpgv (ADR-057 §1.1).
Requires:       gnupg2
Requires:       dconf
Requires:       flatpak
Requires:       polkit
# ADR-052 store apps are rebuilt on the receiving device by its installer.
Recommends:     luma-application-installer
# Continuity Camera (ADR-061): camera nodes and H.264 through GStreamer and PipeWire.
Recommends:     pipewire-gstreamer
Recommends:     gstreamer1-plugins-bad-free

%description
The user service luma-connect-syncd and the luma-connect-sync command
(ADR-054 Phase 1): device keys, join by code or recovery key, the installed
apps of each computer (Flatpak and ADR-052 store records) and the data
folders of closed apps, end-to-end encrypted through the Luma Connect Hub.
It serves org.projectluma.ConnectSync1 on the session bus.

%prep
%autosetup -n luma-connect-sync

%build

%install
install -d %{buildroot}%{python3_sitelib}/luma_connect_sync
install -m 0644 luma_connect_sync/*.py luma_connect_sync/bip39-english.txt %{buildroot}%{python3_sitelib}/luma_connect_sync/
install -D -m 0755 bin/luma-sync %{buildroot}%{_bindir}/luma-sync
install -D -m 0755 bin/luma-connect-syncd %{buildroot}%{_bindir}/luma-connect-syncd
install -D -m 0644 data/luma-connect-syncd.service %{buildroot}%{_userunitdir}/luma-connect-syncd.service
install -D -m 0644 data/85-luma-connect-syncd.preset %{buildroot}%{_userpresetdir}/85-luma-connect-syncd.preset
install -D -m 0644 data/org.projectluma.ConnectSync1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.ConnectSync1.service
install -D -m 0644 data/org.projectluma.ConnectSync1.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.xml
install -D -m 0644 data/org.projectluma.ConnectSync1.Overview.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.Overview.xml
install -D -m 0644 data/org.projectluma.ConnectSync1.AppData.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.AppData.xml
install -D -m 0644 data/org.projectluma.ConnectSync1.Records.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.Records.xml
install -D -m 0755 bin/luma-coeditd %{buildroot}%{_bindir}/luma-coeditd
install -D -m 0644 data/luma-coeditd.service %{buildroot}%{_userunitdir}/luma-coeditd.service
install -D -m 0644 data/org.projectluma.Coedit1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Coedit1.service
install -D -m 0644 data/org.projectluma.Coedit1.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Coedit1.xml
install -D -m 0644 data/org.projectluma.impl.portal.Sync.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.impl.portal.Sync.xml
install -d %{buildroot}%{python3_sitelib}/luma_connect_sync/apps_api
install -m 0644 luma_connect_sync/apps_api/*.py %{buildroot}%{python3_sitelib}/luma_connect_sync/apps_api/
# The app registry's public key and the registry at build time (ADR-057 §10.3). Without the key no app is approved.
install -d %{buildroot}%{_datadir}/luma-connect-sync
for f in registry.pub registry.json registry.json.minisig; do
  if [ -f data/apps-registry/$f ]; then install -m 0644 data/apps-registry/$f %{buildroot}%{_datadir}/luma-connect-sync/$f; fi
done
install -D -m 0644 data/org.projectluma.connect-sync.policy %{buildroot}%{_datadir}/polkit-1/actions/org.projectluma.connect-sync.policy
# Every never-sync, deny, settings, keychain and native-app list (a file left out here never reaches the image).
(cd data/sync && find . -type f ! -name '.*' -print) | while read -r f; do
  install -D -m 0644 "data/sync/$f" "%{buildroot}%{_datadir}/luma/sync/$f"
done

%check
PYTHONPATH=%{buildroot}%{python3_sitelib} %{python3} -c "import luma_connect_sync.service, luma_connect_sync.cli, luma_connect_sync.coedit_service"
cd tests && PYTHONPATH=$PWD/..:$PWD %{python3} -m unittest discover -p "test_*.py" -v

%post
# Every install and upgrade, not only the first: devices that had the service before the preset existed start it
# with their next session too. A person's own disable (in their home) still wins.
systemctl --no-reload --global preset luma-connect-syncd.service >/dev/null 2>&1 || :

%files
%license LICENSE.md
%doc README.md
%{_bindir}/luma-sync
%{_bindir}/luma-connect-syncd
%{_bindir}/luma-coeditd
%{_userunitdir}/luma-coeditd.service
%{_datadir}/dbus-1/services/org.projectluma.Coedit1.service
%{_datadir}/dbus-1/interfaces/org.projectluma.Coedit1.xml
%{python3_sitelib}/luma_connect_sync/
%{_userunitdir}/luma-connect-syncd.service
%{_userpresetdir}/85-luma-connect-syncd.preset
%{_datadir}/dbus-1/services/org.projectluma.ConnectSync1.service
%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.Overview.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.AppData.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.ConnectSync1.Records.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.impl.portal.Sync.xml
%{_datadir}/luma-connect-sync/
%{_datadir}/polkit-1/actions/org.projectluma.connect-sync.policy
%{_datadir}/luma/sync/

%changelog
* Sun Nov 29 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.30
- Not signed in to Luma Connect, the service idles instead of losing its sync
  thread on the first pass, and Sync starts on the first call after a sign-in.

* Sat Nov 28 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.29
- An app removed on a device stays removed there; a list that can't be read,
  or every app gone at once, is not taken as removals.
- The receiver's never-sync list wins over an older sender's manifest.
- Chat, call, remote-access and self-syncing apps keep their folders on
  their device; Chromium and Electron cookies, sessions and caches,
  LevelDB locks and machine ids never sync.
- toolkit-accessibility no longer syncs (programs set it).
- Wi-Fi networks sync between every device, TVs included: SSID, security,
  password, hidden, autoconnect, metered and the IP method when it isn't
  per device. Interface, MAC, permissions, static addresses and 802.1X
  certificate files never leave the device; networks marked this device
  only (luma-sync wifi this-device-only NAME), hotspots and certificate
  networks stay. A change is written only when it changes something and
  never drops the network in use; a delete reaches only copies Sync made.
- Passwords: keyring items marked luma:sync=1, or whose schema is listed in
  /usr/share/luma/sync/keychain.d, sync between computers and handhelds.
  Connect, device, SSH, GPG, NetworkManager and browser keys never do. Off
  on TVs, which share only their own apps' sign-ins among TVs. A locked
  keyring is never read; a new, empty one takes the account's items again.
  Streamy stream keys follow between computers; its sign-ins stay.
- Each device lists the apps it has (presence); an app no current device
  has is offered as "Previously used" and no longer installs on its own.
- Data from a newer version of an app waits for this device's app to
  update, asks Depot to look for the update, and says "Waiting for an
  update" (or "Held at this version").
- Native binaries in an app's data folder (ELF) stay with devices of their
  CPU; each CPU keeps its own build of a plugin at the same path.
- An app's window sizes and states (its GSettings keyfile and dconf path)
  stay with each device's screen; the rest of its settings sync.
- Sticky Notes, Maps and Streamy sync their data folders like Flatpaks.
  The RPM ships every list in data/sync (the identity deny list was missing).
- Right after joining, a device asks once whether to use the account's look
  or keep its own (settings wait up to 10 minutes, then use the account's).
  A pass that changes something visible shows one notice: Undo, or Keep on
  this device only. D-Bus: SetJoinChoice, SettingsApplied, UndoSettings,
  ListDeviceOnlySettings, SetSettingDeviceOnly; luma-sync settings.

* Sat Nov 28 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.25
- Universal Clipboard (ADR-062): the shell's newest copy reaches the account's
  other computers and handhelds end-to-end encrypted for two minutes, in a
  "clipboard" zone; a Hub wake reads it at once. Secrets and copies from
  password apps never leave the device. A Clipboard category, on by default.

* Sat Nov 28 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.21
- Sync over a poor link: a new connection gets 45 s, a GET or PUT lost on
  the way is sent again, and a cycle that can't reach the Hub retries after
  10 s (doubling to 5 min) instead of waiting 5 minutes. Hub failures are
  logged at WARNING with their reason, at most once a minute. The status
  says "Can't reach Luma's server" instead of nothing.

* Sat Nov 28 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.20
- App data (app folders) syncs between computers only: never on a TV, on
  handhelds from Phase 3. A conflict card recorded before on such a device
  no longer shows; both copies stay kept.
- A device declared a TV or a phone (/etc/luma-device-class,
  /run/luma/experience) is that class; a phone's device tree chassis-type
  makes it a handheld.
- A conflict card needs the app opened on both devices: a device that never
  ran the app (never synced is not "opened") just takes the newest copy.
- SQLite's -shm index never syncs.

* Fri Nov 27 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.16
- Settings are instant: the service starts with the session, and a synced
  setting changed here goes out 300 ms after the person stops (2 s at
  most), on its own, without the apps and app data pass. One from another
  device is applied as soon as the Hub says so. The service's own writes are
  not sent back; a key that changes more than 5 times a minute waits 30 s.
- The app data pass reads folders about 15 times faster, and never reads
  the folders of apps that don't sync (Steam, browsers, apps turned off).
  Settings' app list re-reads sizes at most every 10 minutes.
- Bursts of changes are one full cycle; retries use jittered backoff.
- A Tablet or Mobile presentation's hidden window controls (button-layout
  ":") no longer sync: the layout kept for Desktop goes out instead, and one
  that arrives on a device in Tablet or Mobile waits there for Desktop.
- A Hub wake lists the zones once for the settings pass and the light
  cycle; a change here reuses that listing. Past 1800 requests in an hour,
  wakes gather for 2-60 s, so a busy hour never reaches the Hub's limit.
- Each thread keeps its Hub connection open between requests.
- For 90 s after the service starts, a synced setting changed without the
  person's input (a login default, a program) gets the account's value back
  instead of going out.
- Settings' background and lock-screen writes for one pick go out together.
- A device approved while nothing asked for the join's progress finishes
  joining from its saved request, or shows the code to compare: never
  "join again".
- Run from a source tree, the service uses that tree's D-Bus interface and
  settings allow-list.

* Fri Nov 27 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.15
- Continuity Camera (ADR-061): a handheld offers its cameras to the
  account's computers in an end-to-end encrypted camera zone; a computer
  asks for one and shows it as a PipeWire camera ("Surface Camera") that
  the camera portal, browsers and Snapshot list. The stream is H.264 over
  mutually pinned TLS 1.3 on the LAN, hardware-encoded where the handheld
  can. ListCameras, UseCamera, StopCamera, SetCameraOffer and
  CamerasChanged on org.projectluma.ConnectSync1, for the Shell and
  Settings only.

* Thu Nov 26 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.14
- The "new recovery key" notice says why: a key the person asked for reads
  "You made a new recovery key", not that a device was removed. The notice
  carries why ("asked" or "removed") for Settings.
- An app's own audio server cookie (config/pulse/cookie) describes this
  device and no longer syncs.

* Thu Nov 26 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.13
- A new recovery key with every device kept: luma-sync recovery-key --replace
  (--dry-run lists who is kept; --in-settings leaves the words for Settings'
  Show new key… and never prints them) and ReplaceRecoveryKey. The old words
  open nothing afterwards. Devices that joined while the old key was valid
  and that this device never counted are removed first.

* Thu Nov 26 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.12
- Apps install in their own transient scope under the person's user
  manager, not inside the sync service: their memory and disk cache are the
  install's, and restarting the service doesn't cut an install short.
- Changed on two devices: a card only when the person opened the app on both
  since they last synced. Otherwise the newest copy is used and the other is
  kept quietly for 30 days.

* Thu Nov 26 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.11
- Continue: the session goes out as it changes (unlock, windows opening,
  closing or changing, every shell snapshot), not on the next sync cycle.
  Suspend publishes under a logind delay lock; what didn't go out is sent as
  soon as the network is back.
- An empty snapshot withdraws the session only when the windows were closed:
  never on lock, suspend, lid, shutdown or log-out, while locked or asleep,
  or in the first two minutes after waking or unlocking.
- GetContinueOffer waits for the network after a wake, then answers from the
  sessions this device holds; ContinueOfferChanged says when another device's
  session arrives.

* Thu Nov 26 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.10
- Callers are named by their process, not their scope: the bus broker's pidfd,
  checked before and after reading /proc, and the executable compared by inode
  with a root-owned file. Key, join and Continue calls answer only GNOME Shell
  or Phosh (owning their bus name) and Settings; a login session no longer
  passes. Test machines may add root-owned programs in
  /etc/luma/connect-sync/callers.d.
- A device's own state no longer syncs as app data: where its windows were
  (.local/state/luma/windows), Flatpak's linker cache (.ld.so) and Depot's
  install history and update holds. Synced, they made a conflict every time
  an app was used on two devices.
- Exclusions may name a path from the top of the app's folder.
- Flatpak apps are named as their desktop file names them, not by their ID.
- A setting put back to its old value within two minutes of another
  device's change being applied gets that change again instead of sending
  the old value with a newer clock (a wallpaper reverted this way and won).
  The second time it is the person's change.

* Wed Nov 25 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.9
- GetState says whether the account has Sync, whether this device is a member,
  its name and when the recovery key was saved; GetRestore rows name the device
  each app came from and, while its data comes over, its size.
- A removed device's attention says when the removal was first seen.
- ListConflicts lists the copies kept on this device; UseVersion puts one back.
- ProbeAccount: one look at the account when the person turns Sync on (the
  service is inert until then), so Settings knows to join or set up.

* Wed Nov 25 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.7
- Sync for apps (ADR-057): org.projectluma.impl.portal.Sync for the Sync
  portal; app identity from the deployed commit's signature against the
  signed app registry; keep-both records, assets and leases with a
  coalescing outbox, quotas and rate limits from the registry; suspend,
  revoke and purge; the app directory; daily anonymous usage reports with
  RFC 9578 tokens. Nothing reaches the network until Sync is on.

* Tue Nov 24 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.5
- Settings, Appearance, Same wallpaper everywhere and Keyboard sync
  (ADR-054 §3): only keys in /usr/share/luma/sync/settings.d/*.toml, one
  record each, newest change wins (hybrid logical clock), checked against this
  device's schema before writing. Language, region, clock, accessibility, dark
  mode, accent and keyboard layouts go to every class; the rest only between
  devices of the same class. A wallpaper from the home folder travels as an
  encrypted blob; a joining device takes the account's settings.
- A change to a synced setting wakes a cycle within a second.
- Engine.save_many: one request for many records of a zone.
- The first cycle after Sync is turned on says Syncing.
- luma-sync setup and revoke --new-recovery-key claim the --words-file
  before the key is made: a file that exists or can't be created leaves Sync
  as it was, so a recovery key is never made with nowhere to go.

* Tue Nov 24 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.4
- Every run of an app is seen, however short: Flatpak instances are tracked
  by instance id and store apps by their runtime folder, with a file monitor
  so the look happens at once. A change made in a short run used to wait for
  the five-minute look.
- The sign-in helper's own runs are known by the instance id Flatpak reports
  (--instance-id-fd), not by a 10-second window that also hid the person
  closing the app.
- Newer state that waited on an open app is applied once the app is quiet,
  whether or not its close was seen.
- An account the Hub doesn't admit yet (owner-only) gets "Sync isn't open
  to this account yet." instead of a failed cycle.

* Tue Nov 24 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.3
- Continue (ADR-055): this device's session snapshot is kept for the
  account's other computers and handhelds in the continue zone, sealed again
  to each eligible member's key (never a TV); GetContinueOffer,
  TakeContinue, DeclineContinue, PublishContinue, ClearContinue.

* Mon Nov 23 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.2
- Ships the S2 chain fix (#580): no device added during a pending removal
  gets the next key when the recovery key is replaced.
- Never-synced files nested in an app's folder (its keyring file, locks)
  survive an update; join exits once join-confirm took the approval.
- In the image: off until the person turns Sync on (no Hub contact before);
  the command is luma-sync (luma-connect-sync is prairie-core's Connect sync).
* Mon Nov 23 2026 Project Luma <dev@projectluma.org> - 0.2.1-1.luma.1
- Re-review fixes: approve checks and wraps from one request; capped, visible
  join answers; the joining device waits for the person's confirmation;
  replaced recovery keys are shown; late recovery joins are dropped; the
  zone generation floor covers every zone; signed requests.

* Sun Nov 22 2026 Project Luma <dev@projectluma.org> - 0.2.0-1.luma.1
- Security review fixes, wire format 2: signed membership, approvals bound to
  the joining device's keys, signed bundles with removed devices, zone key
  generation floor, owner-scoped app zones, fixed 1 MiB blocks with Padmé
  padding, sealed tombstones, keys sealed with systemd-creds --user.
* Sun Nov 22 2026 Project Luma <dev@projectluma.org> - 0.1.0-1.luma.1
- Phase 1 of ADR-054: keys, join, installed apps and closed-app state.
