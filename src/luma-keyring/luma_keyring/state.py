# SPDX-License-Identifier: MPL-2.0
"""What state the login keyring is in, said plainly.

The login keyring is unlocked during login by pam_gnome_keyring, using the
password the person typed to log in. When their account password and their
keyring password are no longer the same -- a password changed outside their
own PAM stack, an installer that made the account one way and the keyring
another -- that unlock fails and the person is asked, at every login,
forever.

A session service sees the result a moment after the session starts, so the
check waits for the keyring to settle before concluding anything: the race
between PAM's unlock and the first thing that asks is real, and calling it a
mismatch would be wrong.
"""

from __future__ import annotations

import enum
import os
import struct
from dataclasses import dataclass
from pathlib import Path

from .secrets import Keyring

__all__ = ("State", "Reading", "read", "keyring_path", "stored_entries", "nothing_stored", "other_keyrings")

SETTLE_SECONDS = 20


class State(enum.Enum):
    NO_DAEMON = "no-daemon"
    NO_KEYRING = "no-keyring"
    UNLOCKED = "unlocked"
    LOCKED = "locked"

    @property
    def is_broken(self) -> bool:
        return self is State.LOCKED


@dataclass(frozen=True)
class Reading:
    state: State
    repairable: bool
    label: str = ""
    answered: bool = True   # False: the daemon is stopped at a question for a password

    @property
    def sentence(self) -> str:
        """One line, for a person or a check to read."""
        if self.state is State.NO_DAEMON:
            return "No keyring is running, so nothing keeps saved passwords."
        if self.state is State.NO_KEYRING:
            return "There is no login keyring yet; one is made when it is first needed."
        if self.state is State.UNLOCKED:
            return "Your saved passwords unlock when you log in."
        if not self.answered:
            return "Your saved passwords are locked, and an app is waiting for them."
        if not self.repairable:
            return ("Your saved passwords are locked with an older password, and "
                    "this keyring cannot be re-keyed in place.")
        return "Your saved passwords are locked with an older password."


def keyring_path() -> Path:
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "keyrings" / "login.keyring"


_MAGIC = b"GnomeKeyring\n\r\0\n"
# The encrypted part of a keyring with nothing in it: its MD5 checksum alone.
_EMPTY_BODY = 16


def stored_entries(path: Path | None = None) -> int | None:
    """How many entries a locked keyring holds, or None when that cannot be told.

    gnome-keyring keeps the number in the file's plain header, so it is known
    without a password. Nothing else of the file is read or used. The layout
    is gkm-secret-binary.c's: magic, version, crypto and hash, the name, two
    times, flags, lock timeout, iterations, salt, reserved, the number of
    entries. Anything that is not exactly that is "cannot be told".
    """
    path = path or keyring_path()
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    try:
        if data[:16] != _MAGIC or data[16:20] != b"\0\0\0\0":
            return None
        (name,) = struct.unpack_from(">I", data, 20)
        offset = 24 + (0 if name == 0xFFFFFFFF else name)
        offset += 8 + 8 + 4 + 4 + 4 + 8 + 16
        (entries,) = struct.unpack_from(">I", data, offset)
        if entries:
            return entries
        # None: then nothing but the checksum may follow.
        (body,) = struct.unpack_from(">I", data, offset + 4)
    except struct.error:
        return None
    return 0 if body == _EMPTY_BODY and len(data) == offset + 8 + _EMPTY_BODY else None


def nothing_stored(path: Path | None = None) -> bool:
    """Whether putting the login keyring aside loses nothing: none there, or no entries."""
    path = path or keyring_path()
    return not os.path.lexists(path) or stored_entries(path) == 0


def other_keyrings() -> list[str]:
    """The names of the keyrings beside the login keyring, from their files' plain headers."""
    names = []
    try:
        files = [path for path in keyring_path().parent.glob("*.keyring") if path != keyring_path()]
    except OSError:
        return names
    for path in files:
        try:
            with open(path, "rb") as handle:
                data = handle.read(4096)
        except OSError:
            continue
        name = b""
        if data[:16] == _MAGIC and len(data) >= 24:
            (length,) = struct.unpack_from(">I", data, 20)
            name = b"" if length == 0xFFFFFFFF else data[24:24 + length]
        elif data.startswith(b"[keyring]"):
            name = next((line.partition(b"=")[2] for line in data.splitlines()
                         if line.startswith(b"display-name=")), b"")
        names.append(name.decode("utf-8", "replace").strip() or path.stem)
    return names


def read(keyring: Keyring | None = None) -> Reading:
    """The state right now, without waiting for anything."""
    keyring = keyring or Keyring()
    if not keyring.running():
        return Reading(State.NO_DAEMON, repairable=False)

    collection = keyring.collection()
    if collection is None:
        # No login collection at all: nothing has been saved yet, or the
        # keyring file is not there.
        return Reading(State.NO_KEYRING, repairable=False)

    if not collection.locked:
        return Reading(State.UNLOCKED, repairable=True, label=collection.label)

    if not keyring_path().exists():
        return Reading(State.NO_KEYRING, repairable=False, label=collection.label)

    if not collection.answered:
        # Never "no keyring": what is stored is there, behind the question being asked.
        return Reading(State.LOCKED, repairable=False, answered=False)

    return Reading(State.LOCKED, repairable=keyring.supports_repair(),
                   label=collection.label)
