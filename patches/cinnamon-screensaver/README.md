# cinnamon-screensaver

Fedora's cinnamon-screensaver, rebuilt by
`scripts/packages/build-cinnamon-screensaver.sh` from the SRPM pinned in
`config/desktop/inputs.env` (desktop-components group `cinnamon-screensaver`,
both architectures). It is not an image package: the Cinnamon desktop Mod
(`config/mods/cinnamon`) carries its lock screen from this build, through the
repository-only pin in `config/desktop/repository-packages.txt`.

- `0001-manager-set-logind-LockedHint-while-the-session-is-locked.patch`: the
  screensaver locked on logind's `Lock` signal and unlocked on `Unlock`, but
  never set the session's `LockedHint`, so `loginctl show-session -p
  LockedHint` said `no` while the lock screen was up and everything that asks
  logind whether the session is locked (Luma's privacy gates among them)
  treated a locked Cinnamon session as unlocked. The manager now calls the
  session's `SetLockedHint(true)` when the lock engages and
  `SetLockedHint(false)` when it is released. Written for upstream
  (linuxmint/cinnamon-screensaver); drop it when a release carries it.
- `0000-luma-fedora-spec.patch`: adds the patch and the `luma.N` release.
