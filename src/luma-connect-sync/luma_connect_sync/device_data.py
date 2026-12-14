# SPDX-License-Identifier: Apache-2.0
"""Whose the data on this device is (ADR-054 §3a).

The state of Sync is kept per registration, so a new sign-in starts with an empty one and would take everything on the
device for its own. What is on the device outlives a sign-in: saved passwords, app folders, settings. It belongs to the
Luma account it was synced with. That is remembered here, for each data type, as a hash of the account's name at the Hub
(``account_fingerprint``, the same one prairie_apps/connect_library.py keeps): not the device id, which every sign-in
changes, and not the Sync keys, which are new once synced data was deleted and set up again. The Hub is asked for it once
per sign-in, by the first cycle; until it answered nothing is sent ("checking").

Every zone Sync uses is in ``SYSTEM`` (a data type with an owner) or ``APART`` (with the reason it needs none). The
engine asks ``Owners.refuses`` before it touches a zone, so a zone in neither can't be used at all. For another
account's data a read finds nothing and a write raises ``Held``; the passes don't start in the first place.

Back on its own account, the type's pass compares first. ``begin_return`` hands it what this device last synced there
(the old state's rows, as ``base:<key>``) and sets ``return:<type>``. What differs from that was made meanwhile, maybe
under the other account: it stays here, marked ``foreign``, and isn't sent.

A return ends per item. ``return:<type>`` stays until the store answered in full, so an item that turns up later (a
keyring that was locked, a network that couldn't be read, an app that wasn't listed) is compared as well. ``apart:<key>``
keeps the contents that stayed here, also while the item is gone. Contents that are in neither and turn up after the
return ended were made by the account signed in. A marked item with new contents was edited by it: it syncs.

``owners.json``: {"v": 1, "current": {device, account, unnamed}, "accounts": {account: its registrations here},
"types": {type: entry}}. An entry has one of ``owner`` (the hash), ``state_of`` (it is another account's: the one that
state folder belongs to) or ``unknown``; ``device`` is the owner's last registration here, ``away`` says that another
account was signed in after it. ``unnamed``: the sign-ins just before this one whose account nobody could ask for; the
Hub lists an account's own registrations to it, signed-out ones too, and that tells whose they were.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import store_mark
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
SYSTEM = {"apps": "apps", "appstate:": "app_data", "appdata:": "app_data", "keychain": "passwords", "keychain-tv": "passwords", "wifi": "wifi",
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


# Why a type doesn't sync, in the words of connect_library.held_row.
OTHER, OWNER_UNKNOWN, CHECKING = "other-account", "owner-unknown", "checking"


def account_fingerprint(address: str, reply: dict) -> str:
    """The account behind GET /api/hub/sync/account, hashed; "" when the Hub names none. The same value as
    prairie_apps/connect_library.py account_fingerprint (both have the same test)."""
    name = reply.get("dav_username")
    if not isinstance(name, str) or not name:
        account = reply.get("account")
        number = account.get("id") if isinstance(account, dict) else None
        name = f"u{number}" if isinstance(number, (int, str)) and not isinstance(number, bool) and number != "" else ""
    parts = urlsplit(address)
    port = "" if parts.port in (None, {"https": 443, "http": 80}.get(parts.scheme)) else f":{parts.port}"
    hub = f"{parts.scheme}://{(parts.hostname or '').rstrip('.')}{port}{parts.path.rstrip('/')}"
    return hashlib.sha256(f"{hub}|{name}".encode()).hexdigest() if name else ""


def _own_devices(reply: dict) -> set[str]:
    overview = reply.get("overview")
    rows = overview.get("devices") if isinstance(overview, dict) else None
    return {str(row["id"]) for row in rows or [] if isinstance(row, dict) and row.get("id")}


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


def sentence(kind: str, reason: str = OTHER) -> str:
    what, many, _rows, _signs = TYPES[kind]
    stop = f"so {'they aren' if many else 'it isn'}'t syncing."
    if reason == CHECKING:
        return f"Luma Connect is still checking {what[0].lower() + what[1:]}, {stop}"
    verb = ("belong" if many else "belongs") if reason == OTHER else "may belong"
    return f"{what} {verb} to another Luma account, {stop}"


def _rows(path: Path, prefixes: tuple[str, ...]) -> dict[str, object]:
    """Rows of a registration's state by the start of their key. Raises sqlite3.Error when it can't be read."""
    if not prefixes:
        return {}
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
        return {key: json.loads(value) for start in prefixes
                for key, value in db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=?", (len(start), start))}


def _zones(path: Path) -> set[str]:
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"tokens", "mirror", "kv"} <= tables:
            return set()            # the process ended while it made the file: nothing was ever synced with it
        return {row[0] for row in db.execute("SELECT zone FROM tokens UNION SELECT zone FROM mirror")} | \
            {zone for (value,) in db.execute("SELECT value FROM kv WHERE key='zone_generations'") for zone in json.loads(value)}


LABELS = ("apps", "keychain", "keychain-tv", "wifi", "continue", "clipboard", "glide", "hop", "nearby", "camera", "device-profiles",
          "api-directory", *(f"settings-{c}-{k}" for c in ("appearance", "settings", "wallpaper", "keyboard", "dock")
                             for k in ("shared", "computer", "handheld", "tv", "phone", "tablet")))


class Owners:
    def __init__(self, local, device: str, bundle, hub) -> None:
        self.local, self.device, self.bundle, self.hub = local, device, bundle, hub
        self.folder = local.path.parent                 # this registration's
        self.root = self.folder.parent
        self.path = self.root / "owners.json"
        self._lock = threading.RLock()
        self._read: tuple[object, dict] | None = None
        self.problem = False                            # the Hub was asked whose this sign-in is and didn't say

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

    def _data(self) -> dict:
        with self._lock:
            try:
                info = self.path.stat()
                key = (info.st_ino, info.st_mtime_ns, info.st_size)
            except OSError:
                key = None
            if self._read is None or self._read[0] != key:
                self._read = (key, self._load())
            return self._read[1]

    # -- sign-ins
    def signed_in(self) -> bool:
        """A registration is used here. Kept before it does anything, so a switch is known after a crash too. True when
        it is a new one."""
        with self._writing() as data:
            before = data.get("current") or {}
            if before.get("device") == self.device:
                return False
            data["current"] = {"device": self.device, "account": None}
            if before and not before.get("account"):
                data["current"]["unnamed"] = [*before.get("unnamed", []), before["device"]]
        return True

    def _account(self, data: dict) -> str:
        """The account signed in now, "" while nobody knows."""
        current = data.get("current") or {}
        return str(current.get("account") or "") if current.get("device") == self.device else ""

    def settled(self) -> bool:
        data = self._data()
        return self.bundle() is None or bool(self._account(data)) and set(TYPES) <= set(data.get("types", {}))

    def settle(self) -> None:
        """Whose this sign-in is, asked of the Hub once, and what that means for every data type. Called by every cycle
        before anything is sent. Without an answer nothing is decided."""
        bundle = self.bundle()
        if bundle is None or self.settled():
            return
        try:
            reply = self.hub.call("GET", "/api/hub/sync/account")
            mine = account_fingerprint(self.hub.registration.hub, reply)
        except (HubError, ValueError) as error:
            reply, mine = {}, ""
            log.info("Whose this sign-in is couldn't be asked (%s); it is asked again", error)
        self.problem = not mine
        if not mine:
            return
        own = _own_devices(reply) | {self.device}
        with self._writing() as data:
            accounts = data.setdefault("accounts", {})
            if mine not in accounts:            # a Hub that moved to another address still lists the same registrations
                mine = next((name for name, devices in accounts.items() if own & set(devices)), mine)
            current = data.get("current") or {}
            accounts[mine] = sorted({*accounts.get(mine, []), self.device, *(own & {path.name for path in self.root.iterdir()})})
            others = [device for device in current.get("unnamed", []) if device not in own]
            if others:
                data["others"] = True           # signed in, and never said whose
            data["current"] = {"device": self.device, "account": mine}
            types = data.setdefault("types", {})
            for kind in TYPES:
                entry = types.get(kind)
                if entry is None:
                    entry = types[kind] = self._first(kind, bundle, mine, own)
                if "state_of" in entry and self._same(entry["state_of"], bundle, own):
                    entry = types[kind] = {"owner": mine, "device": entry["state_of"], "away": True}
                if entry.get("owner") == mine:
                    before = entry.get("device")
                    if entry.get("away") or (others and before != self.device) or (before != self.device and self._open(kind, before)):
                        self._begin_return(kind, before)
                    elif before and before != self.device:
                        self._carry(kind, before)
                    types[kind] = {"owner": mine, "device": self.device}
                elif "owner" in entry:
                    entry["away"] = True
        held = [kind for kind in TYPES if self.held(kind)]
        if held:
            log.info("On this device and not this account's, so not syncing: %s", ", ".join(held))

    # -- what the marks in the stores are compared with (store_mark.py)
    @staticmethod
    def _claimed(data: dict, name: str) -> list[str]:
        return data.get("claimed", {}).get(name.split(":")[0], [])

    def own_sign_ins(self, name: str) -> set[str]:
        data, bundle = self._data(), self.bundle()
        everywhere = {*bundle.members, *(row.split("/", 1)[0] for row in bundle.removed)} if bundle is not None else set()
        return {store_mark.sign_in(device) for device in
                {self.device, *everywhere, *data.get("accounts", {}).get(self._account(data), []), *self._claimed(data, name)}}

    def alone(self, name: str) -> bool:
        """No other account was signed in on this device, as far as anyone knows, or the person said that it is all this one's."""
        data = self._data()
        return bool(self._claimed(data, name)) or not (data.get("accounts", {}).keys() - {self._account(data)}) and not data.get("others")

    def marked(self, name: str) -> bool:
        return name in self._data().get("marked", [])

    def mark(self, name: str) -> None:
        if not self.marked(name):
            with self._writing() as data:
                data["marked"] = sorted({*data.get("marked", []), name})

    def put_back(self, kind: str, again: bool = False) -> None:
        """The store is one from under another account: compared as after a return to this one. ``again``: from the
        start, when another store was being compared."""
        if not returning(self.local, kind):
            log.info("What is here was put back from when another account was signed in: %s", kind)
        elif not again:
            return
        self._begin_return(kind, self.device)

    # -- the one check
    def reason(self, kind: str) -> str:
        """Why nothing of this data type syncs for the account signed in now, "" when it may."""
        if self.bundle() is None:
            return ""                   # not in Sync: there is nothing to send with
        data = self._data()
        mine, entry = self._account(data), data.get("types", {}).get(kind)
        if not mine or entry is None:
            return CHECKING
        if entry.get("owner") == mine:
            return ""
        return OWNER_UNKNOWN if "unknown" in entry else OTHER

    def held(self, kind: str) -> str:
        reason = self.reason(kind)
        return sentence(kind, reason) if reason else ""

    def refuses(self, label: str, name: str = "") -> str:
        kind = type_of(label, name)
        if kind == "passwords" and not name:        # the whole zone: it holds both
            return self.held(kind) and self.held("sign_ins")
        return self.held(kind) if kind else ""

    def rows(self) -> dict[str, dict]:
        """{data type: {held, held_reason, local_count}} of what is here and doesn't sync, as connect_library.held_row says
        it. A type there is nothing of here is left out. "checking" ends by itself with the next cycle; it is only said
        once the Hub was asked in vain."""
        out, counts = {}, self.local.get("held_counts", {})
        for kind in TYPES:
            reason, count = self.reason(kind), counts.get(kind)
            if reason and count != 0 and (reason != CHECKING or self.problem):
                out[kind] = {"held": sentence(kind, reason), "held_reason": reason}
                if count is not None:
                    out[kind]["local_count"] = count
        return out

    def status(self) -> dict[str, str]:
        """{data type: sentence} of every type that doesn't sync because it is another account's."""
        return {kind: self.held(kind) for kind in TYPES if (reason := self.reason(kind)) and (reason != CHECKING or self.problem)}

    def only_here(self) -> dict[str, int]:
        """{data type: how many of its items stay on this device only}: made here while another account was signed in."""
        if self.bundle() is None:
            return {}
        get = self.local.get
        away = {app for app in get("foreign:app_data", []) if (get(f"app:{app}") or {}).get("state") == "local_only"} | {
            key[len("apart:app:"):] for key, marks in self.local_rows("apart:app:").items() if any(mark[0] for mark in marks.values())}
        count = {"apps": len(get("foreign:apps", [])), "app_data": len(away), "sign_ins": len(self.local_rows("foreign:sign_ins:")),
                 "settings": len(set(get("foreign:settings", {})) & set(get("settings_device_only", []) or []))}
        for kind in ("passwords", "wifi"):
            count[kind] = sum(bool(row and row.get("foreign")) for row in self.local_rows(TYPES[kind][2][0]).values())
        return {kind: number for kind, number in count.items() if number and not self.reason(kind)}

    def unsure(self, settings: set[str] = frozenset()) -> str:
        """What isn't the same here and in the account, and nobody can tell which is the newer one (store_mark.UNSURE).
        ``settings``: the categories of settings that sync here."""
        rows = {kind: [row["unsure"] for row in self.local_rows(start).values() if isinstance(row, dict) and row.get("unsure")]
                for kind, start in (("passwords", "password:"), ("wifi", "wifi:"), ("sign_ins", "foreign:sign_ins:"))
                if self.bundle() is not None and not self.reason(kind)}
        if items := sorted(rows.get("passwords", []) + rows.get("wifi", [])):
            one = len(items) == 1
            names = f"“{items[0]}”" if one else f"“{items[0]}” and “{items[1]}”" if len(items) == 2 else f"“{items[0]}” and {len(items) - 1} more"
            return f"{names} {'isn’t' if one else 'aren’t'} the same here and in your account. Both were kept. " + \
                (f"Change {'it' if one else 'them'} here to sync {'it' if one else 'them'}, or remove {'it' if one else 'them'} here to use "
                 "your account’s.")
        if apps := sorted(rows.get("sign_ins", [])):
            return f"Your sign-in in {apps[0]} isn’t the same here and in your account. Both were kept. Sign out of {apps[0]} here to use " \
                   "your account’s."
        said = self.local.get("unsure:settings") or {}
        if self.bundle() is not None and not self.reason("settings") and abs(time.time() - said.get("at", 0)) < self.SAID:
            apart = set(self.local.get("foreign:settings", {})) & set(self.local.get("settings_device_only", []) or [])
            if any(category in settings for name, category in said["names"].items() if name in apart):
                return "Some settings aren’t the same here and in your account. Both were kept. Change one here to sync it again."
        return ""

    SAID = 7 * 86400        # one sentence for all settings, for a week: there can be many, and they just stay as they are

    def claim(self, kind: str = "") -> list[str]:
        """The person says that this device's data is the signed-in account's. Only where nobody can tell whose it is:
        data known to be another account's stays that account's. Returns the types that changed."""
        if kind and kind not in TYPES:
            raise ValueError(f"There is no {kind} data type.")
        bundle = self.bundle()
        if bundle is None:
            raise HubError(403, "This device has not joined Sync.", "not_member")
        self.settle()
        done = []
        with self._writing() as data:
            mine = self._account(data)
            if not mine:
                raise Held(sentence(kind or "settings", CHECKING))
            for one in [kind] if kind else list(TYPES):
                entry = data["types"][one]
                if "unknown" in entry:
                    data["types"][one] = {"owner": mine, "device": self.device}
                    data.setdefault("claimed", {})[one] = sorted(path.name for path in self.root.iterdir() if path.is_dir())
                    done.append(one)
                elif kind and entry.get("owner") != mine:
                    raise Held(sentence(kind))
        return done

    # -- the first start of this version
    def _first(self, kind: str, bundle, mine: str, own: set[str]) -> dict:
        """Whose a type is when nobody kept it: told from the state folder of every registration used here."""
        signs = TYPES[kind][3]
        mine_at, others, doubt = [], [], False
        for path in sorted(self.root.glob("*/state.sqlite")):
            device = path.parent.name
            if device == "apps":
                continue
            try:
                known = device == self.device or self._same(device, bundle, own)
                if not known and not _zones(path):
                    continue                    # signed in, never synced
                synced = any(_rows(path, (sign,)) for sign in signs)
            except (sqlite3.Error, OSError, ValueError):
                doubt = doubt or device not in own      # a state nobody can read: it may have synced this
                continue
            if known:
                mine_at += [(path.stat().st_mtime, device)] if synced else []
            else:
                others.append((path.stat().st_mtime, device, synced))
        if not others and not doubt:
            return {"owner": mine, "device": max(mine_at)[1] if mine_at else self.device}
        having = [row for row in others if row[2]]
        if doubt or (mine_at and having) or not (mine_at or having):
            return {"unknown": True}
        if mine_at:
            return {"owner": mine, "device": max(mine_at)[1]}
        last = max(having)[1]
        if all(device == last or _zones(self.root / device / "state.sqlite") & _zones(self.root / last / "state.sqlite")
               for _at, device, _synced in having):
            return {"state_of": last}
        return {"unknown": True}

    def _same(self, device: str, bundle, own: set[str]) -> bool:
        """That registration's state is of this account: the Hub lists it as the account's, its zones have this account's ids (a keyed hash of their
        labels that no other account shares), or this account's key lists the device."""
        if device in own or device in bundle.members or any(row.split("/", 1)[0] == device for row in bundle.removed):
            return True
        try:
            return bool(_zones(self.root / device / "state.sqlite") & {bundle.zone_id(label) for label in LABELS})
        except (sqlite3.Error, OSError, ValueError):
            return False

    # -- back on its own account
    def local_rows(self, start: str) -> dict[str, dict]:
        return {key: json.loads(value) for key, value in
                self.local.db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=?", (len(start), start)).fetchall()}

    def _old(self, kind: str, device: str | None, *starts: str) -> dict[str, object]:
        """Rows an earlier registration of this account left; none when there is nothing to read."""
        path = self.root / str(device) / "state.sqlite"
        try:
            return _rows(path, starts) if path.is_file() else {}
        except (sqlite3.Error, ValueError):
            return {}

    def _open(self, kind: str, device: str | None) -> bool:
        """The owner's last sign-in here didn't get to compare everything."""
        return kind != "settings" and any(self._old(kind, device, f"return:{kind}").values())

    def _carry(self, kind: str, device: str) -> None:
        """The same account again: what stayed apart stays apart, and everything else goes on as if nothing was."""
        start = TYPES[kind][2][0] if TYPES[kind][2] else ""
        rows = {} if not start else self._old(kind, device, f"apart:{start}", f"left:{start}", f"foreign:{kind}", f"compared:{kind}", f"pending:{kind}",
                                              f"hollow:{kind}", f"had:{kind}", f"mark:{kind}")
        if kind == "app_data":
            # What the app's folder was last compared with, else a change made while nobody was signed in would be a new
            # device's. "old:": the account may have been set up again and have nothing of it (AppData._sync_app).
            for key, row in self._old(kind, device, "app:").items():
                if isinstance(row, dict) and row.get("base") and key[4:] not in (rows.get("foreign:app_data") or []):
                    rows[key] = {**row, "base": f"old:{str(row['base']).removeprefix('old:')}", "use_synced": 0}
        if not rows:
            return
        if kind in ("passwords", "wifi"):
            rows.update({key: row for key, row in self._old(kind, device, start).items() if isinstance(row, dict) and row.get("foreign")})
        elif kind == "app_data":
            apart = {f"base:app:{app}" for app in rows.get("foreign:app_data", [])}
            rows.update({key: row for key, row in self._old(kind, device, "base:app:").items() if key in apart})
            self._carry_manifests(device)
        elif kind == "settings":
            kept = set(self.local.get("settings_device_only", []) or [])
            theirs = set(self._old(kind, device, "settings_device_only").get("settings_device_only") or [])
            rows.update(self._old(kind, device, "return:settings", "base:setting:", "unsure:settings"))      # a category that is off isn't compared yet
            rows.update({f"base:{key}": row for key, row in self._old(kind, device, "setting:").items()})
            rows["settings_device_only"] = sorted(kept | theirs & set(rows.get("foreign:settings") or {}))
        with self.local.lock:
            self.local.db.executemany("INSERT OR REPLACE INTO kv VALUES(?,?)", [(key, json.dumps(row)) for key, row in rows.items()])

    def _carry_manifests(self, device: str | None) -> None:
        if device == self.device:
            return
        (self.folder / "manifests").mkdir(mode=0o700, exist_ok=True)
        for manifest in (self.root / str(device) / "manifests").glob("*.json"):
            target = self.folder / "manifests" / manifest.name
            if not target.exists():
                target.write_bytes(manifest.read_bytes())
                target.chmod(0o600)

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
        if kind == "app_data":
            self._carry_manifests(device)
        # Contents that stayed here before still do, and what was here before is still known.
        if kind == "sign_ins":          # what was another account's then still is
            for key in self._old(kind, device, "foreign:sign_ins:"):
                base.pop(f"base:portal:{key[len('foreign:sign_ins:'):]}", None)
        if kind == "settings":
            apart = self._old(kind, device, "foreign:settings").get("foreign:settings") or {}
            base = {key: row for key, row in base.items() if key.split(":", 3)[-1] not in apart}
        base.update(self._old(kind, device, f"apart:{starts[0]}", f"left:{starts[0]}", f"had:{kind}"))
        with self.local.lock:
            db = self.local.db
            db.execute("BEGIN IMMEDIATE")
            try:
                for start in (*starts, *(f"base:{start}" for start in starts),
                              *(f"{mark}:{kind}" for mark in ("foreign", "compared", "pending", "hollow", "empty", "unsure"))):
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
    """The type's store answered in full and everything in it was compared: what turns up from now on is new."""
    with local.lock:
        for start in TYPES[kind][2]:
            local.db.execute("DELETE FROM kv WHERE substr(key,1,?)=?", (len(start) + 5, f"base:{start}"))
        local.db.execute("DELETE FROM kv WHERE key IN (?,?)", (f"return:{kind}", f"empty:{kind}"))


def apart(local, key: str, here: str, state: dict | None, record: dict | None, theirs: bool, back: bool, **more) -> dict | None:
    """The state of an item that is here, for passwords and Wi-Fi. ``here``: the hash of its contents; ``theirs``: the
    account's copy has the same; ``back``: not compared yet. A state with ``foreign``: the contents stay here and aren't
    sent. ``detached`` in it makes a version before this one leave them alone as well."""
    known = local.get(f"apart:{key}", [])
    marked = bool(state and state.get("foreign"))
    if theirs:
        if known:
            local.delete(f"apart:{key}")
        if marked:
            local.delete(key)
        return None if marked else state
    base = local.get(f"base:{key}") or {}
    if here not in known:
        if marked:                              # edited since, by the account signed in: its own now, and newer
            return {name: value for name, value in state.items() if name not in ("foreign", "detached", "unsure")}
        if state is not None or not back or (base.get("synced") and not base.get("gone") and base.get("fp") == here):
            return state
        local.put(f"apart:{key}", [*known, here])
    row = {**more, "foreign": True, "detached": True, "fp": here, "c": (record or {}).get("c")}
    if not marked:
        local.put(key, row)
    return row


def unanswered(local, kind: str, nothing: bool, sure: bool = True) -> bool:
    """During a return: a store that lists nothing although this account had items in it here (or that can't be sure) is
    one that isn't answering yet, for as long as five minutes of asking. Then the account's items are stored again, and
    the return goes on until something is listed."""
    if not returning(local, kind) or not nothing:
        return False
    had = any(local.db.execute("SELECT 1 FROM kv WHERE substr(key,1,?)=? LIMIT 1", (len(start) + 5, f"base:{start}")).fetchone()
              for start in TYPES[kind][2])
    if sure and not had:
        return False
    since = local.get(f"empty:{kind}") or time.time()
    if since > time.time() + 600:
        since = time.time()                     # noted while the clock ran ahead
    local.put(f"empty:{kind}", since)
    return time.time() - since < 300
