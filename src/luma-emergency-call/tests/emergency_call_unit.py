# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.EmergencyCall1 without a modem: who may ask, what is dialled, one call at a time,
and when a call counts as ended. Nothing here reaches a real bus: the calls are stand-ins and the
test starts a session bus of its own. PYTHONPATH names the folder of prairie_apps."""
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

if os.environ.get("EMERGENCY_SERVICE_TEST") != "own-bus":
    nowhere = "unix:path=/nonexistent/emergency-service-test"  # no system bus at all: no modem, ever
    sys.exit(subprocess.run(["dbus-run-session", "--", sys.executable, __file__, *sys.argv[1:]],
                            env=os.environ | {"EMERGENCY_SERVICE_TEST": "own-bus",
                                              "DBUS_SYSTEM_BUS_ADDRESS": nowhere}).returncode)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gi.repository import Gio, GLib  # noqa: E402

import emergency_call as service  # noqa: E402

CALL = "/org/freedesktop/ModemManager1/Call/0"


def connection():
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    return Gio.DBusConnection.new_for_address_sync(os.environ["DBUS_SESSION_BUS_ADDRESS"], flags, None, None)


def spin(until, seconds=5.0):
    context, end = GLib.MainContext.default(), time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        context.iteration(False)
        time.sleep(.005)
    return until()


class Transport:
    """A modem that knows one call."""

    def __init__(self):
        self.state, self.hangups, self.deaf, self.error = 4, 0, False, None

    def bus(self, _path, _interface, _method, *_a):
        if self.error:
            raise self.error
        return (self.state,)

    def hangup(self, _path):
        self.hangups += 1
        if not self.deaf:
            self.state = 7


class Call:
    """EmergencyCall's face: what the service needs of it."""
    made, answer = [], None

    def __init__(self, number, *, on_status):
        self.number, self.on_status, self._ended = number, on_status, threading.Event()
        Call.made.append(self)

    def cancel(self):
        self._ended.set()

    cancelled = property(lambda self: self._ended.is_set())

    def finish_attempt(self):
        pass

    def run(self):
        self.on_status("calling")
        if isinstance(Call.answer, Exception):
            raise Call.answer
        while Call.answer is None:
            if self._ended.wait(.02):
                return None
        return (None if self.cancelled else (Call.answer, CALL))


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell, cls.other = connection(), connection()
        cls.shell.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                            GLib.Variant("(su)", ("org.gnome.Shell", 4)), None, 0, 3000, None)

    def setUp(self):
        Call.made, Call.answer, self.found, self.seen = [], None, None, []
        service.running_call = lambda: self.found
        service._stay_awake = lambda: None
        self.bus, self.left = connection(), False
        self.start()

    def start(self):
        self.service = service.EmergencyService(self.bus, lambda: setattr(self, "left", True), new_call=Call)
        show = self.service._show
        self.service._show = lambda state, text="": (self.seen.append((state, text)), show(state, text))[1]

    def tearDown(self):
        for call in Call.made:  # its thread must not live on into the next test
            call.cancel()
        self.service._hang_up.set()
        if self.service._timer:
            GLib.source_remove(self.service._timer)
        self.bus.close_sync(None)

    def ask(self, method, *arguments, by=None):
        """(answer, error name)"""
        done = []
        signature = {"Dial": "(s)", "Speaker": "(b)"}.get(method)
        (by or self.shell).call(self.bus.get_unique_name(), service.PATH, service.NAME, method,
                                GLib.Variant(signature, arguments) if signature else None, None, 0, 5000, None,
                                lambda bus, result: done.append(self.finish(bus, result)))
        self.assertTrue(spin(lambda: done))
        return done[0]

    @staticmethod
    def finish(bus, result):
        try:
            answer = bus.call_finish(result)
            return answer.unpack() if answer else (), ""
        except GLib.Error as error:
            return None, Gio.DBusError.get_remote_error(error) or str(error)

    def state(self):
        return self.service.state["state"]

    def test_only_the_shell_may_ask(self):
        for method, arguments in (("Open", ()), ("Dial", ("112",)), ("HangUp", ()), ("Speaker", (True,))):
            self.assertEqual(self.ask(method, *arguments, by=self.other)[1], service.NAME + ".Error.NotAllowed")
        self.assertEqual((Call.made, self.state()), ([], "idle"))

    def test_every_other_number_is_refused(self):
        for number in ("600100200", "+48600100200", "1120", "0", "", "*#06#", "112 600", "tel:600100200"):
            self.assertEqual(self.ask("Dial", number)[1], service.NAME + ".Error.NotEmergency", number)
        self.assertEqual((Call.made, self.state()), ([], "idle"))

    def test_one_call_however_often_the_key_is_pressed(self):
        for _ in range(5):
            self.assertEqual(self.ask("Dial", "112")[1], "")
        self.assertEqual([call.number for call in Call.made], ["112"])
        Call.answer = Transport()
        self.assertTrue(spin(lambda: self.state() == "active"))
        self.ask("Dial", "911")
        self.assertEqual(len(Call.made), 1)

    def test_hanging_up_before_the_answer(self):
        self.ask("Dial", "112")
        self.ask("HangUp")
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertEqual(self.ask("Open")[0][0]["state"], "idle")

    def test_hanging_up_an_answered_call(self):
        Call.answer = line = Transport()
        self.ask("Dial", "112")
        self.assertTrue(spin(lambda: self.state() == "active"))
        self.ask("HangUp")
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertEqual(line.hangups, 1)

    def test_ended_only_when_the_modem_says_so(self):
        Call.answer = line = Transport()
        self.ask("Dial", "112")
        self.assertTrue(spin(lambda: self.state() == "active"))
        line.deaf = True
        self.ask("HangUp")
        self.assertFalse(spin(lambda: self.state() != "ending", 3))
        line.error = GLib.Error("Timeout was reached")
        self.assertFalse(spin(lambda: self.state() != "ending", 1))
        line.error, line.deaf = None, False
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertGreaterEqual(line.hangups, 2)

    def test_the_other_side_hangs_up(self):
        Call.answer = line = Transport()
        self.ask("Dial", "112")
        self.assertTrue(spin(lambda: self.state() == "active"))
        line.state = 7
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertEqual(line.hangups, 0)

    def test_a_call_that_can_not_be_placed(self):
        Call.answer = RuntimeError("internals nobody should read")
        self.ask("Dial", "112")
        self.assertTrue(spin(lambda: self.state() == "failed"))
        self.assertEqual(self.service.state["text"], service.text("failed"))
        Call.answer = None
        self.ask("Dial", "112")  # and once more
        self.assertEqual((len(Call.made), self.state()), (2, "calling"))

    def test_a_call_under_way_is_taken_over_not_dialled_again(self):
        line = Transport()
        self.tearDown()
        self.found, self.bus = ("112", service.Line(line, CALL)), connection()
        self.start()
        self.assertTrue(spin(lambda: self.state() == "active"))
        self.assertEqual(self.service.state["number"], "112")
        self.ask("Dial", "112")
        self.assertEqual(Call.made, [])
        self.ask("HangUp")
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertEqual(line.hangups, 1)

    def test_a_stuck_modem_service_does_not_hold_up_the_call(self):
        service.running_call = lambda: time.sleep(30)
        started = time.monotonic()
        self.assertIsNone(service._soon(service.running_call, .2))
        self.assertLess(time.monotonic() - started, 1)

    def test_it_leaves_when_idle_and_never_in_a_call(self):
        self.ask("Dial", "112")
        self.assertTrue(self.service._leave())
        self.ask("HangUp")
        self.assertTrue(spin(lambda: self.state() == "ended"))
        self.assertFalse(self.left)
        self.assertFalse(self.service._leave())
        self.assertTrue(self.left)


if __name__ == "__main__":
    unittest.main()
