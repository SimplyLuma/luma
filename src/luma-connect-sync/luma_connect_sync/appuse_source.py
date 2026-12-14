# SPDX-License-Identifier: Apache-2.0
"""Where a use comes from: the Shell says which app was last used, this keeps it in the use log (appuse.UseLog).

Luma's Shell (computer, phone, tablet and TV are modes of one Shell) keeps the app in front and when it last had input
(js/ui/lumaAppUse.js). It emits ``AppUseChanged`` without saying what, and answers ``GetAppUse`` to the system only.
Nothing is polled: one signal and one call when another app comes to the front, the screen locks, or input has
stopped for a minute while an app is in front. All of it happens while the person is at the device.

A session whose shell has no ``GetAppUse`` (the desktop Mods) can't tell a used app from an open one: there an app that
ran was possibly used (``closed``). The same goes for an app that stood in front without keyboard, pointer or touch
while a game controller was connected and the Shell doesn't read controllers.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

from .appuse import Moment, UseLog, boot_id

log = logging.getLogger("luma-connect-sync")

BUS_NAME, OBJECT_PATH, INTERFACE = "org.projectluma.Session", "/org/projectluma/Session", "org.projectluma.Session1"
INSTALLED = "org.projectluma.Installed."    # the launcher of a store app (ADR-052) is this and its id
STILL = 60_000                              # ms in front without input that a controller may explain
BTN_GAMEPAD = 0x130


def app_id(desktop: str, sandbox: str) -> str:
    """The id Sync knows an app by, from its window: a Flatpak says it itself, others have their launcher's name."""
    name = sandbox or desktop.removesuffix(".desktop")
    return name.removeprefix(INSTALLED)


def controller_connected(inputs: Path = Path("/sys/class/input")) -> bool:
    """A game controller is connected: a device with BTN_GAMEPAD among its keys. Reads no input."""
    for file in inputs.glob("event*/device/capabilities/key"):
        try:
            words = file.read_text().split()
        except OSError:
            continue
        bits = 32 if max(map(len, words), default=0) <= 8 else 64
        word, bit = divmod(BTN_GAMEPAD, bits)
        if len(words) > word and int(words[-1 - word], 16) >> bit & 1:
            return True
    return False


class Source:
    def __init__(self, uses: Callable[[], UseLog | None], controller: Callable[[], bool] = controller_connected) -> None:
        self.uses, self.controller = uses, controller       # the log of who is signed in now; None: nobody
        self.tells = False                  # the shell of this session says what is used
        self._taken: dict[str, tuple[int, int]] = {}        # app -> the last use and the last possible one taken
        self._asking = self._again = False
        self._connection = None

    def start(self, connection) -> None:
        from gi.repository import Gio
        self._connection = connection
        connection.signal_subscribe(BUS_NAME, INTERFACE, "AppUseChanged", OBJECT_PATH, None, Gio.DBusSignalFlags.NONE,
                                    lambda *_args: self.ask())
        Gio.bus_watch_name_on_connection(connection, BUS_NAME, Gio.BusNameWatcherFlags.NONE, lambda *_args: self.ask(), self._gone)

    def _gone(self, *_args) -> None:
        self.tells = False                  # a shell that comes back counts from new, with its own list
        self._taken.clear()

    def ask(self) -> None:
        """Ask the Shell, once at a time; what changes meanwhile is asked for right after."""
        from gi.repository import Gio, GLib
        if self._asking:
            self._again = True
            return
        self._asking = True

        def done(connection, result) -> None:
            self._asking = False
            try:
                self.take(json.loads(connection.call_finish(result).unpack()[0]))
            except GLib.Error as error:
                self.tells = False
                log.info("The shell doesn't say which app is used: %s", error.message)
            except (ValueError, TypeError, KeyError) as error:
                self.tells = False
                log.warning("The shell's answer about app use can't be read: %s", error)
            if self._again:
                self._again = False
                self.ask()
        self._connection.call(BUS_NAME, OBJECT_PATH, INTERFACE, "GetAppUse", None, GLib.VariantType("(s)"),
                              Gio.DBusCallFlags.NO_AUTO_START, 5000, None, done)

    def take(self, answer: dict) -> None:
        """The Shell's list: {"controllers": it reads them, "apps": [{"app", "sandbox", "used": [up, boot] | null,
        "since": up, "front": [up, boot]}]}: since when and until when it was in front the last time; times in ms as appuse.awake() and boottime() count them."""
        apps = [(app_id(str(row["app"]), str(row.get("sandbox") or "")), row.get("used"), row["front"], int(row.get("since", row["front"][0])))
                for row in answer["apps"]]
        unseen = not answer.get("controllers")
        self.tells = True
        uses = self.uses()
        if uses is None:
            return
        pads = None
        for app, used, front, since in apps:
            was_used, was_front = self._taken.get(app, (-1, -1))
            if used is not None and int(used[0]) > was_used:
                uses.seen(app, front=True, input=True, at=Moment(boot_id(), int(used[1]), int(used[0])))
                was_used = int(used[0])
            if unseen and int(front[0]) > was_front and int(front[0]) - max(was_used, since) >= STILL:
                pads = self.controller() if pads is None else pads
                if pads:
                    uses.seen(app, front=True, input=None, at=Moment(boot_id(), int(front[1]), int(front[0])))
                    was_front = int(front[0])
            self._taken[app] = was_used, was_front

    def closed(self, app: str) -> None:
        """The app ran and closed (quiet.Watcher). Only where the shell can't tell does that say anything."""
        uses = self.uses()
        if uses is not None and not self.tells:
            uses.seen(app, front=None, input=None)
