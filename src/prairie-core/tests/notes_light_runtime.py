#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The light at the top of a page lies under it: the title, the text, the quiet line, pictures and ink there
are drawn in the colours they have farther down, at window and phone width. Dark: NOTES_TEST_APPEARANCE=dark
with the kit's dark sheets."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault('GSK_RENDERER', 'cairo')
os.environ.setdefault('PRAIRIE_EDS_MODE', 'disabled')
_home = tempfile.mkdtemp(prefix='notes-light-')
for variable, leaf in (('HOME', ''), ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                       ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache')):
    os.environ[variable] = os.path.join(_home, leaf)
    os.makedirs(os.environ[variable], exist_ok=True)

import gi  # noqa: E402

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Graphene, Gtk  # noqa: E402

from prairie_apps import notes as notes_module  # noqa: E402
from prairie_apps.notes_attachments import store_picture  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow  # noqa: E402

mock.patch('luma_appkit.widgets._prefers_dark', lambda: Adw.StyleManager.get_default().get_dark()).start()
context = GLib.MainContext.default()
WORDS = 'Hill hut MMM'
LINES = 14
LIGHT_HEIGHT = 380
DARK = os.environ.get('NOTES_TEST_APPEARANCE', 'light') == 'dark'
PICTURE = (0x6f, 0x9f, 0x86)


def pump(seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(.005)


def picture() -> str:
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 90)
    pixbuf.fill(int.from_bytes(bytes((*PICTURE, 255)), 'big'))
    ok, data = pixbuf.save_to_bufferv('png', [], [])
    assert ok
    return store_picture(bytes(data))


class Shot:
    """The window's document as drawn, read by place."""

    def __init__(self, widget):
        self.widget = widget
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(widget).snapshot(snapshot, widget.get_width(), widget.get_height())
        texture = self.texture = widget.get_native().get_renderer().render_texture(
            snapshot.to_node(), Graphene.Rect().init(0, 0, widget.get_width(), widget.get_height()))
        loader = Gdk.TextureDownloader.new(texture)
        loader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, self.stride = loader.download_bytes()
        self.data, self.width, self.height = data.get_data(), texture.get_width(), texture.get_height()

    def pixels(self, widget, x, y, width, height):
        ok, at = widget.compute_point(self.widget, Graphene.Point().init(x, y))
        assert ok
        for row in range(max(0, int(at.y)), min(self.height, int(at.y + height))):
            for column in range(max(0, int(at.x)), min(self.width, int(at.x + width))):
                start = row * self.stride + column * 4
                yield tuple(self.data[start:start + 3])

    def ink(self, widget, x=0, y=0, width=None, height=None):
        """The colour of what is written there: what is farthest from the surface, the middle of a stem."""
        return (max if DARK else min)(self.pixels(widget, x, y, width or widget.get_width(),
                                                  height or widget.get_height()), key=sum)


class LightTests(unittest.TestCase):
    size = (1100, 900)
    app = None

    def setUp(self):
        if LightTests.app is None:
            LightTests.app = notes_module.NotesApplication()
            LightTests.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
            assert LightTests.app.register(None)
            notes_module.install_appkit()
            notes_module._install_notes_style()
            manager = Adw.StyleManager.get_default()
            manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK if DARK else Adw.ColorScheme.FORCE_LIGHT)
            assert manager.get_dark() == DARK
        os.environ['XDG_DATA_HOME'] = tempfile.mkdtemp(prefix='library-', dir=_home)
        os.environ['LUMA_NOTES_LIVE'] = '0'
        self.seed = NotesStore()
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window._close_notes(self.window)
            self.window.destroy()
        self.seed.close()
        pump(.1)

    def open(self, body, runs=(), before=None):
        note = self.seed.create_note(title=WORDS, body=body)
        self.seed.update_note(note.id, title=WORDS, body=body, runs=runs)
        self.window = window = NotesLumaWindow(LightTests.app)
        window.set_default_size(*self.size)
        window.present()
        pump(.9)
        if window.phone:
            window._phone_open(window.store.get_note(note.id))
            pump(.5)
        if before is not None:
            before(window)
        window.set_focus(None)
        return window, self.shot()

    def shot(self):
        pump(.6)
        self.assertTrue(self.window.light.get_mapped())
        return Shot(self.window.document_host)

    def line(self, shot, number):
        """The colour of the text's line `number`."""
        window = self.window
        box = window.editor.get_iter_location(window.buffer.get_iter_at_line(number)[1])
        x, y = window.editor.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, box.x, box.y)
        return shot.ink(window.editor, x, y, 60, box.height)

    def test_text_has_one_colour_at_the_top_and_lower(self):
        window, shot = self.open('\n'.join([WORDS] * LINES))
        title, texts = shot.ink(window.title_entry), {self.line(shot, n) for n in range(LINES - 1)}
        self.assertEqual(len(texts), 1, texts)
        # the light is there all the same, strongest at the top
        top, low = (next(shot.pixels(window.document_host, 6, y, 1, 1)) for y in (3, shot.height - 6))
        self.assertGreater(sum(abs(a - b) for a, b in zip(top, low)), 4, (top, low))
        window.canvas.set_margin_top(LIGHT_HEIGHT + 20)
        shot = self.shot()
        self.assertEqual(title, shot.ink(window.title_entry))
        self.assertEqual(texts, {self.line(shot, 0)})

    def test_the_quiet_line_is_as_it_is_lower(self):
        window, shot = self.open(WORDS)
        if window.phone:                        # a phone says it in the title island, over the page
            self.assertFalse(window.meta.get_mapped())
            return
        said = window.meta, 0, 0, 90           # its start: the page's controls float over the end of it
        line = shot.ink(*said)
        window.canvas.set_margin_top(LIGHT_HEIGHT + 20)
        self.assertEqual(line, self.shot().ink(*said))

    def test_a_picture_at_the_top(self):
        window, shot = self.open('\ufffc\n' + WORDS, (
            {'start': 0, 'end': 1, 'style': 'image', 'src': picture(), 'width': 300},))
        box = window.page.pictures[0]
        self.assertEqual({PICTURE}, set(shot.pixels(box, box.get_width() / 2, box.get_height() / 2, 4, 4)))

    def test_ink_at_the_top(self):
        places = 20, 480

        def draw(window):
            over = window.page.ink.over
            window._toggle_draw()
            pump(.3)
            window.page.ink.set_style(ink='ink', width=8)
            for y in places:
                over.begin(200, y, .8, t_ms=0)
                for step in range(1, 30):
                    over.extend(200 + 2 * step, y, .8, t_ms=4 * step)
                over.end()
            window._toggle_draw()
            pump(.3)
        window, shot = self.open('\n'.join([WORDS] * LINES), (), draw)
        over = window.page.ink.over
        top, low = (shot.ink(over, 200, y - 15, 60, 45) for y in places)
        self.assertEqual(top, low)
        self.assertGreater(abs(sum(top) - sum(next(shot.pixels(over, 300, places[0], 1, 1)))), 200)     # it was drawn

    def test_a_sheet_shows_the_light_under_its_text(self):
        window, shot = self.open('\n'.join([WORDS] * LINES), (), lambda window: window._set_ink_layout('pages'))
        frame = window.page.ink.frame
        x, y = (int(at) for at in frame.origin)
        sheet = {at: next(shot.pixels(frame, x + 24, y + at, 1, 1)) for at in (12, 420)}
        want = (0x2e, 0x30, 0x38) if DARK else (255, 255, 255)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(sheet[420], want)), 1, sheet)
        self.assertGreater(sum(abs(a - b) for a, b in zip(sheet[12], sheet[420])), 6, sheet)
        # as the page beside it, which a wide window shows
        if x > 40:
            beside = {at: next(shot.pixels(frame, x - 24, y + at, 1, 1)) for at in sheet}
            for a, b, c, d in zip(sheet[12], sheet[420], beside[12], beside[420]):
                self.assertLessEqual(abs((a - b) - (c - d)), 6, (sheet, beside))
        title = shot.ink(window.title_entry)
        window.canvas.set_margin_top(LIGHT_HEIGHT + 20)
        # a phone shows the sheet small: no stem covers a whole pixel
        for a, b in zip(title, self.shot().ink(window.title_entry)):
            self.assertLessEqual(abs(a - b), 4)


class PhoneLightTests(LightTests):
    size = (390, 844)


if __name__ == '__main__':
    unittest.main(verbosity=2)
