# SPDX-License-Identifier: Apache-2.0

%global use_source_date_epoch_as_buildtime 1

Name:           luma-mods
Version:        0.1.0
Release:        1.luma.38%{?dist}
Summary:        Project Luma Mod inspection and lifecycle foundation
License:        Apache-2.0
URL:            https://github.com/SimplyLuma/luma
BuildArch:      noarch

Source0:        luma-mods.tar.gz
Source1:        LICENSE.md

BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
BuildRequires:  python3-gobject-base
BuildRequires:  squashfs-tools
BuildRequires:  erofs-utils
Requires:       python3
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       luma-developer-platform >= 0.1.0-1.luma.100
Requires:       polkit
Requires:       luma-application-installer >= 0.1.0-1.luma.55
Recommends:     python3-tuf >= 7
Recommends:     python3-sigstore

%description
Strict Luma Mod manifest inspection, capability planning, trust verification,
host inventory, crash-safe state, bounded preference lifecycle, adaptive review
UI, and a closed-by-default system-composition boundary. No privileged Mod
backend is enabled by this package.

%prep
%autosetup -n luma-mods/src/luma-mods
cp %{SOURCE1} LICENSE.md

%build

%install
install -d %{buildroot}%{python3_sitelib}/luma_mods
install -m 0644 luma_mods/*.py %{buildroot}%{python3_sitelib}/luma_mods/
install -D -m 0755 bin/luma-mod %{buildroot}%{_bindir}/luma-mod
install -D -m 0755 bin/luma-mods %{buildroot}%{_bindir}/luma-mods
install -D -m 0755 bin/luma-mod-author %{buildroot}%{_bindir}/luma-mod-author
install -D -m 0755 bin/luma-mod-catalog-author %{buildroot}%{_bindir}/luma-mod-catalog-author
install -D -m 0755 bin/luma-mod-catalog-ceremony %{buildroot}%{_bindir}/luma-mod-catalog-ceremony
install -D -m 0755 bin/luma-mod-catalog-accept %{buildroot}%{_bindir}/luma-mod-catalog-accept
install -D -m 0755 bin/luma-mod-review %{buildroot}%{_bindir}/luma-mod-review
install -D -m 0755 bin/luma-mod-recover %{buildroot}%{_bindir}/luma-mod-recover
install -D -m 0755 bin/luma-mod-data %{buildroot}%{_bindir}/luma-mod-data
install -D -m 0755 bin/luma-mod-sysext-units %{buildroot}%{_libexecdir}/luma-mod-sysext-units
install -D -m 0755 bin/luma-mod-builtin %{buildroot}%{_libexecdir}/luma-mod-builtin
install -D -m 0755 bin/luma-mod-session %{buildroot}%{_libexecdir}/luma-mod-session
install -D -m 0755 bin/luma-mod-session-trial %{buildroot}%{_libexecdir}/luma-mod-session-trial
install -D -m 0644 data/luma-mod-session-trial.service %{buildroot}%{_unitdir}/luma-mod-session-trial.service
for unit in luma-session-scope-restore.service luma-mod-session-notice.service; do
  install -D -m 0644 data/$unit %{buildroot}%{_userunitdir}/$unit
done
install -d %{buildroot}%{_userunitdir}/graphical-session.target.wants
ln -s ../luma-mod-session-notice.service \
  %{buildroot}%{_userunitdir}/graphical-session.target.wants/luma-mod-session-notice.service
install -D -m 0644 data/90-luma-mods-loop.rules %{buildroot}%{_udevrulesdir}/90-luma-mods-loop.rules
for unit in luma-mod-builtin.service luma-mod-builtin-recover.service luma-mod-builtin-recover-early.service \
            luma-mod-free.service luma-mod-free.timer; do
  install -D -m 0644 data/$unit %{buildroot}%{_unitdir}/$unit
done
install -d %{buildroot}%{_unitdir}/sysinit.target.wants
ln -s ../luma-mod-builtin-recover-early.service \
  %{buildroot}%{_unitdir}/sysinit.target.wants/luma-mod-builtin-recover-early.service
install -d %{buildroot}%{_unitdir}/graphical.target.wants
ln -s ../luma-mod-builtin-recover.service \
  %{buildroot}%{_unitdir}/graphical.target.wants/luma-mod-builtin-recover.service
# The rollback drill's extension: never enabled outside the drill.
install -d %{buildroot}%{_prefix}/lib/luma/mods/drill
# An image, like every built-in layer: a directory below /usr cannot merge.
# Fixed times match the manifest's sha256; mksquashfs refuses them beside
# rpmbuild's SOURCE_DATE_EPOCH.
env -u SOURCE_DATE_EPOCH mksquashfs data/drill/luma-mod-drill %{buildroot}%{_prefix}/lib/luma/mods/drill/luma-mod-drill.raw \
  -noappend -quiet -no-progress -reproducible -mkfs-time 0 -all-time 0 -all-root \
  -xattrs-exclude '.*' -pf data/drill/luma-mod-drill.pseudo
install -m 0644 data/drill/luma-mod-drill.json %{buildroot}%{_prefix}/lib/luma/mods/drill/luma-mod-drill.json
install -D -m 0755 bin/luma-mod-system-health %{buildroot}%{_bindir}/luma-mod-system-health
install -D -m 0755 bin/luma-mod-transaction-service \
  %{buildroot}%{_libexecdir}/luma-mod-transaction-service
install -D -m 0644 README.md %{buildroot}%{_pkgdocdir}/README.md
install -D -m 0644 data/org.projectluma.Mods.desktop \
  %{buildroot}%{_datadir}/applications/org.projectluma.Mods.desktop
install -d %{buildroot}%{_datadir}/luma/mods/catalog/manifests
install -d %{buildroot}%{_datadir}/luma/mods/catalog/profiles
install -m 0644 catalog/manifests/*.json \
  %{buildroot}%{_datadir}/luma/mods/catalog/manifests/
install -m 0644 catalog/profiles/*.json \
  %{buildroot}%{_datadir}/luma/mods/catalog/profiles/
install -D -m 0644 data/luma-mod-recover.service \
  %{buildroot}%{_userunitdir}/luma-mod-recover.service
install -D -m 0644 data/luma-mod-profiles.service \
  %{buildroot}%{_userunitdir}/luma-mod-profiles.service
install -D -m 0644 data/org.projectluma.ModProfiles1.service \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.ModProfiles1.service
install -D -m 0644 data/luma-mod-transactions.service \
  %{buildroot}%{_unitdir}/luma-mod-transactions.service
install -D -m 0644 data/luma-mod-data.service %{buildroot}%{_unitdir}/luma-mod-data.service
install -D -m 0644 data/luma-mod-sysext-units.service %{buildroot}%{_unitdir}/luma-mod-sysext-units.service
install -D -m 0644 data/luma-mod-caches.service %{buildroot}%{_unitdir}/luma-mod-caches.service
install -D -m 0644 data/10-luma-loop.conf %{buildroot}%{_unitdir}/systemd-sysext.service.d/10-luma-loop.conf
install -D -m 0644 data/10-luma-loop.conf %{buildroot}%{_unitdir}/systemd-sysext@.service.d/10-luma-loop.conf
install -d %{buildroot}%{_unitdir}/sysinit.target.wants
ln -s ../luma-mod-sysext-units.service \
  %{buildroot}%{_unitdir}/sysinit.target.wants/luma-mod-sysext-units.service
ln -s ../luma-mod-caches.service \
  %{buildroot}%{_unitdir}/sysinit.target.wants/luma-mod-caches.service
for unit in luma-mod-boot-observe.service luma-mod-boot-promote.service \
  luma-mod-boot-watchdog.service luma-mod-boot-watchdog.timer; do
  install -D -m 0644 data/$unit %{buildroot}%{_unitdir}/$unit
done
install -D -m 0644 data/org.projectluma.ModTransactions1.service \
  %{buildroot}%{_datadir}/dbus-1/system-services/org.projectluma.ModTransactions1.service
install -D -m 0644 data/org.projectluma.ModTransactions1.conf \
  %{buildroot}%{_datadir}/dbus-1/system.d/org.projectluma.ModTransactions1.conf
install -D -m 0644 data/org.projectluma.ModTransactions1.xml \
  %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.ModTransactions1.xml
install -D -m 0644 data/org.projectluma.mods.policy \
  %{buildroot}%{_datadir}/polkit-1/actions/org.projectluma.mods.policy
install -d %{buildroot}%{_userunitdir}/graphical-session-pre.target.wants
ln -s ../luma-mod-recover.service \
  %{buildroot}%{_userunitdir}/graphical-session-pre.target.wants/luma-mod-recover.service
ln -s ../luma-session-scope-restore.service \
  %{buildroot}%{_userunitdir}/graphical-session-pre.target.wants/luma-session-scope-restore.service
install -d %{buildroot}%{_unitdir}/multi-user.target.wants
ln -s ../luma-mod-boot-observe.service \
  %{buildroot}%{_unitdir}/multi-user.target.wants/luma-mod-boot-observe.service
ln -s ../luma-mod-data.service \
  %{buildroot}%{_unitdir}/multi-user.target.wants/luma-mod-data.service
install -d %{buildroot}%{_unitdir}/graphical.target.wants
ln -s ../luma-mod-boot-promote.service \
  %{buildroot}%{_unitdir}/graphical.target.wants/luma-mod-boot-promote.service
ln -s ../luma-mod-session-trial.service \
  %{buildroot}%{_unitdir}/graphical.target.wants/luma-mod-session-trial.service
install -d %{buildroot}%{_unitdir}/timers.target.wants
ln -s ../luma-mod-boot-watchdog.timer \
  %{buildroot}%{_unitdir}/timers.target.wants/luma-mod-boot-watchdog.timer

%check
PYTHONPYCACHEPREFIX=%{_builddir}/pycache \
  %{python3} -m py_compile luma_mods/*.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_profile_boundary.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_builtin.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_layer_guard.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_desktops.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_sessions.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_refs.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_drop_data.py
PYTHONPATH=$PWD %{python3} ../../tests/unit/test_luma_mods_profile_client.py

%files
%license LICENSE.md
%doc %{_pkgdocdir}/README.md
%{_bindir}/luma-mod
%{_bindir}/luma-mods
%{_bindir}/luma-mod-author
%{_bindir}/luma-mod-catalog-author
%{_bindir}/luma-mod-catalog-ceremony
%{_bindir}/luma-mod-catalog-accept
%{_bindir}/luma-mod-review
%{_bindir}/luma-mod-recover
%{_bindir}/luma-mod-data
%{_libexecdir}/luma-mod-sysext-units
%{_libexecdir}/luma-mod-builtin
%{_libexecdir}/luma-mod-session
%{_libexecdir}/luma-mod-session-trial
%{_unitdir}/luma-mod-session-trial.service
%{_unitdir}/graphical.target.wants/luma-mod-session-trial.service
%{_userunitdir}/luma-session-scope-restore.service
%{_userunitdir}/graphical-session-pre.target.wants/luma-session-scope-restore.service
%{_userunitdir}/luma-mod-session-notice.service
%{_userunitdir}/graphical-session.target.wants/luma-mod-session-notice.service
%{_udevrulesdir}/90-luma-mods-loop.rules
%{_unitdir}/luma-mod-builtin.service
%{_unitdir}/luma-mod-builtin-recover.service
%{_unitdir}/luma-mod-builtin-recover-early.service
%{_unitdir}/luma-mod-free.service
%{_unitdir}/luma-mod-free.timer
%{_unitdir}/sysinit.target.wants/luma-mod-builtin-recover-early.service
%{_unitdir}/graphical.target.wants/luma-mod-builtin-recover.service
%{_prefix}/lib/luma/mods/drill/
%{_bindir}/luma-mod-system-health
%{_libexecdir}/luma-mod-transaction-service
%{python3_sitelib}/luma_mods/
%{_datadir}/applications/org.projectluma.Mods.desktop
%{_datadir}/luma/mods/catalog/
%{_userunitdir}/luma-mod-recover.service
%{_userunitdir}/luma-mod-profiles.service
%{_datadir}/dbus-1/services/org.projectluma.ModProfiles1.service
%{_userunitdir}/graphical-session-pre.target.wants/luma-mod-recover.service
%{_unitdir}/luma-mod-transactions.service
%{_unitdir}/luma-mod-boot-observe.service
%{_unitdir}/luma-mod-boot-promote.service
%{_unitdir}/luma-mod-boot-watchdog.service
%{_unitdir}/luma-mod-boot-watchdog.timer
%{_unitdir}/multi-user.target.wants/luma-mod-boot-observe.service
%{_unitdir}/luma-mod-data.service
%{_unitdir}/multi-user.target.wants/luma-mod-data.service
%{_unitdir}/luma-mod-sysext-units.service
%{_unitdir}/sysinit.target.wants/luma-mod-sysext-units.service
%{_unitdir}/luma-mod-caches.service
%{_unitdir}/systemd-sysext.service.d/
%{_unitdir}/systemd-sysext@.service.d/
%{_unitdir}/sysinit.target.wants/luma-mod-caches.service
%{_unitdir}/graphical.target.wants/luma-mod-boot-promote.service
%{_unitdir}/timers.target.wants/luma-mod-boot-watchdog.timer
%{_datadir}/dbus-1/system-services/org.projectluma.ModTransactions1.service
%{_datadir}/dbus-1/system.d/org.projectluma.ModTransactions1.conf
%{_datadir}/dbus-1/interfaces/org.projectluma.ModTransactions1.xml
%{_datadir}/polkit-1/actions/org.projectluma.mods.policy

%changelog
* Thu Dec 31 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Android and Mods merge on drives with 4096-byte sectors.
- An extension image that does not open no longer keeps the others from merging.

* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.37
- A desktop chosen in Mods is signed in to with luma-hold where it is installed:
  from then on desktops change under open apps.

* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.36
- Signing in without a Mod no longer starts the recovery of Mods.

* Sun Dec 27 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.35
- The system caches are no longer rebuilt at every start: a desktop Mod the OS
  only offers made the image's own Mod set look changed.

* Mon Dec 14 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.34
- ModTransactions1.UseDesktop: the person's next session is a turned-on desktop
  Mod or Prairie, and the current one ends. ListDesktops says "use": true.
- Session trial: a first start still loading from a slow disk gets up to 240 s;
  the note about a failed desktop is in /var/lib/luma/mod-notices, where the
  person's session can read it; the last desktop off drops every trial record.
- polkit restarts after a merge change when it misses the merged actions.
- A turned-off desktop's image is freed once its last holder exits
  (luma-mod-free.timer).

* Sun Dec 13 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.33
- Mod data goes to the /var the system runs on, also when /var is a subvolume
  or a file system of its own; it is copied where it can't be a hard link.

* Sat Dec 12 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.32
- Turning a desktop Mod off: a template unit is asked about by its loaded
  instances (the GNOME Mod's shell unit rolled every off back); units and
  D-Bus services another merged Mod ships stay; the session trial's records
  for the Mod go.
- Session trial: a session whose shell answered is not a failed start. A shell
  that comes up and ends within 30 s three times in a row still goes back to
  Prairie.
- A desktop Mod's session is known by its session file name.
- luma-mods session works for the person, not only root.

* Sun Dec 06 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.28
- Layer guard (luma_mods.layer_guard), shared with Depot's Mod review and the
  image build: refuses a layer that changes a base directory's owner, group
  or mode (overlayfs takes them from the top layer), puts a directory over a
  base file or symlink, carries an undeclared setuid, setgid, world-writable,
  non-root or device entry, or ships a generated cache over the base's own
  (MIME database, compiled schemas, base icon theme caches, ld.so.cache, font
  and module caches). Squashfs, EROFS and GPT images are read without
  mounting.
- Built-in reinstall runs the guard against the booted commit before
  anything changes.
- The guard reads extended attributes and refuses POSIX ACLs, overlay
  markers and file capabilities the manifest does not declare.
- System caches for the merged Mods (luma_mods.system_caches): every merge
  and unmerge rebuilds the MIME database, compiled schemas, base icon theme
  caches and font caches from the merged /usr into a cache layer under
  /run/extensions (only caches that differ from the base's);
  luma-mod-caches.service rebuilds it at boot. Every merge path reloads the
  system and user managers and the system and session buses.

* Sun Dec 06 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.27
- Built-in Mods: ModTransactions1 ListBuiltin, GetBuiltinTransaction,
  RemoveBuiltin and ReinstallBuiltin (polkit change-builtin); the work runs
  in luma-mod-builtin.service: journaled, health-checked after every merge
  and unmerge, whole-state rollback before the commit point, data freed after.
- Gate: a forced-failure rollback drill on a drill extension must pass on the
  booted deployment before any built-in Mod change.
- Interrupted changes are rolled back (before systemd-sysext merges at boot)
  or finished forward.
- ModTransactions1 admits the signed Depot Flatpak (its deployment checked
  like Mods') and a host Depot, for built-in Mods only.
- Built-in changes start only the units the layer enables (never a target,
  which stopped gdm), reach user managers with the runner's stderr (a
  captured stderr made every user-scope call fail), unmerge before merging,
  and fail the removal check while a user manager still has a unit loaded.
- Removal drops the run-time state the Mod declares (state directories with
  its data, run-time files such as the Android network's DHCP leases always),
  the emptied data checkout parent, and per-user data in root's home too.
- The drill image is built without rpmbuild's SOURCE_DATE_EPOCH.

* Sat Dec 05 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.26
- luma-mod-data: check out each enabled built-in Mod's data ref (from the
  local repository, rebuilt from an older OS deployment, or pulled from the
  OS remote) and switch to it only after every file matches the manifest.
- luma-mod-sysext-units: start the units merged system extensions enable,
  which the boot transaction computed before systemd-sysext merged /usr.

* Wed Nov 25 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.25
- ModTransactions1 holds its caller by pidfd; a ProcessFD the bus names but
  doesn't deliver is refused; only a bus that offers none falls back to the
  pid and its start time.
- ModTransactions1 answers only the signed Mods app, the host Mods gallery
  and root, checked by process before anything else; GetStatus is theirs only.
  Stage, Activate and Rollback are refused while system Mods are closed,
  before polkit is asked, so no admin prompt appears.
- ModProfiles1 checks that the caller is Mods before it takes an operation
  slot; one check per caller at a time.

* Fri Sep 04 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.20
- The Mods gallery and review are the Application Kit's window

* Fri Aug 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.19
- Rebuild system Mod authority from the protected catalog inside the root service
- Derive hardware and kernel compatibility from protected host identity sources
- Admit TUF payloads into the content store with independent digest verification
- Replace client-authored deployment JSON with reviewed Mod and composition identities

* Fri Aug 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.18
- Connect the graphical Gallery to live TUF catalog review and installation
- Acquire preference profiles as digest-bound TUF evidence targets
- Revalidate the exact catalog composition immediately before each write

* Fri Aug 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.17
- Bind verified preference installs to a live TUF catalog admission
- Recompute catalog snapshot identities and enforce delegated target namespaces
- Bind declarative preference profiles to their reviewed manifest digest

* Fri Aug 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.16
- Bind kernel-facing Mods to exact hardware and kernel identities
- Add deterministic review/authorization locks for image-time Mod composition
- Permit recovery-gated Luma Verified hardware payloads at the kernel boundary

* Thu Aug 27 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.15
- Add explicit active-provider ownership and replacement planning
- Reject incomplete or undeclared desktop-experience provider transitions
- Surface deterministic old-to-new provider changes in CLI and graphical review

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.14
- Add role-bound catalog ceremony and signed-staging acceptance tooling
- Hold every automatic update outside its verified reviewed envelope
- Show exact dependency selections and add the Surface Pro 9 qualification gate

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.13
- Materialize verified same-inode .rpm names for rpm-ostree local-artifact parsing.

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.12
- Pass verified absolute RPM paths to rpm-ostree's supported install syntax.

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.11
- Unwrap and strictly validate Gio's nested PolicyKit method result

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.10
- Correct the typed PolicyKit CheckAuthorization GVariant tuple
- Return a closed D-Bus error for GLib/type construction failures

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.9
- Create the protected Mods state directory before boot-health isolation
- Bind recovery readiness to the health unit actually shipped by the package

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.8
- Add crash-safe known-good/candidate deployment journaling
- Add fixed boot observation, promotion, and rollback watchdog units
- Add deterministic catalog target assembly for offline TUF signing

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.7
- Fix adaptive gallery page expansion and mutually exclusive navigation
- Prevent the RPM builder container from inheriting and retaining the build lock

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.6
- Add deterministic Mod authoring init, lint, plan, and evidence commands

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.5
- Add the narrow polkit/D-Bus system transaction boundary
- Keep rpm-ostree activation closed until recovery readiness is proven

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.4
- Add the adaptive Mods gallery and graphical lifecycle actions

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.3
- Add the complete bounded preference lifecycle to the CLI
- Ship the built-in Green Dock pilot and its supported Prairie dock API record

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Recover interrupted preference transactions automatically before a session
- Keep the runtime-consumed preference-domain registry empty until an API lands

* Sat Aug 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Add strict Mod inspection, planning, publisher verification, and host inventory
- Add crash-safe preference lifecycle with exact rollback and dependency ownership
- Keep privileged system composition closed until recovery and D-Bus gates pass
