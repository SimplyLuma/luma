# SPDX-License-Identifier: Apache-2.0
"""Records for Luma's own apps on the host: put, delete and fetch changes per zone (org.projectluma.ConnectSync1.Records).

Sync for apps (ADR-057) serves apps in a sandbox through the portal and refuses callers the portal names as the host.
Some of Luma's own apps sync from the host: the sync worker that prairie-core-apps runs for Photos (and later Notes)
is a user service, not a sandbox. Before this interface it ran the engine itself with this service's keys. Now it
sends and receives plaintext records over D-Bus, and the service seals and opens them: no zone key, account key or
naming key ever leaves this process (ADR-057 §2.2).

Who may call: the management interface's rule (callers.py). Every app in a sandbox is refused; an unsandboxed program
of the person's is allowed, as for Glide. Such a program could read the keystore anyway; the interface gives it
nothing it couldn't take, and keeps keys out of its memory and its crash dumps.

Which zones: only zones an app declares in a root-owned JSON file in /usr/share/luma/sync/records.d, shipped with the
app's package and so approved by the release process, as first-party entries of the app registry are (ADR-057
§10.2): {"app": "org.projectluma.Photos", "zones": ["photos-library"]}. A declaration can never name a system zone
(the keychain, installed apps, app data, settings, the Sync for apps zones), so this interface can't reach them.

Model: a record is a name and a JSON value with a version (the Hub's). Writes name the version they replace; a stale
one comes back as a conflict with the current value and the caller merges. The caller keeps its own copy and its own
change token: the service keeps nothing per caller, so a caller that saves the token after applying a page never
misses a change. Records are padded before they are sealed (ADR-057 §2.4).

Another Luma account may sign in here at any time (service.py, ``_try_sign_in``), and the caller's copy and token are
about one account. A call works to its end for the account signed in when it began. GetZone names the account
(``account``: opaque, the same for as long as it is that account); until a connection has asked for the zone since the
change, its other calls are refused with ``account_changed``, so nothing it kept of one account reaches another.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from . import crypto, device_data
from .account import SyncStateError
from .hub import HubError

log = logging.getLogger("luma-connect-sync")

SYSTEM_DIR = Path("/usr/share/luma/sync/records.d")
PACKAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "sync" / "records.d"
ZONE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")
APP = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*){2,}")
# System zones a declaration may never name (engine labels; every label with a colon is refused by ZONE already).
RESERVED = {"apps", "keychain", "continue", "glide", "camera", "clipboard", "device-profiles", "api-directory"}
RESERVED_PREFIXES = ("settings-", "api-")
MAX_NAME = 255
MAX_VALUE = 256 * 1024          # canonical JSON bytes of one value, as Sync for apps (ADR-057 §3.3)
MAX_BATCH = 200                 # one Hub request
MAX_ARGUMENT = 8 * 1024 * 1024
MAX_TOLD = 1024                 # connections remembered; one forgotten asks again


def _owned_by_root(path: Path) -> bool:
    try:
        info = path.stat()
        folder = path.parent.stat()
    except OSError:
        return False
    return info.st_uid == 0 and not info.st_mode & 0o022 and folder.st_uid == 0 and not folder.st_mode & 0o022


def declarations(folders: list[tuple[Path, bool]] | None = None) -> dict[str, str]:
    """zone -> the app that declared it. ``folders`` is [(folder, must be root-owned)]: a source tree's own data
    first (a preview), then the image's. The first declaration of a zone wins; a bad file is skipped whole."""
    if folders is None:
        folders = [(PACKAGE_DIR, False)] if PACKAGE_DIR.is_dir() else []
        folders.append((SYSTEM_DIR, True))
    zones: dict[str, str] = {}
    for folder, root_only in folders:
        try:
            paths = sorted(folder.glob("*.json")) if folder.is_dir() else []
        except OSError:
            paths = []
        for path in paths:
            if path.name.startswith(".") or (root_only and not _owned_by_root(path)):
                continue
            try:
                data = json.loads(path.read_text())
                app, labels = data["app"], data["zones"]
                if not isinstance(app, str) or not APP.fullmatch(app) or not isinstance(labels, list) or \
                        not all(isinstance(label, str) and allowed_zone(label) for label in labels):
                    raise ValueError("an app ID and a list of zone labels")
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.warning("Records declaration %s skipped: %s", path.name, error)
                continue
            for label in labels:
                zones.setdefault(label, app)
    return zones


def allowed_zone(label: str) -> bool:
    return bool(ZONE.fullmatch(label)) and len(label) <= 64 and label not in RESERVED and not label.startswith(RESERVED_PREFIXES)


def _arguments(text: str) -> list:
    if not isinstance(text, str) or len(text) > MAX_ARGUMENT:
        raise SyncStateError("invalid", "The records are too large for one call.")
    try:
        items = json.loads(text)
    except ValueError as error:
        raise SyncStateError("invalid", "The records aren't JSON.") from error
    if not isinstance(items, list):
        raise SyncStateError("invalid", "The records must be a list.")
    if len(items) > MAX_BATCH:
        raise SyncStateError("invalid", f"At most {MAX_BATCH} records a call.")
    return items


def _name(item: dict) -> str:
    name = item.get("name")
    if not isinstance(name, str) or not name or "\0" in name or len(name.encode()) > MAX_NAME:
        raise SyncStateError("invalid", "A record name is 1 to 255 bytes of UTF-8 without NUL.")
    return name


def _base(item: dict) -> int:
    base = item.get("base", 0)
    if not isinstance(base, int) or isinstance(base, bool) or base < 0:
        raise SyncStateError("invalid", "A base version is a whole number, 0 for a new record.")
    return base


class Records:
    """For one sign-in: the next one's knows no connection yet."""

    def __init__(self, sync, declared=declarations) -> None:
        self.sync = sync
        self.declared = declared
        self.seen: set[tuple[str, str]] = set()
        self.told: dict[tuple[str, str], str] = {}      # (connection, zone) -> the account GetZone answered

    def account(self, app: str) -> str:
        """The account as this app may know it; "": not joined. Made from a key only the account's devices have."""
        bundle = self.sync.account.bundle()
        return crypto.mac(crypto.hkdf(bundle.names, "luma-sync-records-account-v1"), bundle.account, app)[:16].hex() if bundle else ""

    def _allow(self, sender: str, label: str) -> None:
        """Only a connection that knows whose zone it is."""
        app = self._zone(label)
        if self.told.get((sender, label)) != self.account(app):
            raise SyncStateError("account_changed", "Ask GetZone whose records these are: another Luma account may be signed in now.")
        self._log(sender, label, app)

    def _zone(self, label: str) -> str:
        """The zone's app, once Sync can carry it on this device."""
        app = self.declared().get(label) if isinstance(label, str) else None
        if app is None:
            raise SyncStateError("unknown_zone", "No app declared that zone for records.")
        if not self.sync.settings()["enabled"]:
            raise SyncStateError("off", "Sync is turned off on this device.")
        self.sync.engine.bundle()       # not joined: HubError not_member
        device_data.RECORD_ZONES.add(label)
        return app

    def _log(self, sender: str, label: str, app: str) -> None:
        if (sender, label) not in self.seen and len(self.seen) < 256:
            self.seen.add((sender, label))
            log.info("records: %s uses zone %s (%s)", sender, label, app)

    def status(self, sender: str, label: str) -> dict:
        """{zone, app, state, account}: available, off, not-member or unknown-zone ("account" is "" then). Never raises
        for those."""
        try:
            app = self._zone(label)
        except SyncStateError as error:
            return {"zone": label, "app": self.declared().get(label, ""), "state": error.code.replace("_", "-"), "account": ""}
        except HubError as error:
            if error.code != "not_member":
                raise
            return {"zone": label, "app": self.declared().get(label, ""), "state": "not-member", "account": ""}
        account = self.account(app)
        self.told.pop((sender, label), None)
        self.told[sender, label] = account
        for key in list(self.told)[:-MAX_TOLD]:
            self.told.pop(key, None)
        return {"zone": label, "app": app, "state": "available", "account": account}

    def fetch_changes(self, sender: str, label: str, token: int) -> dict:
        """One page of records changed after ``token`` (0: every record, deletions included):
        {records: [{name, version, value, deleted, writer, updated}], token, more}."""
        self._allow(sender, label)
        engine = self.sync.engine
        info = engine.zone(label, create=False)
        if info is None:
            return {"records": [], "token": 0, "more": False}
        rows, seq, more = engine.changes_page(info["zone"], max(0, int(token)))
        return {"records": [{"name": name, "version": version, "value": value, "deleted": value is None,
                             "writer": writer, "updated": updated} for name, value, version, writer, updated in rows],
                "token": seq, "more": more}

    def put(self, sender: str, label: str, text: str) -> dict:
        """[{name, value, base}] (a null value deletes) -> {saved: [{name, version}], conflicts: [{name, version, value,
        deleted, writer, updated}]}."""
        items = []
        for item in _arguments(text):
            if not isinstance(item, dict) or "value" not in item:
                raise SyncStateError("invalid", "Each record is {name, value, base}.")
            value = item["value"]
            if value is not None and len(crypto.canonical(value)) > MAX_VALUE:
                raise SyncStateError("invalid", f"A record value is at most {MAX_VALUE // 1024} KiB.")
            items.append((_name(item), value, _base(item)))
        return self._write(sender, label, items)

    def delete(self, sender: str, label: str, text: str) -> dict:
        """[{name, base}] -> as ``put``. A delete on a stale base is a conflict: the edit it missed stays."""
        items = []
        for item in _arguments(text):
            if not isinstance(item, dict):
                raise SyncStateError("invalid", "Each record is {name, base}.")
            items.append((_name(item), None, _base(item)))
        return self._write(sender, label, items)

    def _write(self, sender: str, label: str, items: list[tuple[str, object, int]]) -> dict:
        self._allow(sender, label)
        if len({name for name, _value, _base in items}) != len(items):
            raise SyncStateError("invalid", "A record appears twice in one call.")
        if not items:
            return {"saved": [], "conflicts": []}
        engine = self.sync.engine
        zone = engine.zone(label)["zone"]
        saved, conflicts = engine.write_many(zone, items, pad=True)
        return {"saved": [{"name": name, "version": version} for name, version in saved.items()],
                "conflicts": [{"name": name, "version": version, "value": value, "deleted": value is None,
                               "writer": writer, "updated": updated}
                              for name, (version, value, writer, updated) in conflicts.items()]}


__all__ = ["Records", "declarations", "allowed_zone", "SYSTEM_DIR"]
