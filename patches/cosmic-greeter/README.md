# cosmic-greeter

Fedora's cosmic-greeter, rebuilt by `scripts/packages/build-cosmic-greeter.sh`
from the SRPM pinned in `config/desktop/inputs.env` (desktop-components group
`cosmic-greeter`, both architectures). It is not an image package: the COSMIC
desktop Mod (`config/mods/cosmic`) carries its lock screen (`cosmic-greeter`,
the locker that cosmic-session starts) from this build, through the
repository-only pin in `config/desktop/repository-packages.txt`.

- `0001-locker-set-logind-LockedHint-while-the-session-is-locked.patch`: the
  locker locked on logind's `Lock` signal and unlocked on `Unlock`, but never
  set the session's `LockedHint`, so `loginctl show-session -p LockedHint`
  said `no` while the lock screen was up and everything that asks logind
  whether the session is locked (Luma's privacy gates among them) treated a
  locked COSMIC session as unlocked. The locker now calls the session's
  `SetLockedHint(true)` once the compositor reports the session locked and
  `SetLockedHint(false)` once it reports it unlocked. Written for upstream
  (pop-os/cosmic-greeter); drop it when a release carries it.
- `0000-luma-fedora-spec.patch`: adds the patch and the `luma.N` release.
