# SPDX-License-Identifier: Apache-2.0
"""A short window (the on-screen keyboard up) keeps the sheet inside it and the focused field in view."""
import os
import time
import unittest

os.environ.setdefault("LUMA_SETUP_FIXTURE", "1")
os.environ.setdefault("LUMA_SETUP_WINDOWED", "400x900")
os.environ.setdefault("LUMA_SETUP_FIXTURE_STATE", '{"connected": "Home", "networks": [["Home", 3, true]]}')
try:
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk
    DISPLAY = Gtk.init_check()
    from luma_setup import app, sheet
except (ImportError, ValueError):  # no GTK 4 on this machine
    DISPLAY = False


def spin(until, seconds: float = 5.0) -> bool:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        context.iteration(False)
        time.sleep(0.005)
    return until()


@unittest.skipUnless(DISPLAY, "needs GTK 4 and a display")
class Keyboard(unittest.TestCase):
    def setUp(self):
        self.window = sheet.SetupWindow(None, app.initial_setup(), sheet.Posture.PHONE)
        self.window.set_default_size(400, 900)
        self.window.present()
        self.addCleanup(self.window.destroy)
        self.assertTrue(spin(lambda: self.window.page == "hello" and self.window.get_height() > 0))

    def settle(self, seconds: float = 0.6) -> None:
        start = time.monotonic()
        spin(lambda: time.monotonic() - start > seconds)

    def visible(self, widget) -> bool:
        """Whether the widget lies inside the body's visible part."""
        body = self.window.body
        ok, bounds = widget.compute_bounds(body)
        return ok and bounds.get_y() >= -1 and bounds.get_y() + bounds.get_height() <= body.get_height() + 1

    def test_focused_field_is_revealed_when_the_window_shrinks(self):
        window = self.window
        while window.page != "you":
            window.key.emit("clicked")
            self.settle()
        again = window.page_parts["again"].text
        again.grab_focus()
        self.settle()
        self.assertTrue(self.visible(again), "the field is out of view before the window shrank")
        # The keyboard comes up: the window shrinks below the page, the focus stays where it was.
        window.set_default_size(400, 250)
        self.settle()
        self.assertTrue(self.visible(again), "the focused field is outside the visible part")
        # Dismissed again: the sheet is its full height once more.
        window.set_default_size(400, 900)
        self.settle()
        self.assertTrue(self.visible(again))
        self.assertGreater(window.body.get_vadjustment().get_page_size(), 250)

if __name__ == "__main__":
    unittest.main()
