# SPDX-License-Identifier: Apache-2.0
"""callers.is_borrowd on a real bus: the group of the program that connected decides, also after it gave the group up
and hid itself. As root only (a build root, a container): somebody has to be given a group."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from types import SimpleNamespace

from luma_connect_sync import callers

try:
    from gi.repository import Gio, GLib
except ImportError:
    Gio = None

GROUP = 54321
CALLER = """
import ctypes, os, sys
from gi.repository import Gio
bus = Gio.DBusConnection.new_for_address_sync(sys.argv[1], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
os.setresgid(int(sys.argv[2]), int(sys.argv[2]), int(sys.argv[2]))
ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
print(bus.get_unique_name(), flush=True)
sys.stdin.read()
"""


@unittest.skipUnless(Gio and shutil.which("dbus-daemon") and os.getuid() == 0, "needs root and a bus")
class BorrowdTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.address = f"unix:path={folder.name}/bus"
        daemon = subprocess.Popen(["dbus-daemon", "--session", f"--address={self.address}", "--nofork", "--print-address"], stdout=subprocess.PIPE)
        self.addCleanup(lambda: (daemon.kill(), daemon.wait(), daemon.stdout.close()))
        daemon.stdout.readline()
        self.bus = Gio.DBusConnection.new_for_address_sync(self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        patch = unittest.mock.patch("grp.getgrnam", lambda _name: SimpleNamespace(gr_gid=GROUP))
        patch.start()
        self.addCleanup(patch.stop)

    def caller(self, gid: int) -> str:
        child = subprocess.Popen(["python3", "-c", CALLER, self.address, str(os.getgid())], stdin=subprocess.PIPE, stdout=subprocess.PIPE, group=gid, text=True)
        self.addCleanup(lambda: (child.stdin.close(), child.wait(), child.stdout.close()))
        return child.stdout.readline().strip()

    def test_the_group_it_connected_with_counts(self) -> None:
        self.assertTrue(callers.is_borrowd(self.bus, self.caller(GROUP)))
        self.assertFalse(callers.is_borrowd(self.bus, self.caller(os.getgid())))
        self.assertFalse(callers.is_borrowd(self.bus, ":1.999"))

    def test_not_installed_is_nobody(self) -> None:
        with unittest.mock.patch("grp.getgrnam", side_effect=KeyError):
            self.assertFalse(callers.is_borrowd(self.bus, self.caller(GROUP)))


class GateTests(unittest.TestCase):
    """Service._call: which methods are luma-borrowd's alone."""

    def call(self, method: str, *, borrowd: bool, refused: str = "") -> str:
        from luma_connect_sync import service
        s = service.Service.__new__(service.Service)
        s.extra_callers, s.refusals_logged = (), set()
        s.pool = s.offers_pool = SimpleNamespace(submit=lambda *_a: None)
        invocation = unittest.mock.Mock()
        with unittest.mock.patch.object(callers, "refusal", return_value=(refused, "unreadable process" if refused else "", 5)), \
                unittest.mock.patch.object(callers, "is_borrowd", return_value=borrowd):
            s._call(None, ":1.5", "", "", method, None, invocation)
        return "refused" if invocation.return_dbus_error.called else "let in"

    def test_offers_are_luma_borrowds_alone(self) -> None:
        for method in ("PublishBorrowOffer", "WithdrawBorrowOffer", "BorrowPeers"):
            self.assertEqual(self.call(method, borrowd=False), "refused", "a program of the person: " + method)
            self.assertEqual(self.call(method, borrowd=True, refused="sandbox"), "let in")

    def test_a_hidden_program_gets_nothing_else(self) -> None:
        for method in ("GetState", "ListDevices"):
            self.assertEqual(self.call(method, borrowd=True, refused="sandbox"), "let in")
            self.assertEqual(self.call(method, borrowd=False, refused="sandbox"), "refused")
            self.assertEqual(self.call(method, borrowd=False), "let in")
        for method in ("PublishHopOffer", "ExportKeychain", "SyncNow"):
            self.assertEqual(self.call(method, borrowd=True, refused="sandbox"), "refused", method)


@unittest.skipUnless(Gio, "needs GLib")
class WakeTests(unittest.TestCase):
    """Service._wake_borrowd: started by another computer's offer, and by nothing else."""

    def started(self, *, installed: bool = True, runs: bool = False, peers=("tv",)) -> bool:
        from luma_connect_sync import service
        s = service.Service.__new__(service.Service)
        calls = []

        def call(_name, _path, _interface, method, *_rest):
            calls.append(method)
            names = [service.BORROW_NAME] if installed else ["org.example.Other"]
            return SimpleNamespace(unpack=lambda: (names,))
        s.connection = SimpleNamespace(call_sync=call)
        s.apps = [SimpleNamespace()]
        fake = SimpleNamespace(borrow=SimpleNamespace(peers=lambda **_: self.asked.append(1) or list(peers)))
        self.asked = []
        with unittest.mock.patch.object(service.Service, "sync", fake, create=True), \
                unittest.mock.patch.object(callers, "name_owner", return_value=":1.7" if runs else ""):
            s._wake_borrowd()
        return "StartServiceByName" in calls

    def test_another_computers_offer_starts_it(self) -> None:
        self.assertTrue(self.started())

    def test_nothing_else_does(self) -> None:
        self.assertFalse(self.started(peers=()))
        for how in ({"installed": False}, {"runs": True}):
            self.assertFalse(self.started(**how))
            self.assertEqual(self.asked, [], "the Hub isn't asked for that")


if __name__ == "__main__":
    unittest.main()
