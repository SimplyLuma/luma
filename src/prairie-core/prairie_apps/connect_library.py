# SPDX-License-Identifier: Apache-2.0

"""Whose library is it: the one check every Luma Connect service passes before it syncs.

What an app keeps on this device (notes, contacts, calendar, photos, cities, books, music servers,
messages) is one library per person at the device, not one per Luma account. Another account that signs
in here finds the first one's library. So each library remembers the account it syncs with, and:

- the library's own account: it syncs;
- another account, or one that can't be told yet (offline, a Hub that names no account, state from
  before this was kept that doesn't say): it is held. Nothing is sent, received, changed or deleted;
- its own account again after another was signed in here: it syncs, as ``returning``. What was changed on
  this device in between (the ``away`` window) is never taken as that account's. The service keeps it on
  this device and takes the account's version; without a way to compare, the library stays held.

``Libraries.gate`` is called once per pass, under the sync lock, before anything is requested for a
service. A service missing from ``RETURN`` is never let through.

``libraries.json`` beside the sync state, kept through a sign-out. It names no account, only hashes:
``signed_in`` {registration, account, since}; ``libraries`` {service: {account, away: {since, until}}};
``held`` {service: reason}, what ``status`` and the apps show (``why_held``).
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

# How a service comes back to its own account after another was signed in here:
# "compare": it takes the account's version and keeps this device's changes here (returning());
# "unless-added": it goes on when nothing was added meanwhile, else it stays held;
# "hold": it can't tell what was added meanwhile, so it stays held.
RETURN = {
    "notes": "compare", "contacts": "compare", "calendar": "compare", "world-clocks": "compare",
    "weather-places": "compare", "leaf-books": "compare", "tide-sources": "compare",
    "photos": "unless-added", "messages": "hold", "calls": "hold",
}
# What each service leaves in the sync state once it has synced: "hub|device id|" + one of these.
TRACES = {
    "notes": ("notes", "notes-delta"),
    "contacts": ("contacts", "contacts-dav"),
    "calendar": ("calendar", "tasks"),
    "world-clocks": ("collection|world-clocks", "collection|clock-alarms-computer",
                     "collection|clock-alarms-handheld", "collection|clock-alarms-tv"),
    "weather-places": ("collection|weather-places",),
    "leaf-books": ("collection|leaf-books",),
    "tide-sources": ("collection|tide-sources", "collection|tide-library"),
    "photos": ("photos",),
    "messages": ("messages|sent", "messages|store"),
    "calls": ("calls|sent", "calls|store"),
}
# What the next registration of the same account goes on from; the rest belongs to one registration.
CARRIED = ("account-id", "notes", "notes-delta", *(suffix for suffixes in TRACES.values() for suffix in suffixes
                                                  if suffix.startswith("collection|")))

NOUNS = {
    "notes": "These notes", "contacts": "These contacts", "calendar": "This calendar", "photos": "These photos",
    "world-clocks": "These clocks", "weather-places": "These places", "leaf-books": "These books",
    "tide-sources": "This music library", "messages": "These messages", "calls": "This call history",
}
SINGULAR = frozenset({"calendar", "tide-sources", "calls"})
OTHER, OWNER_UNKNOWN, ACCOUNT_UNKNOWN, ADDED, OLD_HUB = (
    "other-account", "owner-unknown", "account-unknown", "changed-meanwhile", "cannot-compare")


def sentence(service: str, reason: str) -> str:
    """Why a library isn't syncing, for a person."""
    noun = NOUNS.get(service, "These items")
    one = service in SINGULAR
    stop = "so it isn’t syncing." if one else "so they aren’t syncing."
    if reason == OTHER:
        return f"{noun} {'belongs' if one else 'belong'} to another Luma account, {stop}"
    if reason in (ADDED, OLD_HUB):
        return f"{noun} may include changes made while another Luma account was signed in, {stop}"
    if reason == ACCOUNT_UNKNOWN:
        return f"Luma Connect can’t tell yet which account this is, {stop}"
    return f"Luma Connect can’t tell which account {noun[0].lower() + noun[1:]} {'belongs' if one else 'belong'} to, {stop}"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def account_fingerprint(address: str, reply: dict) -> str:
    """The account behind GET /api/hub/sync/account, hashed; "" when the Hub doesn't name one. Both names are
    the Hub's permanent number for the account ("u12", 12): the same in every sign-in, whatever its
    email address, name or phone number."""
    name = reply.get("dav_username")
    if not isinstance(name, str) or not name:
        account = reply.get("account")
        number = account.get("id") if isinstance(account, dict) else None
        name = f"u{number}" if isinstance(number, (int, str)) and not isinstance(number, bool) and number != "" else ""
    return _hash(f"{address}|{name}") if name else ""


def _file(environment) -> Path:
    from .connect_sync import connect_data_directory
    return connect_data_directory(environment) / "libraries.json"


def _load(environment) -> dict:
    """{} only when there is no file yet: an unreadable one is an error, never "no owner"."""
    from .connect_sync import ConnectError
    path = _file(environment)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not all(isinstance(value.get(key), dict)
                                                  for key in ("signed_in", "libraries", "held")):
            raise ValueError("not a library record")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConnectError(f"{path} could not be read ({error}); nothing is syncing.") from None
    return value


def _when(text: str, otherwise: float) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return otherwise


def why_held(service: str, environment=None) -> str:
    """Why this library isn't syncing, or "". Reads only: for ``status`` and the apps."""
    from .connect_sync import ConnectError, hub_url, load_identity
    try:
        identity = load_identity(environment)
        if identity is None:
            return ""
        data = _load(environment)
    except ConnectError:
        return sentence(service, ACCOUNT_UNKNOWN)
    if data.get("signed_in", {}).get("registration") != _hash(f"{hub_url(identity.hub)}|{identity.device_id}"):
        return sentence(service, ACCOUNT_UNKNOWN)    # no pass has run since this sign-in
    reason = data["held"].get(service)
    return sentence(service, reason) if reason else ""


class Libraries:
    """The owners, for one pass of one registration. Called under the sync lock."""

    def __init__(self, *, environment, identity, address: str, http, state: dict, scope: str, clock=time.time):
        self.environment, self.identity, self.address = environment, identity, address
        self.http, self.state, self.scope, self.clock = http, state, scope, clock
        self.account = ""
        self.problem: Exception | None = None      # why the account couldn't be asked for; worth a retry
        self._reply: dict | None = None
        self.data = _load(environment) or {"signed_in": {}, "libraries": {}, "held": {}}
        registration, before = _hash(f"{address}|{identity.device_id}"), self.data["signed_in"]
        if before.get("registration") != registration:
            if before and not before.get("account"):
                self._away("", before["since"])      # signed in and out again before anyone could ask who it was
            if not before and f"{scope}|revision" in state:
                # The first pass ever with this record, and this registration has synced everything before.
                self.data["synced_before"] = registration
            self.data["signed_in"] = {"registration": registration, "account": "",
                                      "since": min(clock(), _when(identity.registered_at, clock()))}
            self._save()

    def _save(self) -> None:
        path = _file(self.environment)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=".libraries-", dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self.data, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _away(self, account: str, since: float) -> None:
        """``account`` ("" for not known) was signed in from ``since``: every other account's library was away."""
        for entry in self.data["libraries"].values():
            if not account or entry.get("account") != account:
                entry["away"] = {"since": min(since, entry.get("away", {}).get("since", since))}

    # ------------------------------------------------------------ the account

    def _ask(self) -> dict:
        from .connect_sync import _account
        if self._reply is None:
            self._reply = _account(self.http, self.identity, self.address)
        return self._reply

    def _identify(self) -> None:
        """Whose this registration is; asked once, a registration never changes account."""
        from .connect_sync import AuthorisationError, ConnectError
        key = f"{self.scope}|account-id"
        if not self.state.get(key):
            try:
                found = account_fingerprint(self.address, self._ask())
            except AuthorisationError:
                raise
            except ConnectError as error:
                found, self.problem = "", error
            if found:
                self.state[key] = found
        self.account = str(self.state.get(key) or "")
        if self.account and self.data["signed_in"].get("account") != self.account:
            self.data["signed_in"]["account"] = self.account
            self._away(self.account, self.data["signed_in"]["since"])

    def _own_devices(self) -> set[str]:
        """This account's registrations, signed-out ones included, as the Hub lists them to itself."""
        overview = self._ask().get("overview")
        rows = overview.get("devices") if isinstance(overview, dict) else None
        return {str(row["id"]) for row in rows or [] if isinstance(row, dict) and row.get("id")}

    # ------------------------------------------------- an owner not written down

    def _scopes(self, service: str) -> set[str]:
        """The registrations this library has synced under, from the sync state."""
        return {key[:-len(suffix) - 1] for key in self.state for suffix in TRACES[service]
                if key.endswith(f"|{suffix}") and key.count("|") == suffix.count("|") + 2}

    def _earlier_sign_in(self) -> bool:
        """The lock file is made by the first sync ever and never written: older than this sign-in, there
        was another before it whose state went with its sign-out."""
        try:
            made = (_file(self.environment).parent / ".sync.lock").stat().st_mtime
        except OSError:
            return False
        return made < _when(self.identity.registered_at, 0)

    def _left_address_books(self) -> set[str]:
        """Starts of device ids: the Luma address books that signing out left behind in the contacts service."""
        env = os.environ if self.environment is None else self.environment
        config = Path(env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", str(Path.home()))) / ".config")
        prefix = "luma-connect-contacts-"
        return {path.stem.removeprefix(prefix) for path in (config / "evolution" / "sources").glob(f"{prefix}*.source")}

    def _first_owner(self, service: str) -> tuple[bool, bool]:
        """(this account's, returning) for a library whose owner was never written down."""
        others = {tuple(scope.rsplit("|", 1)) for scope in self._scopes(service) - {self.scope}}
        if others:
            own = self._own_devices()
            return all(address == self.address and device in own for address, device in others), False
        if self._scopes(service) or self.data.get("synced_before") == self.data["signed_in"]["registration"]:
            return True, False
        if not self._earlier_sign_in():
            return True, False
        short = lambda device: re.sub(r"[^a-z0-9]", "", device.lower())[:12]
        left = self._left_address_books() - {short(self.identity.device_id)}
        return bool(left) and left <= {short(device) for device in self._own_devices()}, True

    # --------------------------------------------------------------- the check

    def gate(self, enabled: dict[str, bool]) -> dict[str, str]:
        """Turns off in ``enabled`` every service whose library isn't this account's. Returns why, per service."""
        from .connect_sync import AuthorisationError, ConnectError
        self._identify()
        held: dict[str, str] = {}
        for service in [name for name, on in enabled.items() if on]:
            try:
                reason = self._reason(service)
            except AuthorisationError:
                raise
            except ConnectError as error:
                reason, self.problem = ACCOUNT_UNKNOWN, error
            if reason:
                held[service] = reason
                enabled[service] = False
        self.data["held"] = held
        if self.account:
            self._carry()
        self.state[f"{self.scope}|returning"] = sorted(
            service for service, entry in self.data["libraries"].items() if enabled.get(service) and entry.get("away"))
        self._save()
        return held

    def _reason(self, service: str) -> str:
        if not self.account:
            return ACCOUNT_UNKNOWN
        if service not in RETURN:
            return OWNER_UNKNOWN
        entry = self.data["libraries"].setdefault(service, {"account": ""})
        if not entry["account"]:
            mine, returning = self._first_owner(service)
            if not mine:
                return OWNER_UNKNOWN
            entry["account"] = self.account
            if returning:
                entry.setdefault("away", {})["since"] = 0
        if entry["account"] != self.account:
            return OTHER
        away = entry.get("away")
        if away:
            if "until" not in away:
                away["until"] = self.clock()
                self.state.pop(f"{self.scope}|returned", None)
            if RETURN[service] == "hold" or (RETURN[service] == "unless-added" and self._photos_added(away["since"])):
                return ADDED
        return ""

    def foreign(self, service: str) -> bool:
        """For sharing that goes on while its service is switched off: not with another account's library."""
        return (not self.account or service in self.data["held"]
                or self.data["libraries"].get(service, {}).get("account", self.account) not in ("", self.account))

    def _photos_added(self, since: float) -> bool:
        from .connect_photos import _walk, library_directory
        try:
            return any(path.stat().st_ctime >= since for path in _walk(library_directory(self.environment)))
        except OSError:
            return True

    def _carry(self) -> None:
        """A new registration of the same account goes on from what the one before had acknowledged."""
        own = {key[:-len("|account-id")] for key, value in self.state.items()
               if key.endswith("|account-id") and value == self.account} - {self.scope}
        for scope in own:
            for suffix in CARRIED:
                value = self.state.pop(f"{scope}|{suffix}", None)
                if suffix == "account-id" or value is None or f"{self.scope}|{suffix}" in self.state:
                    continue
                if isinstance(value, dict):
                    value = {key: entry for key, entry in value.items() if key not in ("pulled_revision", "fingerprint")}
                self.state[f"{self.scope}|{suffix}"] = value

    # ------------------------------------------------------------- coming back

    def away(self, service: str) -> dict | None:
        return self.data["libraries"].get(service, {}).get("away")

    def hold(self, service: str, reason: str) -> str:
        """A service that finds out on the way that it can't go on."""
        self.data["held"][service] = reason
        self._save()
        return sentence(service, reason)

    def settled(self, service: str) -> None:
        """What was changed here while another account was signed in is sorted out."""
        # The address book service may have been away: Personal has not been looked at then.
        for suffix in {"contacts": ("contacts-dav",), "calendar": ("calendar", "tasks")}.get(service, ()):
            if not self.state.get(f"{self.scope}|{suffix}", {}).get("migrated"):
                return
        if self.data["libraries"].get(service, {}).pop("away", None) is not None:
            key = f"{self.scope}|returning"
            self.state[key] = [name for name in self.state.get(key, []) if name != service]
            self._save()


def returning(state: dict, scope: str, service: str) -> bool:
    """Whether this pass is the library's first with its account after another was signed in here."""
    return service in state.get(f"{scope}|returning", ())


def keep_here(environment, name: str, value) -> Path:
    """This device's version of a list, as a file of its own, before the account's version replaces it."""
    directory = _file(environment).parent / "kept"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False)
    path = directory / f"{name}-{_hash(text)[:12]}.json"
    if not path.exists():
        temporary = directory / f".{path.name}"
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    return path


def after_sign_out(state: dict) -> dict:
    """What stays of the sync state: what the account's next sign-in here goes on from, and the traces of a
    library whose owner isn't written down. No credential is in it."""
    suffixes = {*CARRIED, *(suffix for group in TRACES.values() for suffix in group)} - {
        "contacts-dav", "calendar", "tasks", "messages|sent", "messages|store", "calls|sent", "calls|store"}
    return {key: value for key, value in state.items()
            if key.count("|") >= 2 and key.split("|", 2)[2] in suffixes}
