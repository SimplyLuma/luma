# SPDX-License-Identifier: MPL-2.0
"""The two repairs, and what they cost.

Repairing in place keeps everything that is stored and asks for the old
keyring password to do it. Starting again keeps nothing but the file: the
old keyring is moved aside with the date on it, so a password remembered
next week still opens it, and a new login keyring is made with the account
password so it unlocks by itself from now on.

On an account that signs in automatically the keyring is on a random
keyring key, sealed for the device and wrapped with the account password
(see autounlock). Where the installer did not enrol it, the password is
asked for once here; where the seal stopped opening, the password unwraps
the key and it is sealed again. A password change re-wraps it.

None of these is done without the person choosing it, and none is claimed
to do more than it does.
"""

from __future__ import annotations

import datetime
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .login import PamUnavailable, check_login_password
from .secrets import Keyring, KeyringError
from .state import keyring_path
from . import autounlock

__all__ = ("Outcome", "repair_in_place", "start_again", "enable_auto_unlock",
           "recover", "rewrap", "rewrap_current", "start_again_with_auto_unlock",
           "use_login_password", "onto_login_password", "store_unencrypted",
           "password_quality_note")

log = logging.getLogger("luma-keyring")


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str
    kept_file: Path | None = None


def _login_password_is_right(login_password: str, verify=None) -> Outcome | None:
    """None when the password is right; an Outcome to show when it is not.

    `verify` exists so the acceptance tests can stand in for PAM, which
    cannot check a password that no account has.
    """
    try:
        if (verify or check_login_password)(login_password):
            return None
    except PamUnavailable as error:
        log.info("could not check the login password: %s", error)
        # Better to say so than to re-key to something unverified and lock
        # the person out at their next login.
        return Outcome(False,
                       "Luma could not check your login password on this "
                       "system, so it has changed nothing.")
    return Outcome(False, "That is not your current login password.")


def repair_in_place(old_password: str, login_password: str,
                    keyring: Keyring | None = None, verify=None) -> Outcome:
    """Re-key the login keyring to the account password, keeping its contents."""
    keyring = keyring or Keyring()

    wrong = _login_password_is_right(login_password, verify)
    if wrong is not None:
        return wrong

    try:
        keyring.change_password(old_password, login_password)
    except KeyringError as error:
        text = str(error).lower()
        if "match" in text or "wrong" in text or "denied" in text or "password" in text:
            return Outcome(False, "That is not the password your saved "
                                  "passwords were locked with.")
        return Outcome(False, f"The keyring could not be changed: {error}")

    try:
        keyring.unlock_with(login_password)
    except KeyringError as error:
        # Re-keyed but still locked: say so plainly rather than promising.
        return Outcome(True, "Your saved passwords now use your login "
                             f"password, and will unlock at your next login ({error}).")

    return Outcome(True, "Your saved passwords are unlocked, and will unlock "
                         "by themselves from now on.")


def _keep_aside(path: Path, now: datetime.datetime | None) -> Path | None:
    if not path.exists():
        return None
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%d")
    kept = path.with_name(f"{path.name}.kept-{stamp}")
    count = 1
    while kept.exists():
        count += 1
        kept = path.with_name(f"{path.name}.kept-{stamp}-{count}")
    path.rename(kept)
    return kept


def start_again(login_password: str, keyring: Keyring | None = None,
                now: datetime.datetime | None = None, verify=None) -> Outcome:
    """A new login keyring, with the old one kept aside."""
    keyring = keyring or Keyring()

    wrong = _login_password_is_right(login_password, verify)
    if wrong is not None:
        return wrong

    keyring.must_answer()  # nothing moves while gnome-keyring is stopped at a question
    path = keyring_path()
    kept = _keep_aside(path, now)

    try:
        keyring.create_login(login_password)
    except KeyringError as error:
        if kept is not None:
            kept.rename(path)
        return Outcome(False, f"A new keyring could not be made: {error}")

    return Outcome(True,
                   "A new keyring is in use, and unlocks when you log in. The "
                   "old one is kept in case you remember its password.",
                   kept_file=kept)





_UNLOCKS_BY_ITSELF = ("Your saved passwords are unlocked, and will unlock by "
                      "themselves from now on. Your password still recovers them "
                      "on other hardware.")
_CANNOT_SEAL = ("This device could not keep a key for your saved passwords, so "
                "nothing was changed: they stay locked with your password, and "
                "Luma will offer this again.")


def password_quality_note(password: str) -> str:
    """A sentence to add when the password is weak (pwscore, libpwquality).

    The recovery copy can be guessed at offline, one Argon2id run per guess,
    by someone who has it; a weak password makes that cheap.
    """
    try:
        done = subprocess.run(["pwscore"], input=password.encode("utf-8"),
                              capture_output=True, timeout=10, check=False)
        score = int(done.stdout.strip() or 0) if done.returncode == 0 else 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        score = 100 if len(password) >= 12 else 0
    if score >= 50:
        return ""
    return (" Your password is weak; anyone who copies this device's files could "
            "try to guess it. A stronger one is worth setting in Settings.")


def _enrol(password: str, keyring: Keyring, rekey, seal=None) -> Outcome:
    """Put the keyring on a new keyring key, sealed and wrapped.

    Crash-safe: the new slots are written and fsynced as ``*.new`` before
    `rekey(key)` moves the keyring, and promoted after; ensure() and
    recover() try ``*.new`` too, so some slot on disk always opens it. If
    nothing can be sealed, nothing changes (fail closed). A daemon that
    gives no answer (NoAnswer) leaves ``*.new`` too: it may still re-key.
    """
    autounlock.settle_pending(keyring)
    key = autounlock.new_key()
    try:
        sealed = (seal or autounlock.seal_key)(key)
    except KeyringError as error:
        log.warning("nothing can be sealed on this device: %s", error)
        return Outcome(False, _CANNOT_SEAL)

    credential, wrap = autounlock.credential_path(), autounlock.wrap_path()
    autounlock.write_private(autounlock.pending(wrap), autounlock.make_wrap(key, password))
    autounlock.write_private(autounlock.pending(credential), sealed)
    try:
        rekey(key)
    except KeyringError:
        autounlock.discard_pending(credential, wrap)
        raise
    autounlock.promote(wrap, credential)
    autounlock.install_recovery_tool()
    try:
        keyring.unlock_with(key)
    except KeyringError as error:
        log.info("the keyring did not open straight away: %s", error)
    return Outcome(True, _UNLOCKS_BY_ITSELF + password_quality_note(password))


def _rekey_for(password: str, keyring: Keyring):
    path = keyring_path()
    if not path.exists():
        return lambda key: keyring.create_login(key)
    if autounlock.stored_unencrypted():
        def rekey(key):
            keyring.unlock_with("")
            keyring.change_password("", key)
        return rekey
    return lambda key: keyring.change_password(password, key)


def enable_auto_unlock(password: str, keyring: Keyring | None = None,
                       seal=None, verify=None, keyring_password: str | None = None) -> Outcome:
    """Asked once on an account that signs in automatically.

    `password` is the account's current login password (checked with PAM): the
    recovery copy is wrapped with it. `keyring_password` is what the keyring is
    locked with now, when that is an older password; the keyring is re-keyed
    from it onto the new keyring key, its contents kept.
    """
    keyring = keyring or Keyring()
    wrong = _login_password_is_right(password, verify)
    if wrong is not None:
        return wrong
    try:
        return _enrol(password, keyring, _rekey_for(keyring_password or password, keyring), seal)
    except KeyringError:
        return Outcome(False, "Your saved passwords are locked with a different "
                              "password than your login password. Repair them "
                              "first, or start a new keyring.")


def store_unencrypted(password: str, keyring: Keyring | None = None, verify=None) -> Outcome:
    """Explicit opt-in only (luma-keyring --enable-auto-unlock --unencrypted).

    For a device that cannot seal anything: the keyring gets an empty
    password, which gnome-keyring stores as plain text.
    """
    keyring = keyring or Keyring()
    wrong = _login_password_is_right(password, verify)
    if wrong is not None:
        return wrong
    try:
        _rekey_for(password, keyring)("")
    except KeyringError as error:
        return Outcome(False, f"The keyring could not be changed: {error}")
    return Outcome(True, "Your saved passwords are now stored without encryption.")


def recover(password: str, keyring: Keyring | None = None, seal=None, verify=None) -> Outcome:
    """The seal no longer opens: the account password unwraps the key."""
    keyring = keyring or Keyring()
    credential, wrap = autounlock.credential_path(), autounlock.wrap_path()
    wrong_password = False
    # The previous wrap still opens with the password before an unconfirmed change.
    for candidate in (wrap, autounlock.pending(wrap), autounlock.previous(wrap)):
        try:
            wrapped = autounlock.read_slot(candidate)
        except KeyringError as error:
            log.warning("%s: %s", candidate.name, error)
            continue
        if wrapped is None:
            continue
        try:
            key = autounlock.unwrap_key(wrapped, password)
        except autounlock.WrongPassword:
            wrong_password = True
            continue
        except KeyringError as error:
            log.warning("%s: %s", candidate.name, error)
            continue
        try:
            keyring.unlock_with(key)
        except KeyringError:
            continue
        try:
            sealed = (seal or autounlock.seal_key)(key)
        except KeyringError as error:
            return Outcome(True, "Your saved passwords are unlocked, but this device "
                                 f"could not keep their key ({error}), so it will ask again.")
        if candidate == autounlock.pending(wrap):
            autounlock.promote(wrap)
        autounlock.write_private(credential, sealed)
        autounlock.discard_pending(credential)
        return Outcome(True, _UNLOCKS_BY_ITSELF)

    # A key change that never reached the keyring: it is still on the password.
    try:
        keyring.change_password(password, password)
    except KeyringError:
        pass
    else:
        autounlock.discard_pending(credential, wrap)
        return enable_auto_unlock(password, keyring, seal=seal, verify=verify)

    if wrong_password:
        return Outcome(False, "That password does not open them. If you changed "
                              "your password outside Settings, type the previous one.")
    return Outcome(False, "This device cannot recover them: the recovery copy is "
                          "missing or damaged. The keyring is unchanged; you can "
                          "start a new keyring and keep the old one aside.")


def rewrap(old_password: str, new_password: str) -> Outcome:
    """Re-wrap the recovery copy with a new password, given the old one."""
    path = autounlock.wrap_path()
    try:
        wrapped = path.read_bytes()
    except OSError:
        return Outcome(True, "There is no recovery copy to change.")
    try:
        key = autounlock.unwrap_key(wrapped, old_password)
    except autounlock.WrongPassword:
        try:
            autounlock.unwrap_key(wrapped, new_password)
        except autounlock.WrongPassword:
            return Outcome(False, "The recovery copy is locked with another password.")
        return Outcome(True, "The recovery copy already uses the new password.")
    except KeyringError as error:
        return Outcome(False, str(error))
    autounlock.write_private(path, autounlock.make_wrap(key, new_password))
    autounlock.previous(path).unlink(missing_ok=True)
    return Outcome(True, "The recovery copy now uses the new password.")


def rewrap_current(password: str, unseal=None, verify=None) -> Outcome:
    """After a password change: wrap the key, unsealed here, with the new password."""
    wrong = _login_password_is_right(password, verify)
    if wrong is not None:
        return wrong
    try:
        key = (unseal or autounlock.unseal_key)(autounlock.credential_path())
    except KeyringError as error:
        return Outcome(False, f"This device could not open its key: {error}")
    autounlock.write_private(autounlock.wrap_path(), autounlock.make_wrap(key, password))
    autounlock.previous(autounlock.wrap_path()).unlink(missing_ok=True)
    return Outcome(True, "Your password can recover your saved passwords again." +
                   password_quality_note(password))


def start_again_with_auto_unlock(login_password: str, keyring: Keyring | None = None,
                                 now: datetime.datetime | None = None,
                                 seal=None, verify=None) -> Outcome:
    """A new login keyring on a new keyring key, with the old one kept aside."""
    keyring = keyring or Keyring()
    wrong = _login_password_is_right(login_password, verify)
    if wrong is not None:
        return wrong
    keyring.must_answer()  # nothing moves while gnome-keyring is stopped at a question
    path = keyring_path()
    kept = _keep_aside(path, now)
    try:
        outcome = _enrol(login_password, keyring, lambda key: keyring.create_login(key), seal)
    except KeyringError as error:
        if kept is not None:
            kept.rename(path)
        return Outcome(False, f"A new keyring could not be made: {error}")
    if not outcome.ok and kept is not None:
        kept.rename(path)
        return outcome
    return Outcome(outcome.ok, "A new keyring is in use. " + outcome.message +
                   " The old one is kept in case you remember its password.",
                   kept_file=kept)


def use_login_password(login_password: str, keyring: Keyring | None = None,
                       unseal=None, verify=None) -> Outcome:
    """Automatic sign-in was turned off: back onto the login password."""
    wrong = _login_password_is_right(login_password, verify)
    if wrong is not None:
        return wrong
    return onto_login_password(login_password, keyring, unseal)


def sealed_keys(unseal=None):
    """Each key a device seal gives up here."""
    unseal = unseal or autounlock.unseal_key
    credential = autounlock.credential_path()
    for path in (credential, autounlock.pending(credential)):
        if not path.exists():
            continue
        try:
            yield unseal(path)
        except KeyringError as error:
            log.info("%s did not open: %s", path.name, error)


def _keys(login_password: str, unseal):
    """Every key the slots hold, seals first, then the wraps the password opens."""
    wrap = autounlock.wrap_path()
    yield from sealed_keys(unseal)
    for path in (wrap, autounlock.pending(wrap), autounlock.previous(wrap)):
        try:
            data = autounlock.read_slot(path)
        except KeyringError:
            continue
        if data is None:
            continue
        try:
            yield autounlock.unwrap_key(data, login_password)
        except (autounlock.WrongPassword, KeyringError):
            continue


def onto_login_password(login_password: str, keyring: Keyring | None = None,
                        unseal=None) -> Outcome:
    """Re-key the login keyring onto a login password already verified, and drop the slots.

    The password sign-in's step (autounlock.pam_login, after the password
    verified against /etc/shadow) and the window's. A keyring already on the
    password (the slots outlived a key change, or the keyring was made at a
    password sign-in) only loses the slots. Otherwise whichever key the slots
    hold is tried: the device seal, then the recovery copy, which the same
    password opens. The keyring is moved before the slots go, so a crash in
    between leaves a keyring on the password and slots the next sign-in drops.
    If no key opens it, nothing changes.
    """
    keyring = keyring or Keyring()
    unseal = unseal or autounlock.unseal_key
    moved = False
    try:
        keyring.change_password(login_password, login_password)
        moved = True
    except KeyringError:
        for key in _keys(login_password, unseal):
            try:
                keyring.change_password(key, login_password)
            except KeyringError:
                continue
            moved = True
            break
    if not moved:
        return Outcome(False, "The keyring could not be changed: no key opens it.")
    credential, wrap = autounlock.credential_path(), autounlock.wrap_path()
    for path in (credential, wrap, autounlock.previous(wrap)):
        path.unlink(missing_ok=True)
    autounlock.discard_pending(credential, wrap)
    try:
        keyring.unlock_with(login_password)
    except KeyringError as error:
        log.info("the login keyring did not unlock straight away: %s", error)
    return Outcome(True, "Your saved passwords now unlock with your login "
                         "password, and only with it.")


def onto_device_key(login_password: str, keyring: Keyring | None = None,
                    unseal=None, seal=None) -> Outcome:
    """A password sign-in on an account that signs in automatically.

    The password sign-in's step (autounlock.pam_login, after the password
    verified against /etc/shadow): the login keyring goes onto a key sealed
    to this device, and the recovery copy onto this password, so automatic
    sign-ins open it by themselves and nobody is asked anything.

    * A keyring on the password (made, or re-made, at a password sign-in;
      automatic sign-in turned on since) is enrolled: a new key, sealed and
      wrapped, the keyring re-keyed onto it, contents kept.
    * A keyring on its sealed key keeps it; a seal that no longer opens is
      made again from the recovery copy, which the password opens.
    * Either way a recovery copy that is missing or not on this password
      (changed where the PAM module did not see it) is written again.

    If no key opens the keyring, nothing changes.
    """
    keyring = keyring or Keyring()
    unseal = unseal or autounlock.unseal_key
    credential, wrap = autounlock.credential_path(), autounlock.wrap_path()
    try:
        keyring.change_password(login_password, login_password)
    except KeyringError:
        on_password = False
    else:
        on_password = True
    if on_password:
        # Old slots, if any, held a key this keyring no longer uses.
        autounlock.discard_pending(credential, wrap)
        outcome = _enrol(login_password, keyring,
                         lambda key: keyring.change_password(login_password, key), seal)
        if outcome.ok:
            autounlock.previous(wrap).unlink(missing_ok=True)
        return outcome
    opened = autounlock.open_with_slots(keyring, unseal, create=False)
    if opened != autounlock.Result.UNLOCKED:
        outcome = recover(login_password, keyring, seal=seal, verify=lambda _password: True)
        if not outcome.ok:
            return Outcome(False, "The keyring could not be changed: no key opens it.")
    if not wrap.exists() or autounlock.wrap_is_stale(unseal=unseal) or not _opens(wrap, login_password):
        outcome = rewrap_current(login_password, unseal=unseal, verify=lambda _password: True)
        if not outcome.ok:
            return outcome
    return Outcome(True, _UNLOCKS_BY_ITSELF)


def _opens(path: Path, password: str) -> bool:
    try:
        data = autounlock.read_slot(path)
        if data is None:
            return False
        autounlock.unwrap_key(data, password)
    except (autounlock.WrongPassword, KeyringError):
        return False
    return True


def hold_on_device_until_sign_in(old_password: str, keyring: Keyring | None = None,
                                  seal=None) -> str | None:
    """A keyring on an older password, just opened with it, where nothing else can.

    The account's current password is not in hand here, so the keyring is
    moved onto a new key sealed to this device, with a recovery copy under
    the older password: the session start opens it by itself from then on,
    and the next password sign-in moves it onto that password and removes
    the slots (onto_login_password), as after automatic sign-in is turned
    off. Contents are kept. Returns the key the keyring is on now, or None
    when nothing could be sealed (the keyring stays on the older password).
    """
    keyring = keyring or Keyring()
    autounlock.settle_pending(keyring)
    key = autounlock.new_key()
    try:
        sealed = (seal or autounlock.seal_key)(key)
    except KeyringError as error:
        log.warning("nothing can be sealed on this device: %s", error)
        return None
    credential, wrap = autounlock.credential_path(), autounlock.wrap_path()
    # Recorded as an older password (no password_id, no change day), so the
    # session never takes it for a copy on the current one.
    autounlock.write_private(autounlock.pending(wrap), autounlock.wrap_key(key, old_password, changed=0))
    autounlock.write_private(autounlock.pending(credential), sealed)
    try:
        keyring.change_password(old_password, key)
    except KeyringError as error:
        autounlock.discard_pending(credential, wrap)
        log.info("the keyring could not be moved: %s", error)
        return None
    autounlock.promote(wrap, credential)
    autounlock.previous(wrap).unlink(missing_ok=True)
    autounlock.install_recovery_tool()
    try:
        keyring.unlock_with(key)
    except KeyringError as error:
        log.info("the keyring did not open straight away: %s", error)
    return key


def _key_in_use(password: str, keyring: Keyring, unseal) -> str | None:
    """Which of the slots' keys the (unlocked) keyring is on; the re-key to itself is the check."""
    for key in _keys(password, unseal):
        try:
            keyring.change_password(key, key)
        except KeyringError:
            continue
        return key
    return None


def secrets_for(password: str, unseal=None):
    """What may open the login keyring for somebody who typed PASSWORD: each key the
    slots give up (the device seal, a recovery copy on this password), then the password."""
    yield from _keys(password, unseal)
    yield password


def device_key(keyring: Keyring | None = None, unseal=None) -> str | None:
    """The key sealed to this device, when the login keyring is on it."""
    keyring = keyring or Keyring()
    unseal = unseal or autounlock.unseal_key
    credential = autounlock.credential_path()
    for path in (credential, autounlock.pending(credential)):
        if not path.exists():
            continue
        try:
            key = unseal(path)
            keyring.change_password(key, key)
            keyring.unlock_with(key)
        except KeyringError:
            continue
        return key
    return None


def unlock_when_used(password: str, keyring: Keyring | None = None, unseal=None,
                     seal=None, verify=None) -> str | None:
    """The one question left, asked when something needs a saved password.

    The login keyring is locked and nothing on this device opens it: a seal
    that no longer opens (new hardware), or a keyring on a password this
    account no longer signs in with. `password` is whatever the person typed.
    Returns the secret the keyring opens with now, for the prompts waiting on
    it, or None when the password opens nothing (nothing changes then).

    * An automatic sign-in: the recovery copy opens the key and the device
      seals it again, or a keyring on the login password is enrolled
      (recover); either way the next sign-in opens it by itself.
    * A keyring on an older password, which this password is: it moves onto
      a sealed key (hold_on_device_until_sign_in), and the next password
      sign-in moves it onto the login password, so it is not asked again.
    * A keyring on the login password itself (a sign-in that typed none,
      such as a fingerprint) is only unlocked.

    Contents are always kept; nothing is reset or deleted.
    """
    keyring = keyring or Keyring()
    unseal = unseal or autounlock.unseal_key
    if autounlock.is_autologin() and recover(password, keyring, seal=seal, verify=verify).ok:
        return _key_in_use(password, keyring, unseal) or password
    for key in _keys(password, unseal):
        try:
            keyring.unlock_with(key)
        except KeyringError:
            continue
        # Opened from the slots of an account that no longer signs in
        # automatically: the next password sign-in moves it (onto_login_password).
        return key
    try:
        keyring.unlock_with(password)
    except KeyringError:
        return None
    from .first_unlock import login_password_differs

    if not login_password_differs(password, verify):
        return password
    return hold_on_device_until_sign_in(password, keyring, seal) or password
