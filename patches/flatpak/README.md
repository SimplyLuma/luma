# flatpak

Fedora's flatpak, rebuilt by `scripts/packages/build-flatpak.sh` from the SRPM
pinned in `config/desktop/inputs.env` (desktop-components group `flatpak`,
both architectures).

- `0001-run-start-sandboxes-through-the-luma-application-view.patch`: when
  `/usr/libexec/luma-flatpak-view` is installed (luma-application-installer,
  `luma_installer.flatpak_view`), `flatpak run`:
  - after the overrides are merged, takes away from every bundle whatever it
    is given inside Luma's and the session's own places
    (`luma_strip_filesystems`: `xdg-data/{luma,flatpak}`,
    `xdg-config/{autostart,systemd,environment.d}`,
    `xdg-run/{luma-*,pulse,.flatpak,.dbus-proxy,bus,systemd,keyring}`; Viola's
    `luma-viola` and `luma-native-messaging` excepted), in any spelling and
    through links (realpath at this start), and covers those places under a
    parent it has. The same list is `luma_installer.flatpak_guard` (which
    guards Flatpaks a stock flatpak starts); `tests/test_flatpak_view.py`
    checks the two agree. Luma's own Phone keeps `xdg-data/luma/phone` as the
    system copy from the `luma` remote. An application that asked for
    `xdg-run/pulse` gets its own sound server there (`flatpak_view`).
  - makes no name the keyring daemon answers to reachable
    (`org.freedesktop.secrets`, `org.gnome.keyring*`,
    `org.freedesktop.impl.portal.Secret`), nor any broker name (`io.luma.F*`,
    `io.luma.Secrets.*`), by name or by a covering wildcard; an application
    that may talk to the Secret Service talks to its own broker name instead
    (`io.luma.F` + one base-36 digit for each of the first 14 bytes of the
    ID's SHA-256, `capsule_secrets.flatpak_bus_name`).
  - executes the sandbox as `luma-flatpak-view --app ID --instance N --
    bwrap ARGS...` (before `flatpak_bwrap_finish()`; the `execvpe()` uses
    `argv[0]`). The helper joins the keeper's namespaces (pidfd, checked to be
    `luma-app-views.service`), adds the folder view (every top-level home
    folder the bundle does not already have, real when granted, a read-only
    per-application refusal stub otherwise) and waits on `--block-fd` until
    the grants are on top. Sandboxes started with `--sandbox` are left as
    they are. Without the helper nothing changes. Luma-specific.

  Known limits: a revoked folder is unmounted lazily, so a descriptor, working
  directory or watch the application already holds inside it keeps working
  until closed; the folder is gone for every new open. The broker and relay
  run unsandboxed in the application's own scope (app-flatpak-ID-N.scope),
  as a child of its bubblewrap, so they end with it; scope-based identity
  sees them as the application. A link the application swaps between this
  check and bubblewrap's mount is not caught (the check is at each start,
  not inside bubblewrap).
- `0000-luma-fedora-spec.patch`: adds the patch and the `luma.N` release.

To do (before this branch replaces the stock-flatpak guard as the boundary):

- **Per start, refuse any export whose realpath lands in a guarded place**,
  inside flatpak's own export step after canonical parsing (closes links
  planted between starts: review G2/R1; today the check runs on the context
  before bubblewrap, so a link swapped in between is not caught).
- **Home- and host-level applications get a view, not the raw home.** With
  stock flatpak such an application can rename a folder above any cover
  (`mv ~/.config ~/.c0`) and make a fresh one, so it is counted as full
  control (review X1). Here: the real home is bound read-only, each visible
  top-level folder is its own read-write mount (mount points cannot be
  renamed), and the hidden folders are the application's private ones. A
  rename then fails with EROFS, and a new loose top-level file fails visibly
  instead of landing in temporary storage. Store apps already get this
  layout at the all-files level (`sandbox_permissions.effective_folders` ->
  every visible folder bound at its real path, the home itself private), so
  the Flatpak view should reuse `permission_views` for it and drop the
  home/host full-control rule for Luma's flatpak.
  Its proof reruns the Flathub top-200 measurement (the same script as
  luma-build `/srv/ssd-build/app-model-flatpak/measure/measure.py`, results
  `proofs/measure-v2.txt`) with the read-only home view in place, and reports
  the before/after share of escape-class and full-control applications.

- **Soft reserved IDs: no automatic own of the colliding name.** An ID in
  `reserved_ids.soft` (installable, disclosed as "can take over a system
  service name") still gets flatpak's automatic `--own=ID` and `--own=ID.*`.
  xdg-dbus-proxy has no deny rule (a name's policy is the highest rule that
  matches it), so the patch cannot carve one name out of `ID.*`; it would
  have to replace the wildcard with exact owns for the names the
  application exports (its `exports/share/dbus-1/services`) and the ID
  itself, leaving out any name in `soft.services`. GNOME Web shows the
  limit: Flathub's org.gnome.Epiphany exports org.gnome.Epiphany.WebAppProvider
  itself, the same name the host's epiphany-runtime answers to, so that own
  stays and the collision is disclosed, not removed. Measure on Flathub's
  soft hits (2026-11-24: Epiphany and nine freedesktop.org projects) before
  shipping it.
- **Reserved names at start, not only after the guard runs.** The guard takes
  away (policy none, in the application's own override) any own of a
  HARD-reserved name or a namespace above one, and any talk or see of Luma's
  own names, for an application not of Luma's origin (`flatpak_guard.squatted`).
  It runs on .changed, so a bundle could start once before it. The patch's bus
  policy step (where the keyring names become none) should apply the same
  rule from `flatpak-narrow-grants.json` at every start.
