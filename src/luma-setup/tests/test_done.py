# SPDX-License-Identifier: Apache-2.0
"""The last page: all set, and the way to the community, on every device."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("LUMA_SETUP_FIXTURE", "1")
os.environ.setdefault("LUMA_SETUP_WINDOWED", "1440x900")

try:
    import gi
    gi.require_version("Gdk", "4.0")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    from luma_setup import session
    DISPLAY = Gtk.init_check()
    from luma_setup import app, connect, sheet, welcome
except (ImportError, ValueError):  # no GTK 4 on this machine
    session = None
    DISPLAY = False

ADDRESS = "https://simplyluma.com/discord"


def spin(until, seconds: float = 5.0) -> bool:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        context.iteration(False)
        time.sleep(0.005)
    return until()


def widgets(root):
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from widgets(child)
        child = child.get_next_sibling()


@unittest.skipIf(session is None, "GTK 4 is not available")
class Session(unittest.TestCase):
    def setUp(self):
        self.ran = []
        self.state = Path(tempfile.mkdtemp())
        for patch in (mock.patch.object(session.subprocess, "run", lambda argv, **_k: self.ran.append(argv)),
                      mock.patch.object(session, "_state_dir", lambda: self.state / "luma-setup"),
                      mock.patch.object(session, "SYSTEM_WELCOME", self.state),
                      mock.patch.object(session.GLib, "get_user_name", lambda: "sam")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_address(self):
        """One constant, our own; whether it answers is not this test's business."""
        self.assertEqual(session.COMMUNITY, ADDRESS)

    def test_always_the_last_page(self):
        for phone in (True, False):
            for groups in ([], [{"id": "x"}]):
                names = session.page_names(phone, groups)
                self.assertEqual(names[-1], "done")
                self.assertEqual(names.count("done"), 1)

    def test_opens_after_setup_only_when_asked(self):
        for asked in (False, True):
            (self.state / "sam").write_text(json.dumps({"first_session": {"community": asked}}))
            shutil.rmtree(self.state / "luma-setup", ignore_errors=True)
            session.first_session("settings")
            self.assertEqual(self.ran, [])
            session.first_session("desktop")
            self.assertEqual([argv[-1] for argv in self.ran], [ADDRESS] if asked else [])


@unittest.skipUnless(DISPLAY, "needs GTK 4 and a display")
class Done(unittest.TestCase):
    """The page in both windows it ends: first boot's sheet and the one after the sign-in."""

    size = {"desktop": (1440, 900), "tablet": (820, 1180), "phone": (412, 915)}

    def setUp(self):
        sheet.load_style()
        self.state = Path(tempfile.mkdtemp())
        self.opened = []
        self.installed = []
        for patch in (mock.patch.object(session, "_state_dir", lambda: self.state / "luma-setup"),
                      mock.patch.object(welcome, "open_community", lambda: self.opened.append(True)),
                      mock.patch.object(welcome, "start_installs", self.installed.append),
                      mock.patch.object(welcome, "set_tiling", lambda _on: None)):
            patch.start()
            self.addCleanup(patch.stop)

    def welcome(self, kind: str = "desktop", name: str = "Sam Rivera", light: bool = False):
        for patch in (mock.patch.dict(os.environ, LUMA_DEVICE_CLASS="handheld" if kind == "phone" else kind,
                                      LUMA_SETUP_THEME="light" if light else "dark"),
                      mock.patch.object(welcome.GLib, "get_real_name", lambda: "")):
            patch.start()
            self.addCleanup(patch.stop)
        window = welcome.WelcomeWindow(None, {"full_name": name, "lift": False, "pages_before": 4},
                                       phone=kind == "phone")
        return self.show(window, kind)

    def setup_window(self, kind: str = "desktop", name: str = "Sam Rivera"):
        setup = app.initial_setup()
        setup.set_name(name)
        form = sheet.Posture.PHONE if kind == "phone" else sheet.Posture.DESKTOP
        return self.show(sheet.SetupWindow(None, setup, form), kind)

    def show(self, window, kind):
        window.set_default_size(*self.size[kind])
        window.index = len(window.pages) - 1
        window.draw()
        window.present()
        self.addCleanup(window.destroy)
        self.assertTrue(spin(window.get_mapped))
        self.settle(window)
        return window

    @staticmethod
    def settle(window):
        start = time.monotonic()
        spin(lambda: time.monotonic() - start > 1.2 and window._gate.open())

    @staticmethod
    def texts(window):
        return [w.get_label() for w in widgets(window.stack.get_visible_child()) if isinstance(w, Gtk.Label)]

    @staticmethod
    def codes(window):
        return [w for w in widgets(window) if w.has_css_class("su-qr")]

    @staticmethod
    def button(window, text):
        found = [w for w in widgets(window) if isinstance(w, Gtk.Button) and w.get_label() == text]
        return found[0] if found else None

    def test_with_and_without_a_name(self):
        for make in (self.welcome, self.setup_window):
            self.assertIn("You’re all set, Sam.", self.texts(make()))
            self.assertIn("You’re all set.", self.texts(make(name="")))

    def test_a_code_where_a_phone_can_scan_it(self):
        for make in (self.welcome, self.setup_window):
            window = make()
            self.assertEqual(len(self.codes(window)), 1)
            self.assertIn("simplyluma.com/discord", self.texts(window))
            self.assertIsNone(self.button(window, "Open Discord"))

    def test_the_logo_is_there(self):
        for kind in ("desktop", "phone", "tablet"):
            for make in (self.welcome, self.setup_window):
                marks = [w for w in widgets(make(kind)) if isinstance(w, sheet.DiscordMark)]
                self.assertEqual(len(marks), 1, kind)
                self.assertGreaterEqual(marks[0].get_width(), 88)
                self.assertGreaterEqual(marks[0].get_height(), 67)
                self.assertEqual(marks[0].get_accessible_role(), Gtk.AccessibleRole.PRESENTATION)
                self.assertFalse(marks[0].path.is_empty())

    def test_a_phone_has_the_button_instead(self):
        window = self.welcome("phone")
        self.assertEqual(self.codes(window), [])
        self.assertIsNotNone(self.button(window, "Open Discord"))
        self.button(window, "Open Discord").emit("clicked")
        self.assertEqual(self.opened, [True])
        self.assertTrue((self.state / "luma-setup" / "welcome-done").exists())

    def test_a_tablet_has_both(self):
        window = self.welcome("tablet")
        self.assertEqual(len(self.codes(window)), 1)
        self.assertIsNotNone(self.button(window, "Open it on this tablet"))

    def test_first_boot_leaves_the_phones_button_to_the_first_session(self):
        for pressed in (True, False):
            window = self.setup_window("phone")
            payloads = []
            applier = mock.Mock(side_effect=lambda *_a: mock.Mock(run=payloads.append))
            with mock.patch.object(sheet.system, "Applier", applier):
                (self.button(window, "Open Discord") if pressed else window.key).emit("clicked")
            self.assertEqual([p["first_session"]["community"] for p in payloads], [pressed])

    def test_a_tv_ends_with_the_code(self):
        try:
            from luma_setup import sheet_tv
        except ImportError:
            self.skipTest("needs LumaUI's TV layer")
        setup = app.initial_setup()
        setup.set_name("Sam Rivera")
        window = sheet_tv.SetupTVWindow(None, setup)
        self.addCleanup(window.destroy)
        window.set_default_size(1920, 1080)
        window.index = len(window.pages) - 1
        window.draw()
        window.present()
        stage = window.stage
        self.assertEqual(window.pages[-2:], ["device", "done"])
        spin(stage._gate.open)
        self.assertEqual(len(self.codes(window)), 1)
        self.assertEqual(len([w for w in widgets(window) if isinstance(w, sheet.DiscordMark)]), 1)
        self.assertIs(stage.focus.focused, stage.key)
        stage.finish = mock.Mock()
        stage._press_key()
        stage.finish.assert_called_once_with()

    def test_without_libqrencode_the_address_stays(self):
        sheet._qr_texture.cache_clear()
        self.addCleanup(sheet._qr_texture.cache_clear)
        with mock.patch.object(connect, "qr_modules", lambda _text: None):
            window = self.welcome()
        self.assertEqual(self.codes(window), [])
        self.assertIn("simplyluma.com/discord", self.texts(window))

    def test_return_starts_luma(self):
        window = self.welcome()
        self.assertIs(window.get_focus(), window.key)
        self.assertEqual(window.key.get_label(), "Start using Luma")
        window._key(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))
        self.assertEqual((self.state / "luma-setup" / "welcome-done").read_text(), "finished\n")
        self.assertEqual(self.opened, [])

    def test_back_and_nothing_to_leave(self):
        window = self.welcome()
        self.assertIsNone(self.button(window, session.LEAVE))
        window.chosen = {"org.example.App"}
        self.button(window, "Back").emit("clicked")
        self.assertEqual(window.page, window.pages[-2])
        self.assertIsNotNone(self.button(window, session.LEAVE))
        self.settle(window)
        window.go(1)
        window.finish()   # the rest of a double click: the page has not been seen yet
        self.assertEqual(self.installed, [])
        self.settle(window)
        window.finish()
        self.assertEqual(self.installed, [["org.example.App"]])

    def test_dots_count_it(self):
        window = self.welcome()
        dots = [w for w in widgets(window.dots) if w.has_css_class("su-dot")]
        self.assertEqual(len(dots), 4 + len(window.pages))
        self.assertTrue(dots[-1].has_css_class("su-on"))
        window = self.setup_window()
        dots = [w for w in widgets(window.dots) if w.has_css_class("su-dot")]
        self.assertEqual(len(dots), len(window.pages))
        self.assertTrue(dots[-1].has_css_class("su-on"))

    def test_still_at_once_without_animations(self):
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-enable-animations",
                        settings.get_property("gtk-enable-animations"))
        settings.set_property("gtk-enable-animations", False)
        self.assertEqual(sheet.Settle(Gtk.Label()).value, 1.0)
        settings.set_property("gtk-enable-animations", True)
        self.assertEqual(sheet.Settle(Gtk.Label()).value, 0.0)

    @unittest.skipUnless(shutil.which("zbarimg"), "needs zbar")
    def test_the_drawn_code_says_the_address(self):
        for kind in ("desktop", "tablet"):
            for light in (False, True):
                window = self.welcome(kind, light=light)
                picture = str(self.state / f"{kind}-{light}.png")
                snap = Gtk.Snapshot()
                Gtk.WidgetPaintable.new(window).snapshot(snap, window.get_width(), window.get_height())
                window.get_renderer().render_texture(snap.to_node(), None).save_to_png(picture)
                said = subprocess.run(["zbarimg", "--quiet", "--raw", picture], capture_output=True, text=True).stdout
                self.assertEqual(said.strip(), ADDRESS, f"{kind}, {'light' if light else 'dark'}")


if __name__ == "__main__":
    unittest.main()
