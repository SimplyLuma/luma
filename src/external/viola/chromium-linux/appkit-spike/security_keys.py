# SPDX-License-Identifier: GPL-3.0-only
"""Security keys for Viola's sandbox, which has no /dev/hidraw*.

ViolaHost1 offers them to the signed Viola application alone. The engine asks
once for each WebAuthn request (engine patch 0016), after Chromium's own checks
of origin, permission policy and focus; a page cannot reach this.

A request sees only what udev marks ID_FIDO_TOKEN=1, under random names. It can
hold one open handle per key. All handles are revoked when it ends, when the
application is gone and when the person's session is no longer the active one.
"""
import fcntl
import os
import re
import stat
import uuid
from collections import namedtuple
from pathlib import Path

MARK = 'ID_FIDO_TOKEN'
NODE = re.compile(r'/dev/hidraw[0-9]{1,4}')
NAME = re.compile('[0-9a-f]{32}')
# A tab with a passkey field holds a request for as long as it is open.
REQUESTS = 64
DESCRIPTOR_LIMIT = 4096     # HID_MAX_DESCRIPTOR_SIZE
# The engine's last report, which tells the key to stop blinking, may still be
# on its way when the request ends.
GRACE_MS = 1000
HIDIOCREVOKE = 0x4004480D   # _IOW('H', 0x0D, int), Linux 6.12

Key = namedtuple('Key', 'vendor product name descriptor')


def close_handle(handle):
    """Close our copy, and the application's with it."""
    try:
        fcntl.ioctl(handle, HIDIOCREVOKE, 0)
    except OSError:
        pass    # unplugged, or a kernel without it: the application closes its own
    os.close(handle)


class UdevKeys:
    """The marked hidraw devices, by their sysfs path."""

    def __init__(self, added, removed):
        import gi
        gi.require_version('GUdev', '1.0')
        from gi.repository import GUdev
        self.client = GUdev.Client(subsystems=['hidraw'])
        self.client.connect('uevent', self._event, added, removed)

    @staticmethod
    def _event(_client, action, device, added, removed):
        if action == 'remove':
            removed(device.get_sysfs_path())
        elif device.get_property(MARK) == '1':
            added(device.get_sysfs_path())

    def paths(self):
        return [device.get_sysfs_path() for device in self.client.query_by_subsystem('hidraw')
                if device.get_property(MARK) == '1']

    def _device(self, path):
        device = self.client.query_by_sysfs_path(path)
        if device is None or device.get_subsystem() != 'hidraw' or device.get_property(MARK) != '1':
            raise PermissionError('This is not a security key.')
        return device

    def describe(self, path):
        parent = self._device(path).get_parent()
        _bus, vendor, product = ((parent and parent.get_property('HID_ID')) or '').split(':')
        with open(Path(parent.get_sysfs_path()) / 'report_descriptor', 'rb') as stream:
            descriptor = stream.read(DESCRIPTOR_LIMIT + 1)
        if not descriptor or len(descriptor) > DESCRIPTOR_LIMIT:
            raise ValueError('The security key does not describe itself.')
        return Key(int(vendor, 16) & 0xffff, int(product, 16) & 0xffff,
                   (parent.get_property('HID_NAME') or '')[:128], descriptor)

    def open(self, path):
        node = self._device(path).get_device_file() or ''
        if not NODE.fullmatch(node):
            raise PermissionError('This is not a security key.')
        handle = os.open(node, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # The number may belong to another device by now: what was opened
            # has to be the device that is marked.
            status = os.fstat(handle)
            number = self._device(path).get_device_number()
            if not stat.S_ISCHR(status.st_mode) or not number or status.st_rdev != number:
                raise PermissionError('This is not a security key.')
        except BaseException:
            os.close(handle)
            raise
        return handle


class ActiveSession:
    """Whether the person's own session is the one at the screen (logind)."""

    SERVICE = 'org.freedesktop.login1'

    def __init__(self, ended):
        from gi.repository import Gio
        self.ended = ended
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.watched = None
        self.subscription = None

    def _get(self, path, interface, name):
        from gi.repository import Gio, GLib
        return self.bus.call_sync(self.SERVICE, path, 'org.freedesktop.DBus.Properties', 'Get',
                                  GLib.Variant('(ss)', (self.SERVICE + '.' + interface, name)), None,
                                  Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]

    def active(self):
        from gi.repository import Gio, GLib
        user = self.bus.call_sync(self.SERVICE, '/org/freedesktop/login1', self.SERVICE + '.Manager',
                                  'GetUser', GLib.Variant('(u)', (os.getuid(),)), None,
                                  Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        name, path = self._get(user, 'User', 'Display')
        if not name:
            return False
        if path != self.watched:
            if self.subscription is not None:
                self.bus.signal_unsubscribe(self.subscription)
            self.watched = path
            self.subscription = self.bus.signal_subscribe(
                self.SERVICE, 'org.freedesktop.DBus.Properties', 'PropertiesChanged', path, None,
                Gio.DBusSignalFlags.NONE, self._changed)
        return bool(self._get(path, 'Session', 'Active')) and not self._get(path, 'Session', 'Remote')

    def _changed(self, _bus, _sender, _path, _interface, _signal, parameters):
        if parameters.unpack()[1].get('Active') is False:
            self.ended()


class _Request:
    def __init__(self, owner):
        self.owner = owner
        self.keys = {}      # our name for a key: its sysfs path
        self.handles = {}


class SecurityKeys:
    """Requests of the application's connections; all on one thread."""

    def __init__(self, emit, later, *, devices=UdevKeys, session=ActiveSession, close=close_handle):
        self.emit = emit
        self.later = later
        self.close_handle = close
        self.requests = {}
        self.closing = []
        self.devices = devices(self.added, self.removed)
        self.session = session(self.session_ended)

    def _require_session(self):
        if not self.session.active():
            raise PermissionError('Security keys are for the person at the computer.')

    def _own(self, owner, name):
        request = self.requests.get(name) if NAME.fullmatch(name) else None
        if request is None or request.owner != owner:
            raise PermissionError('This request belongs to another connection or has ended.')
        return request

    def _name(self, request, path):
        try:
            key = self.devices.describe(path)
        except (OSError, ValueError):
            return None     # unplugged again, or not readable
        name = uuid.uuid4().hex
        request.keys[name] = path
        return (name, *key)

    def watch(self, owner):
        """A new request and the keys that are plugged in."""
        self._require_session()
        if len(self.requests) >= REQUESTS:
            raise RuntimeError('Too many requests for a security key.')
        name, request = uuid.uuid4().hex, _Request(owner)
        keys = [key for key in (self._name(request, path) for path in self.devices.paths()) if key]
        self.requests[name] = request
        return name, keys

    def open(self, owner, name, key):
        """An open handle; an earlier one of this request to this key ends."""
        request = self._own(owner, name)
        path = request.keys.get(key)
        if path is None:
            raise PermissionError('This security key is not part of the request.')
        self._require_session()
        previous = request.handles.pop(key, None)
        if previous is not None:
            self.close_handle(previous)
        handle = request.handles[key] = self.devices.open(path)
        return handle

    def end(self, owner, name):
        request = self._own(owner, name)
        del self.requests[name]
        if request.handles:
            self.closing.append(request)
            self.later(GRACE_MS, self._closed, request)

    def _closed(self, request):
        if request in self.closing:
            self.closing.remove(request)
            self._close(request)
        return False

    def _close(self, request):
        handles, request.handles = request.handles, {}
        for handle in handles.values():
            self.close_handle(handle)

    def disconnect(self, owner):
        self._end_now(lambda request: request.owner == owner)

    def session_ended(self):
        self._end_now(lambda request: True)

    def _end_now(self, chosen):
        for name in [name for name, request in self.requests.items() if chosen(request)]:
            request = self.requests.pop(name)
            for key in request.keys:
                self.emit(request.owner, 'KeyRemoved', (name, key))
            self._close(request)
        for request in [request for request in self.closing if chosen(request)]:
            self._closed(request)

    def added(self, path):
        for name, request in list(self.requests.items()):
            if path not in request.keys.values():
                key = self._name(request, path)
                if key:
                    self.emit(request.owner, 'KeyAdded', (name, key))

    def removed(self, path):
        for name, request in self.requests.items():
            for key in [key for key, known in request.keys.items() if known == path]:
                del request.keys[key]
                handle = request.handles.pop(key, None)
                if handle is not None:
                    self.close_handle(handle)
                self.emit(request.owner, 'KeyRemoved', (name, key))

    def empty(self):
        return not self.requests and not self.closing
