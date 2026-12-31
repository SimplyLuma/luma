# SPDX-License-Identifier: MPL-2.0
"""What keeps an idle phone from going to sleep.

GNOME's power daemon suspends an idle handheld on battery. It knows only the
session manager's inhibitors: a call, a song, a hotspot, a download or somebody
signed in over SSH would not stop it, and a suspend that logind refuses because
of a block inhibitor is not tried again until the next touch. This watch turns
those facts into one session inhibitor (suspend only: the screen still goes
off) and drops it when none is left, which starts the idle count again.

It looks every LOOK_SECONDS, and only on a handheld that runs on battery and
is set to sleep. Clock takes its own hold before and during an alarm.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import journal  # noqa: E402

LOOK_SECONDS = 20
#: A transfer worth staying up for, received or sent, averaged between looks.
#: Mail, chat and the phone network's own talk are far below it.
BUSY_BYTES_PER_SECOND = 64 * 1024
GSM_INHIBIT_SUSPEND = 4
CALL_AUDIO_MODE_CALL = 1
NM_WIRELESS_AP = 3
ORDER = ("call", "sound", "hotspot", "transfer", "update", "remote", "asked")
REASONS = {"call": "A call is active", "sound": "Sound is playing or recording", "hotspot": "The hotspot is on",
           "transfer": "Data is being transferred", "update": "The system is updating",
           "remote": "Somebody is signed in remotely", "asked": "A program asked to stay awake"}


def sound_running(dump: str) -> bool:
    """Whether pw-dump shows a sound output or input in use."""
    try:
        nodes = json.loads(dump)
    except ValueError:
        return False
    for node in nodes if isinstance(nodes, list) else ():
        info = node.get("info") or {}
        if (info.get("props") or {}).get("media.class") in ("Audio/Sink", "Audio/Source") and info.get("state") == "running":
            return True
    return False


def network_bytes(text: str) -> int:
    """Received plus sent bytes of every link that is not local or virtual."""
    total = 0
    for line in text.splitlines()[2:]:
        name, _, rest = line.partition(":")
        fields = rest.split()
        if name.strip().startswith(("lo", "veth", "virbr", "waydroid", "podman", "tun", "wg")) or len(fields) < 9:
            continue
        total += int(fields[0]) + int(fields[8])
    return total


def blocks_sleep(inhibitors: list[tuple]) -> bool:
    """Whether a logind inhibitor (what, who, why, mode, uid, pid) blocks sleep or idle."""
    return any(row[3] == "block" and {"sleep", "idle"} & set(row[0].split(":")) for row in inhibitors)


class Facts:
    """Asks the services that own each fact; one that is missing or silent says no."""

    def __init__(self, system: Gio.DBusConnection, session: Gio.DBusConnection) -> None:
        self.system, self.session = system, session
        self._bytes: tuple[float, int] | None = None

    @staticmethod
    def _call(bus, name, path, interface, method, parameters=None):
        try:
            return bus.call_sync(name, path, interface, method, parameters, None,
                                 Gio.DBusCallFlags.NO_AUTO_START, 2_000, None).unpack()
        except GLib.Error:
            return None

    def _get(self, bus, name, path, interface, prop):
        value = self._call(bus, name, path, "org.freedesktop.DBus.Properties", "Get",
                           GLib.Variant("(ss)", (interface, prop)))
        return value[0] if value else None

    def call(self) -> bool:
        return self._get(self.session, "org.mobian_project.CallAudio", "/org/mobian_project/CallAudio",
                         "org.mobian_project.CallAudio", "AudioMode") == CALL_AUDIO_MODE_CALL

    def sound(self) -> bool:
        try:
            return sound_running(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=3).stdout)
        except (OSError, subprocess.SubprocessError):
            return False

    def hotspot(self) -> bool:
        name = "org.freedesktop.NetworkManager"
        for device in self._get(self.system, name, "/org/freedesktop/NetworkManager", name, "Devices") or ():
            if self._get(self.system, name, device, f"{name}.Device.Wireless", "Mode") == NM_WIRELESS_AP and \
                    self._get(self.system, name, device, f"{name}.Device", "State") == 100:
                return True
        return False

    def transfer(self) -> bool:
        try:
            now, total = time.monotonic(), network_bytes(Path("/proc/net/dev").read_text())
        except (OSError, ValueError):
            return False
        before, self._bytes = self._bytes, (now, total)
        return before is not None and now > before[0] and \
            (total - before[1]) / (now - before[0]) >= BUSY_BYTES_PER_SECOND

    def update(self) -> bool:
        return bool(self._get(self.system, "org.projectatomic.rpmostree1", "/org/projectatomic/rpmostree1/Sysroot",
                              "org.projectatomic.rpmostree1.Sysroot", "ActiveTransactionPath"))

    def remote(self) -> bool:
        name, manager = "org.freedesktop.login1", "org.freedesktop.login1.Manager"
        sessions = self._call(self.system, name, "/org/freedesktop/login1", manager, "ListSessions")
        return any(self._get(self.system, name, row[4], f"{name}.Session", "Remote") and
                   self._get(self.system, name, row[4], f"{name}.Session", "State") != "closing"
                   for row in (sessions[0] if sessions else ()))

    def asked(self) -> bool:
        rows = self._call(self.system, "org.freedesktop.login1", "/org/freedesktop/login1",
                          "org.freedesktop.login1.Manager", "ListInhibitors")
        return blocks_sleep(rows[0] if rows else [])

    def can_sleep(self) -> bool:
        """On battery and set to sleep: only then is there anything to hold off."""
        return bool(self._get(self.system, "org.freedesktop.UPower", "/org/freedesktop/UPower",
                              "org.freedesktop.UPower", "OnBattery")) and \
            Gio.Settings.new("org.gnome.settings-daemon.plugins.power").get_string("sleep-inactive-battery-type") != "nothing"


class SessionHold:
    def __init__(self, session: Gio.DBusConnection) -> None:
        self.session, self.cookie = session, 0

    def _call(self, method: str, parameters: GLib.Variant):
        return self.session.call_sync("org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager",
                                      method, parameters, None, Gio.DBusCallFlags.NO_AUTO_START, 3_000, None)

    def take(self, reason: str) -> None:
        self.cookie = self._call("Inhibit", GLib.Variant("(susu)", ("org.projectluma.Background", 0, reason,
                                                                    GSM_INHIBIT_SUSPEND))).unpack()[0]

    def drop(self) -> None:
        cookie, self.cookie = self.cookie, 0
        self._call("Uninhibit", GLib.Variant("(u)", (cookie,)))


class StayAwake:
    """The rule, with the facts and the hold behind ports so it can be tested."""

    def __init__(self, facts, hold) -> None:
        self.facts, self.hold, self.reason = facts, hold, ""

    def start(self) -> None:
        self.look()
        GLib.timeout_add_seconds(LOOK_SECONDS, self.look)

    def look(self) -> bool:
        reason = ""
        if self.facts.can_sleep():
            # Every fact is read each time: a transfer is a rate between two looks.
            found = [name for name in ORDER if getattr(self.facts, name)()]
            reason = found[0] if found else ""
        if bool(reason) != bool(self.reason):
            try:
                self.hold.take(REASONS[reason]) if reason else self.hold.drop()
            except GLib.Error as error:
                journal.send(f"The session manager did not change the sleep hold: {error.message}",
                             priority="warning", event="stay-awake-failed")
                return GLib.SOURCE_CONTINUE
            journal.send(f"Staying awake: {REASONS[reason]}" if reason else "Nothing keeps the device awake any more",
                         event="stay-awake")
        self.reason = reason
        return GLib.SOURCE_CONTINUE
