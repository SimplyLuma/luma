# SPDX-License-Identifier: Apache-2.0

"""Whose photo library this is: the Luma account the Pictures library was synced with.

The photos are files in the person's Pictures folder and the Photos catalog is one per person, not one
per Luma account. Another account that signs in on this device finds the first one's photos, albums and
Recently Deleted there. Nothing on disk says which are whose, so nothing is sent to that account and
nothing of it is brought here: what arrived would go to the first account when it comes back. That a
choice is open is remembered (``choice``); no default is taken for the person.

``photos-library.json`` beside the sync state, kept through a sign-out (names no account, only
fingerprints):

- ``account``: the Hub's account id, hashed. ``records``: the account as luma-connect-syncd names it.
- ``tenure``: a random id, new whenever the library goes to another account (connect_photo_library.py
  then agrees nothing from before).
- ``root``: the Pictures folder it was.
- ``choice``: ``{"account", "since"}`` while an account waits for an answer.
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import uuid

from .connect_guard import file_identity, trashed_paths

HELD = ("not synced: the photos on this device were synced with another Luma account. Nothing was sent and "
        "nothing was brought here")
UNSURE = "not synced: can't tell yet whether the photos on this device are this Luma account's"


def owner_file(environment: dict[str, str] | None = None) -> Path:
    env = os.environ if environment is None else environment
    data = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", str(Path.home()))) / ".local" / "share")
    return data / "luma" / "connect" / "photos-library.json"


def load(environment: dict[str, str] | None = None) -> dict:
    """The owner; {} when there is none yet. An unreadable file is an error, never "no owner"."""
    path = owner_file(environment)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise OSError(f"{path} could not be read ({error}); photos aren't synced") from None
    if not isinstance(value, dict) or not value.get("tenure"):
        raise OSError(f"{path} could not be read; photos aren't synced")
    return value


def _save(environment, value: dict) -> None:
    path = owner_file(environment)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".photos-library-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def registration_account(state: dict, scope: str, *, http, address: str, token: str) -> str:
    """The Hub's account of this registration, hashed; asked once, a registration never changes account."""
    key = f"{scope}|account"
    if not state.get(key):
        account = http.get_json(f"{address}/api/hub/sync/account", token=token).get("account")
        identity = account.get("id") if isinstance(account, dict) else None
        # A Hub that names no id: the registration itself, so another sign-in is another account.
        named = f"{address}|{identity}" if identity else f"registration|{scope}"
        state[key] = hashlib.sha256(named.encode()).hexdigest()
    return str(state[key])


def _emptied(environment, root: Path, owner: dict) -> bool:
    """Nothing of the owner's is left: no photo in the folder it was, its Trash or the Photos catalog."""
    from .connect_photo_library import catalog_path
    from .connect_photos import MEDIA_SUFFIXES, _walk
    if not owner.get("root") or file_identity(root) != list(owner["root"]):
        return False        # an unmounted disk leaves an empty folder of the same name
    if next(_walk(root), None) is not None:
        return False
    real = os.path.realpath(root) + os.sep
    if any(os.path.realpath(path).startswith(real) and Path(path).suffix.casefold() in MEDIA_SUFFIXES
           for path in trashed_paths(environment)):
        return False
    database = catalog_path(environment)
    if not database.is_file():
        return True
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)) as connection:
            return not any(connection.execute(f"SELECT EXISTS(SELECT 1 FROM {table})").fetchone()[0]
                           for table in ("assets", "copies", "albums"))
    except sqlite3.Error:
        return False


def held(environment: dict[str, str] | None, root: Path, *, account: str = "", records: str = "") -> str:
    """"" when the library is this account's (and from now on, when it was nobody's); else why nothing syncs.

    ``account`` is registration_account()'s answer and decides when known; ``records`` is the account as
    GetZone names it. Called under the sync lock.
    """
    if not account and not records:
        return UNSURE
    owner = load(environment)
    if not root.is_dir():
        return UNSURE if owner and (not account or owner.get("account") != account) else ""
    now = {"account": account, "records": records, "root": file_identity(root)}
    if owner:
        if account and owner.get("account"):
            same = account == owner["account"]
        elif records and owner.get("records"):
            same = records == owner["records"]
        else:
            return UNSURE
        if same:
            value = {"tenure": owner["tenure"],
                     **{key: now[key] or owner.get(key, "") for key in ("account", "records", "root")}}
            if value != owner:
                _save(environment, value)       # an open choice ends when the library's own account is back
            return ""
        if not _emptied(environment, root, owner):
            waiting = account or records
            if (owner.get("choice") or {}).get("account") != waiting:
                _save(environment, {**owner, "choice": {"account": waiting, "since": int(time.time())}})
            return HELD
    _save(environment, {**now, "tenure": uuid.uuid4().hex})
    return ""


def choice_open(environment: dict[str, str] | None = None) -> bool:
    """Whether the account signed in now waits for the person to say what happens to this library."""
    try:
        return bool(load(environment).get("choice"))
    except OSError:
        return False
