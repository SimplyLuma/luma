# SPDX-License-Identifier: GPL-3.0-only
"""What the host refuses: every device that is not a marked security key, every
request that is not the caller's own, and every session that is not in front."""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import security_keys
from security_keys import Key, SecurityKeys, UdevKeys

YUBIKEY = '/sys/devices/usb1/0003:1050:0407.0001/hidraw/hidraw3'
OTHER = '/sys/devices/usb1/0003:1209:0001.0002/hidraw/hidraw4'


class Devices:
    """The marked devices; describing or opening another one is refused as by udev."""

    def __init__(self, added, removed):
        self.added, self.removed = added, removed
        self.marked = [YUBIKEY]
        self.opened = []

    def paths(self):
        return list(self.marked)

    def describe(self, path):
        if path not in self.marked:
            raise PermissionError('This is not a security key.')
        return Key(0x1050, 0x0407, 'Test key', b'\x06\xd0\xf1')

    def open(self, path):
        self.describe(path)
        self.opened.append(path)
        return 100 + len(self.opened)


class Session:
    def __init__(self, ended):
        self.ended = ended
        self.is_active = True

    def active(self):
        return self.is_active


class SecurityKeysTest(unittest.TestCase):
    def setUp(self):
        self.signals, self.later, self.closed = [], [], []
        self.keys = SecurityKeys(lambda *signal: self.signals.append(signal),
                                 lambda delay, done, request: self.later.append((done, request)),
                                 devices=Devices, session=Session, close=self.closed.append)

    def request(self, owner=':1.5'):
        name, keys = self.keys.watch(owner)
        return name, [key[0] for key in keys]

    def test_a_request_names_keys_without_their_path(self):
        name, keys = self.keys.watch(':1.5')
        self.assertEqual(keys[0][1:], (0x1050, 0x0407, 'Test key', b'\x06\xd0\xf1'))
        self.assertRegex(name, '^[0-9a-f]{32}$')
        self.assertRegex(keys[0][0], '^[0-9a-f]{32}$')
        self.assertNotEqual(keys[0][0], self.keys.watch(':1.5')[1][0][0])

    def test_a_key_opens_once_per_request_and_the_earlier_handle_ends(self):
        name, (key,) = self.request()
        first, second = self.keys.open(':1.5', name, key), self.keys.open(':1.5', name, key)
        self.assertNotEqual(first, second)
        self.assertEqual(self.closed, [first])

    def test_refused(self):
        name, (key,) = self.request()
        for owner, request, wanted in ((':1.6', name, key), (':1.5', '0' * 32, key), (':1.5', '../x', key),
                                       (':1.5', name, '/dev/hidraw0'), (':1.5', name, '')):
            with self.subTest(owner=owner, request=request, wanted=wanted), self.assertRaises(PermissionError):
                self.keys.open(owner, request, wanted)
        with self.assertRaises(PermissionError):
            self.keys.end(':1.6', name)
        self.assertEqual(self.keys.devices.opened, [])

    def test_a_key_that_lost_its_mark_does_not_open(self):
        name, (key,) = self.request()
        self.keys.devices.marked = []
        with self.assertRaises(PermissionError):
            self.keys.open(':1.5', name, key)
        self.assertEqual(self.keys.devices.opened, [])

    def test_only_the_session_in_front(self):
        name, (key,) = self.request()
        self.keys.session.is_active = False
        with self.assertRaises(PermissionError):
            self.keys.watch(':1.5')
        with self.assertRaises(PermissionError):
            self.keys.open(':1.5', name, key)

    def test_leaving_the_session_ends_every_request(self):
        name, (key,) = self.request()
        handle = self.keys.open(':1.5', name, key)
        self.keys.session.ended()
        self.assertEqual(self.closed, [handle])
        self.assertEqual(self.signals, [(':1.5', 'KeyRemoved', (name, key))])
        self.assertTrue(self.keys.empty())

    def test_the_end_closes_the_handle_a_moment_later(self):
        name, (key,) = self.request()
        handle = self.keys.open(':1.5', name, key)
        self.keys.end(':1.5', name)
        with self.assertRaises(PermissionError):
            self.keys.open(':1.5', name, key)
        self.assertEqual(self.closed, [])
        self.assertFalse(self.keys.empty())
        done, request = self.later.pop()
        self.assertFalse(done(request))
        self.assertEqual(self.closed, [handle])
        self.assertTrue(self.keys.empty())

    def test_a_connection_that_is_gone_loses_its_handles_at_once(self):
        name, (key,) = self.request()
        handle = self.keys.open(':1.5', name, key)
        kept, _keys = self.request(':1.6')
        self.keys.disconnect(':1.5')
        self.assertEqual(self.closed, [handle])
        self.assertEqual(list(self.keys.requests), [kept])

    def test_plugging_in_and_out(self):
        self.keys.devices.marked = []
        name, keys = self.request()
        self.assertEqual(keys, [])
        self.keys.devices.marked = [YUBIKEY]
        self.keys.added(YUBIKEY)
        self.keys.added(YUBIKEY)
        owner, signal, (request, key) = self.signals.pop()
        self.assertEqual((owner, signal, request, self.signals), (':1.5', 'KeyAdded', name, []))
        handle = self.keys.open(':1.5', name, key[0])
        self.keys.removed(YUBIKEY)
        self.assertEqual(self.closed, [handle])
        self.assertEqual(self.signals, [(':1.5', 'KeyRemoved', (name, key[0]))])

    def test_a_limit_to_requests(self):
        for _ in range(security_keys.REQUESTS):
            self.keys.watch(':1.5')
        with self.assertRaises(RuntimeError):
            self.keys.watch(':1.5')


class UdevKeysTest(unittest.TestCase):
    """The check at the device itself, with udev's answers stood in."""

    def udev(self, mark='1', node='/dev/hidraw3', subsystem='hidraw', number=None):
        device = SimpleNamespace(get_subsystem=lambda: subsystem, get_sysfs_path=lambda: YUBIKEY,
                                 get_property=lambda name: mark if name == 'ID_FIDO_TOKEN' else None,
                                 get_device_file=lambda: node, get_device_number=lambda: number)
        keys = UdevKeys.__new__(UdevKeys)
        keys.client = SimpleNamespace(query_by_sysfs_path=lambda path: device if path == YUBIKEY else None,
                                      query_by_subsystem=lambda name: [device])
        return keys

    def test_only_marked_devices_are_listed_and_opened(self):
        self.assertEqual(self.udev().paths(), [YUBIKEY])
        for mark in (None, '0', ''):
            self.assertEqual(self.udev(mark=mark).paths(), [])
        refused = [self.udev(mark=None), self.udev(subsystem='input'), self.udev(node='/dev/input/event0'),
                   self.udev(node='/dev/hidraw3/../sda'), self.udev(node=None)]
        with mock.patch.object(security_keys.os, 'open') as opened:
            for keys in refused:
                with self.assertRaises(PermissionError):
                    keys.open(YUBIKEY)
            with self.assertRaises(PermissionError):
                self.udev().open(OTHER)
        opened.assert_not_called()

    def test_another_device_behind_the_same_name_is_closed_again(self):
        null = os.open('/dev/null', os.O_RDONLY)
        number = os.fstat(null).st_rdev
        with mock.patch.object(security_keys.os, 'open', return_value=null):
            self.assertEqual(self.udev(number=number).open(YUBIKEY), null)
            with self.assertRaises(PermissionError):
                self.udev(number=number + 1).open(YUBIKEY)
        with self.assertRaises(OSError):
            os.fstat(null)

    def test_a_plain_file_is_not_a_device(self):
        plain = os.open(__file__, os.O_RDONLY)
        with mock.patch.object(security_keys.os, 'open', return_value=plain), self.assertRaises(PermissionError):
            self.udev(number=os.fstat(plain).st_rdev).open(YUBIKEY)


if __name__ == '__main__':
    unittest.main()
