# hyprlock

hyprlock from the source RPM pinned in `config/desktop/hyprland-sources.txt`, rebuilt with the rest of
Hyprland by `scripts/packages/build-hyprland.sh` (desktop-components group `hyprland`, both
architectures). It is not an image package: the Hyprland desktop Mod (`config/mods/hyprland`) carries it
through the repository-only pins in `config/desktop/repository-packages.txt`.

- `0001-core-set-logind-LockedHint-while-the-session-is-locked.patch`: hyprlock locked the session
  through ext-session-lock-v1 but never told logind, so `loginctl show-session -p LockedHint` said `no`
  while the lock screen was up and everything that asks logind whether the session is locked (Luma's
  privacy gates among them) treated a locked Hyprland session as unlocked. hyprlock now calls the
  session's `SetLockedHint(true)` once the compositor reports the session locked and
  `SetLockedHint(false)` once it has unlocked it (`/org/freedesktop/login1/session/auto`: hypridle starts
  hyprlock from the user manager, outside the session scope). Written for upstream (hyprwm/hyprlock);
  drop it when a release carries it.
- `0002-defines-remove-using-namespace-Hyprgraphcs.patch`: upstream commit 5a8cc099d6 (after 0.9.7, its
  `flake.lock` change left out). hyprgraphics 0.8.0, which hyprtoolkit 0.8.0 requires, declares
  `Hyprgraphics::CImage`, and hyprlock 0.9.7's global `using namespace Hyprgraphics` made its own `CImage`
  widget ambiguous (the build fails). Drop it with the next release.

The build adds the patch to the spec (`%autosetup -p1` applies it) and checks the built binary carries it.
