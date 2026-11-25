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
