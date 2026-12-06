# SPDX-License-Identifier: Apache-2.0
"""The maintained D-Bus proxy check across /usr overlay generations."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
from luma_installer.app_data_broker import _trusted_dbus_proxy
from luma_installer.app_data_migration import MigrationError


class TrustedProxy(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.copy = self.tmp / 'proxy'
        shutil.copyfile(f'/proc/{os.getpid()}/exe', self.copy)
        self.copy.chmod(0o755)

    def check(self, path):
        _trusted_dbus_proxy(os.getpid(), proxies=(str(path),), owner=os.getuid())

    def test_same_program_through_another_device_is_accepted(self):
        self.check(self.copy)

    def test_same_file_is_accepted(self):
        real = os.path.realpath(f'/proc/{os.getpid()}/exe')
        _trusted_dbus_proxy(os.getpid(), proxies=(real,), owner=os.stat(real).st_uid)

    def test_other_bytes_are_refused(self):
        with self.copy.open('r+b') as stream:
            stream.seek(-1, os.SEEK_END)
            last = stream.read(1)
            stream.seek(-1, os.SEEK_END)
            stream.write(bytes([last[0] ^ 1]))
        with self.assertRaises(MigrationError):
            self.check(self.copy)

    def test_writable_or_linked_proxy_is_refused(self):
        self.copy.chmod(0o775)
        with self.assertRaises(MigrationError):
            self.check(self.copy)
        self.copy.chmod(0o755)
        link = self.tmp / 'link'
        link.symlink_to(self.copy)
        with self.assertRaises(MigrationError):
            self.check(link)

    def test_other_owner_is_refused(self):
        with self.assertRaises(MigrationError):
            _trusted_dbus_proxy(os.getpid(), proxies=(str(self.copy),), owner=os.getuid() + 1)


if __name__ == '__main__':
    unittest.main()
