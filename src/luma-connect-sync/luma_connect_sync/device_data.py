# SPDX-License-Identifier: Apache-2.0
"""Whose the data on this device is (ADR-054 §3a).

The state of Sync is kept per registration, so a new sign-in starts with an empty one and would take everything on the
device for its own. What is on the device outlives a sign-in: saved passwords, app folders, settings. It belongs to the
Luma account it was synced with. That is remembered here, for each data type, as a hash of the account in the Sync
bundle (not the device id, which every sign-in changes).

Every zone Sync uses is in ``SYSTEM`` (a data type with an owner) or ``APART`` (with the reason it needs none). The
engine asks ``Owners.refuses`` before it touches a zone, so a zone in neither can't be used at all. For another
account's data a read finds nothing and a write raises ``Held``; the passes don't start in the first place.

Back on its own account, the type's pass compares first. ``begin_return`` hands it what this device last synced there
(the old state's rows, as ``base:<key>``) and sets ``return:<type>``. What differs from that was made meanwhile, maybe
under the other account: it stays here, marked ``foreign``, and is never sent.

``owners.json``: {"v": 1, "current": {device, account}, "types": {type: entry}}. An entry has one of ``owner`` (the
hash), ``state_of`` (it is another account's: the one that state folder belongs to) or ``unknown``; ``device`` is the
owner's last registration here, ``away`` says that another sign-in came after it.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path

from . import crypto
from .hub import HubError

log = logging.getLogger("luma-connect-sync")

# data type -> (how the status names it, plural, state rows its pass compares with, rows that show it was synced)
TYPES: dict[str, tuple[str, bool, tuple[str, ...], tuple[str, ...]]] = {
    "apps": ("The list of apps on this device", False, ("install:",), ("install:", "apps_seen")),
    "app_data": ("The app data on this device", False, ("app:",), ("app:",)),
    "sign_ins": ("These app sign-ins", True, ("portal:",), ("portal:",)),
    "passwords": ("These passwords", True, ("password:",), ("password:", "passwords_before:")),
    "wifi": ("These Wi-Fi networks", True, ("wifi:",), ("wifi:", "wifi_before")),
    "settings": ("These settings", True, ("setting:",), ("setting:",)),
    "continue": ("What is open on this device", False, (), ("cycle_seq",)),
}
# zone label, or its start when it ends in ":" or "-" -> data type
SYSTEM = {"apps": "apps", "appdata:": "app_data", "keychain": "passwords", "keychain-tv": "passwords", "wifi": "wifi",
          "settings-": "settings", "continue": "continue"}
APART = {
    "api:": "an app's own zones: each account has its own stores (apps_api/accounts.py)",
    "api-directory": "what the account's apps are, from those stores",
    "coedit:": "an editing session open now, from those stores",
    "clipboard": "live: what was just copied, sealed to the devices that are on now, gone after minutes",
    "glide": "live: where this device listens",
    "hop": "live: where this device listens",
    "nearby": "live: where this device listens",
    "camera": "live: this device's camera offer and the asks for it",
    "device-profiles": "the device itself: its model, form and CPU",
}


RECORD_ZONES: set[str] = set()      # zones a root-owned declaration gives to one of Luma's own apps (records.py)


class Held(HubError):
    """This device's data belongs to another account: nothing of it goes out or comes in."""

    def __init__(self, message: str) -> None:
        super().__init__(409, message, "other_account")


def account_hash(account: str) -> str:
    return hashlib.sha256(crypto.lp("luma-sync-device-data-v1", account)).hexdigest()[:32]


def _listed(label: str, table: dict) -> str | None:
    if label in table:
        return table[label]
    return next((value for start, value in table.items() if start[-1] in ":-" and label.startswith(start)), None)


def type_of(label: str, name: str = "") -> str | None:
    """The data type of a zone, None for one that needs no owner. A zone nobody decided about raises."""
    if label.startswith("keychain") and name.startswith("portal:"):
        return "sign_ins"
    kind = _listed(label, SYSTEM)
    if kind is not None or _listed(label, APART) is not None:
        return kind
    if label in RECORD_ZONES:
        return None             # records.py: the app keeps its copies per account and is refused until it asked whose
    raise ValueError(f"{label}: whose data this zone holds isn't decided (device_data.py)")


def sentence(kind: str, known: bool = True) -> str:
    what, many, _rows, _signs = TYPES[kind]
    verb = ("belong" if many else "belongs") if known else "may belong"
    return f"{what} {verb} to another Luma account, so {'they aren' if many else 'it isn'}'t syncing."


def _rows(path: Path, prefixes: tuple[str, ...]) -> dict[str, object]:
    """Rows of a registration's state by the start of their key. Raises sqlite3.Error when it can't be read."""
    if not prefixes:
        return {}
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
        return {key: json.loads(value) for start in prefixes
                for key, value in db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=?", (len(start), start))}


def _zones(path: Path) -> set[str]:
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
        return {row[0] for row in db.execute("SELECT zone FROM tokens UNION SELECT zone FROM mirror")} | \
            {zone for (value,) in db.execute("SELECT value FROM kv WHERE key='zone_generations'") for zone in json.loads(value)}


LABELS = ("apps", "keychain", "keychain-tv", "wifi", "continue", "clipboard", "glide", "hop", "nearby", "camera", "device-profiles",
          "api-directory", *(f"settings-{c}-{k}" for c in ("appearance", "settings", "wallpaper", "keyboard", "dock")
                             for k in ("shared", "computer", "handheld", "tv", "phone", "tablet")))


class Owners:
    def __init__(self, local, device: str, bundle) -> None:
        self.local, self.device, self.bundle = local, device, bundle
        self.folder = local.path.parent                 # this registration's
        self.root = self.folder.parent
        self.path = self.root / "owners.json"
        self._lock = threading.RLock()
        self._read: tuple[object, dict] | None = None
        self._settled = ""

    # -- the file
    @contextmanager
    def _writing(self):
        """The file as it is now, kept when the block ends; one writer at a time (the service and the CLI)."""
        with self._lock:
            handle = os.open(self.root / "owners.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX)
                data = self._load()
                before = json.dumps(data, sort_keys=True)
                yield data
                if json.dumps(data, sort_keys=True) != before:
                    self._save(data)
            finally:
                os.close(handle)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict) and data.get("v") == 1 and isinstance(data.get("types", {}), dict) and \
                    all(isinstance(entry, dict) for entry in data.get("types", {}).values()):
                return data
        except FileNotFoundError:
            return {"v": 1}
        except (OSError, ValueError):
            pass
        log.warning("Whose data is on this device can't be read; nothing of it syncs until that is settled")
        return {"v": 1, "types": {kind: {"unknown": True} for kind in TYPES}}

    def _save(self, data: dict) -> None:
        temporary = self.path.with_name(f".owners-{os.getpid()}")
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
        with os.fdopen(handle, "w") as file:
            json.dump(data, file, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.path)

    def _entries(self) -> dict:
        with self._lock:
            try:
                info = self.path.stat()
                key = (info.st_ino, info.st_mtime_ns, info.st_size)
            except OSError:
                key = None
            if self._read is None or self._read[0] != key:
                self._read = (key, self._load().get("types", {}))
            return self._read[1]

    # -- sign-ins
    def signed_in(self) -> None:
        """A registration is used here. Kept before it does anything, so a switch is known after a crash too."""
        with self._writing() as data:
            before = data.get("current") or {}
            if before.get("device") == self.device:
                return
            for entry in data.get("types", {}).values():
                if before and before.get("account") != entry.get("owner"):
                    entry["away"] = True        # the one before was another account's, or nobody learnt whose
            data["current"] = {"device": self.device, "account": None}

    def settle(self) -> None:
        """This sign-in's account is known: decide for every data type, once per process and whenever the file moved on."""
        bundle = self.bundle()
        if bundle is None:
            return
        mine = account_hash(bundle.account)
        if self._settled == mine and set(TYPES) <= set(self._entries()):
            return
        with self._writing() as data:
            types = data.setdefault("types", {})
            for kind in TYPES:
                entry = types.get(kind)
                if entry is None:
                    entry = types[kind] = self._first(kind, bundle, mine)
                if "state_of" in entry and self._same(entry["state_of"], bundle):
                    entry = types[kind] = {"owner": mine, "device": entry["state_of"], "away": True}
                if entry.get("owner") == mine:
                    if entry.get("away") or (entry.get("device") != self.device and self._marked(kind, entry.get("device"))):
                        self._begin_return(kind, entry.get("device"))
                    types[kind] = {"owner": mine, "device": self.device}
                elif "owner" in entry:
                    entry["away"] = True
            if (data.get("current") or {}).get("device") == self.device:
                data["current"]["account"] = mine
        self._settled = mine
        held = [kind for kind in TYPES if self.held(kind)]
        if held:
            log.info("On this device and not this account's, so not syncing: %s", ", ".join(held))

    # -- the one check
    def held(self, kind: str) -> str:
        """Why nothing of this data type syncs for the account signed in now, "" when it may."""
        bundle = self.bundle()
        if bundle is None:
            return ""                   # not in Sync: there is nothing to send with
        if self._settled != account_hash(bundle.account) or kind not in self._entries():
            self.settle()
        entry = self._entries().get(kind) or {"unknown": True}
        if entry.get("owner") == self._settled:
            return ""
        return sentence(kind, known="unknown" not in entry)

    def refuses(self, label: str, name: str = "") -> str:
        kind = type_of(label, name)
        if kind == "passwords" and not name:        # the whole zone: it holds both
            return self.held(kind) and self.held("sign_ins")
        return self.held(kind) if kind else ""

    def status(self) -> dict[str, str]:
        """{data type: sentence} of what doesn't sync because it is another account's."""
        if self.bundle() is None:
            return {}
        return {kind: reason for kind in TYPES if (reason := self.held(kind))}

    def claim(self, kind: str = "") -> list[str]:
        """The person says that this device's data is the signed-in account's. Only where nobody can tell whose it is:
        data known to be another account's stays that account's. Returns the types that changed."""
        if kind and kind not in TYPES:
            raise ValueError(f"There is no {kind} data type.")
        bundle = self.bundle()
        if bundle is None:
            raise HubError(403, "This device has not joined Sync.", "not_member")
        self.settle()
        mine, done = account_hash(bundle.account), []
        with self._writing() as data:
            for one in [kind] if kind else list(TYPES):
                entry = data["types"][one]
                if "unknown" in entry:
                    data["types"][one] = {"owner": mine, "device": self.device}
                    done.append(one)
                elif kind and entry.get("owner") != mine:
                    raise Held(sentence(kind))
        return done

    # -- the first start of this version
    def _first(self, kind: str, bundle, mine: str) -> dict:
        """Whose a type is when nobody kept it: told from the state folder of every registration used here."""
        signs = TYPES[kind][3]
        same, others, doubt = False, [], False
        for path in sorted(self.root.glob("*/state.sqlite")):
            device = path.parent.name
            if device == "apps":
                continue
            try:
                known = device == self.device or self._same(device, bundle)
                if not known and not _zones(path):
                    continue                    # signed in, never synced
                synced = any(_rows(path, (sign,)) for sign in signs)
            except (sqlite3.Error, OSError, ValueError):
                doubt = True                    # a state nobody can read: it may have synced this
                continue
            if known:
                same = same or synced
            else:
                others.append((path.stat().st_mtime, device, synced))
        if not others and not doubt:
            return {"owner": mine, "device": self.device}
        having = [row for row in others if row[2]]
        if doubt or (same and having) or not (same or having):
            return {"unknown": True}
        if same:
            return {"owner": mine, "device": self.device, "away": False}
        last = max(having)[1]
        if all(device == last or _zones(self.root / device / "state.sqlite") & _zones(self.root / last / "state.sqlite")
               for _at, device, _synced in having):
            return {"state_of": last}
        return {"unknown": True}

    def _same(self, device: str, bundle) -> bool:
        """That registration's state is of this account: its zones have this account's ids (a keyed hash of their
        labels that no other account shares), or this account's key lists the device."""
        if device == self.device or device in bundle.members or any(row.split("/", 1)[0] == device for row in bundle.removed):
            return True
        try:
            return bool(_zones(self.root / device / "state.sqlite") & {bundle.zone_id(label) for label in LABELS})
        except (sqlite3.Error, OSError, ValueError):
            return False

    # -- back on its own account
    def local_rows(self, start: str) -> dict[str, dict]:
        return {key: json.loads(value) for key, value in
                self.local.db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=?", (len(start), start)).fetchall()}

    def _marked(self, kind: str, device: str | None) -> bool:
        """The owner's last sign-in here still kept things apart."""
        try:
            path = self.root / str(device) / "state.sqlite"
            if any(_rows(path, (f"return:{kind}", f"foreign:{kind}")).values()):
                return True
            return any(isinstance(row, dict) and row.get("foreign") for row in _rows(path, TYPES[kind][2]).values())
        except (sqlite3.Error, ValueError):
            return False

    def _begin_return(self, kind: str, device: str | None) -> None:
        """Hand the type's pass what was last synced under this account here. In one transaction; done again after a crash."""
        starts = TYPES[kind][2]
        if kind == "continue":
            return                      # what is open now, whoever opened it: a new snapshot replaces the last
        base: dict[str, object] = {}
        try:
            path = self.root / str(device) / "state.sqlite"
            if path.is_file():
                base = _rows(path, tuple(f"base:{start}" for start in starts))      # a return that never finished
                base.update({f"base:{key}": row for key, row in _rows(path, starts).items()
                             if not (isinstance(row, dict) and row.get("foreign")) and (kind != "app_data" or (row or {}).get("base"))})
                if kind == "apps":
                    base = {"base:apps_seen": _rows(path, ("apps_seen",)).get("apps_seen")
                            or _rows(path, ("base:apps_seen",)).get("base:apps_seen") or []}
        except (sqlite3.Error, ValueError):
            base = {}                   # nothing to compare with: all of it counts as made meanwhile
        if kind == "app_data" and device != self.device:
            (self.folder / "manifests").mkdir(mode=0o700, exist_ok=True)
            for manifest in (self.root / str(device) / "manifests").glob("*.json"):
                target = self.folder / "manifests" / manifest.name
                if not target.exists():
                    target.write_bytes(manifest.read_bytes())
                    target.chmod(0o600)
        with self.local.lock:
            db = self.local.db
            db.execute("BEGIN IMMEDIATE")
            try:
                for start in (*starts, *(f"base:{start}" for start in starts), f"returned:{kind}", f"foreign:{kind}"):
                    if start != "app:":         # an app's switch stays; only what its folder is compared with goes
                        db.execute("DELETE FROM kv WHERE substr(key,1,?)=?", (len(start), start))
                rows = {**base, f"return:{kind}": True}
                if kind == "app_data":
                    rows.update({key: {**row, "base": None} for key, row in self.local_rows("app:").items()})
                db.executemany("INSERT OR REPLACE INTO kv VALUES(?,?)", [(key, json.dumps(row)) for key, row in rows.items()])
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise


def returning(local, kind: str) -> bool:
    return bool(local.get(f"return:{kind}"))


def returned(local, kind: str) -> None:
    """The type's first pass compared everything."""
    with local.lock:
        for start in TYPES[kind][2]:
            local.db.execute("DELETE FROM kv WHERE substr(key,1,?)=?", (len(start) + 5, f"base:{start}"))
        local.db.execute("DELETE FROM kv WHERE key=?", (f"return:{kind}",))
