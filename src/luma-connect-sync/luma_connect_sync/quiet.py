# SPDX-License-Identifier: Apache-2.0
"""Quiet points (ADR-054 §4.3): an app's folder is touched only while the app
is closed and 20 seconds have passed with no new launch.

Flatpak instances are read from ``$XDG_RUNTIME_DIR/.flatpak/<instance>``
(what ``flatpak ps`` reads); ADR-052 store apps hold a shared lock on
``$XDG_RUNTIME_DIR/luma-apps/<id>/.running`` while any launcher runs them.
"""
from __future__ import annotations

import configparser
import fcntl
import json
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path

from .appdata import QUIET_SECONDS

log = logging.getLogger("luma-connect-sync")


def runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def _flatpak_app(instance: Path) -> str:
    try:
        info = configparser.ConfigParser(strict=False, interpolation=None)
        info.read(instance / "info")
        return info.get("Application", "name", fallback="")
    except (OSError, configparser.Error):
        return ""


def _flatpak_pid(instance: Path) -> int:
    try:
        return int(json.loads((instance / "bwrapinfo.json").read_text()).get("child-pid") or 0)
    except (OSError, ValueError, AttributeError):
        return 0


def running_flatpaks() -> set[str]:
    """Every app with a live instance, helpers included (the last check before a folder is swapped)."""
    root = runtime_dir() / ".flatpak"
    out: set[str] = set()
    try:
        instances = list(root.iterdir())
    except OSError:
        return out
    for instance in instances:
        app, pid = _flatpak_app(instance), _flatpak_pid(instance)
        if app and pid and Path(f"/proc/{pid}").exists():
            out.add(app)
    return out


def running_store_apps() -> set[str]:
    root = runtime_dir() / "luma-apps"
    out: set[str] = set()
    try:
        folders = list(root.iterdir())
    except OSError:
        return out
    for folder in folders:
        try:
            with open(folder / ".running", "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            continue
        except OSError:
            out.add(folder.name)
    return out


def installed_stamp() -> tuple:
    """Changes when an app is installed or removed (Flatpak user and system, ADR-052 records)."""
    folders = [Path.home() / ".local/share/flatpak/app", Path("/var/lib/flatpak/app"),
               Path.home() / ".local/share/luma/apps", Path.home() / ".local/share/luma/installer/applications"]
    out = []
    for folder in folders:
        try:
            out.append(folder.stat().st_mtime_ns)
        except OSError:
            out.append(0)
    return tuple(out)


_NATIVE: dict[str, str] | None = None


def _native_programs() -> dict[str, str]:
    """Program name -> app id for Luma's native apps whose data syncs (read once: the list ships in the image)."""
    global _NATIVE
    if _NATIVE is None:
        from .appdata import native_apps
        _NATIVE = {program: spec["id"] for spec in native_apps() for program in spec["process"]}
    return _NATIVE


def running_native(proc: Path = Path("/proc")) -> set[str]:
    """Luma's native apps running for this person: argv[0], or the script Python runs, by basename."""
    programs = _native_programs()
    out: set[str] = set()
    if not programs:
        return out
    uid = os.getuid()
    try:
        entries = [entry for entry in os.scandir(proc) if entry.name.isdigit()]
    except OSError:
        return out
    for entry in entries:
        try:
            if entry.stat(follow_symlinks=False).st_uid != uid:
                continue
            argv = (Path(entry.path) / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        names = [os.path.basename(word.decode("utf-8", "replace")) for word in argv[:2]]
        if len(names) > 1 and not names[0].startswith(("python", "pypy")):
            names = names[:1]                       # argv[1] names the program only under an interpreter
        app = next((programs[name] for name in names if name in programs), None)
        if app:
            out.add(app)
    return out


def running() -> set[str]:
    return running_flatpaks() | running_store_apps() | running_native()


class Helpers:
    """Sandboxed helpers this service runs under an app's id (sign-ins, ``portal_secrets``).

    Their instances are not the person using the app: they neither hold the app's quiet point nor count as it
    closing. Each helper is known by the instance id Flatpak reports for it (``--instance-id-fd``), never by
    timing, so a person closing the same app while a helper runs is still seen. A new instance of an app that
    has a helper in flight whose id isn't known yet is left unclassified until it is.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids: set[str] = set()
        self._unknown: dict[str, int] = {}

    def begin(self, app: str) -> None:
        with self._lock:
            self._unknown[app] = self._unknown.get(app, 0) + 1

    def identify(self, app: str, instance: str | None) -> None:
        """The helper's instance id is known (or will never be: ``None``)."""
        with self._lock:
            if instance:
                self._ids.add(instance)
            if self._unknown.get(app, 0) > 1:
                self._unknown[app] -= 1
            else:
                self._unknown.pop(app, None)

    def classify(self, app: str, instance: str) -> str:
        """helper | person | unknown (ask again at the next look)."""
        with self._lock:
            if instance in self._ids:
                return "helper"
            return "unknown" if self._unknown.get(app) else "person"

    def forget(self, instance: str) -> None:
        with self._lock:
            self._ids.discard(instance)


HELPERS = Helpers()
STARTING_SECONDS = 30       # an instance folder without bwrapinfo.json yet is a start in progress, then a failed one


class _Instance:
    __slots__ = ("app", "helper", "pid", "new", "born")

    def __init__(self, app: str, helper: bool, new: bool, born: float) -> None:
        self.app, self.helper, self.pid, self.new, self.born = app, helper, 0, new, born




class Watcher:
    """Knows when each app last ran and calls back when apps reach their quiet point.

    Every run is seen, however short: Flatpak instances are tracked by instance id and store apps by their
    runtime folder, so a run that starts and ends between two looks still counts, and a file monitor on both
    folders makes the look happen at once rather than at the next tick. ``on_closed(apps)`` is called once
    the apps have been closed for ``QUIET_SECONDS`` with no new launch: to send what changed. The same call
    comes for an app that ``wait_for`` named (newer state from another device waits on it) once it is quiet,
    whether or not its close was seen. Runs of this service's own helpers count for neither. ``on_opened(apps)``
    is called at the look that first sees an app running, also for those that ran before this service did.
    """

    # A settings change goes out once the person stops for SETTLE seconds, and at most SETTLE_MAX after the first.
    SETTLE = 0.3
    SETTLE_MAX = 2.0
    # Schemas a writer sets one after the other for one choice: Settings writes the background, then ~0.6 s later the
    # lock screen's picture and colours. While one of them is pending, the quiet wait is SETTLE_GROUPED, so one pick
    # is one send.
    GROUPED = {"org.gnome.desktop.background", "org.gnome.desktop.screensaver"}
    SETTLE_GROUPED = 0.8
    # A key that changes more than FLAP_COUNT times in FLAP_WINDOW seconds (two devices putting back their own
    # value, a program fighting the person) waits FLAP_HOLD seconds before it goes out again.
    FLAP_COUNT, FLAP_WINDOW, FLAP_HOLD = 5, 60.0, 30.0
    EXPECT_SECONDS = 10.0

    def __init__(self, on_closed=None, interval: float = 3.0, on_installed=None, on_settings=None, on_opened=None) -> None:
        self.on_opened = on_opened
        self.last_running: dict[str, float] = {}
        self.current: set[str] = set()
        self.on_closed = on_closed
        self.interval = interval
        self.requested: set[str] = set()
        self.on_installed = on_installed
        self._installed = installed_stamp()
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._instances: dict[str, _Instance] = {}
        self._store: dict[str, tuple] = {}
        self._gone_store: set[str] = set()
        self._primed = False
        self._closing: set[str] = set()       # closed, quiet point not reached yet
        self._waiting: set[str] = set()       # newer state waits until these are quiet
        self._loop = None
        self._kick = None
        self.on_settings = on_settings
        self.settings_source = None             # tests: their own schemas and an in-memory backend
        self.settings_backend = None
        self._setting_keys: dict[str, set[str]] = {}
        self._watched: dict[str, object] = {}
        self._seen: dict[str, str | None] = {}        # "schema/key" -> its value as last seen here
        self._expected: dict[str, tuple[str, float]] = {}   # values this service is writing: their echo is not a change
        self._pending: set[str] = set()
        self._first = 0.0
        self._setting_kick = None
        self._flaps: dict[str, deque] = {}
        self._held: dict[str, float] = {}
        self._hold_timer = None
        self._by_person: dict[str, bool] = {}
        self.idle_time = None               # () -> ms since the person last touched this device, or None (tests set it)

    # -- what ran
    def _scan_flatpaks(self, now: float, live: set[str], ran: set[str]) -> None:
        root = runtime_dir() / ".flatpak"
        try:
            folders = {folder.name: folder for folder in root.iterdir()}
        except OSError:
            folders = {}
        for name in set(self._instances) - set(folders):
            HELPERS.forget(name)
            del self._instances[name]
        for name, folder in folders.items():
            entry = self._instances.get(name)
            if entry is None:
                app = _flatpak_app(folder)
                if not app:
                    continue                    # info not written yet: the next look reads it
                kind = HELPERS.classify(app, name)
                if kind == "unknown":
                    continue
                entry = self._instances[name] = _Instance(app, kind == "helper", self._primed, now)
            if entry.helper:
                continue
            if not entry.pid:
                entry.pid = _flatpak_pid(folder)
            alive = Path(f"/proc/{entry.pid}").exists() if entry.pid else now - entry.born < STARTING_SECONDS
            if alive:
                live.add(entry.app)
            if entry.new:
                ran.add(entry.app)
                entry.new = False

    def _scan_store(self, live: set[str], ran: set[str]) -> None:
        running_now = running_store_apps()
        root = runtime_dir() / "luma-apps"
        stamps: dict[str, tuple] = {}
        try:
            for folder in root.iterdir():
                try:
                    info = folder.stat()
                    stamps[folder.name] = (info.st_ino, info.st_mtime_ns)
                except OSError:
                    continue
        except OSError:
            pass
        for app, stamp in stamps.items():
            if self._primed and self._store.get(app) != stamp:
                ran.add(app)                    # a launch writes the runtime folder
        ran |= self._gone_store                 # a folder created and removed between two looks
        self._gone_store = set()
        self._store = stamps
        live |= running_now

    def poll(self) -> set[str]:
        """One look. Returns the apps seen closing (or having run and closed) since the last look."""
        with self._lock:
            now = time.monotonic()
            live: set[str] = set()
            ran: set[str] = set()
            self._scan_flatpaks(now, live, ran)
            self._scan_store(live, ran)
            live |= running_native()
            for app in live | ran:
                self.last_running[app] = now
            closed = (self.current - live) | (ran - live)
            opened = live - self.current
            self.current = live
            self._primed = True
            self._closing |= closed
            self._closing -= live
            due = {app for app in self._closing | self._waiting if self.quiet(app)}
            self._closing -= due
            self._waiting -= due
        stamp = installed_stamp()
        if stamp != self._installed:
            self._installed = stamp
            if self.on_installed:
                self.on_installed()
        if opened and self.on_opened:
            self.on_opened(opened)
        if due and self.on_closed:
            self.on_closed(due)
        return closed

    def wait_for(self, apps: set[str]) -> None:
        """Newer state for these apps waits until they are quiet; say so when they are."""
        with self._lock:
            self._waiting |= {app for app in apps if not self.quiet(app)}

    def is_running(self, app: str) -> bool:
        return app in self.current

    def quiet(self, app: str) -> bool:
        if app in self.current:
            return False
        if app in self.requested:
            return True
        seen = self.last_running.get(app)
        return seen is None or time.monotonic() - seen >= QUIET_SECONDS

    # -- synced settings (settings_sync): a change here goes out at once, on its own
    def watch_settings(self, keys) -> None:
        """Watch these keys ({schema: keys}; a set of schemas means every key of each)."""
        self._setting_keys = {schema: set(names) for schema, names in keys.items()} if isinstance(keys, dict) \
            else {schema: set() for schema in keys}
        if self._loop is not None:
            from gi.repository import GLib
            source = GLib.idle_source_new()
            source.set_callback(lambda *_args: self._watch_settings_now() and False)
            source.attach(self._loop.get_context())

    PERSON_MS = 5000

    def by_person(self, name: str) -> bool:
        """The last change of ``name`` seen here came while the person was using this device (input in the last 5 s).
        False when unknown: no idle monitor, or no change seen."""
        with self._lock:
            return self._by_person.get(name, False)

    def _idle_ms(self) -> int | None:
        if self.idle_time is not None:
            return self.idle_time()
        try:
            from gi.repository import Gio, GLib
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            answer = bus.call_sync("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
                                   "org.gnome.Mutter.IdleMonitor", "GetIdletime", None, GLib.VariantType("(t)"),
                                   Gio.DBusCallFlags.NO_AUTO_START, 500, None)
            return int(answer.unpack()[0])
        except Exception:  # noqa: BLE001 - no Mutter (a test, another compositor): unknown
            return None

    def expect(self, schema: str, key: str, text: str) -> None:
        """This service is about to write ``text``: the change it causes here is not the person's (no echo)."""
        with self._lock:
            self._expected[f"{schema}/{key}"] = (text, time.monotonic() + self.EXPECT_SECONDS)

    def _watch_settings_now(self) -> bool:
        from gi.repository import Gio
        source = self.settings_source or Gio.SettingsSchemaSource.get_default()
        for schema in sorted(set(self._setting_keys) - set(self._watched)):
            found = source.lookup(schema, True) if source else None
            if found is None:
                continue
            settings = Gio.Settings.new_full(found, self.settings_backend, None)
            settings.connect("changed", self._setting_changed)
            self._watched[schema] = settings
            # Read every key once: what a change is compared with (GSettings also signals only keys it has read).
            for key in self._setting_keys[schema] or found.list_keys():
                if found.has_key(key):
                    self._seen[f"{schema}/{key}"] = settings.get_value(key).print_(False)
        return True

    def _setting_changed(self, settings, key: str) -> None:
        schema = settings.props.schema_id
        keys = self._setting_keys.get(schema)
        if keys is None or (keys and key not in keys):
            return
        name = f"{schema}/{key}"
        try:
            text = settings.get_value(key).print_(False)
        except Exception:  # noqa: BLE001 - a key gone from the schema: nothing to send
            return
        now = time.monotonic()
        with self._lock:
            if self._seen.get(name) == text:
                return                          # signalled without a new value (a reset, a whole-folder notice)
            self._seen[name] = text
            expected = self._expected.get(name)
            if expected is not None and (expected[0] == text or now > expected[1]):
                del self._expected[name]
                if expected[0] == text and now <= expected[1]:
                    return                      # the echo of this service's own write
            idle = self._idle_ms()
            if idle is None:
                self._by_person.pop(name, None)
            else:
                self._by_person[name] = idle < self.PERSON_MS
            flaps = self._flaps.setdefault(name, deque(maxlen=self.FLAP_COUNT + 1))
            flaps.append(now)
            if len(flaps) > self.FLAP_COUNT and now - flaps[0] < self.FLAP_WINDOW or now < self._held.get(name, 0):
                if name not in self._held or now >= self._held[name]:
                    log.info("%s changed %d times in a minute; held for %.0f s", name, len(flaps), self.FLAP_HOLD)
                    self._held[name] = now + self.FLAP_HOLD
                self._arm_hold()
                return
            if not self._pending:
                self._first = now
            self._pending.add(name)
        self._arm_settle(now)

    def _arm_settle(self, now: float) -> None:
        from gi.repository import GLib
        if self._loop is None:
            return
        if self._setting_kick is not None:
            self._setting_kick.destroy()
        with self._lock:
            grouped = any(name.split("/", 1)[0] in self.GROUPED for name in self._pending)
        settle = self.SETTLE_GROUPED if grouped else self.SETTLE
        delay = max(0.0, min(settle, self._first + self.SETTLE_MAX - now))
        self._setting_kick = GLib.timeout_source_new(int(delay * 1000))
        self._setting_kick.set_callback(self._settings_settled)
        self._setting_kick.attach(self._loop.get_context())

    def _arm_hold(self) -> None:
        from gi.repository import GLib
        if self._loop is None or self._hold_timer is not None:
            return
        due = min(self._held.values()) - time.monotonic()
        self._hold_timer = GLib.timeout_source_new(max(0, int(due * 1000)) + 10)
        self._hold_timer.set_callback(self._hold_over)
        self._hold_timer.attach(self._loop.get_context())

    def _hold_over(self, *_args) -> bool:
        self._hold_timer = None
        now = time.monotonic()
        with self._lock:
            over = {name for name, until in self._held.items() if until <= now}
            for name in over:
                del self._held[name]
                self._flaps.pop(name, None)
            if over:
                if not self._pending:
                    self._first = now
                self._pending |= over           # its newest value goes out once now
            again = bool(self._held)
        if over:
            self._arm_settle(now)
        if again:
            self._arm_hold()
        return False

    def _settings_settled(self, *_args) -> bool:
        self._setting_kick = None
        with self._lock:
            names, self._pending = self._pending, set()
        if names:
            if self.on_settings:
                self.on_settings(names)
            elif self.on_installed:
                self.on_installed()
        return False

    # -- the thread
    def _changed(self, _monitor, child, _other, event) -> None:
        from gi.repository import Gio, GLib
        if event == Gio.FileMonitorEvent.DELETED and child is not None and child.get_parent() is not None \
                and child.get_parent().get_basename() == "luma-apps":
            with self._lock:
                self._gone_store.add(child.get_basename())
        if self._kick is None and self._loop is not None:
            # A burst of changes is one look, 100 ms after the first.
            self._kick = GLib.timeout_source_new(100)
            self._kick.set_callback(self._kicked)
            self._kick.attach(self._loop.get_context())

    def _kicked(self, *_args) -> bool:
        self._kick = None
        self._tick()
        return False

    def _tick(self, *_args) -> bool:
        try:
            self.poll()
        except Exception:  # noqa: BLE001 - a bad instance folder is skipped next time too
            pass
        return not self._stop.is_set()

    def run(self) -> None:
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except (ImportError, ValueError):
            while not self._stop.wait(self.interval):
                self._tick()
            return
        context = GLib.MainContext.new()
        context.push_thread_default()
        try:
            monitors = []
            for folder in (runtime_dir() / ".flatpak", runtime_dir() / "luma-apps"):
                try:
                    monitor = Gio.File.new_for_path(str(folder)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                except GLib.Error:
                    continue
                monitor.connect("changed", self._changed)
                monitors.append(monitor)
            self._loop = GLib.MainLoop.new(context, False)
            try:
                self._watch_settings_now()
            except Exception:  # noqa: BLE001 - no GSettings: the 5-minute look still finds changes
                pass
            ticker = GLib.timeout_source_new(int(self.interval * 1000))
            ticker.set_callback(self._tick)
            ticker.attach(context)
            self._tick()
            if not self._stop.is_set():
                self._loop.run()
            for monitor in monitors:
                monitor.cancel()
        finally:
            context.pop_thread_default()

    def stop(self) -> None:
        self._stop.set()
        if self._loop is not None:
            self._loop.quit()
