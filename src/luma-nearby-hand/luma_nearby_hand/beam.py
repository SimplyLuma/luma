# SPDX-License-Identifier: Apache-2.0
"""luma-nearbyd, which beams, held to what is chosen for Nearby.

Who can see this device is one choice. Settings and Quick Options make it here; this passes Nobody, My devices and
Contacts on to luma-nearbyd. Everyone isn't passed on: on a desktop luma-nearbyd never takes it back.
"""
from __future__ import annotations

import os
import subprocess
import threading

from gi.repository import Gio, GLib

from .settle import REACHES, stricter

NAME, PATH, INTERFACE = "org.projectluma.Nearby1", "/org/projectluma/Nearby1", "org.projectluma.Nearby1"
# luma-nearbyd takes this from its own command, the Shell and Settings only.
COMMAND = os.environ.get("LUMA_NEARBY_COMMAND", "/usr/bin/luma-nearby")
RETRY_SECONDS = (2, 10, 60, 300)


class Beam:
    """`wanted` is what luma-nearbyd still has to be told; it outlives a restart (load/keep)."""

    def __init__(self, conn: Gio.DBusConnection, wanted: str, keep, changed, log):
        self.conn, self.wanted, self.keep, self.changed, self.log = conn, wanted, keep, changed, log
        self.now = ""        # its reach; "" while it isn't running
        self.running = False
        self.telling = ""    # what its command was started with, while that runs
        self.heard = False   # its own word since we began telling it
        self.failed = 0
        conn.signal_subscribe(NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged", PATH, INTERFACE,
                              Gio.DBusSignalFlags.NONE, self._props)
        # Only watched: luma-nearbyd starts with the session, and not at all for who turned it off.
        Gio.bus_watch_name_on_connection(conn, NAME, Gio.BusNameWatcherFlags.NONE, self._appeared, self._vanished)

    @property
    def reach(self) -> str:
        """What it is or is about to be; what it really is once telling it failed."""
        return self.wanted if self.wanted and self.running and not self.failed else self.now

    def want(self, reach: str):
        self.wanted, self.failed = reach, 0
        self.keep(reach)
        self._tell()

    def _appeared(self, conn, _name, _owner):
        self.running = True
        conn.call(NAME, PATH, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (INTERFACE, "Reach")),
                  GLib.VariantType("(v)"), Gio.DBusCallFlags.NO_AUTO_START, 10000, None, self._got)

    def _got(self, conn, result):
        try:
            self._is(conn.call_finish(result).unpack()[0])
        except GLib.Error as e:
            self.log(f"luma-nearbyd: {e.message}")
        self._tell()

    def _vanished(self, _conn, _name):
        self.running = False
        self._is("")

    def _props(self, _conn, _sender, _path, _iface, _signal, params):
        reach = params.unpack()[1].get("Reach")
        if isinstance(reach, str):
            self.heard = True
            chosen, self.now = reach not in (self.now, self.telling), reach
            if chosen and self.wanted in REACHES and reach in REACHES and reach != self.wanted \
                    and stricter(reach, self.wanted) == reach:
                # Chosen on Beam's own page while the looser one still waited, or was on its way: this one holds.
                self.wanted, self.failed = reach, 0
                self.keep(reach)
                self._tell()
            self.changed()

    def _is(self, reach: str):
        self.now = reach
        self.changed()

    def _tell(self) -> bool:
        if not self.wanted or not self.running or self.telling:
            return False
        if self.now == self.wanted:
            self._done(self.wanted, 0, "")
            return False
        self.telling, self.heard = self.wanted, False
        threading.Thread(target=self._run, args=(self.wanted,), daemon=True).start()
        return False

    def _run(self, reach: str):
        try:
            p = subprocess.run([COMMAND, "reach", reach], capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL)
            code, said = p.returncode, p.stderr.strip()
        except (OSError, subprocess.SubprocessError) as e:
            code, said = 1, str(e)
        GLib.idle_add(self._done, reach, code, said)

    def _done(self, reach: str, code: int, said: str) -> bool:
        self.telling = ""
        if not code and not self.heard:
            self.now = reach  # its own word may still be on its way
        if code:
            wait = RETRY_SECONDS[min(self.failed, len(RETRY_SECONDS) - 1)]
            self.failed += 1
            self.log(f"Beam couldn't be set to {reach}: {said}")
            GLib.timeout_add_seconds(wait, self._tell)
        elif reach == self.wanted:
            # Somebody may have changed it since, before the command's end got here: `now` is what it said last.
            self.wanted, self.failed = "", 0
            self.keep("")
        else:
            self._tell()  # chosen anew meanwhile
        self.changed()
        return False


def open_to_more(files: str, beam: str) -> bool:
    """Beam is still seen by more than the choice for Nearby says; "can't be seen" would be wrong."""
    return files != "everyone" and (beam == "everyone" or (files == "nobody" and beam not in ("", "nobody")))
