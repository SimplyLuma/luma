#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Phone's window never dials an emergency number by itself: only the call key does. The real window
against the simulated phone of phone_emergency_unit; that module refuses to run beside a modem."""
import gc
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from phone_emergency_unit import phone  # noqa: E402  (first: private bus, no modem)

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402
from prairie_apps import phone_emergency  # noqa: E402
from prairie_apps.phone import PhoneApplication, PhoneWindow  # noqa: E402

# As g_application_run() does: the main loop is this thread's, also between two turns of pump().
# Without it a library's worker thread finds the main context free and runs the window's work itself.
assert GLib.MainContext.default().acquire()


def pump(seconds, check=lambda: False):
    limit = time.monotonic() + seconds
    while not check() and time.monotonic() < limit:
        GLib.MainContext.default().iteration(False)
        time.sleep(.005)
    return check()


def find(widget, name):
    if widget.get_name() == name:
        return widget
    child = widget.get_first_child()
    while child:
        result = find(child, name)
        if result:
            return result
        child = child.get_next_sibling()
    return None


class Program(unittest.TestCase):
    """The program itself, started cold as links, contacts and other apps start it."""

    def test_cold_and_second_start_fill_the_pad_only(self):
        program = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "prairie-phone")
        for arguments in (["--call", "tel:911"], ["tel:112"], ["--call", "tel:+1911"], []):
            with self.subTest(arguments):
                phone.reset(state=8, registration=1)
                # -s and -P of the installed program would hide the tree under test.
                command = [sys.executable, program]
                first = subprocess.Popen(command + arguments, stderr=subprocess.PIPE, text=True)
                pump(6)
                self.assertIsNone(first.poll(), "Phone did not stay open")
                second = subprocess.run(command + ["--call", "tel:911"], timeout=20, capture_output=True, text=True)
                pump(2)
                first.terminate()
                errors = first.communicate(timeout=10)[1] + second.stderr
                self.assertNotIn("Traceback", errors)
                self.assertEqual(phone.dialled, [])


class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = PhoneApplication()
        cls.app.set_application_id("org.projectluma.Phone.EmergencyTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        phone.reset(state=7, registration=3)
        self.window = PhoneWindow(self.app)
        self.window.set_default_size(402, 874)
        self.window.present()

    def tearDown(self):
        phone.stuck, phone.unreadable = 0, False
        if self.window.voice:
            self.window.voice.control("hangup")
        pump(1)
        self.window.close()
        pump(.5)

    def ready(self):
        self.assertTrue(pump(10, lambda: self.window.capability_ready))

    def quiet(self):
        pump(3)
        self.assertEqual(phone.dialled, [])
        self.assertIsNone(self.window.call)

    def test_typing_dials_nothing_and_the_key_does(self):
        self.ready()
        self.window.set_dial_address("")
        for digit in "9112":
            find(self.window, "pn-key-" + digit).emit("clicked")
            pump(.6)
        self.quiet()
        self.window._delete_digit()
        pump(.3)
        self.assertEqual(self.window.number, "911")
        self.assertTrue(find(self.window, "pn-call-voice").get_sensitive())
        self.quiet()
        find(self.window, "pn-call-voice").emit("clicked")
        self.assertTrue(pump(5, lambda: phone.dialled))
        self.assertEqual(phone.dialled, [("modem", "911")])

    def test_a_link_or_another_app_only_fills_the_pad(self):
        for early in (True, False):
            with self.subTest(before_the_line_was_read=early):
                if not early:
                    self.ready()
                self.window.start_dial_address("tel:911")
                self.ready()
                self.quiet()
                self.assertEqual((self.window.tab, self.window.number), ("pad", "911"))

    def press(self, name="pn-call-voice"):
        find(self.window, name).emit("clicked")

    def shown(self, text):
        def search(widget):
            if isinstance(widget, Gtk.Label) and widget.get_label() == text and widget.get_mapped():
                return True
            child = widget.get_first_child()
            while child:
                if search(child):
                    return True
                child = child.get_next_sibling()
            return False
        return search(self.window)

    def cold(self, number, presses=1, **line):
        """The window in its first moment: nothing was read, there is no call control yet."""
        self.window.close()
        phone.reset(outcomes=["ring"], **line)
        self.window = PhoneWindow(self.app)
        self.window.set_default_size(402, 874)
        self.window.present()
        self.assertIsNone(self.window.voice)
        self.window.set_dial_address(number)
        key = find(self.window, "pn-call-voice")
        self.assertTrue(key.get_sensitive())
        for _ in range(presses):
            key.emit("clicked")
        self.assertIsNotNone(self.window.call, "nothing to see at once")
        self.assertIn(self.window._progress(), {"Calling…", "Turning on the mobile radio…"})

    def test_the_call_key_before_the_window_is_ready(self):
        for number, line in (("911", dict(state=7, registration=3)), ("112", {})):
            for presses in (1, 3):
                with self.subTest(number=number, presses=presses):
                    self.cold(number, presses, **line)
                    self.assertTrue(pump(8, lambda: phone.dialled))
                    pump(2)
                    self.assertEqual(phone.dialled, [("modem", number)])

    def test_leaving_before_the_window_is_ready_calls_nobody(self):
        held = threading.Event()
        self.enterContext(mock.patch.object(phone_emergency, "_airplane_off", lambda: held.wait(20)))
        for leave in ("hang up", "close"):
            with self.subTest(leave):
                held.clear()
                self.cold("911")
                if leave == "close":
                    self.window.close()
                else:
                    self.window._end_call()
                held.set()
                if leave == "hang up":
                    self.assertTrue(pump(12, lambda: self.window.call is None))
                pump(3)
                self.assertEqual(phone.dialled, [])

    def test_a_call_that_may_be_connected_waits_for_the_person(self):
        self.ready()
        phone.outcomes = ["ring"]
        self.window.set_dial_address("911")
        self.press()
        self.assertTrue(pump(5, lambda: self.shown("Ringing…")))
        phone.unreadable = True
        self.assertTrue(pump(8, lambda: self.shown("The call may still be connected.")))
        self.assertIsNotNone(find(self.window, "pn-end"))
        pump(5)
        self.assertEqual(len(phone.dialled), 1)
        phone.unreadable = False
        phone.stuck = 2
        again = find(self.window, "pn-call-again")
        for _ in range(3):
            again.emit("clicked")
        self.assertTrue(pump(12, lambda: self.window.call.connected))
        self.assertIsNone(find(self.window, "pn-call-again"))
        self.assertEqual(len(phone.dialled), 2)
        self.assertLessEqual(phone.together, 1)

    def test_ended_only_once_the_modem_says_so(self):
        self.ready()
        phone.stuck = 999
        self.window.set_dial_address("911")
        self.press()
        self.assertTrue(pump(5, lambda: self.window.call and self.window.call.connected))
        pump(.5)
        self.press("pn-end")
        self.assertTrue(pump(8, lambda: self.shown("The call may still be connected.")))
        self.assertIsNotNone(self.window.call)
        phone.stuck = 0
        self.assertTrue(pump(5, lambda: self.window.call is None))

    def test_a_double_tap_on_either_key_is_one_tap(self):
        self.ready()
        phone.outcomes = ["ring"]
        self.window.set_dial_address("911")
        self.press()
        self.press("pn-end")  # where the call key was a moment ago
        self.assertTrue(pump(5, lambda: self.shown("Ringing…")))
        pump(.5)
        self.press("pn-end")
        self.assertTrue(pump(5, lambda: self.window.call is None))
        self.press()
        pump(3)
        self.assertEqual(len(phone.dialled), 1)

    def test_widgets_are_collected_on_the_main_thread(self):
        """Python collects in any thread that allocates; GTK's widgets may only go in this one."""
        self.ready()
        threads = set()
        def note(phase, _info):
            threads.add(threading.current_thread())
        gc.callbacks.append(note)
        self.addCleanup(gc.callbacks.remove, note)
        def allocate():
            for _ in range(200):
                kept = [[] for _ in range(3000)]
                del kept
        worker = threading.Thread(target=allocate)
        worker.start()
        kept = []
        for _ in range(20):
            kept.append([[] for _ in range(1000)])  # what a program allocates in the meantime
            self.window.dial_pad = None  # draw it anew: the old one is garbage
            self.window._pad()
            pump(.3)
        worker.join()
        self.assertEqual(threads, {threading.main_thread()})

    def test_a_new_line_state_dials_nothing(self):
        self.ready()
        self.window.set_dial_address("112")
        for _ in range(3):
            self.window._capability(self.window.capability)
        phone.state, phone.registration = 8, 1
        self.quiet()


if __name__ == "__main__":
    unittest.main()
