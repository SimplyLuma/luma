# SPDX-License-Identifier: Apache-2.0
"""Larger text: every page grows with the text setting, at once, and nothing of it is cut off."""
import os
import re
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
    from gi.repository import Gio, GLib, Gtk
    DISPLAY = Gtk.init_check()
    from luma_setup import app, i18n, sheet, system, textsize, welcome
except (ImportError, ValueError):  # no GTK 4 on this machine
    DISPLAY = False

CSS = Path(__file__).parents[1] / "luma_setup" / "setup.css"
PICTURES = {".su-wordmark", ".su-av.su-big", ".su-av.su-mid", ".su-av.su-small"}   # drawn, not read
LONG = " und noch einmal so lang"   # what a language longer than English adds

FIXTURE = {
    "networks": [["Home", 3, True], ["A network with quite a long name", 2, True]], "locale": "en_US.UTF-8",
    "timezone": "Europe/Warsaw", "name": "Alexandra Rivera",
    "collections": [{"id": "office", "name": "Office", "summary": "", "apps": [
        {"id": n, "name": n, "icon": "x-office-document"} for n in ("Write", "Grid", "Darkroom")]}],
}


def widgets(root):
    yield root
    if isinstance(root, Gtk.Text):
        return
    child = root.get_first_child()
    while child is not None:
        yield from widgets(child)
        child = child.get_next_sibling()


class Style(unittest.TestCase):
    def test_no_text_is_sized_in_px(self):
        """GTK never scales px with the text setting; --px and --half it does."""
        fixed = []
        for rule in re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S).split("}"):
            selector, _brace, body = rule.partition("{")
            if re.search(r"(?:^|[\s;])(?:font-size|line-height|letter-spacing|font):[^;]*\dpx", body):
                fixed.append(selector.strip())
        self.assertEqual(set(fixed), PICTURES)


@unittest.skipUnless(DISPLAY, "needs GTK 4 and a display")
class Pages(unittest.TestCase):
    """The pages of both windows, first boot's and the one after the sign-in."""

    def setUp(self):
        sheet.load_style()
        self.settings = Gtk.Settings.get_default()
        self.addCleanup(self.settings.set_property, "gtk-enable-animations",
                        self.settings.get_property("gtk-enable-animations"))
        self.settings.set_property("gtk-enable-animations", False)
        self.addCleanup(self.scale, 1.0)
        self.scale(1.0)
        patch = mock.patch.object(system, "_FIXTURE", {k: v for k, v in FIXTURE.items()})
        patch.start()
        self.addCleanup(patch.stop)

    def scale(self, factor: float) -> None:
        self.settings.set_property("gtk-xft-dpi", round(96 * 1024 * factor))

    @staticmethod
    def spin(seconds: float = 0.25) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.002)

    def windows(self, size, phone):
        setup = app.initial_setup()
        form = sheet.Posture.PHONE if phone else sheet.Posture.DESKTOP
        yield sheet.SetupWindow(None, setup, form)
        yield welcome.WelcomeWindow(None, {"full_name": "Alexandra Rivera", "lift": False}, phone=phone)

    def pages(self, size, phone):
        for window in self.windows(size, phone):
            window.set_default_size(*size)
            window.present()
            for index, page in enumerate(window.pages):
                window.index = index
                window.draw()
                self.spin()
                while window.stack.get_visible_child() is not window.stack.get_first_child():
                    self.spin(0.05)   # the page before it is still fading
                self.spin(0.05)
                yield window, f"{type(window).__name__} {page} {size[0]}x{size[1]}"
            window.destroy()

    @staticmethod
    def labels(window):
        return [w for w in widgets(window.sheet) if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_label()]

    @classmethod
    def sizes(cls, window):
        return {(w.get_label(), *w.get_css_classes()): w.get_pango_context().get_font_description().get_size()
                for w in cls.labels(window) if "su-av" not in (w.get_parent().get_css_classes() + w.get_css_classes())
                and "su-wordmark" not in w.get_css_classes()}

    def test_every_text_grows_at_once(self):
        for phone, size in ((False, (1440, 900)), (True, (412, 915))):
            for window, where in self.pages(size, phone):
                before = self.sizes(window)
                self.assertGreater(len(before), 4, where)
                self.scale(2.0)
                self.spin()
                after = self.sizes(window)
                for what, normal in before.items():
                    if what in after:   # a field's prefix moves over it on a phone
                        times = 1.5 if phone and "su-title" in what else 2.0
                        self.assertAlmostEqual(after[what] / normal, times, places=2, msg=f"{where}: {what}")
                self.scale(1.0)
                self.spin()
                self.assertEqual(self.sizes(window), before, where)

    def test_nothing_is_cut_off(self):
        longer = mock.patch.object(i18n, "_translation", mock.Mock(
            gettext=lambda text: text if text in ("Back", "Skip", "Join", "Continue") else text + LONG,
            ngettext=lambda one, many, n: (one if n == 1 else many) + LONG))
        longer.start()
        self.addCleanup(longer.stop)
        for phone, sizes in ((True, ((360, 740), (412, 915), (360, 420))), (False, ((1280, 720), (820, 1180)))):
            for size in sizes:
                for factor in (1.25, 2.0):
                    self.scale(factor)
                    for window, where in self.pages(size, phone):
                        self.check(window, size, f"{where} at {factor}")

    def check(self, window, size, where):
        def inside(widget, frame):
            ok, box = widget.compute_bounds(frame)
            self.assertTrue(ok, where)
            left, top = box.get_x(), box.get_y()
            name = f"{where}: {type(widget).__name__}.{'.'.join(widget.get_css_classes())}"
            self.assertGreaterEqual(left, -0.5, name)
            self.assertLessEqual(left + box.get_width(), frame.get_width() + 0.5, name)
            return top, top + box.get_height()
        self.assertEqual((window.get_width(), window.get_height()), size, where)
        for part in (window.sheet, window.key):
            top, bottom = inside(part, window)
            self.assertGreaterEqual(top, -0.5, where)
            self.assertLessEqual(bottom, size[1] + 0.5, where)
        self.assertGreater(window.body.get_height(), 40, f"{where}: no room to read")
        for label in self.labels(window):
            self.assertFalse(label.get_layout().is_ellipsized(), f"{where}: {label.get_label()}")
            self.assertLessEqual(label.get_layout().get_pixel_size()[0], label.get_width() + 2, f"{where}: {label.get_label()}")
            inside(label, window.sheet)
        # What does not fit can be scrolled to.
        page, adjustment = window.stack.get_visible_child(), window.body.get_vadjustment()
        width = page.compute_bounds(window.stack)[1].get_width()
        self.assertGreaterEqual(adjustment.get_upper() + 1, page.measure(Gtk.Orientation.VERTICAL, round(width))[0], where)

    def test_what_was_typed_stays(self):
        window = next(self.windows((360, 740), True))
        self.addCleanup(window.destroy)
        window.set_default_size(360, 740)
        window.present()
        window.open_network = "Home"
        window.index = window.pages.index("wifi")
        window.draw()
        self.spin()
        field = window.page_parts["wpw"]
        field.text.set_text("typed already")
        field.grab_focus()
        self.scale(1.25)
        self.spin()
        self.assertIs(window.page_parts["wpw"], field)
        self.assertEqual(field.value, "typed already")
        self.assertTrue(field.text.has_focus() or window.get_focus() is field.text)
        self.assertTrue(field.caption.get_mapped())   # still says which field this is

    def test_the_focused_field_is_in_view_over_the_keyboard(self):
        window = next(self.windows((360, 740), True))
        self.addCleanup(window.destroy)
        window.set_default_size(360, 740)
        window.present()
        self.scale(2.0)
        window.index = window.pages.index("you")
        window.draw()
        self.spin()
        for part in ("name", "again"):
            field = window.page_parts[part]
            field.grab_focus()
            for size in ((360, 420), (360, 740)):
                window.set_default_size(*size)
                self.spin(0.6)
                ok, box = field.text.compute_bounds(window.body)
                self.assertTrue(ok)
                self.assertGreaterEqual(box.get_y(), -1, part)
                self.assertLessEqual(box.get_y() + box.get_height(), window.body.get_height() + 1, part)

    def test_the_normal_size_is_built_as_it_was(self):
        """Back at the normal size nothing of the larger layout is left."""
        def look(window):
            return [(type(w).__name__, w.get_visible(), w.get_css_classes(),
                     w.get_orientation() if isinstance(w, Gtk.Box) else None,
                     (w.get_ellipsize(), w.get_wrap(), w.get_xalign()) if isinstance(w, Gtk.Label) else None,
                     w.get_pixel_size() if isinstance(w, Gtk.Image) else None, w.get_width(), w.get_height())
                    for w in widgets(window.sheet) if not isinstance(w.get_parent(), Gtk.ScrolledWindow)
                    and w.get_ancestor(Gtk.Scrollbar) is None]
        for window, where in self.pages((360, 740), True):
            before = look(window)
            self.scale(1.5)
            self.spin()
            self.assertNotEqual(look(window), before, where)
            self.scale(1.0)
            self.spin()
            self.assertEqual(look(window), before, where)


@unittest.skipUnless(DISPLAY, "needs GTK 4 and a display")
class Switch(unittest.TestCase):
    def test_the_switch_is_the_text_setting(self):
        """Larger text in the head writes the setting GTK takes its text size from, and the account gets it."""
        from luma_setup import session
        written = []
        with mock.patch.object(system, "accessibility", lambda _name: False), \
                mock.patch.object(system, "set_accessibility", lambda *what: written.append(what)):
            window = sheet.SetupWindow(None, app.initial_setup(), sheet.Posture.DESKTOP)
            self.addCleanup(window.destroy)
            switches = [w for w in widgets(window.a11y.get_popover()) if isinstance(w, Gtk.Switch)]
            switches[1].set_active(True)
            self.assertEqual(written, [("large-text", True)])
            self.assertEqual(window.setup.payload()["accessibility"], {"large-text": True})
            session.carry_accessibility({"accessibility": {"large-text": True}})
            self.assertEqual(written[1:], [("large-text", True)])
        self.assertEqual(system.ACCESSIBILITY["large-text"], ("org.gnome.desktop.interface", "text-scaling-factor"))

    def test_the_setting_reaches_gtk(self):
        """With no Settings portal in the session GTK would never hear of it."""
        schema = system.ACCESSIBILITY["large-text"][0]
        if Gio.SettingsSchemaSource.get_default().lookup(schema, True) is None:
            self.skipTest("needs the desktop's schemas")
        setting = Gio.Settings.new_with_backend(schema, Gio.memory_settings_backend_new())
        self.addCleanup(Gtk.Settings.get_default().set_property, "gtk-xft-dpi", 96 * 1024)
        with mock.patch.object(system, "_settings", lambda _schema: setting):
            kept = textsize.follow_setting()
            self.assertEqual(textsize.scale(), 1.0)
            system.set_accessibility("large-text", True)
            self.assertEqual(textsize.scale(), 1.25)
            self.assertTrue(system.accessibility("large-text"))
            system.set_accessibility("large-text", False)
            self.assertEqual(textsize.scale(), 1.0)
        self.assertIsNotNone(kept)


if __name__ == "__main__":
    unittest.main()
