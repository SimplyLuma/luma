"""Typing goes on when a window crosses 900, 720 or 560: every letter is in the text."""
import time
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
from luma_appkit import ListFirst
from luma_appkit.commands import CommandRegistry
from luma_appkit.structure_adapt import tier_for
from luma_appkit.structure_layers import LayerHost
from luma_appkit.widgets import AppWindow

CROSSINGS = ((950, 760), (760, 950), (760, 640), (640, 760), (640, 540), (540, 640), (950, 540), (540, 950))


def settle(seconds=0.25):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.002)


def press(window, text):
    """A letter goes where a key press would: to the focus, or nowhere."""
    for letter in text:
        focus = window.get_focus()
        if isinstance(focus, (Gtk.Text, Gtk.TextView)):
            focus.emit("insert-at-cursor", letter)


class TypingThroughResize(unittest.TestCase):
    height = 600

    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="org.projectluma.TypingThroughResize",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def build(self, editor, *, points=(), listed=True, app_window=True):
        """The editor in the page beside a list, with the app's own breakpoints."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(Gtk.Button(label="First"))
        page.append(editor)
        body = page
        if listed:
            body = ListFirst(Gtk.Box(), page, push_on_activate=False)
        if app_window:
            window = AppWindow(application=self.app, app_id="org.projectluma.TypingThroughResize", title="Test",
                               icon_name="", commands=CommandRegistry(()), minimum_width=360, minimum_height=200)
            window.set_body(body)
        else:
            window = Gtk.Window()
            window.layer_host = LayerHost(body, name="window")
            window.set_child(window.layer_host)
        for width in points:
            point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}px"))
            point.add_setter(editor, "margin-start", width % 7)
            window.add_breakpoint(point)
        self.addCleanup(lambda: (window.destroy(), settle(0.05)))
        return window, body

    def cross(self, window, editor, text_of, *, body=None):
        for start, end in CROSSINGS:
            with self.subTest(start=start, end=end):
                window.set_default_size(start, self.height)
                window.present()
                settle()
                if isinstance(body, ListFirst):
                    body.show_detail()
                target = editor.get_delegate() if isinstance(editor, Gtk.Entry) else editor
                target.grab_focus()
                before = text_of()
                press(window, "ab")
                position = self.caret(target)
                window.set_default_size(end, self.height)
                press(window, "cd")  # before the next frame
                settle()
                self.assertEqual(tier_for(window.get_width()), tier_for(end))
                self.assertIs(window.get_focus(), target)
                press(window, "ef")
                self.assertEqual(self.caret(target), position + 4)
                self.assertEqual(text_of().replace("abcdef", "", 1), before)

    @staticmethod
    def caret(target):
        if isinstance(target, Gtk.TextView):
            buffer = target.get_buffer()
            return buffer.get_iter_at_mark(buffer.get_insert()).get_offset()
        return target.get_position()

    @staticmethod
    def view():
        view = Gtk.TextView(vexpand=True)
        view.get_buffer().set_text("One line.\nAnother line.")
        view.get_buffer().place_cursor(view.get_buffer().get_iter_at_offset(4))
        buffer = view.get_buffer()
        return view, lambda: buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    def test_page_moves_to_the_phone_shape_and_back(self):
        view, text_of = self.view()
        window, body = self.build(view, app_window=False)
        self.cross(window, view, text_of, body=body)

    def test_low_window_as_with_the_onscreen_keyboard(self):
        self.height = 330
        view, text_of = self.view()
        window, body = self.build(view)
        self.cross(window, view, text_of, body=body)

    def test_app_breakpoints(self):
        self.require_libadwaita()
        view, text_of = self.view()
        window, body = self.build(view, points=(899, 720, 559))
        self.cross(window, view, text_of, body=body)

    def test_field_in_a_sheet(self):
        self.require_libadwaita()
        view, _text_of = self.view()
        window, body = self.build(view, points=(899, 720, 559))
        window.set_default_size(950, self.height)
        window.present()
        settle()
        card = Gtk.Box()
        card.append(Gtk.Button(label="First"))
        entry = Gtk.Entry(hexpand=True)
        card.append(entry)
        window.layer_host.present_modal(card, initial_focus=entry, drawer=False)
        settle()
        self.cross(window, entry, entry.get_text)

    def test_selection_scroll_and_undo_stay(self):
        view, _text_of = self.view()
        view.get_buffer().set_text("\n".join(f"Line {n}" for n in range(200)))
        view.set_vexpand(False)
        scroller = Gtk.ScrolledWindow(vexpand=True)
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.append(scroller)
        scroller.set_child(view)
        window, body = self.build(holder, app_window=False)
        window.set_default_size(760, self.height)
        window.present()
        settle()
        view.grab_focus()
        buffer = view.get_buffer()
        buffer.place_cursor(buffer.get_iter_at_line(100)[1])
        press(window, "typed")
        buffer.select_range(buffer.get_iter_at_line(100)[1], buffer.get_iter_at_line(102)[1])
        view.scroll_to_mark(buffer.get_insert(), 0, True, 0, 0.5)
        scrolled = -1.0  # the view scrolls on while it measures its lines
        while scrolled != scroller.get_vadjustment().get_value():
            scrolled = scroller.get_vadjustment().get_value()
            settle(0.6)
        self.assertGreater(scrolled, 0)
        chosen = [i.get_offset() for i in buffer.get_selection_bounds()]
        for width in (540, 760):
            window.set_default_size(width, self.height)
            settle()
            self.assertIs(window.get_focus(), view)
            if "X11" not in type(window.get_display()).__name__:  # X11 takes it back with the primary clipboard
                self.assertEqual([i.get_offset() for i in buffer.get_selection_bounds()], chosen)
            self.assertAlmostEqual(scroller.get_vadjustment().get_value(), scrolled, delta=2)
        buffer.undo()
        self.assertTrue(buffer.get_iter_at_line(100)[1].starts_line())
        self.assertNotIn("typed", buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True))

    def test_entry_keeps_its_text(self):
        """An entry selects everything when it takes the focus; the next letter must not replace it."""
        entry = Gtk.Entry(text="kept ")
        entry.set_position(-1)
        window, body = self.build(entry, app_window=False)
        window.set_default_size(760, self.height)
        window.present()
        settle()
        entry.get_delegate().grab_focus_without_selecting()
        entry.set_position(-1)
        window.set_default_size(540, self.height)
        settle()
        press(window, "too")
        self.assertEqual(entry.get_text(), "kept too")

    def test_half_composed_text_stays_through_a_new_parent(self):
        view, text_of = self.view()
        window, body = self.build(view, app_window=False)
        window.set_default_size(760, self.height)
        window.present()
        settle()
        view.grab_focus()
        view.connect("unrealize", lambda *_a: view.emit("preedit-changed", ""))  # what an input method does
        view.emit("preedit-changed", "か")
        window.set_default_size(540, self.height)
        settle()
        self.assertEqual(text_of(), "One か" + "line.\nAnother line.")

    def test_reading_still_opens_on_the_list(self):
        view, _text_of = self.view()
        window, body = self.build(view, app_window=False)
        window.set_default_size(760, self.height)
        window.present()
        settle()
        window.set_focus(None)
        window.set_default_size(540, self.height)
        settle()
        self.assertEqual(body.showing, "list")

    def require_libadwaita(self):
        """libadwaita keeps the focus through a breakpoint since 1.luma.57 (patches/libadwaita 0047)."""
        window = Adw.Window(default_width=600, default_height=300)
        entry = Gtk.Entry()
        window.set_content(entry)
        point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700px"))
        point.add_setter(entry, "margin-start", 1)
        window.add_breakpoint(point)
        window.present()
        settle()
        entry.grab_focus()
        lost = []
        window.connect("notify::focus-widget", lambda *_a: lost.append(window.get_focus()))
        window.set_default_size(800, 300)
        settle()
        window.destroy()
        if lost:
            self.skipTest("this libadwaita drops the focus at a breakpoint")


if __name__ == "__main__":
    unittest.main()
