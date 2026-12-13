# SPDX-License-Identifier: Apache-2.0
"""Who uses the camera, the microphone or the location now (ADR-052, Amendment 4).

No application is asked about before its first use, so the bar always says
when one is in use, and by whom where that can be known. The Shell sees for
itself that PipeWire's camera, a recording or GeoClue runs; this adds what it
cannot see, as ``AppPermissions1.InUse`` (kind, application, name):

* names: WirePlumber writes who records and films through it to the
  ``luma-application-uses`` metadata (``data/pipewire/application-sound.lua``),
  which no application may write; the location portal stamps the row of the
  application it answers;
* devices opened without PipeWire: ``/dev/video*`` and the sound cards'
  capture devices are watched with inotify, which follows the device itself
  and not a path, so an open inside any sandbox is seen. Who has it open is
  read from ``/proc`` then, by inode, and named by what Luma or Flatpak
  started it as. PipeWire's own opens do not count: what it passes on is
  above.

An application looking for cameras opens each one for a moment. That is not
shown; holding one longer than ``GRACE``, mapping its pictures, or opening it
again and again for seconds is (PipeWire tries a device that is plugged in, or
all of them when it starts, many times in one or two). An open whose process cannot be found is shown without a
name, never left out.

The first use is stored as allowed, so Settings lists the application and the
person can take it away there.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import app_identity

METADATA = "luma-application-uses"
KINDS = ("camera", "microphone", "location")
GRACE = 0.3
SHOWN = 2.0
BURST, BURST_IN, BURST_OVER = 8, 10.0, 4  # opens, within seconds, in so many different ones of them

IN_OPEN, IN_CLOSE, IN_ATTRIB, IN_CREATE, IN_IGNORED = 0x20, 0x18, 0x4, 0x100, 0x8000
_QUERYCAP = 0x80685600
_CAPTURE = 0x1 | 0x1000  # VIDEO_CAPTURE, VIDEO_CAPTURE_MPLANE
_MEM2MEM = 0x8000 | 0x4000  # VIDEO_M2M, VIDEO_M2M_MPLANE: a codec, no camera
_SOUND_SERVERS = re.compile(r"/(pipewire|wireplumber(@[^/]+)?)\.service\Z")


# -- WirePlumber's metadata ------------------------------------------------------------

def entries_in(batch, name: str) -> list[tuple[str, dict]]:
    """(application, value) for each application's key of the metadata ``name`` in one ``pw-dump`` batch."""
    from . import app_sound
    found: list[tuple[str, dict]] = []
    for item in batch if isinstance(batch, list) else []:
        if not isinstance(item, dict) or (item.get("props") or {}).get("metadata.name") != name:
            continue
        for entry in item.get("metadata") or []:
            if not isinstance(entry, dict) or entry.get("subject") != 0 or not app_sound.valid(str(entry.get("key"))):
                continue
            value = entry.get("value")
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    continue
            if isinstance(value, dict):
                found.append((entry["key"], value))
    return found


def uses_in(batch) -> dict[str, frozenset[str]]:
    """What one ``pw-dump`` batch says of each application in it: the kinds in use through PipeWire."""
    return {app: frozenset(kind for kind in ("camera", "microphone") if value.get(kind) is True)
            for app, value in entries_in(batch, METADATA)}


class Uses:
    """Everything in use through PipeWire, kept over the batches of ``pw-dump -m``.

    The first batch has all entries, each later one only those that changed.
    The object goes, with what it said, when WirePlumber ends; None is the end
    of ``pw-dump``, with PipeWire.
    """

    def __init__(self) -> None:
        self.object = None
        self.known: dict[str, frozenset[str]] = {}

    def read(self, batch) -> list[tuple[dict[str, frozenset[str]]]]:
        before = dict(self.known)
        if batch is None:
            self.object, self.known = None, {}
        for item in batch if isinstance(batch, list) else []:
            if not isinstance(item, dict):
                continue
            named = (item.get("props") or {}).get("metadata.name") == METADATA
            if item.get("id") != self.object and named or item.get("id") == self.object and not named:
                self.known = {}
                self.object = item.get("id") if named else None
            self.known.update(uses_in([item]))
        return [(dict(self.known),)] if self.known != before else []


def watch(*, command, idle, read) -> threading.Thread:
    """Follow a metadata object for the session's lifetime; ``read`` finds what is new in a batch,
    and is given None when ``pw-dump`` has ended.

    ``pw-dump -m`` follows the metadata object by name, so it finds the new one
    when WirePlumber restarts (``pw-metadata -m`` stays bound to the removed
    one); it ends when PipeWire restarts, and is started again.
    """
    def run() -> None:
        pause = 2
        while True:
            started = time.monotonic()
            try:
                process = subprocess.Popen(list(command), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           text=True)
            except OSError as error:
                print(f"luma-app-permissions: {command[0]}: {error}", file=sys.stderr)
                return
            lines: list[str] = []
            for line in process.stdout:  # type: ignore[union-attr]
                lines.append(line)
                if line.rstrip() != "]":
                    continue
                try:
                    batch = json.loads("".join(lines))
                except ValueError:
                    batch = []
                lines = []
                for found in read(batch):
                    idle(*found)
            process.wait()
            for found in read(None):
                idle(*found)
            pause = 2 if time.monotonic() - started > 60 else min(pause * 2, 60)
            time.sleep(pause)

    thread = threading.Thread(target=run, name="pipewire-metadata", daemon=True)
    thread.start()
    return thread


# -- who it is ---------------------------------------------------------------------------

def app_name(app: str) -> str:
    from . import app_sound
    return app_sound.desktop_entry(app).get("Name") or app


def unit_app(unit: str) -> str:
    """The desktop ID in a desktop's unit name (``app-gnome-org.example.Chat-4021.scope``), or ""."""
    found = re.fullmatch(r"app-(?:[^-]+-)?(.+?)(?:-\d+\.scope|(?:@[^@]*)?\.service|\.scope)", unit)
    if not found:
        return ""
    return re.sub(r"\\x([0-9a-f]{2})", lambda code: chr(int(code.group(1), 16)), found.group(1))


def who(pid: int) -> tuple[str, str]:
    """(application ID or "", name) of a running process."""
    app, _kind = app_identity.identify(pid)
    if app:
        return app, app_name(app)
    from . import app_sound
    app = unit_app(app_identity.scope_leaf(pid))
    name = app_sound.desktop_entry(app).get("Name") if app else ""
    if name:
        return "", name  # not sandboxed: no permission of its own, but it has a name
    return "", app_identity._read(f"/proc/{pid}/comm").strip()


def holders(nodes: dict[int, Path], proc: Path = Path("/proc")) -> dict[Path, dict[int, bool]]:
    """Which processes have each node (inode -> path) open: pid -> whether its pictures are mapped.

    By inode from ``fdinfo``: what a sandbox calls the device does not matter,
    and no file system is touched that might not answer. A node only PipeWire
    has open is there without a process: known, and no application's.
    """
    found: dict[Path, dict[int, bool]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            server = _SOUND_SERVERS.search((entry / "cgroup").read_text().strip())
            descriptors = list((entry / "fdinfo").iterdir())
            maps = (entry / "maps").read_text(errors="replace")
        except OSError:
            continue  # gone, or another account's
        for descriptor in descriptors:
            try:
                inode = re.search(r"^ino:\s*(\d+)", descriptor.read_text(), re.M)
                node = nodes.get(int(inode.group(1))) if inode else None
                if node is None or not os.path.samestat(os.stat(entry / "fd" / descriptor.name), node.stat()):
                    continue
            except OSError:
                continue
            users = found.setdefault(node, {})
            if not server:
                users.setdefault(int(entry.name), False)
        if server:
            continue
        for inode, node in nodes.items():
            if f" {inode} " in maps and re.search(rf"^\S+ \S+ \S+ 00:\w+ {inode}\s+/.*{re.escape(node.name)}|"
                                                  rf"^\S+ ..s. \S+ 00:\w+ {inode}\s", maps, re.M):
                found.setdefault(node, {})[int(entry.name)] = True
    return found


def takes_pictures(node: Path) -> bool:
    """Whether a video device is a camera (or capture card): not a codec, an output or a metadata node."""
    buffer = bytearray(104)
    try:
        descriptor = os.open(node, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as error:
        return error.errno != errno.ENODEV
    try:
        fcntl.ioctl(descriptor, _QUERYCAP, buffer)
    except OSError:
        return True
    finally:
        os.close(descriptor)
    everything, device = struct.unpack_from("II", buffer, 84)
    caps = device if everything & 0x80000000 else everything
    return bool(caps & _CAPTURE) and not caps & _MEM2MEM


# -- devices opened without PipeWire --------------------------------------------------------

class _Inotify:
    def __init__(self) -> None:
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify")

    def add(self, path: Path, mask: int) -> int:
        return self.libc.inotify_add_watch(self.fd, os.fsencode(path), mask)

    def read(self) -> list[tuple[int, int, str]]:
        events, offset = [], 0
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return events
        while offset < len(data):
            watch_id, mask, _cookie, length = struct.unpack_from("iIII", data, offset)
            name = data[offset + 16:offset + 16 + length].rstrip(b"\0").decode("utf-8", "replace")
            events.append((watch_id, mask, name))
            offset += 16 + length
        return events


class Devices:
    """Follows cameras and capture devices; ``changed([(kind, pid or 0), ...])`` when their users change.

    ``later(seconds, function)`` runs a function once on the main loop.
    """

    def __init__(self, changed, later, *, dev: Path = Path("/dev"), camera=takes_pictures, find=holders,
                 clock=time.monotonic) -> None:
        self.changed, self.later, self.camera, self.find, self.clock = changed, later, camera, find, clock
        self.folders = {dev: (re.compile(r"video\d+\Z"), "camera"),
                        dev / "snd": (re.compile(r"pcmC\d+D\d+c\Z"), "microphone")}
        self.inotify = _Inotify()
        self.watched: dict[int, tuple[Path, str]] = {}
        self.watched_folders: dict[int, Path] = {}
        self.opened: dict[Path, list[float]] = {}
        self.unfinished: set[Path] = set()
        self.shown: dict[tuple[str, int], float] = {}
        for folder in self.folders:
            self._follow(folder)

    def _follow(self, folder: Path) -> None:
        identity = self.inotify.add(folder, IN_CREATE | IN_ATTRIB)
        if identity < 0:
            return
        self.watched_folders[identity] = folder
        for node in folder.iterdir():
            self._add(folder, node.name)

    def _add(self, folder: Path, name: str) -> None:
        pattern, kind = self.folders[folder]
        node = folder / name
        if any(path == node for path, _kind in self.watched.values()):
            return
        if not pattern.match(name) or kind == "camera" and not self.camera(node):
            return
        identity = self.inotify.add(node, IN_OPEN | IN_CLOSE)
        if identity >= 0:  # else not this person's to use now; its permissions changing says so
            self.watched[identity] = (node, kind)
            self.opened[node] = [self.clock()]  # it may be open already
            self.unfinished.discard(node)
            self.later(GRACE, self.check)

    def event(self) -> None:
        look = False
        for identity, mask, name in self.inotify.read():
            if mask & IN_IGNORED:
                node, _kind = self.watched.pop(identity, (None, ""))
                self.opened.pop(node, None)
                self.unfinished.discard(node)
                look = True
            elif identity in self.watched_folders:
                folder = self.watched_folders[identity]
                if folder / name in self.folders and folder / name not in self.watched_folders.values():
                    self._follow(folder / name)
                self._add(folder, name)
            elif identity in self.watched:
                node = self.watched[identity][0]
                now = self.clock()
                if mask & IN_OPEN:
                    self.opened[node] = [at for at in self.opened.get(node, []) if now - at < BURST_IN] + [now]
                    self.unfinished.add(node)
                    self.later(GRACE / 3, self.check)
                    self.later(GRACE, self.check)
                if mask & IN_CLOSE:
                    self.unfinished.discard(node)
                    look = True
        if look:
            self.check()

    def check(self) -> None:
        now = self.clock()
        kinds = dict(self.watched.values())
        nodes = {}
        for node in kinds:
            try:
                nodes[node.stat().st_ino] = node
            except OSError:
                continue
        found = self.find(nodes) if nodes else {}
        users: set[tuple[str, int]] = set()
        for node, kind in kinds.items():
            opens = self.opened.get(node, [])
            waited = not opens or now - opens[-1] >= GRACE * 0.9
            for pid, mapped in found.get(node, {}).items():
                if mapped or waited or now - opens[0] >= GRACE * 0.9:
                    users.add((kind, pid))
            recent = [at for at in opens if now - at < BURST_IN]
            again = len(recent) >= BURST and len({int(at) for at in recent}) >= BURST_OVER
            if node not in found and (node in self.unfinished and waited or again):
                users.add((kind, 0))
        before = set(self.shown)
        for user in users:
            self.shown[user] = max(self.shown.get(user, 0.0), now + SHOWN)
        for user, until in list(self.shown.items()):
            if user in users:
                continue
            if until <= now:
                del self.shown[user]
            else:
                self.later(until - now + 0.05, self.check)
        if set(self.shown) != before:
            self.changed(sorted(self.shown))


# -- the answer ---------------------------------------------------------------------------------

class InUse:
    """What ``AppPermissions1.InUse`` says; ``changed()`` when it does."""

    def __init__(self, model, changed, *, who=who, name=app_name) -> None:
        self.model, self.changed, self.who, self.name = model, changed, who, name
        self.sound: dict[str, frozenset[str]] = {}
        self.devices: dict[tuple[str, int], tuple[str, str]] = {}
        self.located = ""
        self.stamps = self._stamps(model.store.lookup("location", "location"))
        self.last: list[tuple[str, str, str]] = []

    def entries(self) -> list[tuple[str, str, str]]:
        """(kind, application ID or "", name or ""), one line per application and kind.

        For the location it is who asked for it last, and counts while the location is in use.
        """
        found = {(kind, app, self.name(app)) for app, kinds in self.sound.items() for kind in kinds}
        found |= {(kind, app, name) for (kind, _pid), (app, name) in self.devices.items()}
        if self.located:
            found.add(("location", self.located, self.name(self.located)))
        return sorted(found, key=lambda entry: (KINDS.index(entry[0]), entry[2].casefold(), entry[1]))

    def _say(self) -> None:
        entries = self.entries()
        if entries != self.last:
            self.last = entries
            self.changed()

    def _first_use(self, app: str, kind: str) -> None:
        from . import app_permissions
        if not app:
            return
        table, entry = app_permissions.PORTAL_DEVICES[kind]
        if not self.model.store.lookup(table, entry).get(app):
            self.model.set_device(app, kind, True)
        self.model.record_use(app, kind)

    def through_pipewire(self, uses: dict[str, frozenset[str]]) -> None:
        for app, kinds in uses.items():
            for kind in kinds - self.sound.get(app, frozenset()):
                self._first_use(app, kind)
        self.sound = {app: kinds for app, kinds in uses.items() if kinds}
        self._say()

    def through_devices(self, users: list[tuple[str, int]]) -> None:
        known, self.devices = self.devices, {}
        for kind, pid in users:
            self.devices[(kind, pid)] = known.get((kind, pid)) or (self.who(pid) if pid else ("", ""))
            if (kind, pid) not in known:
                self._first_use(self.devices[(kind, pid)][0], kind)
        self._say()

    @staticmethod
    def _stamps(rows: dict[str, list[str]]) -> dict[str, int]:
        return {app: int(value[1]) for app, value in rows.items()
                if len(value) > 1 and value[0] != "NONE" and value[1].isdigit()}

    def answers_changed(self, table: str, entry: str, rows: dict[str, list[str]]) -> None:
        """The location portal stamps an application's row each time it starts giving it the location."""
        if (table, entry) != ("location", "location"):
            return
        stamps = self._stamps(rows)
        new = [app for app, at in stamps.items() if at and at != self.stamps.get(app)]
        self.stamps = stamps
        if new:
            self.located = max(new, key=stamps.__getitem__)
        elif self.located not in stamps:
            self.located = ""
        self._say()


def start(service) -> InUse:
    """Follow everything for ``AppPermissionsService``."""
    from gi.repository import Gio, GLib

    from .app_permissions import PortalStore
    in_use = InUse(service.model, service.in_use_changed)
    service.connection.signal_subscribe(
        PortalStore.NAME, PortalStore.NAME, "Changed", PortalStore.PATH, None, Gio.DBusSignalFlags.NONE,
        lambda _c, _s, _p, _i, _n, values: in_use.answers_changed(
            values.get_child_value(0).get_string(), values.get_child_value(1).get_string(),
            {} if values.get_child_value(2).get_boolean() else values.get_child_value(4).unpack()))
    watch(command=("pw-dump", "-m", "-N", METADATA), read=Uses().read,
          idle=lambda uses: GLib.idle_add(lambda: in_use.through_pipewire(uses) and False))
    devices = Devices(in_use.through_devices,
                      lambda seconds, function: GLib.timeout_add(max(1, int(seconds * 1000)),
                                                                 lambda: function() and False))
    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, devices.inotify.fd, GLib.IOCondition.IN,
                          lambda *_: devices.event() or True)
    in_use.watching = devices
    return in_use
