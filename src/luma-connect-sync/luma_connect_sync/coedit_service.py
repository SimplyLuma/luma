# SPDX-License-Identifier: Apache-2.0
"""luma-coeditd: org.projectluma.Coedit1, the live co-editing channel on this device.

Started by D-Bus activation when Notes opens a page and gone a minute after
the last page closes. It holds the one WebSocket this device keeps to the
Hub's relay while documents are open (``coedit.py`` says what travels and how
it is sealed), so an app never sees the device's Hub token or keys, and no
request is spent per keystroke: the connection costs one request, frames
cost none.

Interface (data/org.projectluma.Coedit1.xml):
  Status() -> s                       {"state": available|unavailable|offline, "reason", "device", "name"}
  Join(s doc) -> s                    opens the room; {"room", "device", "name", "version", "state": b64 durable copy or ""}
  Leave(s doc)
  Send(s doc, ay message)             one sealed update frame
  SetPresence(s doc, ay presence)     the latest goes out within 200 ms; never stored
  Commit(s doc, ay state) -> s        the durable copy; {"saved": bool, "state": b64 of the stored copy on a conflict}
Signals, to the app that joined only:
  Message(s doc, ay message, s device)   Presence(s doc, ay presence, s device)
  Peers(s doc, s json)                    Channel(s json)

Who may call: Notes and Viola in their Flatpak sandboxes (the app id from the
caller's ``.flatpak-info``, as portals read it) or one of them run from the host
(``LUMA_COEDIT_HOST_APP``, a preview). Rooms are per app id. luma-hop
(/usr/libexec/luma-hop on the host) has one room, ``signals``, for its
connection offers: Join answers at once (no durable copy), Commit is refused.
"""
from __future__ import annotations

import configparser
import hashlib
import json
import logging
import os
import random
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import gi
gi.require_version("Gio", "2.0")
gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup  # noqa: E402

from . import coedit, crypto  # noqa: E402
from .account import Account  # noqa: E402
from .crypto import CryptoError  # noqa: E402
from .engine import Engine, LocalState, state_directory  # noqa: E402
from .hub import Hub, HubError, SignIn, connect_directory, load_registration  # noqa: E402
from .keystore import KeystoreError, open_keystore  # noqa: E402

BUS_NAME = "org.projectluma.Coedit1"
OBJECT_PATH = "/org/projectluma/Coedit1"
INTERFACE = "org.projectluma.Coedit1"
ERROR = "org.projectluma.Coedit1.Error"
IDLE_EXIT = 60                   # seconds with no room open before the service leaves
PING = 60
log = logging.getLogger("luma-coeditd")


def introspection() -> str:
    for path in (Path("/usr/share/dbus-1/interfaces/org.projectluma.Coedit1.xml"),
                 Path(__file__).resolve().parent.parent / "data" / "org.projectluma.Coedit1.xml"):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError("org.projectluma.Coedit1.xml")


def account_mark(account: str, app: str) -> str:
    """Tells an app whether the signed-in account is the one it had before. Another app's mark of it is another one, and
    none says who it is."""
    return hashlib.sha256(f"luma-coedit-account-v1\0{app}\0{account}".encode()).hexdigest()[:32]


def caller_app(connection: Gio.DBusConnection, sender: str) -> str:
    """The calling app's id: from its sandbox's .flatpak-info, or the host preview's declared app."""
    result = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                  "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)),
                                  GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 2000, None)
    pid = result.unpack()[0]
    info = Path(f"/proc/{pid}/root/.flatpak-info")
    try:
        text = info.read_text()
    except FileNotFoundError:
        # Not sandboxed: a program of this user on the host, which can read the keystore anyway. luma-hop gets its
        # signals room; otherwise only a preview that says which app it is gets rooms, under that app's id.
        try:
            app = coedit.host_app(os.readlink(f"/proc/{pid}/exe"))
        except OSError:
            app = ""
        return app or os.environ.get("LUMA_COEDIT_HOST_APP", "")
    except OSError:
        return ""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    return parser.get("Application", "name", fallback="")


_marks: dict[str, tuple] = {}       # {library: (its files, the mark in it)}


def _last_checked(mark: dict) -> bool:
    """Whether the Notes library is the one the last pass looked at: that left a mark in it. Opening it touches its
    directory, which starts a pass, so it is only opened when it has changed."""
    try:
        files = []
        for name, when in ((mark["path"], "st_ctime_ns"), (mark["path"] + "-wal", "st_mtime_ns")):
            found = Path(name).stat() if os.path.exists(name) else None
            files.append(found and (found.st_ino, found.st_size, getattr(found, when)))
        known = _marks.get(mark["path"])
        if known is None or known[0] != files:
            with closing(sqlite3.connect(f"file:{quote(mark['path'])}?mode=ro", uri=True, timeout=2)) as library:
                row = library.execute("SELECT value FROM metadata WHERE key='sync-owner'").fetchone()
            known = _marks[mark["path"]] = (files, json.loads(row[0]).get("mark") if row else None)
        return known[1] in (mark["mark"], mark.get("was", mark["mark"]))
    except (OSError, sqlite3.Error, ValueError, KeyError, AttributeError, TypeError):
        return False


def check_library(app: str, doc: str, registration, *, joining: bool = False) -> None:
    """Refuse live editing of notes that aren't the signed-in account's, whatever Notes asks for (an older one
    doesn't look). prairie-core-apps keeps the record, ``libraries.json`` (prairie_apps/connect_library.py); a
    version without that file holds nothing back."""
    if app != "org.projectluma.Notes" or registration is None:
        return
    current = load_registration()
    if current is None or current.device != registration.device:
        raise PermissionError("This device signed in again since the page was opened.")
    try:
        data = json.loads((connect_directory() / "libraries.json").read_text())
        signed, held = data["signed_in"], data["held"]
        entry = data.get("libraries", {}).get("notes", {})
        left, mark = entry.get("left") or (), entry.get("mark")
        known = (signed.get("account")
                 and signed.get("registration") == hashlib.sha256(registration.device.encode()).hexdigest())
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        known, held, left, mark = False, {}, (), None
    if not known or "notes" in held or doc in left:
        raise PermissionError("These notes don't sync with the Luma account signed in here.")
    if mark and not _last_checked(mark):
        raise PermissionError("The Notes library was replaced since the last sync.")
    if joining:
        try:
            state = json.loads((connect_directory() / "sync-state.json").read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            raise PermissionError("Whose page this is can't be read.") from None
        if any(doc in (record.get("withheld") or ()) for key, record in state.items()
               if key.endswith(f"|{registration.device}|notes-delta") and isinstance(record, dict)):
            raise PermissionError("This page was written under another Luma account and stays on this device.")


class Keys:
    """The device's registration and the account bundle, read when needed; nothing here is ever written."""

    def __init__(self, registration=None) -> None:
        self.registration = registration or load_registration()
        self.hub = Hub(self.registration) if self.registration else None
        self.keystore = open_keystore() if self.registration else None
        self.local = LocalState(state_directory(self.registration.device) / "coedit.sqlite") if self.registration else None
        self.account = Account(self.hub, self.keystore, self.local) if self.registration else None
        self.engine = Engine(self.hub, self.account, self.local) if self.registration else None
        self.bundles: dict[int, object] = {}
        self.read_at = 0.0

    def bundle(self, fresh: bool = False):
        """The current account bundle, or None when this device hasn't joined Sync."""
        if self.account is None:
            return None
        if fresh and time.monotonic() - self.read_at > 10:
            self.account._bundle = None        # Sync may have moved to a new account key since
        bundle = self.account.bundle()
        self.read_at = time.monotonic() if fresh else self.read_at
        if bundle is not None:
            self.bundles[bundle.epoch] = bundle
            for old in [e for e in self.bundles if e < bundle.epoch - 1]:
                del self.bundles[old]
        return bundle

    def sign_upgrade(self) -> dict[str, str]:
        at = int(time.time())
        signature = self.account.keys().sign.sign(crypto.request_message(self.registration.device, "GET", "live", at, b""))
        return {"Authorization": f"Bearer {self.registration.token}", "X-Luma-Sync-Time": str(at),
                "X-Luma-Sync-Signature": crypto.b64(signature)}


class Relay:
    """The WebSocket to the Hub, reconnecting with full jitter while any room is open."""

    def __init__(self, service: "Service") -> None:
        self.service = service
        self.session = Soup.Session(user_agent="luma-coedit/1", timeout=30)
        self.connection: Soup.WebsocketConnection | None = None
        self.connecting = False
        self.attempt = 0
        self.retry_source = 0
        self.cancellable: Gio.Cancellable | None = None
        self.ended = False              # the sign-in it was opened for is over: what still arrives goes nowhere

    @property
    def open(self) -> bool:
        return self.connection is not None and self.connection.get_state() == Soup.WebsocketState.OPEN

    def ensure(self) -> None:
        if self.open or self.connecting or self.retry_source:
            return
        keys = self.service.keys
        try:
            if keys.bundle() is None:
                return
        except KeystoreError as error:
            self.service.channel("offline", str(error))
            self.later()
            return
        url = keys.registration.hub.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/api/sync/v1/live"
        message = Soup.Message.new("GET", url)
        if message is None:
            self.service.channel("offline", "The Hub address can't be used.")
            return
        try:
            headers = keys.sign_upgrade()
        except Exception as error:  # noqa: BLE001 - the keystore refused; Sync's own status says why
            self.service.channel("unavailable", f"This device's keys can't be read ({error}).")
            return
        for name, value in headers.items():
            message.get_request_headers().replace(name, value)
        self.connecting = True
        self.cancellable = Gio.Cancellable()
        self.session.websocket_connect_async(message, None, None, GLib.PRIORITY_DEFAULT, self.cancellable, self._connected, message)

    def _connected(self, session, result, message) -> None:
        self.connecting = False
        try:
            self.connection = session.websocket_connect_finish(result)
        except GLib.Error as error:
            if self.ended:
                return
            status = message.get_status()
            retry = message.get_response_headers().get_one("Retry-After")
            log.info("live relay refused (%s %s)", status, error.message)
            self.connection = None
            reason = {401: "This device isn't signed in to Sync.", 403: "This device hasn't joined Sync.",
                      429: "Sync is resting for a while.", 503: "The relay is busy."}.get(int(status), "The relay can't be reached.")
            self.service.channel("unavailable" if int(status) in (401, 403) else "offline", reason)
            self.later(int(retry) if retry and retry.isdigit() else None, permanent=int(status) in (401, 403))
            return
        self.service.follow_sign_in()           # let in for the sign-in there was when it asked
        if self.ended:
            self.close()
            return
        self.attempt = 0
        self.connection.set_keepalive_interval(PING)
        self.connection.set_max_incoming_payload_size(256 * 1024)
        self.connection.connect("message", self._message)
        self.connection.connect("closed", self._closed)
        self.service.channel("available")
        for room in self.service.rooms.all():
            room.joined = False
            self.send({"t": "join", "r": room.room})

    def later(self, retry_after: int | None = None, permanent: bool = False) -> None:
        if not self.service.rooms.all():
            return
        self.attempt += 1
        # Full jitter, 1 s base, 5 min cap; a refusal of this device waits the longest.
        wait = retry_after if retry_after else random.uniform(0, min(300, 2 ** min(self.attempt, 8)))
        if permanent:
            wait = max(wait, 300)
        self.retry_source = GLib.timeout_add(int(wait * 1000), self._retry)

    def _retry(self) -> bool:
        self.retry_source = 0
        self.ensure()
        return GLib.SOURCE_REMOVE

    def _closed(self, connection) -> None:
        code = connection.get_close_code()
        self.connection = None
        if self.ended:
            return
        if code == 4409:          # another connection of this device took over (a second service): it holds the rooms
            self.service.channel("offline", "Another copy of the live channel took over.")
            return
        self.service.channel("unavailable" if code == 4401 else "offline", "")
        if code == 4401:
            return
        if code == 1000 or code == 1001:
            # A clean close (a Hub deploy): the first retry is anywhere in 0-30 s so devices don't all return at once.
            self.retry_source = GLib.timeout_add(int(random.uniform(0, 30) * 1000), self._retry)
        else:
            self.later()

    def send(self, value: dict) -> bool:
        if not self.open:
            self.ensure()
            return False
        self.connection.send_text(json.dumps(value, separators=(",", ":")))
        return True

    def close(self) -> None:
        if self.retry_source:
            GLib.source_remove(self.retry_source)
            self.retry_source = 0
        if self.cancellable:
            self.cancellable.cancel()
        if self.open:
            self.connection.close(Soup.WebsocketCloseCode.NORMAL, None)
        self.connection = None

    def _message(self, _connection, kind, data) -> None:
        if kind != Soup.WebsocketDataType.TEXT:
            return
        self.service.follow_sign_in()           # a frame can come before the notice about the file
        if self.ended:
            return
        try:
            frame = json.loads(bytes(data.get_data()).decode())
        except ValueError:
            return
        self.service.frame(frame)


class Service:
    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        self.sign_in = SignIn()
        self.sign_in_file: Gio.FileMonitor | None = None
        self.keys = Keys()
        self.rooms = coedit.Rooms()
        self.relay = Relay(self)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coedit-hub")
        self.connection: Gio.DBusConnection | None = None
        self.idle_source = 0
        self.state = coedit.status_json("offline")
        self.watches: dict[str, int] = {}
        self.presence_sources: dict[str, int] = {}

    # ------------------------------------------------------------ D-Bus
    def run(self) -> int:
        Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, self._bus, None, lambda *_: self.loop.quit())
        self.watch_sign_in()
        self.watch_sync()
        self._idle()
        self.loop.run()
        return 0

    def watch_sign_in(self) -> None:
        """A page that only listens asks nothing of this service when the sign-in changes: the file says so."""
        try:
            self.sign_in_file = Gio.File.new_for_path(str(self.sign_in.path)).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error as error:
            log.warning("the sign-in is looked at on calls only: %s", error.message)
            return
        self.sign_in_file.connect("changed", lambda *_: self.follow_sign_in())

    def watch_sync(self) -> None:
        """Sync says when it did something: the account key may be another one since, or gone with this device's place."""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as error:
            log.warning("a removed device is noticed at the next page only: %s", error.message)
            return
        bus.signal_subscribe("org.projectluma.ConnectSync1", "org.projectluma.ConnectSync1", "StateChanged", None, None,
                             Gio.DBusSignalFlags.NONE, lambda *_: self.follow_sync())

    def follow_sync(self) -> None:
        if not self.rooms.all() or self.follow_sign_in() or self.keys.account is None:
            return
        held = self.keys.account._bundle
        self.keys.account._bundle = None        # what is sent from here on is sealed with the key there is now
        try:
            gone = self.keys.bundle() is None
        except (KeystoreError, CryptoError, OSError, ValueError):
            self.keys.account._bundle = held    # it can't be told now: nobody is cut off for that
            return
        if gone:
            self._end(self.keys.registration, "This device hasn't joined Sync.")

    def _bus(self, connection, _name) -> None:
        self.connection = connection
        node = Gio.DBusNodeInfo.new_for_xml(introspection())
        connection.register_object(OBJECT_PATH, node.interfaces[0], self._call)

    def _call(self, connection, sender, _path, _interface, method, parameters, invocation) -> None:
        try:
            app = caller_app(connection, sender)
            if method == "Status":
                return invocation.return_value(GLib.Variant("(s)", (self.status(),)))
            doc = parameters.unpack()[0]
            coedit.check_doc(app, doc)
            if method != "Leave" and self.follow_sign_in() and method in ("Send", "SetPresence", "Commit"):
                raise PermissionError("This device signed in again since the document was opened.")
            if method in ("Join", "Send", "SetPresence", "Commit"):
                try:
                    check_library(app, doc, self.keys.registration, joining=method == "Join")
                except PermissionError:
                    self.leave(app, doc, sender)
                    raise
            if method == "Join":
                return self.join(app, doc, sender, invocation)
            if method == "Leave":
                self.leave(app, doc, sender)
                return invocation.return_value(None)
            if method == "Send":
                self.send(app, doc, bytes(parameters.unpack()[1]))
                return invocation.return_value(None)
            if method == "SetPresence":
                self.set_presence(app, doc, bytes(parameters.unpack()[1]))
                return invocation.return_value(None)
            if method == "Commit":
                return self.commit(app, doc, bytes(parameters.unpack()[1]), invocation)
            invocation.return_dbus_error(ERROR, f"No method {method}.")
        except PermissionError as error:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", str(error))
        except (ValueError, CryptoError, HubError, KeystoreError, OSError) as error:
            invocation.return_dbus_error(ERROR, str(error))

    def _signal(self, destination: str, name: str, value: GLib.Variant) -> None:
        if self.connection is not None:
            self.connection.emit_signal(destination, OBJECT_PATH, INTERFACE, name, value)

    # ------------------------------------------------------------ methods
    def status(self) -> str:
        if self.keys.registration is None:
            return coedit.status_json("unavailable", "This device isn't signed in to Luma Connect.")
        if self.keys.bundle() is None:
            return coedit.status_json("unavailable", "This device hasn't joined Sync.", self.keys.registration.device)
        return self.state

    def channel(self, state: str, reason: str = "") -> None:
        reg = self.keys.registration
        self.state = coedit.status_json(state, reason, reg.device if reg else "", reg.name if reg else "")
        for subscriber in {s for room in self.rooms.all() for s in room.subscribers}:
            self._signal(subscriber, "Channel", GLib.Variant("(s)", (self.state,)))

    def follow_sign_in(self) -> bool:
        """Signed out, or signed in again, since this service read its keys: nothing goes on under the registration
        before. Its rooms close here and at the relay, and what was asked of the Hub for it isn't sent any more.
        An app joins again for the sign-in there is now. True when that happened."""
        try:
            now = self.sign_in.look()
        except OSError:
            return False                # it can't be told now; the next call or change of the file looks again
        was = self.keys.registration
        if (now and (now.device, now.token, now.hub)) == (was and (was.device, was.token, was.hub)):
            return False
        self._end(now, "This device signed in again." if now else "This device isn't signed in to Luma Connect.")
        return True

    def _end(self, now, reason: str) -> None:
        """Nothing here waits: not for the relay, the Hub, a request that still runs or the keyring."""
        self.relay.ended = True
        self.relay.close()
        if self.keys.hub is not None:
            self.keys.hub.retire()
        self.channel("unavailable", reason)
        self.rooms, self.relay = coedit.Rooms(), Relay(self)
        for source in self.presence_sources.values():
            GLib.source_remove(source)
        self.presence_sources = {}
        self.state = coedit.status_json("offline")
        # A request that hangs doesn't hold up the next sign-in's; one that still waits finds its Hub client retired.
        self.pool.shutdown(wait=False)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coedit-hub")
        self._idle()
        self.keys = Keys(now)

    def join(self, app: str, doc: str, sender: str, invocation) -> None:
        bundle = self.keys.bundle(fresh=True)
        if bundle is None:
            raise PermissionError("This device hasn't joined Sync, so pages can't be edited live.")
        room, new = self.rooms.open(bundle, app, doc, sender)
        self._watch(sender)
        self._busy()
        if new:
            self.relay.send({"t": "join", "r": room.room}) if self.relay.open else self.relay.ensure()
        if app == coedit.HOP_APP:
            reg = self.keys.registration
            answer = {"room": room.room, "device": reg.device, "name": reg.name, "channel": json.loads(self.state)["state"],
                      "peers": sorted(room.peers)}
            return invocation.return_value(GLib.Variant("(s)", (json.dumps(answer),)))

        keys, durable = self.keys, self.keys_durable()      # this sign-in's, whenever the request runs

        def fetch():
            try:
                return (*durable.fetch(app, doc), True)
            except (HubError, CryptoError, OSError) as error:
                log.info("durable copy of a document not read: %s", error)
                return 0, None, False

        def done(future) -> None:
            version, state, fetched = future.result()
            if self.keys is not keys:
                return invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "This device signed in again.")
            reg = keys.registration
            answer = {"room": room.room, "device": reg.device, "name": reg.name, "version": version, "fetched": fetched,
                      "account": account_mark(bundle.account, app),
                      "state": coedit.b64u(state) if state else "", "channel": json.loads(self.state)["state"],
                      "peers": sorted(room.peers)}
            invocation.return_value(GLib.Variant("(s)", (json.dumps(answer),)))
        self.pool.submit(fetch).add_done_callback(lambda future: GLib.idle_add(lambda: done(future) or GLib.SOURCE_REMOVE))

    def keys_durable(self) -> coedit.Durable:
        return coedit.Durable(self.keys.engine)

    def leave(self, app: str, doc: str, sender: str) -> None:
        room = self.rooms.close(app, doc, sender)
        if room is not None:
            self.relay.send({"t": "leave", "r": room.room})
        self._idle()

    def _room(self, app: str, doc: str) -> coedit.Room:
        room = self.rooms.by_doc.get((app, doc))
        if room is None:
            raise ValueError("Open the document first.")
        return room

    def send(self, app: str, doc: str, message: bytes) -> None:
        room = self._room(app, doc)
        if app == coedit.HOP_APP and len(message) > coedit.HOP_MAX_SIGNAL:
            raise ValueError("A Hop signal is too large.")
        bundle = self.keys.bundle()
        payload = coedit.seal_frame(bundle, app, doc, "u", self.keys.registration.device, message)
        if len(payload) > coedit.MAX_FRAME:
            raise ValueError("That update is too large to send live; it travels with the saved copy.")
        coedit.remember_sent(room, payload, time.monotonic())
        self.relay.send({"t": "u", "r": room.room, "d": payload})

    def set_presence(self, app: str, doc: str, presence: bytes) -> None:
        room = self._room(app, doc)
        if len(presence) > 2048:
            raise ValueError("Presence is too large.")
        room.presence = presence
        if room.room in self.presence_sources:
            return
        wait = coedit.presence_due(room, time.monotonic())
        self.presence_sources[room.room] = GLib.timeout_add(int(wait * 1000), self._presence, room)

    def _presence(self, room: coedit.Room) -> bool:
        self.presence_sources.pop(room.room, None)
        if room.presence is None or self.rooms.by_room.get(room.room) is not room:
            return GLib.SOURCE_REMOVE
        bundle = self.keys.bundle()
        payload = coedit.seal_frame(bundle, room.app, room.doc, "p", self.keys.registration.device, room.presence)
        room.presence, room.presence_at = None, time.monotonic()
        self.relay.send({"t": "p", "r": room.room, "d": payload})
        return GLib.SOURCE_REMOVE

    def commit(self, app: str, doc: str, state: bytes, invocation) -> None:
        self._room(app, doc)
        if app == coedit.HOP_APP:
            raise ValueError("Hop keeps no copy.")

        durable = self.keys_durable()           # this sign-in's, whenever the request runs

        def write():
            try:
                saved, stored = durable.commit(app, doc, state)
                return {"saved": saved, "state": coedit.b64u(stored) if stored else ""}
            except (HubError, CryptoError, OSError) as error:
                return {"saved": False, "state": "", "error": str(error), "retry_after": getattr(error, "retry_after", 0) or 30}

        def done(future) -> None:
            invocation.return_value(GLib.Variant("(s)", (json.dumps(future.result()),)))
        self.pool.submit(write).add_done_callback(lambda future: GLib.idle_add(lambda: done(future) or GLib.SOURCE_REMOVE))

    # ------------------------------------------------------------ the relay's frames
    def frame(self, frame: dict) -> None:
        kind, room = frame.get("t"), self.rooms.by_room.get(str(frame.get("r", "")))
        if kind == "pong" or room is None:
            return
        if kind == "joined":
            room.joined = True
            room.peers = {str(p) for p in frame.get("peers", [])}
            return self._peers(room)
        if kind in ("j", "l"):
            (room.peers.add if kind == "j" else room.peers.discard)(str(frame.get("f", "")))
            return self._peers(room)
        if kind == "slow":
            # The relay refused updates for a moment: send what went out in the last second again (Yjs updates are
            # idempotent), after a pause.
            frames = list(room.last_update)
            relay = self.relay
            GLib.timeout_add(1000, lambda: [relay.send({"t": "u", "r": room.room, "d": f}) for f in frames if not relay.ended] and GLib.SOURCE_REMOVE)
            return
        if kind not in ("u", "p"):
            return
        device, payload = str(frame.get("f", "")), str(frame.get("d", ""))
        try:
            if coedit.frame_epoch(payload) < max(self.keys.bundles, default=0) and device in self._removed():
                return          # removed from the account: what it still sends with the key before is nobody's
            plain = self._open(room, kind, device, payload)
        except (CryptoError, ValueError):
            return              # not sealed for this room by a device of this account: dropped, never applied
        name = "Message" if kind == "u" else "Presence"
        for subscriber in room.subscribers:
            self._signal(subscriber, name, GLib.Variant("(says)", (room.doc, plain, device)))

    def _removed(self) -> set[str]:
        newest = max(self.keys.bundles, default=None)
        if newest is None:
            return set()
        bundle = self.keys.bundles[newest]
        return {entry.split("/", 1)[0] for entry in bundle.removed} - set(bundle.members)

    def _open(self, room: coedit.Room, kind: str, device: str, payload: str) -> bytes:
        epoch = coedit.frame_epoch(payload)
        bundle = self.keys.bundles.get(epoch)
        if bundle is None:
            self.keys.bundle(fresh=True)        # Sync may hold a newer account key than this service read
            bundle = self.keys.bundles.get(epoch)
        if bundle is None:
            raise CryptoError("a frame of an account key this device doesn't hold")
        return coedit.open_frame(bundle, room.app, room.doc, kind, device, payload)

    def _peers(self, room: coedit.Room) -> None:
        for subscriber in room.subscribers:
            self._signal(subscriber, "Peers", GLib.Variant("(ss)", (room.doc, coedit.peers_json(room, {}))))

    # ------------------------------------------------------------ lifetime
    def _watch(self, sender: str) -> None:
        if sender in self.watches:
            return
        self.watches[sender] = Gio.bus_watch_name_on_connection(self.connection, sender, Gio.BusNameWatcherFlags.NONE,
                                                                 None, lambda *_: self._vanished(sender))

    def _vanished(self, sender: str) -> None:
        Gio.bus_unwatch_name(self.watches.pop(sender, 0))
        for room in self.rooms.gone(sender):
            self.relay.send({"t": "leave", "r": room.room})
        self._idle()

    def _busy(self) -> None:
        if self.idle_source:
            GLib.source_remove(self.idle_source)
            self.idle_source = 0

    def _idle(self) -> None:
        if self.rooms.all() or self.idle_source:
            return
        self.idle_source = GLib.timeout_add_seconds(IDLE_EXIT, self._exit)

    def _exit(self) -> bool:
        self.idle_source = 0
        if not self.rooms.all():
            self.relay.close()
            self.loop.quit()
        return GLib.SOURCE_REMOVE


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return Service().run()
