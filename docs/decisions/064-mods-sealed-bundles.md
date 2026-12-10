# ADR-064: Mods are sealed bundles

- **Status:** Proposed
- **Date:** 2026-12-05
- **Owner:** Project Luma
- **Review basis:** ADR-052 (one app model; Amendment 1 chose signed `systemd-sysext` images with a `systemd-confext` part for system modules, rpm-ostree layering only as a fallback), `src/luma-mods` (manifest schema, closed system boundary), systemd 259 (`systemd-sysext`, `systemd-confext`), ostree 2026.4.

## Context

A Mod may reach deep into the system: a desktop environment, Android, a Windows or macOS
subsystem. Unlike an app it can't live in a sandbox. Two such Mods must still stack without
breaking the system, and removing one must be exact: here is where it lives; remove it and
it's gone. Nothing may be scattered through the base that later needs cleaning.

## Decision

1. **A Mod is a sealed bundle.** Its files arrive only as Mod-owned layers: a system extension
   (sysext) for `/usr` and `/opt`, and large data as a signed OSTree ref. A Mod never writes
   `/etc` (see "No configuration extension" below). Nothing is copied or patched into the base. Runtime state lives
   only in declared, Mod-owned directories (`/var/lib/<mod>`, per user
   `~/.local/share/<mod>`), created by the Mod's own tmpfiles or `StateDirectory=`.
2. **Every effect is declared.** The manifest lists the Mod's files (computed from each layer at
   build), services, D-Bus names, kernel features, SELinux modules, users and the provider slots
   it fills. The engine refuses a Mod whose layers hold anything undeclared.
3. **Stacking is checked before anything changes.** Two Mods that provide the same path, D-Bus
   name, unit or user conflict at plan time, never at run time. Exclusive roles (session and
   compositor, display manager, shell, keyboard, audio server) are provider slots with exactly
   one active provider, swapped only through an explicit `replaces` the person sees. Mods may
   depend on other Mods explicitly.
4. **The base never depends on a Mod.** Base code offers only generic extension points (an
   app-format handler, a session slot, a settings-page slot, the data-ref provisioner) that are
   inert when no Mod fills them. Where a technical limit forces a Mod-specific piece into the
   base, the Mod's manifest lists it as *base-carried*, it is inert without the Mod, and it is
   reviewed.
5. **Removal is exact.** Remove means: stop the Mod's services, unmerge its layers, drop its
   OSTree ref, and remove its state directories (the person's data is kept by default and
   deleted only by choice). A removal test proves zero leftovers: file tree, units, users,
   D-Bus names, and the `/etc` diff.
6. **Mods version against base interfaces**, not base internals (the `min-host-*` contract). An
   OS update never silently breaks a Mod: an incompatible Mod is held with a clear message, and
   every change is rollback-safe.
7. **Apps stay apps.** A desktop-environment Mod brings the session, shell and settings
   integration. Its applications are ordinary apps under ADR-052, not part of the Mod.
8. **Third-party Mods use the same mechanism** with the same containment and checks. Trust
   differs, not the rules: high-impact kinds (`core-system`, compatibility runtimes,
   experiences) need publisher identity and deeper Depot review. There is no hook or
   shell-command escape hatch.

## The layer guard

A merged layer can break the base without replacing a single base file: overlayfs gives a
merged directory the owner, group and mode of the topmost layer that has it. A KDE Mod
prototype shipped `/usr/share/mime` as `0700`; while it was merged no program outside root
could read the MIME database, so GNOME lost its wallpaper and icons. The same image had 337
directories carrying the build server's setgid group.

`src/luma-mods/luma_mods/layer_guard.py` is one check, run in three places with the same code:
the image build (on every built-in layer, against the image's own tree), the built-in engine
(before a reinstall merges, against the booted commit in `/sysroot/ostree/repo`) and Depot's
Mod review (`tools/depot-review`, format `mod`, against a listing of the published base per
CPU). It refuses a layer that:

- gives a directory the base also has a different owner, group or mode, or puts a directory
  where the base has a file or symlink (or the other way round; `/usr/sbin` is a symlink);
- carries a setuid, setgid, world-writable or non-root entry that the manifest does not declare
  with exactly that mode in `special_modes` (path, `mode`, optional `uid`/`gid`, `reason`), or
  any device node (an overlay whiteout is one). A base directory's metadata cannot be declared;
- ships a generated cache over the base's copy: the shared MIME database (only package XML in
  `/usr/share/mime/packages` is allowed), `gschemas.compiled`, a base icon theme's
  `icon-theme.cache`, `ld.so.cache`, fontconfig caches, `mimeinfo.cache`, the GIO module,
  gdk-pixbuf loader and GTK input-method caches and `hwdb.bin`. They freeze the base as it was
  when the Mod was built. The Mod ships the inputs; Luma regenerates.

- carries extended attributes that change the merged view: a POSIX ACL
  (`system.posix_acl_access`/`_default`; a build host's default ACLs leaked into a COSMIC and a
  KDE image, on `/usr` itself), an overlay marker (`trusted.overlay.*`, `user.overlay.*`: an
  opaque directory or whiteout hides base files, a redirect points elsewhere), or file
  capabilities (`security.capability`) the manifest does not declare with exactly those in
  `capabilities` (`{"/usr/bin/kwin_wayland": "cap_sys_nice=ep"}`, getcap's form). SELinux
  labels are expected.

Layers are read without mounting or running anything: directories, squashfs (gzip, xz, lzma,
zstd) and EROFS images (inline, shared and long-prefix xattrs), bare or in a GPT disk image.
An image the reader can't read (other compressors, EROFS 48-bit or metabox layouts) is refused.
Android declares one special mode, lxc's setuid `lxc-user-nic`.

## System caches for the merged set

A Mod ships cache inputs (MIME package XML, schema XML, icons, fonts), never the caches. After
every merge and unmerge the engine (`luma_mods/system_caches.py`) rebuilds, from the merged
`/usr`, the MIME database (`update-mime-database`), `gschemas.compiled`
(`glib-compile-schemas`), the icon cache of each base icon theme whose file names changed
(`gtk-update-icon-cache`, run on a tree of symlinks) and fontconfig's caches for font
directories whose cache no longer matches (`fc-cache` with a generation config whose first
cache directory is a scratch one). Only files whose bytes differ from the base's go into one
more system extension, a directory at `/run/extensions/luma-mods-caches`, with the merged
view's directory owners, modes, times and SELinux labels and the label of the file each one
replaces. The order is unmerge, drop the cache layer, merge the Mods, build, and (only when a
cache differs) merge again with the cache layer. With no Mod inputs merged there is no cache
layer, so every cache is the base's byte for byte. Nothing is written into the deployment's
`/usr` (composefs, read-only) and nothing persists: at boot `luma-mod-caches.service` rebuilds
the layer after `systemd-sysext.service` merged the enabled Mods. The generators reproduce the
base's own caches byte for byte from the base's inputs (checked on 20261204.1), so a cache that
differs differs because of a Mod. `ld.so.cache` is not rebuilt by the engine: it lives in `/etc`,
Mods carry no `/etc` (so no `ld.so.conf.d`), and ld.so finds libraries in the default
directories without it; at boot systemd's own `ldconfig.service` (`ConditionNeedsUpdate=/etc`)
rebuilds it whenever the merged set changed, since systemd-sysext gives the merged `/usr` the
merge time. The cache layer is not a Mod: `merged_extensions()` leaves it out and no Mod may take its
name. A cache that does not build (a broken schema) fails the transaction's health check, so
the change rolls back.

After the merge every service manager and message bus rereads its unit and D-Bus service
files through its own reload call: `systemctl daemon-reload` and `ReloadConfig` on the system
bus, and the same for each user manager and session bus that `loginctl` lists (the login
screen's included). A Mod's user units and session services work without a new login, and a
removed Mod's are gone. `luma-mod-builtin refresh` does the same for a layer linked or
unlinked outside a transaction.

## Built-in Mods (first-party, shipped in the OS)

A built-in Mod is resolved and built in the **same compose** as the OS, so its code always
matches the base it runs on:

- `config/mods/<name>/mod.json` names the Mod's packages, its data packages and its
  base-carried pieces. The package step installs the Mod's packages in the base transaction;
  `image/luma-desktop/scripts/build-mod-layers.py` then moves every file they own into
  a layer directory, turns `/etc/systemd` enablement and
  drop-ins into vendor units inside the sysext, keeps any other `/etc` file the Mod declares
  (`etc_files`, each with the reason it is not needed in `/etc`) as a factory default under the
  sysext's `/usr/share/factory/etc`, refuses an undeclared one, records `/var` directories as the Mod's own
  tmpfiles, refuses if any base package requires a Mod package, drops the Mod's packages from
  the base rpm database, and writes `/usr/share/luma/mods/builtin/<name>.json` with each layer's
  computed file list. The build inventory (`packages-installed.tsv`, SBOM) still lists the
  Mod's packages.
- `finalize-image.sh` packs each layer into `/usr/lib/luma/mods/available/sysext/<name>.raw`
  (squashfs, reproducible, times zeroed, each file labelled with the image policy's SELinux
  context for the path it takes once merged; the manifest records the image's sha256). A
  directory layer below `/usr` cannot work: it would be an overlay lower layer inside another
  lower layer (`/usr`), which overlayfs refuses with ELOOP (measured on a 20261205.71 VM).
  The images live inside the OS commit, so the OS commit's GPG signature covers them and an OS
  rollback brings back the matching layers. Enabled = `/etc/extensions/<name>.raw` links to it. `extension-release.<name>` carries
  the OS `ID` and `VERSION_ID` plus the build's `IMAGE_VERSION`. Signed dm-verity raw images
  need their own signing key; that is a separate decision for third-party Mods.
- **No configuration extension.** On Luma's OSTree `/etc` (a writable bind of the deployment's
  `etc`, `/` on composefs) `systemd-confext` cannot work: its default merge mounts `/etc`
  read-only and `noexec`; `--mutable=yes` sends every later `/etc` write of the whole system to
  `/var/lib/extensions.mutable/etc`, outside the deployment's `/etc` and the OSTree 3-way merge,
  and the writes vanish from `/etc` at unmerge; an upper layer on the real `/etc` is refused
  ("parent directory of the upperdir is in a different filesystem"). Measured on a 20261204.1
  VM (systemd 259). `systemd-confext.service` also never looks in `/etc/confexts`.
- **Units inside a sysext.** The boot transaction is computed before `systemd-sysext.service`
  merges `/usr`, so units a sysext enables through its own vendor `.wants` directories are not
  started (measured: a test unit stayed inactive). `luma-mod-sysext-units.service` (luma-mods,
  `sysinit.target`, after `systemd-sysext.service`, inert without extensions) reloads PID 1 and
  starts again each target that is active or has a start job queued, which pulls in the new
  wants (measured: the test unit started 1 s later in the same boot). The same command runs
  after a live merge. User units need nothing: user managers start after the merge.
- Enabled means a link `/etc/extensions/<name>`. A default-on Mod ships the link in the
  image's `/etc`. `/etc` is per deployment and 3-way merged, so the
  person's choice survives updates and an OS rollback restores the matching state.
- **Data** (a Mod's data package) is never installed in the image. Export builds one commit per
  data set from the package payload on `luma/mods/<major>/<arch>/<data>/<channel>`, signed with
  the OS release key and published beside the OS ref. The commit is deterministic (fixed
  timestamp, metadata, bindings to every channel's ref, and the OS policy's labels on the
  package's own paths), so an unchanged package costs nothing at export or publish, and its
  file objects are the objects older OS commits already hold. The image's manifest pins the
  SHA-256 of every data file from the package header.
- On a device, `luma-mod-data.service` (luma-mods) checks the data out with hard links into the
  Mod's state directory, from the local repository, from the installer's copy, rebuilt from an
  older OS deployment (an update from a release with the data in `/usr`, offline, nothing
  downloaded), or by pulling the published ref. It switches `current` only after every file
  matches the signed manifest.
- `luma-mod-data remove <name>` stops the Mod's system and user units first (a unit keeps
  running after its files leave `/usr`), then drops the enable link, refreshes the merge,
  reloads the managers, deletes the Mod's data ref and checkout and lets `ostree admin cleanup`
  free what nothing else holds; the person's state stays unless `--delete-data`. `enable`
  reverses it live (merge, reload, data, `luma-mod-sysext-units`).

## Desktop Mods (first-party, downloaded)

A desktop Mod (KDE Plasma, COSMIC, Hyprland, Cinnamon, GNOME) is not in the OS commit and not on
the installer. Each is still built against exactly one OS commit:

- The OS offers it: the image build writes `/usr/share/luma/mods/desktops/<name>.json` (identity,
  title, summary, ref template) for every `config/mods/<name>/desktop-mod.conf`, so the offer is
  covered by the OS commit's signature.
- Export builds each desktop Mod against the candidate (`scripts/os/export-desktop-mods.sh`:
  `scripts/mods/desktop/build.sh` on a host of the candidate's CPU) and commits `<name>.raw` and
  `<name>.json` on `luma/mods/<major>/<arch>/<name>/<channel>`, signed with the OS release key,
  bound to that ref and the OS collection, its parent the previous published build. Metadata names
  the OS commit and build it was made for. `publish-channel.sh` publishes these refs with the OS ref
  (as Mod data); the installer medium leaves them out; nightly retention keeps as many builds as OS
  commits.
- The layer's `extension-release` carries the OS build's `SYSEXT_LEVEL` (os-release sets it to the
  build ID), so `systemd-sysext` merges it only on that build. Built-in layers set no
  `SYSEXT_LEVEL` and keep matching on `ID` and `VERSION_ID`.
- Turning one on (`SetDesktop`) pulls, into `/var/lib/luma/mods/repo` with the OS remote's own URL
  and keys, the commit objects of the ref's newest builds, picks the one whose OS commit is the
  booted one, pulls it, checks it out with hard links to `/var/lib/luma/mods/available` and checks
  the record against the image's sha256; then the built-in transaction runs as for any delivered
  desktop. Turning it off removes the image, the record, the ref and every object only it held.
- After an OS update or rollback the layer is held: not merged, shown as paused, until it is turned
  on again, which fetches the build for the running commit. Its people sign in to Prairie meanwhile.
- The same fetcher can carry a built-in Mod's data ref later; Android keeps its delivery for now.

## Mobile shells (amendment, 2026-12-10)

Mobile shells (Plasma Mobile, Phosh) are desktop Mods: the same build, delivery, engine and session
wrapper. Four generic pieces, each inert without a Mod:

- **Presentations.** `desktop-mod.conf` `PRESENTATIONS=(...)` (default `(desktop tablet)`; a shell
  `(mobile tablet)`) goes into the offer and the engine record. `ListDesktops` lists the Mods made for the
  device's presentation (`/run/luma/experience`, luma-shell-state), plus any that is still on;
  `SetDesktop` refuses the others. Mods titles the section Shells on a phone.
- **Shared paths.** The plan check before a desktop Mod is turned on refuses a path an enabled desktop
  Mod also ships, unless both records list it as the same file (sha256, mode, owner, link target) from
  the same package build (engine-manifest.py records these). Each layer stays whole, so either turns off
  exactly. Records without content (built before this) are not compared.
- **Session trial.** `luma-mod-session-trial.service` watches logind while a desktop Mod is here. The first
  sign-in to a Mod's session after it was turned on or switched to passes after 60 s with its
  session-shells.d provider answering; a session that ends first, a provider silent for 90 s, or two
  sessions in a row shorter than 30 s set the person's session back to Prairie and leave a note. Two
  failures in a row pause the Mod: turned off through the engine's transaction, download kept.
  `luma-mods session NAME|prairie` (Use now / Use Prairie in Mods) sets the session and signs out.
- **Session-scoped settings.** A manifest's `session_scoped_settings` (dconf paths; never
  `/org/gnome/shell/` or `/org/project-luma/`) are saved and restored around each of the Mod's sessions by
  the session wrapper; `luma-session-scope-restore.service` finishes a restore a session left undone.

Every desktop Mod build also refuses autostart entries and user units that are not limited to the Mod's
sessions, activatable session names a base session uses (`org.freedesktop.Notifications`,
`org.freedesktop.secrets`, `org.gnome.*`, `org.projectluma.*`, portal backends without `UseIn=`), and
other shells' session files (`check-session-scope.py`; `SESSION_CHECK_ALLOW` names a path with its reason).

## Android on Luma (the first proof)

- Layers: `luma-android-runtime`, `waydroid`, `waydroid-selinux`, `lxc`, `lxc-libs`,
  `lxc-templates`, `lxcfs`, `libgbinder`, `libglibutil`, `python3-gbinder`. Their `/etc` files are
  declared factory defaults, none needed in `/etc`: `/etc/luma/android.conf` repeats
  luma-android's built-in defaults, `/etc/lxc/default.conf` is read only by `lxc-create`,
  `/etc/sysconfig/lxc*` belong to the disabled `lxc`/`lxc-net` services, and Waydroid's menu
  merge is not read by Luma's app grid.
- Data: `luma-android-images` (system and vendor images) on
  `luma/mods/1/<arch>/android-images/<channel>`, checked out to
  `/var/lib/luma/mods/android/images/<commit>`. The sysext's `/usr/share/waydroid-extra/images`
  is a link to `.../images/current`, so Waydroid and the runtime keep their path and an OS
  rollback to a release with the images in `/usr` still works.
- **Base-carried:** the SELinux modules `waydroid` and `luma_android_runtime`. The policy is one
  binary compiled from the module store and loaded by PID 1 before `systemd-sysext`
  merges, so a layer cannot add a module. Both modules only describe Android
  paths and are inert without the Mod's files.
- Default on for every install; an update from a release with Android in the base keeps
  Android apps and data with no action and no download.

## Consequences

- The base image no longer carries 2.35 GiB (x86) / 1.86 GiB (ARM) of Android images in `/usr`;
  they stay on disk only while the Mod has them checked out.
- Removal, reinstall, conflict planning and health checks (design steps 4–6) build on these
  layers and the manifest; until they land, the Mod is on for everyone.
- Shared caches the base builds (`ld.so.cache`, MIME and desktop databases, icon caches) still
  include the default-on Mod's entries. Making them follow the merged set is part of exact
  removal (rule 5).
