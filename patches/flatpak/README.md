# flatpak

Fedora's flatpak, rebuilt by `scripts/packages/build-flatpak.sh` from the SRPM
pinned in `config/desktop/inputs.env` (desktop-components group `flatpak`,
both architectures).

- `0001-run-start-sandboxes-through-the-luma-application-view.patch`: when
  `/usr/libexec/luma-flatpak-view` is installed (luma-application-installer,
  `luma_installer.flatpak_view`), `flatpak run` executes the application's
  sandbox as `luma-flatpak-view --app ID --instance N -- bwrap ARGS...`
  (`flatpak_run_app()`, before `flatpak_bwrap_finish()`; the `execvpe()` uses
  `argv[0]`). The helper gives the Flatpak the folder view every application
  format has on Luma (ADR-052): each top-level home folder the bundle does not
  already have, at its real path, as the real folder when granted and as a
  refusal stub otherwise, changeable while the application runs (bubblewrap
  runs in the keeper mount namespace `luma-app-views.service` and waits on
  `--block-fd` until the grants are on top). An application whose context may
  talk to `org.freedesktop.secrets` gets `org.freedesktop.secrets=none` and
  talk access to its own broker name (`io.luma.Secrets.f` + six base-36 digits
  of the ID's SHA-256, `capsule_secrets.flatpak_bus_name`) instead; the
  helper runs that broker and a relay that exchanges the two names on the
  application's bus. Sandboxes started with `--sandbox` are left as they are.
  Without the helper nothing changes. Luma-specific.
- `0000-luma-fedora-spec.patch`: adds the patch and the `luma.N` release.
