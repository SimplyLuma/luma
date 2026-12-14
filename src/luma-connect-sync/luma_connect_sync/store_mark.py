# SPDX-License-Identifier: Apache-2.0
"""Whether a store on this device (the keyring, NetworkManager's profiles, an app's sign-ins, dconf) is the one synced last.

Stores are put back from backups, start over and roll back with the system; the sync state doesn't go with them. So the
store carries a mark: ``id``, random and renewed after every pass that changed something, and ``used``, the sign-ins on
this device it was used under since it was last synced (hashes of their random ids). The state keeps the same ``id``.

* The same id: everything as usual. What is missing was deleted here, what differs was changed here.
* Another id, or none: the store proves nothing. What is missing in it comes back, and where it differs from the
  account's the account's counts, a deletion too (``corrected``). New items in it are new.
* Used under another account's sign-in, or without a mark on a device other accounts were on: compared as after a
  return to this account (device_data.py). What isn't as this account last had it stays here and isn't sent.

A mark is no item of the store: it never syncs and nothing here lists or counts it.
"""
from __future__ import annotations

import hashlib
import logging
import secrets

log = logging.getLogger("luma-connect-sync")
UNSEEN = object()
SAME, OLDER, OTHER = "same", "older", "other"


def sign_in(device: str) -> str:
    return hashlib.sha256(f"luma-sync-mark|{device}".encode()).hexdigest()[:24]


def valid(said) -> bool:
    return isinstance(said, dict) and isinstance(said.get("id"), str) and isinstance(said.get("used"), list)


class Mark:
    """``read()`` gives what the store says (None: nothing) and raises when it can't be asked; ``write(said)`` puts it."""

    def __init__(self, engine, local, device: str, name: str, read, write) -> None:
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
        said = {"id": secrets.token_hex(12), "used": sorted({*used, sign_in(self.device)})}
        # Both are the store's until it has the new one: a process that ends in between knows it again.
        now = row["next"] if row.get("next") and self._says(row["next"]) else row.get("now")
        self.local.put(f"mark:{self.name}", {"now": now, "next": said["id"], "due": True})
        try:
            self.write(said)
        except Exception as error:  # noqa: BLE001 - locked or not allowed meanwhile: the next pass does it
            log.info("The mark of %s wasn't written: %s", self.name.split(":")[0], type(error).__name__)
            return True
        self.seen = said if self.seen is not UNSEEN else UNSEEN
        self.local.put(f"mark:{self.name}", {"now": said["id"]})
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
        if valid(said) and me not in said["used"]:
            self.write({**said, "used": [*said["used"], me]})


def corrected(state: dict, here: str | None, record: dict | None, **more) -> dict | None:
    """The state of an item in a store that isn't the one synced last, so that the pass takes the account's copy.
    ``here``: the hash of its contents, None when it isn't in the store."""
    stays = state.get("gone") or state.get("detached") or state.get("local_only")
    if here is None:
        return state if stays or not state.get("synced") else None
    if state.get("fp") == here:
        return state
    if state.get("local_only") or (state.get("detached") and not state.get("foreign")):
        return {**more, "fp": here, "c": (record or {}).get("c") or state.get("c"), "detached": True}
    return {**more, "fp": here, "c": None, "made": bool(state.get("made") or state.get("gone"))}
