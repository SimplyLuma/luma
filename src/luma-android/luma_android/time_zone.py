# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep Android's time zone the same as the computer's.

Android shares the host's kernel clock but keeps its own zone, which stays GMT
in a container: nothing in it ever learns where the computer is. The container
service sets it when Android starts and when the host's zone changes, with
Android's own `cmd alarm set-timezone`, so running apps get the usual
time-zone-changed broadcast. Android stores the zone, so later boots have it
from the first process on.

Nothing here starts, thaws or keeps Android awake. A change made while Android
is stopped or frozen is applied when the provider starts or thaws it.
"""
from __future__ import annotations

import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

LOCALTIME = Path('/etc/localtime')
ZONEINFO = Path('/usr/share/zoneinfo')
# The name field of Android's zone index is 40 bytes with its terminator.
MAX_NAME = 39
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_+-]*(?:/[A-Za-z0-9][A-Za-z0-9_+-]*)*')

LXC = ['-P', '/var/lib/waydroid/lxc', '-n', 'waydroid']
ATTACH_SECONDS = 20
# Most boots end within a minute; a first boot on a slow disk takes several.
POLL_SECONDS = 1
SLOW_BOOT_SECONDS = 60
SLOW_POLL_SECONDS = 5
BOOT_SECONDS = 900
ATTEMPTS = 3
RETRY_SECONDS = 2

TIMEDATE_NAME = 'org.freedesktop.timedate1'
TIMEDATE_PATH = '/org/freedesktop/timedate1'

# Android's zone database in the order Android itself prefers it: the time zone
# module (versioned directories since Android 15), then the system copy. A
# fixed script; no value is ever put into it.
READ_ZONES = (
    'for f in /apex/com.android.tzdata/etc/tz/versioned/*/tzdata '
    '/apex/com.android.tzdata/etc/tz/tzdata '
    '/system/usr/share/zoneinfo/tzdata; do '
    '[ -r "$f" ] && exec /system/bin/head -c 131072 "$f"; done; exit 1'
)


class TimeZoneError(ValueError):
    """The host's or Android's zone information is not usable."""


def host_zone(localtime: Path = LOCALTIME, zoneinfo: Path = ZONEINFO) -> str:
    """The host's zone name, as systemd defines it: where /etc/localtime points."""
    try:
        target = os.readlink(localtime)
    except FileNotFoundError:
        return 'UTC'
    except OSError as error:
        raise TimeZoneError('/etc/localtime does not name a time zone') from error
    name = target.rpartition('/zoneinfo/')[2]
    if len(name) > MAX_NAME or not NAME.fullmatch(name):
        raise TimeZoneError(f'{target!r} is not a time zone')
    try:
        with (zoneinfo / name).open('rb') as zone:
            valid = zone.read(4) == b'TZif'
    except OSError:
        valid = False
    if not valid:
        raise TimeZoneError(f'{name} is not in the time zone database')
    return name


def equivalent_zones(name: str, zoneinfo: Path = ZONEINFO) -> list[str]:
    """`name`, the zone it links to, then the other names of that same zone.

    A renamed zone is a link in one database and may be the only name in an
    older one (Europe/Kyiv, Europe/Kiev), so both directions count.
    """
    links = {}
    try:
        for line in (zoneinfo / 'tzdata.zi').read_text(encoding='ascii').splitlines():
            fields = line.split()
            if len(fields) == 3 and fields[0] == 'L':
                links[fields[2]] = fields[1]
    except (OSError, UnicodeError):
        return [name]

    def resolve(zone: str) -> str:
        for _ in range(8):
            if zone not in links:
                break
            zone = links[zone]
        return zone

    target = resolve(name)
    return list(dict.fromkeys(
        [name, target, *sorted(link for link in links if resolve(link) == target)]))


def android_zones(tzdata: bytes) -> set[str]:
    """Zone names in the index of Android's bundled tzdata file."""
    if len(tzdata) < 24 or not tzdata.startswith(b'tzdata'):
        raise TimeZoneError("Android's time zone database is not readable")
    start, end = struct.unpack_from('>II', tzdata, 12)
    if not 24 <= start < end <= len(tzdata) or (end - start) % 52:
        raise TimeZoneError("Android's time zone database has an unknown layout")
    return {tzdata[entry:entry + 40].split(b'\0', 1)[0].decode('ascii', 'replace')
            for entry in range(start, end, 52)}


def container_state() -> str:
    return subprocess.run(['/usr/bin/lxc-info', *LXC, '-sH'], check=True,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=ATTACH_SECONDS).stdout.strip()


def in_android(*command: str) -> bytes:
    """Run one Android command, as an argument list, in the running container."""
    return subprocess.run(['/usr/bin/lxc-attach', *LXC, '--clear-env', '--', *command],
                          check=True, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=ATTACH_SECONDS).stdout


def log(message: str) -> None:
    print(f'Android time zone: {message}', file=sys.stderr, flush=True)


class TimeZoneFollower:
    def __init__(self, state=container_state, run=in_android, zone=host_zone,
                 equivalents=equivalent_zones, sleep=time.sleep, clock=time.monotonic):
        self.state = state
        self.run = run
        self.zone = zone
        self.equivalents = equivalents
        self.sleep = sleep
        self.clock = clock
        self.lock = threading.Lock()
        self.pending = False
        self.worker = None
        # Counts Android starts; `settled` is the host zone this one was given.
        self.boot = 0
        self.settled = None

    def android_started(self) -> None:
        with self.lock:
            self.boot += 1
            self.settled = None
        self.notify()

    def notify(self) -> None:
        # Attaching blocks on the container: keep it off the service's main
        # loop, one worker at a time, with a burst of events coalesced.
        with self.lock:
            self.pending = True
            if self.worker is None:
                self.worker = threading.Thread(target=self.work, daemon=True,
                                               name='android-time-zone')
                self.worker.start()

    def work(self) -> None:
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                self.pending = False
            try:
                self.sync()
            except Exception as error:  # The next event must still find a worker.
                log(f'not changed: {error}')

    def sync(self) -> None:
        failures = 0
        started = self.clock()
        while True:
            try:
                delay = self.step(self.clock() - started)
                failures = 0
            except TimeZoneError as error:
                log(f'left alone: {error}')
                return
            except (OSError, subprocess.SubprocessError) as error:
                failures += 1
                if failures >= ATTEMPTS:
                    log(f'not applied: {error}')
                    return
                delay = RETRY_SECONDS
            if delay is None:
                return
            self.sleep(delay)

    def step(self, waited: float) -> int | None:
        """Settle the zone, or return how long to wait for Android to boot."""
        boot = self.boot
        if self.state() != 'RUNNING':
            return None
        # Read on every step, so a change made during boot counts.
        name = self.zone()
        if name == self.settled:
            return None
        # Android accepts the zone and tells its apps only once booted.
        if not self.booted():
            if waited >= BOOT_SECONDS:
                raise TimeZoneError('Android did not finish starting')
            return POLL_SECONDS if waited < SLOW_BOOT_SECONDS else SLOW_POLL_SECONDS
        self.apply(name)
        with self.lock:
            if boot != self.boot:
                return 0  # Android restarted meanwhile: settle the new one.
            self.settled = name
        return None

    def booted(self) -> bool:
        try:
            return self.run('/system/bin/getprop', 'sys.boot_completed').strip() == b'1'
        except (OSError, subprocess.SubprocessError):
            return False

    def current(self) -> str:
        return self.run('/system/bin/getprop', 'persist.sys.timezone').decode(
            'ascii', 'replace').strip()

    def apply(self, name: str) -> None:
        # The host decides the zone (by hand, by place or from a modem), so
        # Android must not detect one of its own next to it.
        self.run('/system/bin/cmd', 'settings', 'put', 'global', 'auto_time_zone', '0')
        current = self.current()
        if current == name:
            return
        # Android turns a name it does not know into GMT: check before setting.
        known = android_zones(self.run('/system/bin/sh', '-c', READ_ZONES))
        chosen = next((zone for zone in self.equivalents(name) if zone in known), None)
        if chosen is None:
            log(f'left at {current or "its default"}: Android does not know {name}')
            return
        if current == chosen:
            return
        self.run('/system/bin/cmd', 'alarm', 'set-timezone', chosen)
        if self.current() != chosen:
            raise OSError(f'Android did not accept {chosen}')
        log(chosen if chosen == name else f'{chosen} for {name}')


def install(container_manager, follower: TimeZoneFollower) -> None:
    """Follow the provider's own start and thaw of the container."""
    def after(original, event):
        def wrapped(*args, **kwargs):
            result = original(*args, **kwargs)
            event()
            return result
        wrapped.luma_time_zone = True
        return wrapped

    for name, event in (('do_start', follower.android_started),
                        ('restart', follower.android_started),
                        ('unfreeze', follower.notify)):
        original = getattr(container_manager, name)
        if not getattr(original, 'luma_time_zone', False):
            setattr(container_manager, name, after(original, event))


def watch_host(follower: TimeZoneFollower):
    """Follow systemd-timedated, which every change of the host zone goes through."""
    from gi.repository import Gio, GLib

    def changed(_bus, _sender, _path, _interface, _signal, parameters):
        _name, values, invalidated = parameters.unpack()
        if 'Timezone' in values or 'Timezone' in invalidated:
            follower.notify()

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.signal_subscribe(TIMEDATE_NAME, 'org.freedesktop.DBus.Properties',
                             'PropertiesChanged', TIMEDATE_PATH, None,
                             Gio.DBusSignalFlags.NONE, changed)
    except GLib.Error as error:
        log(f'follows the computer only when Android starts or resumes: {error.message}')
        return None
    return bus  # The subscription lives as long as its connection.
