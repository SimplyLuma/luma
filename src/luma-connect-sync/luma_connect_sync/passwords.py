# SPDX-License-Identifier: Apache-2.0
"""Sign-ins and passwords in the person's keyring (ADR-054 §3, "Keychain").

Only items an app marks as syncable leave the device. On Luma today an item
is syncable when, in the person's default (login) keyring:

* it carries the attribute ``luma:sync`` = ``1``, set by the app when it
  stores the item (any Secret Service client can: it is one more attribute),
  or
* its ``xdg:schema`` is listed in an allow-list file,
  ``/usr/share/luma/sync/keychain.d/*.toml``, which an app's package (or Luma
  for its own apps) ships for sign-ins that mean the same on every device::

      [[items]]
      schema = "org.example.App.Account"
      app = "org.example.App"               # optional: the app the item belongs to
      classes = ["computer", "handheld"]    # the default; "tv" only for a TV app's own sign-in

Whatever an item or a list says, these never sync, on the sending and the
receiving side: ``luma:sync`` = ``device-only``; Connect's own device
credentials and every ``org.projectluma.Connect*`` item; device keys
(``*.Device`` schemas, items naming a device or machine); SSH and GPG
passphrases; NetworkManager secrets (the Wi-Fi category carries those);
Chromium and Electron "Safe Storage" keys; GNOME Online Accounts; Tide's
source passwords (Tide syncs them itself).

Computers and handhelds share the ``keychain`` zone (records ``item:<hash of
the attributes>``, next to the secret-portal records of app data). A TV never
reads it: TVs share ``keychain-tv`` among themselves, with the sign-ins of
apps installed on the TV (``luma:application`` or the list's ``app``) only.

Records are last-writer-wins by hybrid logical clock; a delete is a record
with ``gone``. Nothing is read while the keyring is locked, and nothing ever
unlocks it or asks for its password. A delete reaches another device only
for an item that was synced; there, an item it had before Sync started stays.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import clock, device_data, store_mark

log = logging.getLogger("luma-connect-sync")

ZONE, TV_ZONE = "keychain", "keychain-tv"
PREFIX = "item:"
MARK, MARK_ON, MARK_DEVICE_ONLY = "luma:sync", "1", "device-only"
APP = "luma:application"
SCHEMA = "xdg:schema"
SYSTEM_DIR = Path("/usr/share/luma/sync/keychain.d")
PACKAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "sync" / "keychain.d"
CLASSES = ("computer", "handheld", "tv")
MAX_SECRET = 64 * 1024
MARK_SCHEMA = "org.projectluma.ConnectSync.Mark"     # store_mark.py; like all of Connect's own, it never syncs
NM_SCHEMA = "org.freedesktop.NetworkManager.Connection"

NEVER_SCHEMA_PREFIXES = ("org.projectluma.Connect", "org.projectluma.Tide.", "org.freedesktop.NetworkManager.",
                         "org.gnome.keyring.", "org.gnupg.", "org.gnome.OnlineAccounts", "org.freedesktop.Secret.Generic.ssh",
                         "chrome_libsecret_os_crypt_password")
NEVER_SCHEMA_SUFFIXES = (".Device", ".DeviceKey", ".Identity")
DEVICE_ATTRIBUTES = {"device", "device-id", "device_id", "machine-id", "machine_id"}


@dataclass(frozen=True)
class Entry:
    schema: str
    app: str
    classes: tuple[str, ...]
    match: tuple[tuple[str, str], ...] = ()       # more attributes the item must have (e.g. kind = "stream-key")


def allow_list(folders: list[Path] | None = None) -> list[Entry]:
    if folders is None:
        override = os.environ.get("LUMA_SYNC_KEYCHAIN_DIR")
        folders = [Path(override)] if override else [SYSTEM_DIR if SYSTEM_DIR.is_dir() else PACKAGE_DIR]
    out: list[Entry] = []
    for folder in folders:
        for path in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            if path.name.startswith("."):
                continue
            try:
                tables = tomllib.loads(path.read_text()).get("items", [])
            except (OSError, ValueError) as error:
                log.warning("Keychain allow-list %s skipped: %s", path.name, error)
                continue
            for table in tables if isinstance(tables, list) else []:
                schema = table.get("schema") if isinstance(table, dict) else None
                if not isinstance(schema, str) or not schema:
                    continue
                classes = tuple(c for c in table.get("classes", ("computer", "handheld")) if c in CLASSES)
                match = table.get("match") if isinstance(table.get("match"), dict) else {}
                out.append(Entry(schema, str(table.get("app") or ""), classes,
                                 tuple(sorted((str(k), str(v)) for k, v in match.items() if k != SCHEMA))))
    return out


def never(attributes: dict[str, str], label: str = "") -> str | None:
    """Why an item never syncs, whoever marked or listed it; None if it may."""
    schema = str(attributes.get(SCHEMA, ""))
    if attributes.get(MARK) == MARK_DEVICE_ONLY:
        return "marked this device only"
    if schema.startswith(NEVER_SCHEMA_PREFIXES) or schema.endswith(NEVER_SCHEMA_SUFFIXES):
        return "a device credential or another category's secret"
    if DEVICE_ATTRIBUTES & set(attributes):
        return "names a device"
    if str(attributes.get("unique", "")).startswith("ssh-store:") or "ssh" in schema.lower() or "keygrip" in attributes \
            or "gnupg" in schema.lower():
        return "an SSH or GPG passphrase"
    if label.endswith("Safe Storage") or "os_crypt" in schema:
        return "a browser's device key"
    return None


def identity(attributes: dict[str, str]) -> dict[str, str]:
    """What an item is, whether or not it carries the mark."""
    return {k: str(v) for k, v in sorted(attributes.items()) if k != MARK}


def name_of(attributes: dict[str, str]) -> str:
    return PREFIX + hashlib.sha256(json.dumps(identity(attributes), sort_keys=True).encode()).hexdigest()[:40]


def fingerprint(label: str, attributes: dict, secret: str, kind: str) -> str:
    return hashlib.sha256(json.dumps([label, dict(sorted(attributes.items())), secret, kind]).encode()).hexdigest()


def valid(record) -> bool:
    if not isinstance(record, dict) or not clock.valid(record.get("c")):
        return False
    if record.get("gone") is True:
        return True
    attributes = record.get("attributes")
    return (isinstance(attributes, dict) and bool(attributes) and all(isinstance(k, str) and isinstance(v, str) for k, v in attributes.items())
            and isinstance(record.get("label"), str) and isinstance(record.get("secret"), str)
            and len(record["secret"]) <= MAX_SECRET and isinstance(record.get("type", ""), str))


def record_fingerprint(record: dict) -> str:
    return fingerprint(record["label"], record["attributes"], record["secret"], record.get("type") or "text/plain")


class Passwords:
    def __init__(self, engine, local, device: str, device_class: str, keyring=None, installed=None,
                 entries: list[Entry] | None = None) -> None:
        self.engine, self.local, self.device, self.device_class = engine, local, device, device_class
        self._keyring, self._installed, self._entries = keyring, installed, entries
        self.zone = TV_ZONE if device_class == "tv" else ZONE

    @property
    def keyring(self):
        if self._keyring is None:
            self._keyring = Keyring()
        return self._keyring

    def mark(self) -> store_mark.Mark:
        return store_mark.Mark(self.engine, self.local, self.device, "passwords", lambda: self.keyring.mark("passwords"),
                               lambda said: self.keyring.put_mark("passwords", said), self.had())

    def had(self) -> store_mark.Had:
        return store_mark.Had(self.engine, self.local, "passwords")

    def use(self) -> None:
        if self.keyring.available():
            self.mark().use()

    def unmark(self) -> None:
        """Passwords don't sync here any more: the keyring says nothing about it."""
        if self.keyring.available():
            self.mark().clear()

    def entries(self) -> list[Entry]:
        return [e for e in (self._entries if self._entries is not None else allow_list()) if self.device_class in e.classes]

    def installed(self) -> set[str]:
        if self._installed is not None:
            return set(self._installed())
        from . import apps
        return apps.installed_names()

    # -- which items
    def _owner(self, attributes: dict[str, str]) -> str:
        if attributes.get(APP):
            return str(attributes[APP])
        schema = attributes.get(SCHEMA, "")
        return next((e.app for e in self.entries() if e.schema == schema and e.app), "")

    def accepts(self, attributes: dict[str, str], label: str = "") -> bool:
        """This device may hold a synced copy: the receiver's own rules, whatever the sender's version knew."""
        if never(attributes, label):
            return False
        if self.device_class == "tv":
            owner = self._owner(attributes)
            installed = self.installed()
            return bool(owner) and (f"flatpak:{owner}" in installed or f"store:{owner}" in installed)
        return True

    def _searches(self) -> list[dict[str, str]]:
        return [{MARK: MARK_ON}] + [{SCHEMA: e.schema, **dict(e.match)} for e in self.entries()]

    def _local(self, names: dict[str, dict]) -> dict[str, dict]:
        """name -> item, for every syncable item here and every item synced before (found by its attributes)."""
        items: dict[str, dict] = {}
        self._unread = set()                    # here, and not to be read now: neither changed nor deleted
        for query in self._searches():
            for item in self.keyring.search(query):
                if item.get("secret") is None or len(item["secret"]) > MAX_SECRET:
                    self._unread.add(name_of(item["attributes"]))
                    continue                    # not text, or too large: stays here
                if self.accepts(item["attributes"], item["label"]):
                    items.setdefault(name_of(item["attributes"]), item)
        for name, attributes in names.items():
            if name in items or not attributes:
                continue
            for item in self.keyring.search(attributes):
                if identity(item["attributes"]) == identity(attributes) and item.get("secret") is None:
                    self._unread.add(name)
                elif identity(item["attributes"]) == identity(attributes):
                    if never(item["attributes"], item["label"]) == "marked this device only" or self.accepts(item["attributes"], item["label"]):
                        items[name] = item
                    break
        return items

    def fingerprint(self) -> str:
        """Cheap, no secrets read: the syncable items' attributes and change times, and whether the keyring is open."""
        try:
            if not self.keyring.available():
                return "locked"
            parts = [self.keyring.stamps(query) for query in self._searches()]
        except Exception:  # noqa: BLE001 - no keyring here
            return ""
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    def count(self) -> int | None:
        """How many items here could sync, without reading a secret; None while the keyring is locked."""
        if not self.keyring.available():
            return None
        return len({json.dumps(stamp[0]) for query in self._searches() for stamp in self.keyring.stamps(query)})

    # -- one pass
    def _state_names(self) -> dict[str, dict]:
        with self.local.lock:
            rows = self.local.db.execute("SELECT key,value FROM kv WHERE key LIKE ?", (f"password:{self.zone}:%",)).fetchall()
        out = {}
        for key, value in rows:
            state = json.loads(value)
            if isinstance(state, dict):
                out[key[len(f"password:{self.zone}:"):]] = state
        return out

    def _put_state(self, name: str, state: dict | None) -> None:
        self.mark().due()
        key = f"password:{self.zone}:{name}"
        if state is None:
            self.local.delete(key)
        else:
            if state.get("fp"):
                self.had().saw(f"{self.zone}:{name}", state["fp"])
            self.local.put(key, state)

    def run(self) -> dict[str, int]:
        counts = {"sent": 0, "applied": 0, "added": 0, "removed": 0, "kept": 0, "skipped": 0}
        if not self.keyring.available():
            return counts                       # locked or not running: nothing is read, nothing is taken as deleted
        states = self._state_names()
        if self.engine.zone(self.zone, create=False) is not None:
            self.engine.fetch(self.zone)
        remote = {name: value for name, (_v, value, _w) in self.engine.all(self.zone).items()
                  if name.startswith(PREFIX) and valid(value)}
        known = {name: st.get("attrs") or {} for name, st in states.items()}
        known.update({name: rec["attributes"] for name, rec in remote.items() if not rec.get("gone") and name not in known})
        mark, had = self.mark(), self.had()
        found = mark.compare()
        items = self._local(known)
        if not self.keyring.available() or not mark.still() or device_data.unanswered(self.local, "passwords", not items):
            return counts                       # it locked or was put back while it was read: what isn't in the list isn't gone
        contents = {name: fingerprint(item["label"], item["attributes"], item["secret"], item.get("type") or "text/plain")
                    for name, item in items.items()}
        if found == store_mark.OTHER and self.engine.owners is not None:
            self.engine.owners.put_back("passwords")
            states = self._state_names()
        elif found == store_mark.OLDER:
            log.info("Passwords: this keyring isn't the one synced last; the account's items count")
            for name in {**states, **items}:
                item, state, here = items.get(name), states.get(name), contents.get(name)
                if name in self._unread or (item and (state or {}).get("local_only") and never(item["attributes"], item["label"])):
                    continue
                whose = had.whose(f"{self.zone}:{name}", here, [mark], item.get("modified")) if item else store_mark.OLD
                if state is None and whose != store_mark.OLD:
                    continue                    # new here
                states[name] = store_mark.corrected(state or {}, here, remote.get(name), whose, (item or {}).get("label") or "A password",
                                                    attrs=(item or {}).get("attributes"))
                if states[name] != state:
                    self._put_state(name, states[name])
            states = {name: state for name, state in states.items() if state is not None}
        synced_here = [n for n, st in states.items() if st.get("synced") and not st.get("gone") and not st.get("detached")]
        if len(synced_here) > 1 and not items and not (found == store_mark.SAME and store_mark.valid(mark.seen)):
            # Every synced item gone at once is a keyring that started over (made again, or reset), not deletes: this
            # device takes the account's items again, and nothing is deleted elsewhere.
            log.info("Passwords: this keyring is new; the account's items are stored again")
            for name in synced_here:
                self._put_state(name, None)
                states.pop(name, None)
        key = f"passwords_before:{self.zone}"
        if self.local.get(key) is None:
            self.local.put(key, sorted(items))  # items here when sync started here: deletes elsewhere never remove them
        before = set(self.local.get(key, []))
        if before - set(items):
            before &= set(items)
            self.local.put(key, sorted(before))
        fresh = self._not_compared(items)
        outgoing: dict[str, tuple[dict, dict]] = {}
        for name in sorted(set(items) | set(remote) | set(states)):
            if name not in items and name in self._unread and (states.get(name) or {}).get("synced"):
                counts["kept"] += 1
                continue
            state = self._kept_apart(name, items.get(name), remote.get(name), states.get(name), name in fresh)
            if state and state.get("foreign"):
                counts["kept"] += 1
                continue
            result = self._one(name, items.get(name), remote.get(name), state, before, outgoing)
            if result:
                counts[result] += 1
        if outgoing:
            answers = self.engine.save_many(self.zone, {name: value for name, (value, _state) in outgoing.items()})
            for name, (value, state) in outgoing.items():
                saved, _now = answers.get(name, (False, None))
                if saved:
                    self._put_state(name, {**state, "c": value["c"], "synced": True})
                    counts["sent"] += 1
                else:
                    counts["skipped"] += 1
        if fresh or (device_data.returning(self.local, "passwords") and not self.local.get("empty:passwords")):
            device_data.returned(self.local, "passwords")
            self.local.put("compared:passwords", [json.dumps(query, sort_keys=True) for query in self._searches()])
        if not device_data.returning(self.local, "passwords"):
            for name, here in contents.items():
                had.saw(f"{self.zone}:{name}", here, items[name].get("modified"))
            mark.renew(found != store_mark.SAME)
        return counts

    def _not_compared(self, items: dict[str, dict]) -> set[str]:
        """The items to compare because another account was signed in here: all at the first pass after it; later those
        that only an entry the list of apps didn't have then finds, and those this device didn't take before."""
        if device_data.returning(self.local, "passwords"):
            return set(items)
        done = self.local.get("compared:passwords")
        if done is None:
            return set()
        old = [json.loads(query) for query in done]
        new = [query for query in self._searches() if query not in old]
        found = lambda item, query: all(item["attributes"].get(k) == v for k, v in query.items())  # noqa: E731
        return {name for name, item in items.items() if new and any(found(item, q) for q in new) and not any(found(item, q) for q in old)}

    def _kept_apart(self, name, item, record, state, back: bool) -> dict | None:
        """The item's state. After another account was signed in here, an item that isn't as this account last had it here
        was added or changed meanwhile: it stays as it is and isn't sent (``foreign``, device_data.apart) until it is
        edited here, is the account's again, or is deleted here (then the account's copy comes back)."""
        if item is None:
            if state and state.get("foreign"):
                self._put_state(name, None)
                return None
            return state
        here = fingerprint(item["label"], item["attributes"], item["secret"], item.get("type") or "text/plain")
        theirs = bool(record and not record.get("gone") and not record.get("device_only") and record_fingerprint(record) == here)
        return device_data.apart(self.local, f"password:{self.zone}:{name}", here, state, record, theirs, back, attrs=item["attributes"])

    def _one(self, name, item, record, state, before, outgoing) -> str | None:
        if item is not None and never(item["attributes"], item["label"]):
            if state is None or not state.get("local_only"):
                self._put_state(name, {"local_only": True, "c": (record or {}).get("c")})
            return "kept"                       # marked "this device only" here: neither sent nor replaced
        if state and state.get("local_only"):
            if item is None:
                return None
            state = None
        if record is not None and (record.get("device_only") is True or
                                   (not record.get("gone") and not self.accepts(record["attributes"], record["label"]))):
            return "kept" if item is not None else None
        if item is None:
            return self._absent(name, record, state)
        kind = item.get("type") or "text/plain"
        here = fingerprint(item["label"], item["attributes"], item["secret"], kind)
        local_changed = state is None or state.get("fp") != here
        # Only its deletion was ever here: this one was made here since.
        made_here = state is None and (record or {}).get("gone") and name not in before and not self.had().listed(f"{self.zone}:{name}", here)
        remote_newer = record is not None and not made_here and (state is None or clock.newer(record["c"], state.get("c")))
        base = {"attrs": item["attributes"], "made": bool(state and state.get("made"))}
        if record is not None and remote_newer and (state is None or not local_changed or state.get("detached")):
            if record.get("gone"):
                if name in before and not base["made"]:
                    self._put_state(name, {**base, "fp": here, "c": record["c"], "detached": True})
                    return "kept"
                if not self.keyring.delete(item["attributes"]):
                    return "skipped"
                self._put_state(name, {"gone": True, "c": record["c"], "synced": True})
                return "removed"
            if record_fingerprint(record) == here:
                self._put_state(name, {**base, "fp": here, "c": record["c"], "synced": True})
                return None
            return self._store(name, record, base, "applied")
        if state and state.get("detached") and not local_changed:
            return None
        if not local_changed and record is not None:
            return None
        if record is not None and not record.get("gone") and record_fingerprint(record) == here:
            self._put_state(name, {**base, "fp": here, "c": record["c"], "synced": True})
            return None
        value = {"c": clock.tick(self.local, "passwords_clock", self.device, (record or {}).get("c")),
                 "label": item["label"], "attributes": dict(item["attributes"]), "secret": item["secret"], "type": kind}
        outgoing[name] = (value, {**base, "fp": here})
        return None

    def _absent(self, name, record, state) -> str | None:
        if record is None:
            if state is not None:
                self._put_state(name, None)
            return None
        if record.get("gone"):
            if state and state.get("synced") and not state.get("gone"):
                self._put_state(name, {"gone": True, "c": record["c"], "synced": True})
            return None
        if state and state.get("synced") and not state.get("gone") and not state.get("detached"):
            if clock.newer(record["c"], state.get("c")):
                return self._store(name, record, {"attrs": record["attributes"], "made": True}, "added")
            value = {"c": clock.tick(self.local, "passwords_clock", self.device, record["c"]), "gone": True}
            saved, _now = self.engine.save(self.zone, name, value)
            if saved:
                self._put_state(name, {"gone": True, "c": value["c"], "synced": True})
                return "sent"
            return "skipped"
        if state and (state.get("gone") or state.get("detached")) and not clock.newer(record["c"], state.get("c")):
            return None
        return self._store(name, record, {"attrs": record["attributes"], "made": True}, "added")

    def _store(self, name: str, record: dict, base: dict, result: str) -> str | None:
        try:
            self.keyring.store(record["label"], record["attributes"], record["secret"], record.get("type") or "text/plain")
        except Exception as error:  # noqa: BLE001 - a keyring that refused: tried again next cycle
            log.info("Passwords: an item from another device wasn't stored: %s", str(error)[:200])
            return "skipped"
        self._put_state(name, {**base, "attrs": record["attributes"], "fp": record_fingerprint(record), "c": record["c"],
                               "synced": True})
        return result


# ---------------------------------------------------------------- the Secret Service, through libsecret

class Keyring:
    """The person's default keyring. Never unlocks it and never prompts: a locked keyring reads as unavailable."""

    def __init__(self) -> None:
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import GLib, Secret
        self.Secret, self.GLib = Secret, GLib
        self.service = Secret.Service.get_sync(Secret.ServiceFlags.OPEN_SESSION, None)

    def _collection(self):
        try:
            return self.Secret.Collection.for_alias_sync(self.service, "default", self.Secret.CollectionFlags.NONE, None)
        except self.GLib.Error:
            return None

    def available(self) -> bool:
        collection = self._collection()
        return collection is not None and not collection.get_locked()

    def _items(self, attributes: dict[str, str], load: bool) -> list:
        collection = self._collection()
        if collection is None or collection.get_locked():
            return []
        prefix = collection.get_object_path() + "/"
        flags = self.Secret.SearchFlags.ALL | (self.Secret.SearchFlags.LOAD_SECRETS if load else 0)
        found = self.service.search_sync(None, attributes, flags, None) or []
        return [item for item in found if item.get_object_path().startswith(prefix) and not item.get_locked()]

    def search(self, attributes: dict[str, str]) -> list[dict]:
        out = []
        for item in self._items(attributes, True):
            value = item.get_secret()
            text = value.get_text() if value is not None else None
            out.append({"label": item.get_label() or "", "attributes": dict(item.get_attributes()), "secret": text,
                        "type": (value.get_content_type() if value is not None else "") or "text/plain", "modified": item.get_modified()})
        return out

    def stamps(self, attributes: dict[str, str]) -> list:
        return sorted([sorted(dict(item.get_attributes()).items()), item.get_modified()] for item in self._items(attributes, False))

    def store(self, label: str, attributes: dict[str, str], secret: str, kind: str = "text/plain") -> None:
        value = self.Secret.Value.new(secret, -1, kind)
        mine = identity(attributes)
        for item in self._items(mine, False):
            if identity(dict(item.get_attributes())) == mine:
                item.set_secret_sync(value, None)
                if item.get_label() != label:
                    item.set_label_sync(label, None)
                if dict(item.get_attributes()) != attributes:
                    item.set_attributes_sync(None, attributes, None)
                return
        collection = self._collection()
        if collection is None or collection.get_locked():
            raise RuntimeError("the keyring is locked")
        self.Secret.Item.create_sync(collection, None, attributes, label, value, self.Secret.ItemCreateFlags.REPLACE, None)

    def delete(self, attributes: dict[str, str]) -> bool:
        mine = identity(attributes)
        for item in self._items(mine, False):
            if identity(dict(item.get_attributes())) == mine:
                item.delete_sync(None)
        return True

    def mark(self, kind: str) -> dict | None:
        """What the keyring says about itself (store_mark.py)."""
        found = self._items({SCHEMA: MARK_SCHEMA, "kind": kind}, True)
        if not self.available():
            raise RuntimeError("the keyring is locked")
        value = found[0].get_secret() if found else None
        try:
            return json.loads(value.get_text() or "") if value is not None else None
        except ValueError:
            return None

    def put_mark(self, kind: str, said: dict | None) -> None:
        if said is None:
            self.delete({SCHEMA: MARK_SCHEMA, "kind": kind})
            return
        self.store("Luma Connect Sync (not a password)", {SCHEMA: MARK_SCHEMA, "kind": kind}, json.dumps(said))

    # NetworkManager's secrets kept by the session's agent ("only for this user"), as GNOME Shell stores them.
    def nm_secret(self, uuid: str, setting: str, key: str) -> str | None:
        found = self.search({SCHEMA: NM_SCHEMA, "connection-uuid": uuid, "setting-name": setting, "setting-key": key})
        if not self.available() or (found and found[0]["secret"] is None):
            raise RuntimeError("the keyring can't be read")
        return found[0]["secret"] if found else None

    def store_nm_secret(self, uuid: str, connection: str, setting: str, key: str, secret: str) -> None:
        self.store(f"Network secret for {connection}/{setting}/{key}",
                   {SCHEMA: NM_SCHEMA, "connection-uuid": uuid, "setting-name": setting, "setting-key": key}, secret)
