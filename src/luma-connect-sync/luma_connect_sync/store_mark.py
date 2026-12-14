# SPDX-License-Identifier: Apache-2.0
"""Whether a store on this device (the keyring, NetworkManager's profiles, an app's sign-ins, dconf) is the
one synced last.

Stores are put back from backups, start over and roll back with the system; the sync state doesn't go with them. So the
store carries a mark: ``id``, random and renewed after every pass that changed something, and ``used``, the sign-ins on
this device it was used under since it was last synced (hashes of their random ids). The state keeps the same ``id``.

* The same id: everything as usual. What is missing was deleted here, what differs was changed here.
* Another id, or none: the store proves nothing. What is missing in it comes back, and where it has a value this device
  had before the account's counts, a deletion too (``corrected``). A value it never had was made here since the store was
  put back: an edit as any other. ``Had`` tells them apart. New items in it are new.
* Used under another account's sign-in, or without a mark on a device other accounts were on: compared as after a
  return to this account (device_data.py). What isn't as this account last had it stays here and isn't sent.

A mark is no item of the store: it never syncs and nothing here lists or counts it. It is taken out when the person turns
the type or Sync off, and at a sign-out. The store then proves nothing when it syncs again: what was deleted in between
comes back. The settings' mark stays: a setting changed while they were off is an edit, and dconf holds no items.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time

from .keystore import value_key

log = logging.getLogger("luma-connect-sync")
UNSEEN = object()
SAME, OLDER, OTHER = "same", "older", "other"
OLD, NEW, UNSURE = "old", "new", "unsure"


def sign_in(device: str) -> str:
    return hashlib.sha256(f"luma-sync-mark|{device}".encode()).hexdigest()[:24]


def valid(said) -> bool:
    return isinstance(said, dict) and isinstance(said.get("id"), str) and isinstance(said.get("used"), list)


class Had:
    """The values each entry of a data type had on this device: the last ``LIMIT``, as hashes with a random key that is kept
    with Sync's other secrets (keystore.py), and when the store says each was written, where it does. The rows are
    ``had:<type>`` (the list's own random id) and ``had:<type>:<entry>``; they follow the account to its next sign-in."""

    LIMIT, DAY, EARLIEST = 32, 86400, 1577836800        # a clock before 2020 isn't set

    def __init__(self, engine, local, kind: str) -> None:
        self.local, self.row, self.key = local, f"had:{kind}", value_key(engine.account.keystore)
        known = local.get(self.row) or {}
        self.list = known.get("list", "")
        if not self.list or known.get("check") != self._hash("list"):      # none yet, or of a key that is gone
            with local.lock:
                local.db.execute("DELETE FROM kv WHERE substr(key,1,?)=?", (len(self.row) + 1, f"{self.row}:"))
            self.list = secrets.token_hex(8)
            local.put(self.row, {"list": self.list, "check": self._hash("list")})

    def _hash(self, *what: str) -> str:
        return hmac.new(self.key, "\0".join((self.list, *what)).encode(), hashlib.sha256).hexdigest()[:24]

    def new_id(self) -> str:
        """For a mark: a store that carries it was compared while this list was kept, so its values are in it."""
        some = secrets.token_hex(8)
        return some + self._hash("mark", some)

    def covers(self, said) -> bool:
        return valid(said) and hmac.compare_digest(said["id"][16:], self._hash("mark", said["id"][:16]))

    def value(self, name: str, contents: str) -> str:
        return self._hash("value", name, contents)

    def saw(self, name: str, contents: str, modified: int | None = None) -> None:
        row = self.local.get(f"{self.row}:{name}") or {"v": {}}
        values, this = row["v"], self.value(name, contents)
        if this in values and modified in (None, values[this]):
            return
        values.pop(this, None)
        values[this] = modified
        if len(values) > self.LIMIT:
            values.pop(next(iter(values)))
            row["cut"] = True
        self.local.put(f"{self.row}:{name}", row)

    def listed(self, name: str, contents: str, modified: int | None = None) -> bool:
        """It was here before; with ``modified``: this very item."""
        values = (self.local.get(f"{self.row}:{name}") or {"v": {}})["v"]
        this = self.value(name, contents)
        return this in values and modified in (None, values[this])

    def whose(self, name: str, contents: str, marks: list[Mark], modified: int | None = None) -> str:
        """Of contents in a store that isn't the one synced last: an OLD value, a NEW one made here since, or UNSURE.
        The time decides alone only for a store that no list covers; an old value then needs a day, clocks being hours off."""
        at, now = max((mark.local.get(f"mark:{mark.name}") or {}).get("at", 0) for mark in marks), time.time()
        told = bool(modified and at and self.EARLIEST < modified <= now + 1 and now >= at)
        later, before = told and modified > int(at), told and modified < int(at)
        if self.listed(name, contents):
            return NEW if later and not self.listed(name, contents, modified) else OLD
        if all(self.covers(mark.seen) for mark in marks) and not (self.local.get(f"{self.row}:{name}") or {}).get("cut"):
            return UNSURE if before else NEW
        return NEW if later else OLD if before and modified < at - self.DAY else UNSURE


class Mark:
    """``read()`` gives what the store says (None: nothing) and raises when it can't be asked; ``write(said)`` puts it,
    None takes it out. ``had``: the list of values that its ids vouch for."""

    def __init__(self, engine, local, device: str, name: str, read, write, had: Had | None = None) -> None:
        self.had = had
        self.owners, self.local, self.device = getattr(engine, "owners", None), local, device
        self.name, self.read, self.write, self.seen = name, read, write, UNSEEN

    def compare(self) -> str:
        said, row = self.read(), self.local.get(f"mark:{self.name}") or {}
        self.seen = said
        if not valid(said):
            if self.owners is not None and self.owners.marked(self.name) and not self.owners.alone(self.name):
                return OTHER
            return OLDER if row.get("now") else SAME
        if self.owners is not None and set(said["used"]) - self.owners.own_sign_ins(self.name):
            return OTHER
        return SAME if not row.get("now") or self.known() else OLDER

    def known(self) -> bool:
        """The store as it was read carries the mark this device gave it last."""
        row = self.local.get(f"mark:{self.name}") or {}
        return bool(row.get("now")) and valid(self.seen) and self.seen["id"] in (row["now"], row.get("next"))

    def still(self) -> bool:
        """The store is the one that was compared. One put back since, or that can't say now, is the next pass's."""
        try:
            return self.seen is UNSEEN or self.read() == self.seen
        except Exception:  # noqa: BLE001
            return False

    def due(self) -> None:
        """Something synced changed: the mark is renewed when the pass ends, or by the next one."""
        row = self.local.get(f"mark:{self.name}") or {}
        if not row.get("due"):
            self.local.put(f"mark:{self.name}", {**row, "due": True})

    def renew(self, always: bool = False, whole: bool = True) -> bool:
        """``whole``: all of it was compared; else it goes on saying who used it. False: it isn't the one compared."""
        row = self.local.get(f"mark:{self.name}") or {}
        if not always and row.get("now") and not row.get("due"):
            return True
        if not self.still():
            return False
        used = [] if whole else self.seen["used"] if valid(self.seen) else ["unknown"]
        said = {"id": self.had.new_id() if self.had and whole else secrets.token_hex(12), "used": sorted({*used, sign_in(self.device)})}
        # Both are the store's until it has the new one: a process that ends in between knows it again.
        now = row["next"] if row.get("next") and self._says(row["next"]) else row.get("now")
        self.local.put(f"mark:{self.name}", {**row, "now": now, "next": said["id"], "due": True})
        try:
            self.write(said)
        except Exception as error:  # noqa: BLE001 - locked or not allowed meanwhile: the next pass does it
            log.info("The mark of %s wasn't written: %s", self.name.split(":")[0], type(error).__name__)
            return True
        self.seen = said if self.seen is not UNSEEN else UNSEEN
        self.local.put(f"mark:{self.name}", {"now": said["id"], "at": time.time()})
        if self.owners is not None and not self.name.startswith("sign_ins:"):      # an app installed again has none
            self.owners.mark(self.name)
        return True

    def _says(self, what: str) -> bool:
        try:
            return (self.read() or {}).get("id") == what
        except Exception:  # noqa: BLE001
            return False

    def use(self) -> None:
        """The store is used under this sign-in, and its own pass doesn't run: it may be another account's."""
        said, me = self.read(), sign_in(self.device)
        if not valid(said):
            unknown = self.owners is not None and self.owners.marked(self.name) and not self.owners.alone(self.name)
            said = {"id": secrets.token_hex(12), "used": ["unknown"] if unknown else []}
        if me not in said["used"]:
            self.write({**said, "used": [*said["used"], me]})

    def clear(self) -> None:
        if self.read() is not None:
            self.write(None)


def corrected(state: dict, here: str | None, record: dict | None, whose: str = OLD, called: str = "", **more) -> dict | None:
    """The state of an item in a store that isn't the one synced last, so that the pass takes the account's copy of an old
    value and sends a new one. One that nobody can tell stays here and isn't sent (``unsure``: what the person calls it).
    ``here``: the hash of its contents, None when it isn't in the store."""
    stays = state.get("gone") or state.get("detached") or state.get("local_only")
    if here is None:
        return state if stays or not state.get("synced") else None
    if state.get("fp") == here:
        return state
    detached = state.get("detached") and not state.get("foreign")
    if whose == NEW and not state.get("local_only"):
        return state if not detached else {**{k: v for k, v in state.items() if k != "detached"}, "c": (record or {}).get("c") or state.get("c")}
    if whose == UNSURE and not state.get("local_only") and not detached:
        return {**more, "foreign": True, "detached": True, "unsure": called, "fp": here, "c": (record or {}).get("c")}
    if state.get("local_only") or detached:
        return {**more, "fp": here, "c": (record or {}).get("c") or state.get("c"), "detached": True}
    return {**more, "fp": here, "c": None, "made": bool(state.get("made") or state.get("gone"))}
