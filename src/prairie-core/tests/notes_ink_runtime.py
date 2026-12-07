# SPDX-License-Identifier: Apache-2.0
"""Notes handwriting in a real Notes window (fixture library, private headless display).

Ink on a word moves with the word when text is typed before it and when the window narrows; ink in open
space keeps its place below its paragraph and shrinks to fit a narrow column; the page saves one ink run
and its layer comes back on reload; Draw, the pen and typing switch the tools in and out; undo.
NOTES_INK_SHOTS=<dir> also writes pictures (desktop, tablet, phone; light and dark).
"""
import math
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
gi.require_version('Gsk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault('LUMA_NOTES_INK_DIR', tempfile.mkdtemp(prefix='notes-ink-blobs-'))

from prairie_apps.notes import NotesApplication  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow  # noqa: E402
from prairie_apps.notes_ink import PAGE_MARGIN, TOOL_ROOM, ink_run, page_text_size, read_layer  # noqa: E402

ROOM = '\nThe room\nTwo mics across a small table. I sit facing the window.\n\n\n\n\n\n\n\n\n'


def pump(seconds=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def draw(canvas, points, tool=None):
    x, y = points[0][:2]
    canvas.begin(x, y, 0.8, tool=tool, t_ms=0)
    for i, (x, y) in enumerate(points[1:], 1):
        canvas.extend(x, y, 0.55 + 0.4 * math.sin(i / 7) ** 2, t_ms=i * 4)
    canvas.end()


def line(x0, y0, x1, y1, n=40):
    return [(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n) for i in range(n + 1)]


def ellipse(cx, cy, rx, ry, n=90, start=0.3):
    return [(cx + rx * math.cos(start + 2.1 * math.pi * i / n), cy + ry * math.sin(start + 2.1 * math.pi * i / n))
            for i in range(n + 1)]


def word(x, y, width, seed=0.0):
    """A handwritten-looking word: cursive loops moving right, a taller stroke every few letters."""
    letters = max(2, int(width / 9))
    n = letters * 14
    out = []
    for i in range(n + 1):
        t = i / n
        phase = t * letters * 2 * math.pi + seed
        tall = 1.0 + 0.9 * (int(t * letters + seed) % 3 == 1)
        out.append((x + t * width + 3.5 * math.cos(phase), y - 6 * tall - 6 * tall * math.sin(phase)))
    return out


class InkWindow(unittest.TestCase):
    size = (1180, 740)

    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_FIXTURE': str(ROOT / 'tests/fixtures/notes-v70.json'),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
        })
        cls.env.start()
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.Ink.' + cls.__name__)
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()
        cls.env.stop()

    def setUp(self):
        with mock.patch.object(NotesLumaWindow, '_watch_store', side_effect=AssertionError('real store watcher')):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(*self.size)
        self.w.present()
        pump(.3)
        self.w._open_note(self.w.store.get_note('3'))
        pump(.2)
        self.page, self.ink = self.w.page, self.w.page.ink
        buffer = self.page.buffer
        first = buffer.get_line_count()
        buffer.insert(buffer.get_end_iter(), ROOM)
        for line_no in range(first, buffer.get_line_count()):
            self.page.set_line_block(line_no, frozenset({'heading'}) if line_no == first else frozenset())
        pump(.3)

    def tearDown(self):
        self.w._flush_save()
        self.w.destroy()
        pump()

    def resize(self, width, height):
        self.w.set_default_size(width, height)
        pump(.6)
        self.ink.relayout()
        pump(.1)

    def word_box(self, text, nth=0):
        """(x, y, width, height) of `text` in the ink canvas's coordinates, and its first character's offset."""
        body = self.page.buffer.get_text(*self.page.buffer.get_bounds(), True)
        at = -1
        for _ in range(nth + 1):
            at = body.index(text, at + 1)
        view = self.page.view
        a = view.get_iter_location(self.page.buffer.get_iter_at_offset(at))
        b = view.get_iter_location(self.page.buffer.get_iter_at_offset(at + len(text)))
        x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, a.x, a.y)
        x1, _ = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, b.x, b.y)
        return (x, y, x1 - x, a.height), at

    def shown_at(self, stroke):
        """Where a stored stroke's first point is drawn now."""
        x, y, s = self.ink._place(stroke)
        return x + stroke.points[0][0] * s, y + stroke.points[0][1] * s

    def underline(self, text, nth=0):
        (x, y, w, h), at = self.word_box(text, nth)
        draw(self.ink.over, line(x, y + h + 1, x + w, y + h + 2))
        self.ink._last_stroke = None
        return self.ink.layer.strokes()[-1], at


class InkTest(InkWindow):
    def test_ink_on_a_word_moves_with_it(self):
        stroke, at = self.underline('table')
        self.assertIn('on', stroke.anchor)
        self.assertTrue(at <= stroke.anchor['on'][0] <= at + len('table'))
        (x, y, w, h), _ = self.word_box('table')
        before = self.shown_at(stroke)
        self.assertAlmostEqual(before[0], x, delta=3)
        # Typing before the word on its line moves the word and its ink.
        it = self.page.buffer.get_iter_at_offset(at)
        it.set_line_offset(0)
        self.page.buffer.insert(it, 'Still: ')
        pump(.2)
        (x2, y2, _w, _h), _ = self.word_box('table')
        after = self.shown_at(stroke)
        self.assertGreater(after[0], before[0] + 20)
        self.assertAlmostEqual(after[0], x2, delta=3)
        self.assertAlmostEqual(after[1] - y2, before[1] - y, delta=2)

    def test_narrow_window_reflows_ink_with_words(self):
        stroke, _ = self.underline('window', nth=0)
        self.resize(390, 820)
        (x, y, w, h), _ = self.word_box('window', nth=0)
        sx, sy = self.shown_at(stroke)
        self.assertAlmostEqual(sx, x, delta=3)
        self.assertAlmostEqual(sy, y + h + 1, delta=4)

    def test_open_space_drawing_keeps_its_paragraph_and_shrinks_to_fit(self):
        (x, y, w, h), _ = self.word_box('Two mics')
        top = y + h + 24
        width = self.page.column_width() - 4
        draw(self.ink.over, line(x, top, x + width, top + 30))
        stroke = self.ink.layer.strokes()[-1]
        self.assertIn('after', stroke.anchor)
        self.resize(600, 820)  # narrower column; a phone width shows the list instead of this page
        sx, sy, scale = self.ink._place(stroke)
        self.assertLess(scale, 1.0)
        x0, _y0, x1, _y1 = stroke.bounds()
        self.assertLessEqual(sx + x1 * scale, self.page.view.get_width() + 1)
        (_x, y2, _w, h2), _ = self.word_box('Two mics')
        self.assertGreater(sy, y2)  # still below its paragraph

    def test_tapping_a_shrunk_drawing_opens_it_full_size(self):
        (x, y, w, h), _ = self.word_box('Two mics')
        top = y + h + 24
        draw(self.ink.over, line(x, top, x + self.page.column_width() - 4, top + 30))
        self.assertIsNone(self.ink.shrunk_at(x + 20, top + 2))   # fits: nothing to open
        self.resize(600, 820)
        ((x0, y0, x1, y1), ids), = self.ink.shrunk
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        self.assertEqual(self.ink.shrunk_at(cx, cy), ids)
        self.ink.set_drawing(True)
        gesture = mock.Mock()
        self.ink._tap_pressed(gesture, 1, cx, cy)
        self.assertIsNone(self.ink._tapped)                       # drawing: a tap is ink, not a viewer
        self.ink.set_drawing(False)
        with mock.patch.object(self.ink, 'open_full_size') as opened:
            self.ink._tap_pressed(gesture, 1, cx, cy)
            self.ink._tap_released(gesture, 1, cx, cy)
        opened.assert_called_once_with(ids)
        path = self.ink.open_full_size(ids)
        texture = Gdk.Texture.new_from_filename(str(path))
        self.assertGreater(texture.get_width(), 2 * (x1 - x0))     # full size, at 2x
        from luma_appkit.lightbox import Lightbox
        pump(.4)
        self.assertTrue(Lightbox.for_window(self.w).get_visible())

    def test_saved_once_and_back_on_reload(self):
        stroke, _ = self.underline('table')
        where = self.shown_at(stroke)
        self.w._flush_save()
        self.w._save()
        note = self.w.store.get_note('3')
        run = ink_run(note.runs)
        self.assertIsNotNone(run)
        self.assertEqual(sum(1 for r in note.runs if r['style'] == 'ink'), 1)
        layer = read_layer(run, self.ink.directory)
        self.assertEqual(len(layer.strokes()), 1)
        self.assertNotIn('￼', note.body[-10:])  # no object character for ink
        self.page.load(note.body, note.runs)
        pump(.2)
        again = self.ink.layer.strokes()
        self.assertEqual(len(again), 1)
        sx, sy = self.shown_at(again[0])
        self.assertAlmostEqual(sx, where[0], delta=2)
        self.assertAlmostEqual(sy, where[1], delta=2)

    def test_note_without_ink_saves_no_ink_run(self):
        self.w._flush_save()
        self.w._save()
        self.assertIsNone(ink_run(self.w.store.get_note('3').runs))

    def names(self):
        from prairie_apps.notes_lumaui import _children
        return [c.get_name() for c in _children(self.w.format_toolbar.bar_row)]

    def test_draw_key_and_draw_mode_bar(self):
        self.assertIn('nt-tool-draw', self.names())
        self.assertFalse(self.w.markup.get_visible())
        self.w._toggle_draw()
        pump()
        self.assertTrue(self.ink.drawing)
        self.assertTrue(self.ink.over.get_can_target())
        self.assertTrue(self.w.markup.get_visible())
        self.assertEqual(self.names(), ['nt-tool-draw', 'nt-tool-undo', 'nt-tool-redo', 'nt-tool-insert'])
        self.w._toggle_draw()
        pump()
        self.assertFalse(self.w.markup.get_visible())
        self.assertFalse(self.ink.over.get_can_target())

    def test_pen_shows_tools_and_typing_steps_them_back(self):
        self.ink.over.emit('pen-near', True)
        pump()
        self.assertTrue(self.w.markup.get_visible())
        self.assertEqual(self.w.markup.tool, 'pen')
        self.ink._key(None, Gdk.KEY_a, 0, 0)  # the pen was just here: tools stay
        self.assertTrue(self.w.markup.get_visible())
        self.ink._last_pen -= 10
        self.ink._key(None, Gdk.KEY_a, 0, 0)
        pump()
        self.assertFalse(self.w.markup.get_visible())

    def test_tools_and_undo(self):
        self.w._toggle_draw()
        self.w._ink_tool('highlighter')
        self.assertEqual(self.ink.over.tool, 'highlighter')
        self.w._ink_colour('#3ccf7c')
        self.assertEqual(self.ink.over.ink, '#3ccf7c')
        self.w._ink_colour(self.w.INK_BLACK)
        self.assertEqual(self.ink.over.ink, 'ink')
        self.underline('table')
        self.underline('window')
        self.assertEqual(len(self.ink.layer.strokes()), 2)
        self.w._ink_undo()
        self.assertEqual(len(self.ink.layer.strokes()), 1)
        self.assertTrue(self.ink._key(None, Gdk.KEY_z, 0, Gdk.ModifierType.CONTROL_MASK
                                      | Gdk.ModifierType.SHIFT_MASK))  # redo
        self.assertEqual(len(self.ink.layer.strokes()), 2)
        self.w._ink_tool('eraser')
        (x, y, w, h), _ = self.word_box('table')
        draw(self.ink.over, line(x + w / 2, y, x + w / 2, y + h + 8), tool='eraser')
        self.assertEqual(len(self.ink.layer.strokes()), 1)

    def test_lasso_moves_anchored_ink_and_deletes(self):
        self.w._toggle_draw()
        stroke, _ = self.underline('table')
        before = self.shown_at(stroke)
        self.w._ink_tool('lasso')
        (x, y, w, h), _ = self.word_box('table')
        draw(self.ink.over, [(x - 8, y + h - 6), (x + w + 8, y + h - 6), (x + w + 8, y + h + 10), (x - 8, y + h + 10),
                             (x - 8, y + h - 5)])
        self.assertEqual(self.ink.over.selection, [stroke.id])
        self.assertIn('nt-tool-delete-selection', self.names())
        box = self.ink.over.selection_box()
        draw(self.ink.over, line((box[0] + box[2]) / 2, (box[1] + box[3]) / 2,
                                 (box[0] + box[2]) / 2 + 30, (box[1] + box[3]) / 2 + 12, 6))
        moved = self.ink.layer.stroke(stroke.id)
        self.assertEqual(moved.anchor, stroke.anchor)          # still on its word
        after = self.shown_at(moved)
        self.assertAlmostEqual(after[0] - before[0], 30, delta=1)
        self.assertAlmostEqual(after[1] - before[1], 12, delta=1)
        self.resize(560, 700)                                     # reflow: the moved ink follows its word
        (nx, ny, _w, _h), _ = self.word_box('table')
        now = self.shown_at(self.ink.layer.stroke(stroke.id))
        self.assertAlmostEqual(now[0] - nx, after[0] - x, delta=2)
        self.assertTrue(self.ink._key(None, Gdk.KEY_Delete, 0, 0))
        self.assertEqual(self.ink.layer.strokes(), [])
        self.w._ink_undo()
        self.assertEqual(len(self.ink.layer.strokes()), 1)

    def test_shapes_tool_eraser_modes_and_swatch(self):
        self.w._toggle_draw()
        self.assertEqual(list(self.w.markup.tool_buttons), list(self.w.INK_TOOLS))
        self.assertIsNotNone(self.w.markup.swatch)
        self.w._ink_tool('shapes')
        (x, y, w, h), _ = self.word_box('Two mics')
        top = y + h + 40
        corners = [(x, top), (x + 200, top + 3), (x + 198, top + 90), (x + 2, top + 88), (x + 3, top + 4)]
        pts = []
        for (ax, ay), (bx, by) in zip(corners, corners[1:]):
            pts += [(ax + (bx - ax) * i / 30 + math.sin(i), ay + (by - ay) * i / 30) for i in range(30)]
        draw(self.ink.over, pts)
        self.assertEqual(self.ink.layer.strokes()[-1].shape, 'rect')
        self.w._ink_tool('eraser')
        self.w.markup.on_option('eraser', 'partial')
        self.assertEqual(self.ink.over.eraser, 'partial')
        draw(self.ink.over, line(x + 100, top - 10, x + 100, top + 10), tool='eraser')
        self.assertEqual(len(self.ink.layer.strokes()), 1)       # the rectangle, opened at the top

    def test_words_written_together_share_one_anchor(self):
        (x, y, w, h), _ = self.word_box('table')
        draw(self.ink.over, word(x + w + 40, y + h - 2, 50))
        draw(self.ink.over, word(x + w + 95, y + h - 2, 30, seed=1))
        a, b = self.ink.layer.strokes()[-2:]
        self.assertEqual(a.anchor, b.anchor)


class LayoutTest(InkWindow):
    def saved_layer(self):
        self.w._flush_save()
        note = self.w.store.get_note('3')
        return note, read_layer(ink_run(note.runs), self.ink.directory)

    def test_layout_is_saved_with_the_note_and_text_stays_intact(self):
        body = self.page.serialize(with_ink=False)
        self.assertEqual(self.w.layout_switch.current, 'scroll')
        self.w._set_ink_layout('pages')
        pump(.4)
        note, layer = self.saved_layer()
        self.assertEqual(layer.layout, 'pages')
        self.assertTrue(layer.view_at)
        self.assertEqual(self.page.serialize(with_ink=False), body)   # page breaks are never saved
        self.w._open_note(self.w.store.get_note('1'))
        pump(.2)
        self.w._open_note(self.w.store.get_note('3'))
        pump(.4)
        self.assertEqual(self.w.page.ink.layout, 'pages')
        self.assertEqual(self.w.layout_switch.current, 'pages')

    def test_pages_paginate_paragraphs_and_zoom_to_fit(self):
        buffer = self.page.buffer
        buffer.insert(buffer.get_end_iter(), ''.join(f'Paragraph {k} of a long note that runs over pages.\n'
                                                     for k in range(80)))
        self.ink.set_layout('pages')
        pump(1.0)
        breaks = self.ink.page_breaks()
        self.assertTrue(breaks)
        frame, view = self.ink.frame, self.page.view
        self.assertGreaterEqual(frame.pages, 2)
        text_h = page_text_size('a4')[1]
        for n in range(buffer.get_line_count() - 1):
            y, h = view.get_line_yrange(buffer.get_iter_at_line(n)[1])
            y += frame.head_h     # the title sits on page one above the text
            top = y + breaks.get(n, 0) + 0.0
            page = int(top // frame.pitch())
            self.assertLessEqual(y + h, page * frame.pitch() + text_h + 1, f'paragraph {n} crosses a page foot: {breaks} ' + str([(m, view.get_line_yrange(buffer.get_iter_at_line(m)[1])) for m in range(max(0, n - 4), n + 2)]))
        self.assertEqual(view.get_width(), int(page_text_size('a4')[0]))
        self.resize(390 + 400, 844)   # a narrow pane: the page zooms out rather than reflowing
        self.assertLessEqual(frame.scale, 1.0)
        self.assertEqual(view.get_width(), int(page_text_size('a4')[0]))
        self.ink.set_layout('scroll')
        pump(.4)
        self.assertEqual(self.ink.page_breaks(), {})

    def test_canvas_free_ink_pans_zooms_and_comes_back_to_scroll(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        frame = self.ink.frame
        ox, oy = frame.offset
        self.assertGreater(ox, 0)   # room to pan left and up
        self.assertEqual(self.w.body_scroll.get_policy()[0], Gtk.PolicyType.AUTOMATIC)
        draw(self.ink.over, line(ox + 760, oy + 40, ox + 900, oy + 60))
        self.ink._last_stroke = None
        stroke = self.ink.layer.strokes()[-1]
        self.assertIn('at', stroke.anchor)
        self.assertEqual(self.ink.set_zoom(9), 4.0)
        self.assertEqual(self.ink.set_zoom(0.5), 0.5)
        pump(.3)
        self.assertAlmostEqual(frame.scale, 0.5)
        self.w._set_ink_layout('scroll')
        pump(.4)
        anchor = self.ink.layer.items[stroke.id]['anchor']
        self.assertIn('after', anchor)
        self.assertEqual(self.w.body_scroll.get_policy()[0], Gtk.PolicyType.NEVER)
        _note, layer = self.saved_layer()
        self.assertEqual(layer.layout, 'scroll')

    def test_tapping_below_the_text_starts_a_line_on_the_grid(self):
        self.ink.set_layout('pages')
        pump(.4)
        buffer, view = self.page.buffer, self.page.view
        lines = buffer.get_line_count()
        top, height = view.get_line_yrange(buffer.get_end_iter())
        row = self.ink._body_line()
        self.assertTrue(self.ink.type_at(20, top + height + 3 * row))
        self.assertLessEqual(buffer.get_line_count(), lines + 1)   # at most one new paragraph, placed on the row
        self.assertEqual(self.page.place_blocks()[-1][0], buffer.get_line_count() - 1)
        self.assertTrue(buffer.get_iter_at_mark(buffer.get_insert()).is_end())
        self.assertFalse(self.ink.type_at(20, 4))

    def test_blocks_side_by_side(self):
        """A block beside another shows on the row it was put on; the text keeps reading order."""
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        buffer, view = page.buffer, page.view
        top, line_h = view.get_line_yrange(buffer.get_end_iter())
        row = ink._body_line()
        self.assertTrue(ink.type_at(24, top + line_h + 3 * row))
        buffer.insert_at_cursor('Left one\nLeft two\nLeft three')
        pump(.6)
        _a, ax, ay, aw = page.place_blocks()[0]
        self.assertFalse(ink.type_at(ax + 300, ay + 4))           # inside the block: no new one
        k, side, *_rest = ink.block_edge(ax + aw, ay + 4)
        self.assertEqual((k, side), (0, 'right'))
        ink.size_block(k, 253)
        pump(.4)
        self.assertEqual(page.place_blocks()[0][3], 256)          # 8 pt steps
        self.assertTrue(ink.type_at(ax + 296, ay + 2))            # beside it, same row
        buffer.insert_at_cursor('Right side')
        pump(.8)
        blocks = page.place_blocks()
        self.assertEqual(len(blocks), 2)
        boxes = [b for b in ink.block_boxes() if b[0] in {line for line, *_r in blocks}]
        right = boxes[1]
        self.assertLess(right[7], -row)                            # drawn up, beside the first
        self.assertAlmostEqual(right[5] + right[7], ay, delta=1)
        self.assertAlmostEqual(right[2], ax + 296, delta=1)
        # A block above both goes first in the text: reading order is top, then left.
        self.assertTrue(ink.type_at(ax, ay - row))
        buffer.insert_at_cursor('Above')
        pump(.8)
        body = buffer.get_text(*buffer.get_bounds(), True)
        self.assertLess(body.index('Above'), body.index('Left one'))
        self.assertLess(body.index('Left three'), body.index('Right side'))
        # A press on the moved block puts the caret in its words, not in the text laid out under it.
        boxes = {b[0]: b for b in ink.block_boxes()}
        line = [b for b in page.place_blocks() if b[1] == ax + 296][0][0]
        box = boxes[line]
        fx, fy = ink.frame.from_sheet(ink.frame.offset[0] + box[2] + 20, ink.frame.offset[1] + box[5] + box[7] + 4)

        class Press:
            state = None
            def get_current_button(self):
                return 1
            def set_state(self, state):
                self.state = state
            def get_start_point(self):
                return True, fx, fy
        press = Press()
        ink._edge_begin(press, fx, fy)
        self.assertEqual(press.state, Gtk.EventSequenceState.CLAIMED)
        ink._edge_update(press, 30, 0)
        ink._edge_end(press, 30, 0)
        start, end = buffer.get_selection_bounds()
        picked = buffer.get_text(start, end, True)
        self.assertGreaterEqual(len(picked), 2)
        self.assertIn(picked, 'Right side')
        # The side under the pointer shows a handle.
        ink._edge_hover(None, fx - 18, fy)
        self.assertEqual(ink.frame.handle, (2, 'left'))
        ink._edge_hover(None, -1e9, -1e9)
        self.assertIsNone(ink.frame.handle)
        note, _layer = self.saved_layer()
        self.assertEqual(len([r for r in note.runs if r['style'] == 'place']), 3)

    def test_typing_in_empty_space_lands_where_you_tap(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        buffer, view = self.page.buffer, self.page.view
        top, height = view.get_line_yrange(buffer.get_end_iter())
        row = self.ink._body_line()
        tap_x, tap_y = 803, top + height + 4.4 * row
        self.assertTrue(self.ink.type_at(tap_x, tap_y))
        buffer.insert_at_cursor('Placed here')
        pump(.8)
        first, x, y, w = self.page.place_blocks()[-1]
        self.assertEqual((x % 8, round(y / row, 6) % 1), (0, 0))   # on the grid
        self.assertAlmostEqual(x, tap_x, delta=4)
        self.assertAlmostEqual(y, tap_y, delta=row / 2 + 1)
        it = buffer.get_iter_at_line(first)[1]
        where = view.get_iter_location(it)
        shown_x, shown_y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, where.x, where.y)
        self.assertAlmostEqual(shown_x, x, delta=2)
        self.assertAlmostEqual(shown_y, y, delta=3)
        note, _layer = self.saved_layer()
        place = [r for r in note.runs if r['style'] == 'place']
        self.assertEqual(len(place), 1)
        self.assertEqual(note.body[place[0]['start']:place[0]['end']], 'Placed here')
        self.assertTrue(note.body.endswith('\nPlaced here'))    # older apps read it in order
        self.w._open_note(self.w.store.get_note('1'))
        pump(.2)
        self.w._open_note(self.w.store.get_note('3'))
        pump(.8)
        self.assertEqual(self.w.page.place_blocks()[-1][1:], (x, y, w))
        # Drag the block by its left edge: it lands on the grid, the ink on its words goes with it.
        ink, page = self.w.page.ink, self.w.page
        box, _at = self.word_box('Placed')
        draw(ink.over, line(box[0] + ink.frame.offset[0], box[1] + box[3] + ink.frame.offset[1] + 2,
                            box[0] + box[2] + ink.frame.offset[0], box[1] + box[3] + ink.frame.offset[1] + 3))
        ink._last_stroke = None
        under = ink.layer.strokes()[-1]
        self.assertIn('on', under.anchor)
        before = self.shown_at(under)
        k, bx, by, _bw = ink.block_at_edge(x + 1, y + 2)
        ink.move_block(k, bx - 203, by + 3 * row)
        pump(.8)
        _line, nx, ny, _nw = page.place_blocks()[-1]
        self.assertEqual((nx, ny), (bx - 200, by + 3 * row))
        after = self.shown_at(under)
        self.assertAlmostEqual(after[0] - before[0], -200, delta=3)
        self.assertAlmostEqual(after[1] - before[1], 3 * row, delta=3)
        self.w._set_ink_layout('scroll')
        pump(.4)
        self.assertEqual(self.w.document_layout.places, {})       # Scroll reads the blocks in order

    def test_title_sits_on_the_first_page_and_the_canvas(self):
        head, frame = self.w.note_head, self.ink.frame
        self.assertIs(head.get_parent(), self.w.head_slot)
        for layout in ('pages', 'canvas'):
            self.w._set_ink_layout(layout)
            pump(.5)
            self.assertIs(head.get_parent(), frame, layout)
            self.assertGreater(frame.head_h, 20)
            ok, title = self.w.title_entry.compute_point(frame, Graphene.Point().init(0, 0))
            ok2, text = self.page.view.compute_point(frame, Graphene.Point().init(0, 0))
            self.assertTrue(ok and ok2)
            self.assertLess(title.y, text.y)          # the title is above the text, on the sheet
            if layout == 'pages':
                self.assertAlmostEqual(frame.offset[1], PAGE_MARGIN + frame.head_h)
                self.assertGreaterEqual(title.y, frame.origin[1] + PAGE_MARGIN * frame.scale - 1)   # on page one
        self.w._set_ink_layout('scroll')
        pump(.4)
        self.assertIs(head.get_parent(), self.w.head_slot)
        self.assertEqual(frame.head_h, 0.0)

    def test_paper_and_page_size_are_saved_with_the_note(self):
        self.w._set_ink_layout('pages')
        pump(.4)
        menu = self.w._paper_menu()
        self.assertEqual(menu.get_name(), 'nt-paper-menu')
        menu.popdown() if hasattr(menu, 'popdown') else None
        self.ink.set_paper(paper='lines', size='letter')
        pump(.5)
        self.assertEqual(self.ink.frame.paper, 'lines')
        self.assertEqual(self.page.view.get_width(), int(page_text_size('letter')[0]))
        _note, layer = self.saved_layer()
        self.assertEqual((layer.paper, layer.size), ('lines', 'letter'))
        self.w._set_ink_layout('canvas')
        self.ink.set_paper(paper='dots')
        pump(.3)
        self.assertEqual(self.ink.frame.paper, 'dots')

    def test_leaving_canvas_is_undone_with_its_free_ink_in_place(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        ox, oy = self.ink.frame.offset
        draw(self.ink.over, line(ox + 760, oy + 40, ox + 900, oy + 60))
        self.ink._last_stroke = None
        stroke = self.ink.layer.strokes()[-1]
        at = list(stroke.anchor['at'])
        self.w._set_ink_layout('scroll')
        pump(.3)
        self.assertIn('after', self.ink.layer.items[stroke.id]['anchor'])
        self.assertTrue(self.ink.undo_layout())
        pump(.4)
        self.assertEqual(self.ink.layout, 'canvas')
        self.assertEqual(self.w.layout_switch.current, 'canvas')
        self.assertEqual(self.ink.layer.items[stroke.id]['anchor']['at'], at)
        self.assertFalse(self.ink.undo_layout())
        self.assertTrue(self.ink.redo())
        pump(.3)
        self.assertEqual(self.ink.layout, 'scroll')

    def test_canvas_growing_left_keeps_the_view_still(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        frame = self.ink.frame
        hadj = self.w.body_scroll.get_hadjustment()
        hadj.set_value(400)
        pump(.2)
        ox, oy = frame.offset
        before = hadj.get_value()
        draw(self.ink.over, line(ox - 200, oy + 40, ox - 120, oy + 60))
        self.ink._last_stroke = None
        pump(.4)
        grown = frame.offset[0] - ox
        self.assertGreater(grown, 100)
        self.assertEqual(frame.lag, (0.0, 0.0))
        self.assertAlmostEqual(hadj.get_value() - before, grown * frame.scale, delta=2)

    def test_draw_mode_adds_room_under_the_last_line(self):
        before = self.ink.frame.measure(Gtk.Orientation.VERTICAL, 600)[1]
        self.w._toggle_draw()
        pump(.2)
        after = self.ink.frame.measure(Gtk.Orientation.VERTICAL, 600)[1]
        self.assertGreaterEqual(after - before, TOOL_ROOM - 1)
        self.w._toggle_draw()

    def test_spreading_two_fingers_on_a_shrunk_drawing_opens_it(self):
        (x, y, w, h), _ = self.word_box('Two mics')
        draw(self.ink.over, line(x, y + h + 40, x + 560, y + h + 90))
        self.ink._last_stroke = None
        self.resize(600, 740)
        self.ink.shrunk_at(0, 0)
        self.assertTrue(self.ink.shrunk)
        (x0, y0, x1, y1), ids = self.ink.shrunk[0]
        fx, fy = self.ink.frame.from_sheet((x0 + x1) / 2, (y0 + y1) / 2)

        class Pinch:
            def get_bounding_box_center(self):
                return True, fx, fy
        opened = []
        with mock.patch.object(self.ink, 'open_full_size', side_effect=opened.append):
            self.ink._pinch_begin(Pinch(), None)
            self.ink._pinch(Pinch(), 1.1)
            self.assertEqual(opened, [])
            self.ink._pinch(Pinch(), 1.4)
            self.ink._pinch(Pinch(), 1.8)
        self.assertEqual(opened, [ids])


def render_window(window, path):
    paintable = Gtk.WidgetPaintable.new(window)
    width, height = window.get_width(), window.get_height()
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    renderer = window.get_renderer() or Gsk.CairoRenderer.new()
    texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
    texture.save_to_png(str(path))


@unittest.skipUnless(os.environ.get('NOTES_INK_SHOTS'), 'NOTES_INK_SHOTS not set')
class Pictures(InkWindow):
    def scene(self):
        ink = self.ink
        over = ink.over
        (x, y, w, h), _ = self.word_box('isn’t a catch')
        over.set_style(ink='#3ccf7c', width=2.4)
        ax = x + w + 18
        draw(over, line(ax + 44, y + h / 2, ax, y + h / 2 + 1, 20))
        draw(over, line(ax + 10, y + h / 2 - 6, ax, y + h / 2 + 1, 6))
        draw(over, word(ax + 58, y + h - 3, 80))
        ink._last_stroke = None
        (x, y, w, h), _ = self.word_box('Two mics')
        cx = x + 250
        top = y + h + 30
        over.set_style(ink='ink', width=2.4)
        draw(over, line(cx - 170, top + 22, cx + 170, top + 22))
        draw(over, line(cx - 170, top + 30, cx + 170, top + 31))
        draw(over, word(cx - 30, top + 12, 60, seed=2))
        draw(over, ellipse(cx, top + 66, 32, 17))
        draw(over, ellipse(cx, top + 150, 150, 55))
        draw(over, ellipse(cx, top + 240, 32, 17))
        draw(over, line(cx + 210, top + 230, cx + 165, top + 175))
        draw(over, line(cx + 165, top + 175, cx + 168, top + 190, 5))
        draw(over, word(cx + 200, top + 262, 46, seed=3))
        corners = [(cx - 200, top + 290), (cx - 70, top + 292), (cx - 72, top + 340), (cx - 198, top + 338),
                   (cx - 197, top + 293)]
        rough = []
        for (ax, ay), (bx, by) in zip(corners, corners[1:]):
            rough += [(ax + (bx - ax) * i / 24 + math.sin(i), ay + (by - ay) * i / 24) for i in range(24)]
        over.set_tool('shapes')
        draw(over, rough)
        over.set_tool('pen')
        over.set_style(ink='#3d8bff', width=2.4)
        draw(over, word(cx + 50, top + 72, 46, seed=4))
        draw(over, word(cx + 50, top + 252, 30, seed=5))
        over.set_style(ink='#ff5a4f', width=2.4)
        draw(over, ellipse(cx - 55, top + 130, 10, 10))
        draw(over, line(cx - 55, top + 140, cx - 55, top + 162, 8))
        draw(over, line(cx + 55, top + 122, cx + 55, top + 146, 8))
        draw(over, ellipse(cx + 55, top + 156, 10, 10))
        over.set_style(ink='ink', width=3)
        self.ink._last_stroke = None
        pump(.2)

    def shoot(self, name, dark, width, height, mode):
        # Dark pictures run with ADW_DEBUG_COLOR_SCHEME=prefer-dark (the app follows the system).
        if dark != Adw.StyleManager.get_default().get_dark():
            self.skipTest('run the dark pictures with ADW_DEBUG_COLOR_SCHEME=prefer-dark')
        self.scene()
        if mode == 'draw':
            self.w._toggle_draw()
        elif mode == 'pen':
            self.ink.over.emit('pen-near', True)
        elif mode == 'lasso':
            self.w._toggle_draw()
            self.w._ink_tool('lasso')
        elif mode in ('pages', 'canvas'):
            self.w._set_ink_layout(mode)
        elif mode == 'blocks':
            self.w._set_ink_layout('canvas')
            pump(.4)
            buffer, view = self.page.buffer, self.page.view
            # (not `height`: that is the window's)
            top, line_h = view.get_line_yrange(buffer.get_end_iter())
            row = self.ink._body_line()
            self.ink.type_at(24, top + line_h + 2 * row)
            buffer.insert_at_cursor('Bring the spare mic.')
            pump(.4)
            first, bx, by, _bw = self.page.place_blocks()[-1]
            self.ink.size_block(len(self.page.place_blocks()) - 1, 200)
            pump(.3)
            self.ink.type_at(bx + 248, by + 2)                     # beside it
            buffer.insert_at_cursor('Questions for Ari: how long is the show, and who edits it?')
        elif mode in ('lined', 'paper-menu', 'grid-canvas'):
            self.w._set_ink_layout('canvas' if mode == 'grid-canvas' else 'pages')
            self.ink.set_paper(paper='grid' if mode == 'grid-canvas' else 'lines')
        self.resize(width, height)
        if width < 560:  # the phone opens on the list: open the page
            self.w._flush_save()
            self.w._phone_open(self.w.store.get_note('3'))
            if mode == 'pen':
                self.w.page.ink.over.emit('pen-near', True)
            if mode == 'lasso' and not self.w.page.ink.drawing:
                self.w._toggle_draw()
                self.w._ink_tool('lasso')
            pump(.6)
            if mode == 'menu':
                self.w.phone_island.title_button.emit('clicked')
                pump(.8)
        if mode == 'open':
            ink = self.w.page.ink
            ink.relayout()
            pump(.3)
            ink.shrunk_at(0, 0)
            biggest = max(ink.shrunk, key=lambda g: (g[0][2] - g[0][0]) * (g[0][3] - g[0][1]))
            ink.open_full_size(biggest[1])
            pump(.8)
        if mode == 'lasso':
            blue = [s.id for s in self.w.page.ink.layer.strokes() if s.ink == '#3d8bff']
            self.w.page.ink.over.select(blue[:1])
            pump(.3)
        scroll = self.w.body_scroll.get_vadjustment() if hasattr(self.w.body_scroll, 'get_vadjustment') else None
        if mode in ('canvas', 'grid-canvas', 'blocks'):
            frame = self.w.page.ink.frame
            pump(.4)
            self.w.body_scroll.get_hadjustment().set_value(frame.offset[0] * frame.scale - 60)
            scroll.set_value((frame.offset[1] - frame.head_h) * frame.scale - 40 + (560 if mode == 'blocks' else 0))
            if mode == 'blocks':   # the pointer on the side block's right edge: its width handle
                ink = self.w.page.ink
                box = ink.block_boxes()[-1]
                ink._edge_hover(None, *frame.from_sheet(frame.offset[0] + box[3],
                                                        frame.offset[1] + (box[5] + box[6]) / 2 + box[7]))
        elif mode in ('pages', 'lined', 'paper-menu'):
            pump(.6)
            scroll.set_value(0)
            if mode == 'paper-menu':
                pump(.3)
                self.w._paper_menu()
        elif scroll is not None:
            scroll.set_value(140 if width > 600 else 260)
        pump(.6)
        render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / f'notes-ink-app-{name}.png')

    def test_desktop_light_draw(self):
        self.shoot('desktop-light', False, 1180, 740, 'draw')

    def test_desktop_dark_draw(self):
        self.shoot('desktop-dark', True, 1180, 740, 'draw')

    def test_desktop_light_lasso(self):
        self.shoot('desktop-light-lasso', False, 1180, 740, 'lasso')

    def test_phone_dark_lasso(self):
        self.shoot('phone-dark-lasso', True, 390, 844, 'lasso')

    def test_phone_light_open_drawing(self):
        self.shoot('phone-light-drawing-open', False, 390, 844, 'open')

    def test_desktop_light_scroll(self):
        self.shoot('desktop-light-reading', False, 1180, 740, None)

    def test_phone_light(self):
        self.shoot('phone-light', False, 390, 844, None)

    def test_phone_dark_pen(self):
        self.shoot('phone-dark', True, 390, 844, 'pen')

    # LUMA_DEVICE_CLASS=tablet (set before start): the tablet shape, pen near.
    def test_tablet_light_pen(self):
        self.shoot('tablet-light', False, 1280, 800, 'pen')

    def test_tablet_dark_pen(self):
        self.shoot('tablet-dark', True, 1280, 800, 'pen')

    # Step 5: Pages and Canvas, the layout switch (phone: in the note's details).
    def test_desktop_light_pages(self):
        self.shoot('desktop-light-pages', False, 1180, 740, 'pages')

    def test_desktop_dark_canvas(self):
        self.shoot('desktop-dark-canvas', True, 1180, 740, 'canvas')

    def test_tablet_light_pages(self):
        self.shoot('tablet-light-pages', False, 1280, 800, 'pages')

    def test_tablet_dark_pages(self):
        self.shoot('tablet-dark-pages', True, 1280, 800, 'pages')

    def test_phone_light_pages(self):
        self.shoot('phone-light-pages', False, 390, 844, 'pages')

    def test_desktop_light_lined(self):
        self.shoot('desktop-light-lined', False, 1180, 740, 'lined')

    def test_desktop_dark_paper_menu(self):
        self.shoot('desktop-dark-paper-menu', True, 1180, 740, 'paper-menu')

    def test_tablet_light_grid_canvas(self):
        self.shoot('tablet-light-grid-canvas', False, 1280, 800, 'grid-canvas')

    def test_desktop_light_canvas_blocks(self):
        self.shoot('desktop-light-canvas-blocks', False, 1180, 740, 'blocks')

    def test_phone_dark_layout_menu(self):
        self.shoot('phone-dark-layout-menu', True, 390, 844, 'menu')


if __name__ == '__main__':
    unittest.main()
