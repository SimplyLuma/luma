# SPDX-License-Identifier: MPL-2.0
"""What the state machine says, without a keyring daemon in sight."""

import os
import socket
import struct
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_keyring import state  # noqa: E402
from luma_keyring.secrets import Collection, Keyring  # noqa: E402


class FakeKeyring:
    def __init__(self, running=True, collection=None, repair=True):
        self._running = running
        self._collection = collection
        self._repair = repair

    def running(self):
        return self._running

    def collection(self, path=None):
        return self._collection

    def supports_repair(self):
        return self._repair


class StateTests(unittest.TestCase):
    def setUp(self):
        self._real_path = state.keyring_path
        self.addCleanup(setattr, state, "keyring_path", self._real_path)

    def _with_file(self, exists: bool):
        state.keyring_path = lambda: types.SimpleNamespace(exists=lambda: exists)

    def test_no_daemon_is_not_a_mismatch(self):
        reading = state.read(FakeKeyring(running=False))
        self.assertIs(reading.state, state.State.NO_DAEMON)
        self.assertFalse(reading.state.is_broken)

    def test_unlocked_says_so(self):
        self._with_file(True)
        reading = state.read(FakeKeyring(
            collection=Collection("/login", locked=False, label="Login")))
        self.assertIs(reading.state, state.State.UNLOCKED)
        self.assertIn("unlock when you log in", reading.sentence)

    def test_locked_keyring_is_the_broken_state(self):
        self._with_file(True)
        reading = state.read(FakeKeyring(
            collection=Collection("/login", locked=True, label="Login")))
        self.assertIs(reading.state, state.State.LOCKED)
        self.assertTrue(reading.state.is_broken)
        self.assertTrue(reading.repairable)
        self.assertIn("older password", reading.sentence)

    def test_locked_without_a_keyring_file_is_not_reported(self):
        self._with_file(False)
        reading = state.read(FakeKeyring(
            collection=Collection("/login", locked=True, label="Login")))
        self.assertIs(reading.state, state.State.NO_KEYRING)
        self.assertFalse(reading.state.is_broken)

    def test_a_keyring_that_cannot_be_re_keyed_says_that_too(self):
        self._with_file(True)
        reading = state.read(FakeKeyring(
            collection=Collection("/login", locked=True, label="Login"), repair=False))
        self.assertTrue(reading.state.is_broken)
        self.assertFalse(reading.repairable)
        self.assertIn("cannot be re-keyed", reading.sentence)


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux")
class FailedLoginTests(unittest.TestCase):
    """gnome-keyring is told, as pam_gnome_keyring tells it, that the login keyring is open."""

    def told(self, answer, password="k\u00e9y"):
        with tempfile.TemporaryDirectory() as folder:
            os.mkdir(os.path.join(folder, "keyring"))
            heard = []
            with socket.socket(socket.AF_UNIX) as daemon, \
                    unittest.mock.patch.dict(os.environ, XDG_RUNTIME_DIR=folder):
                daemon.bind(os.path.join(folder, "keyring", "control"))
                daemon.listen(1)

                def serve():
                    connection, _ = daemon.accept()
                    with connection:
                        heard.append(connection.recv(4096))
                        connection.sendall(answer)
                thread = threading.Thread(target=serve)
                thread.start()
                self.known = Keyring.forget_failed_login(object.__new__(Keyring), password)
                thread.join(5)
            return heard[0]

    def test_the_message_is_gkd_controls_unlock(self):
        secret = "k\u00e9y".encode()
        self.assertEqual(self.told(struct.pack(">II", 8, 0)),
                         b"\0" + struct.pack(">III", 12 + len(secret), 1, len(secret)) + secret)

    def test_a_refusal_or_no_daemon_is_not_an_error(self):
        self.told(struct.pack(">II", 8, 1))
        self.assertTrue(self.known)
        self.told(b"")
        self.assertFalse(self.known)
        with unittest.mock.patch.dict(os.environ, XDG_RUNTIME_DIR="/nonexistent"):
            self.assertFalse(Keyring.forget_failed_login(object.__new__(Keyring), "x"))

    def test_a_slip_is_forgotten_only_where_there_is_a_keyring_and_it_was_heard(self):
        for there, sent, known in ((None, 0, True),
                                   (Collection("/login", locked=True, label="Login"), 1, True),
                                   (Collection("/login", locked=False, label="Login"), 1, True),
                                   (Collection("/login", locked=True, label="", answered=False), 0, False)):
            keyring = object.__new__(Keyring)
            with unittest.mock.patch.object(Keyring, "collection", lambda _self, there=there: there), \
                    unittest.mock.patch.object(Keyring, "forget_failed_login", return_value=True) as forget:
                self.assertIs(keyring.forget_mistyped(), known)
            self.assertEqual([call.args for call in forget.call_args_list], [("",)] * sent)


if __name__ == "__main__":
    unittest.main()
