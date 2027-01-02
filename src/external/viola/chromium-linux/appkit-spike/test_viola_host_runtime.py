# SPDX-License-Identifier: GPL-3.0-only
"""Real private D-Bus lifetime/refusal; positive admission is a unit stand-in.

Installed signed engine/compositor and frames require separate qualification.
"""
import json
import os
from pathlib import Path
import threading
import time
import unittest
from gi.repository import Gio, GLib
from security_keys import Key, SecurityKeys
from viola_host import Service, BUS, PATH


class Display:
    socket_path = Path('/fixture/private-display')
    private_bus_address = 'unix:path=/fixture/private-bus'
    def __init__(self): self.closed = False
    def close(self): self.closed = True


class Keys:
    """One marked device; opening it gives the reading end of a pipe."""
    def __init__(self, added, removed):
        self.added, self.removed = added, removed
        self.reading, self.writing = os.pipe()
    def paths(self): return ['/sys/key']
    def describe(self, path): return Key(0x1050, 0x0407, 'Test key', b'\x06\xd0\xf1')
    def open(self, path): return os.dup(self.reading)


class Boundary(unittest.TestCase):
    def start(self, admission=None, active=True):
        self.devices = None
        def devices(*callbacks):
            self.devices = Keys(*callbacks); return self.devices
        def keys(emit, later):
            return SecurityKeys(emit, later, devices=devices,
                                session=lambda ended: type('Session', (), {'active': lambda _self: active})())
        self.displays = []
        def factory():
            display = Display(); self.displays.append(display); return display
        self.server = self.connection()
        self.service = Service(self.server, factory, keys=keys, **({'admission': admission} if admission else {}))
        self.owner = Gio.bus_own_name_on_connection(self.server, BUS, Gio.BusNameOwnerFlags.NONE, None, None)
        self.loop = self.service.loop
        self.thread = threading.Thread(target=self.loop.run); self.thread.start()
        self.client = self.connection()
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.client.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus',
                    'org.freedesktop.DBus','NameHasOwner',GLib.Variant('(s)',(BUS,)),
                    None,Gio.DBusCallFlags.NONE,1000,None).unpack()[0]: return
            time.sleep(.01)
        self.fail('Actual private host bus name did not register')

    def connection(self):
        return Gio.DBusConnection.new_for_address_sync(__import__('os').environ['DBUS_SESSION_BUS_ADDRESS'],
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,None,None)

    def call(self, method, params=None, connection=None):
        return (connection or self.client).call_sync(BUS,PATH,BUS,method,params,None,Gio.DBusCallFlags.NONE,3000,None)

    def stop(self):
        if not self.client.is_closed():self.client.close_sync(None)
        GLib.idle_add(self.loop.quit); self.thread.join(3)
        self.service.close(); Gio.bus_unown_name(self.owner); self.server.close_sync(None)
        self.assertFalse(self.thread.is_alive())

    def test_real_unsigned_native_actor_is_refused_before_factory(self):
        self.start()
        with self.assertRaises(GLib.Error) as rejected:self.call('Acquire')
        self.assertIn('Refused',str(rejected.exception)); self.assertEqual(self.displays,[])

    def test_other_app_admission_never_creates_display(self):
        self.start(lambda *args:'org.projectluma.Notes')
        with self.assertRaises(GLib.Error):self.call('Acquire')
        self.assertEqual(self.displays,[])

    def test_sender_owner_and_release_with_actual_wire(self):
        self.start(lambda *args:'com.rhyme.viola')
        record=json.loads(self.call('Acquire').unpack()[0]); other=self.connection()
        try:
            with self.assertRaises(GLib.Error):self.call('Release',GLib.Variant('(s)',(record['handle'],)),other)
        finally:other.close_sync(None)
        self.assertFalse(self.displays[0].closed)
        self.call('Release',GLib.Variant('(s)',(record['handle'],))); self.assertTrue(self.displays[0].closed)

    def test_real_sender_loss_closes_lease(self):
        self.start(lambda *args:'com.rhyme.viola')
        self.call('Acquire');self.client.close_sync(None)
        deadline=time.monotonic()+3
        while not self.displays[0].closed and time.monotonic()<deadline:time.sleep(.01)
        self.assertTrue(self.displays[0].closed);self.assertTrue(self.service.leases.empty())

    def test_capacity_and_invalid_handle_wire_refused(self):
        self.start(lambda *args:'com.rhyme.viola')
        for _ in range(4):self.call('Acquire')
        with self.assertRaises(GLib.Error):self.call('Acquire')
        with self.assertRaises(GLib.Error):self.call('Release',GLib.Variant('(s)',('../command',)))
        self.assertEqual(len(self.displays),4)

    def open_key(self, request, key, connection=None):
        reply, handles = (connection or self.client).call_with_unix_fd_list_sync(
            BUS, PATH, BUS, 'OpenKey', GLib.Variant('(ss)', (request, key)), GLib.VariantType.new('(h)'),
            Gio.DBusCallFlags.NONE, 3000, None, None)
        return handles.get(reply.unpack()[0])

    def test_a_key_reaches_viola_and_ends_with_its_request(self):
        self.start(lambda *args: 'com.rhyme.viola')
        self.assertEqual(json.loads(self.call('Acquire').unpack()[0])['security_keys'], 1)
        request, keys = self.call('WatchKeys').unpack()
        self.assertEqual(keys[0][1:], (0x1050, 0x0407, 'Test key', [6, 0xd0, 0xf1]))
        handle = self.open_key(request, keys[0][0])
        os.write(self.devices.writing, b'key')
        self.assertEqual(os.read(handle, 3), b'key')
        os.close(handle)
        other = self.connection()
        try:
            with self.assertRaises(GLib.Error):
                self.open_key(request, keys[0][0], other)
            with self.assertRaises(GLib.Error):
                self.call('EndKeys', GLib.Variant('(s)', (request,)), other)
        finally:
            other.close_sync(None)
        self.call('EndKeys', GLib.Variant('(s)', (request,)))
        with self.assertRaises(GLib.Error):
            self.open_key(request, keys[0][0])

    def test_unplugging_is_told_to_the_connection_that_asked(self):
        self.start(lambda *args: 'com.rhyme.viola')
        other, heard, told = self.connection(), [], []
        for connection, signals in ((self.client, told), (other, heard)):
            connection.signal_subscribe(BUS, BUS, None, PATH, None, Gio.DBusSignalFlags.NONE,
                                        lambda *args, signals=signals: signals.append((args[4], args[5].unpack())))
        request, keys = self.call('WatchKeys').unpack()
        GLib.idle_add(lambda: self.devices.removed('/sys/key') or False)
        deadline = time.monotonic() + 3
        while not told and time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
            time.sleep(.01)
        self.assertEqual(told, [('KeyRemoved', (request, keys[0][0]))])
        self.assertEqual(heard, [])
        other.close_sync(None)

    def test_no_key_for_another_app(self):
        self.start(lambda *args: 'org.projectluma.Notes')
        with self.assertRaises(GLib.Error):
            self.call('WatchKeys')
        self.assertTrue(self.service.keys.empty())

    def test_no_key_while_another_session_is_in_front(self):
        self.start(lambda *args: 'com.rhyme.viola', active=False)
        with self.assertRaises(GLib.Error):
            self.call('WatchKeys')
        self.assertTrue(self.service.keys.empty())

    def test_a_connection_that_closes_ends_its_requests(self):
        self.start(lambda *args: 'com.rhyme.viola')
        self.call('WatchKeys')
        self.assertFalse(self.service.keys.empty())
        self.client.close_sync(None)
        deadline = time.monotonic() + 3
        while not self.service.keys.empty() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(self.service.keys.empty())


if __name__=='__main__':unittest.main()
