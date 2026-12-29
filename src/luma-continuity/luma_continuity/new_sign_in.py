# SPDX-License-Identifier: Apache-2.0
"""A new sign-in puts this computer into the person's own list of devices, once, and asks what should follow them.

Whoever signs in, in first-time setup or in the browser, expects to find the computer there. The Hub is told its name
and a random id (prairie_apps.connect_sync.register), nothing that is on it: what syncs is asked by the page after it.

The note this keeps is written as the sign-in is stored and goes once the Hub has answered. So without a network it is
tried again later, quietly, also after a restart (data/luma-connect-sign-in.service starts the daemon then). A sign-in
from before has no note and changes nothing; a computer somebody removed from the list has none either, so only signing in
again puts it back.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import secrets
import time
import uuid

LOG = logging.getLogger(__name__)
#: Between tries: the account is looked at every few seconds, the Hub isn't asked that often.
FIRST_RETRY, LAST_RETRY = 20, 1800
#: The page comes by itself this soon after the sign-in or the start of the session. Later it would open over somebody's
#: work: a notification says it instead (connect_start's words), and Luma Connect asks when it is opened.
SOON = 600


def note_path(home=None) -> Path:
    return Path(home or Path.home()) / ".local/share/luma-connect/new-sign-in.json"


class NewSignIn:
    def __init__(self, hub: str, *, path=None, register=None, name=None, ask=None, monotonic=time.monotonic) -> None:
        self.hub, self.path = hub, Path(path) if path else note_path()
        self._register, self._name, self._ask, self.monotonic = register, name, ask, monotonic
        self.since, self.next, self.tries = monotonic(), 0.0, 0
        self.owed = os.path.lexists(self.path)

    def begin(self, identity: dict) -> None:
        """Called before the new sign-in is stored: a cut in between leaves a note for nobody, never a sign-in without one."""
        value = {"issuer": identity["issuer"], "subject": identity["subject"], "device_id": str(uuid.uuid4())}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = self.path.with_name(f".{self.path.name}-{secrets.token_hex(8)}")
        try:
            with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(partial, self.path)
        finally:
            partial.unlink(missing_ok=True)
        self.owed, self.next, self.tries, self.since = True, 0.0, 0, self.monotonic()

    def forget(self) -> None:
        self.owed = False
        self.path.unlink(missing_ok=True)

    def _note(self) -> dict | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if str(uuid.UUID(value["device_id"])) == value["device_id"] else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def settle(self, identity: dict, access_token) -> bool:
        """With the account just verified. ``access_token()``: the sign-in's. True when this computer was put into the list."""
        if not self.owed or self.monotonic() < self.next:
            return False
        note = self._note()
        if note is None or any(note.get(key) != identity.get(key) for key in ("issuer", "subject")):
            self.forget()           # somebody else is signed in by now, or it can't be read
            return False
        try:
            made = (self._register or _register)(hub=self.hub, access_token=access_token(), device_id=note["device_id"],
                                                 name=(self._name or _device_name)())
        except Exception as error:  # noqa: BLE001 - the sign-in works without it
            wait = min(LAST_RETRY, FIRST_RETRY * 2 ** self.tries)
            self.tries, self.next = min(self.tries + 1, 12), self.monotonic() + wait
            LOG.info("This computer isn’t in the account’s list yet (%s %s); again in %d s", type(error).__name__,
                     getattr(error, "status", ""), wait)
            return False
        self.forget()
        if made:
            (self._ask or ask_what_follows)(self.monotonic() - self.since < SOON)
        return made


def _register(**how) -> bool:
    from prairie_apps.connect_sync import register
    return register(**how)


def _device_name() -> str:
    from .cloud_sync import device_name
    return device_name()[:60]


#: First-time setup's last frame, still over the first desktop while that starts (luma-setup, gnome-shell 0321).
COVER = "luma-setup-cover.service"
MANAGER, MANAGER_PATH = "org.freedesktop.systemd1", "/org/freedesktop/systemd1"


PAGE = "welcome-if-due"


def ask_what_follows(soon: bool = True) -> None:
    """Luma Connect's one page, where it is due (connect_welcome.due), once the desktop is there. An open Luma Connect asks
    in its own window. A notification instead when it is too late for a page, or when Luma Connect is one without it."""
    from gi.repository import Gio, GLib
    app, path = "org.projectluma.Connect", "/org/projectluma/Connect"

    def told(connection, result) -> None:
        try:
            if PAGE in connection.call_finish(result).unpack()[0]:
                return
        except GLib.Error as error:
            LOG.info("Luma Connect did not open: %s", error.message)
        notify()

    def ask() -> None:
        bus.call(app, path, "org.freedesktop.Application", "ActivateAction", GLib.Variant("(sava{sv})", (PAGE, [], {})), None,
                 Gio.DBusCallFlags.NONE, 60000, None, None)
        bus.call(app, path, "org.gtk.Actions", "List", None, GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, 60000, None, told)
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        after_cover(bus, ask if soon else notify, Gio, GLib)
    except GLib.Error as error:
        LOG.info("Luma Connect did not open: %s", error.message)


def notify() -> None:
    import threading

    def show() -> None:                 # it asks several services in turn
        from prairie_apps import connect_notice, connect_start
        connect_notice.show(connect_start.TITLE, connect_start.TEXT, "start")
    threading.Thread(target=show, daemon=True, name="new-sign-in").start()


def after_cover(bus, then, Gio, GLib, *, longest: int = 180) -> None:
    """``then``, at once or when setup's last frame has gone from the screen."""
    def ask(path, interface, method, values, answer):
        return bus.call_sync(MANAGER, path, interface, method, values, GLib.VariantType(answer) if answer else None,
                             Gio.DBusCallFlags.NONE, 5000, None)
    try:
        unit = ask(MANAGER_PATH, MANAGER + ".Manager", "GetUnit", GLib.Variant("(s)", (COVER,)), "(o)").unpack()[0]
        ask(MANAGER_PATH, MANAGER + ".Manager", "Subscribe", None, None)
    except GLib.Error:                  # not loaded: not a first desktop
        then()
        return
    waiting = {}

    def look(*_signal) -> None:
        state = ask(unit, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (MANAGER + ".Unit", "ActiveState")), "(v)")
        if state.unpack()[0] in ("inactive", "failed"):
            done()

    def done(late: bool = False) -> bool:
        if waiting:
            bus.signal_unsubscribe(waiting.pop("signal"))
            clock = waiting.pop("clock")
            if not late:
                GLib.source_remove(clock)
            then()
        return GLib.SOURCE_REMOVE
    waiting["signal"] = bus.signal_subscribe(MANAGER, "org.freedesktop.DBus.Properties", "PropertiesChanged", unit, None,
                                             Gio.DBusSignalFlags.NONE, look)
    waiting["clock"] = GLib.timeout_add_seconds(longest, done, True)
    look()
