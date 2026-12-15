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
from prairie_apps.notes_ink import (PAGE_MARGIN, PAPER_SIZES, TOOL_ROOM, ink_run, make_ctx, page_text_size, read_layer,  # noqa: E402
                                    write_run)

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


# A real stroke from the Surface Slim Pen (probe trace, 2026-12-10), moved to (200, 200): written fast.
# (event, ms, x, y, pressure, backlog [(ms, x, y)]); GTK leaves each motion event's own sample out of its
# backlog, so the event comes after it.
PEN_TRACE = [
    ('down', 0, 200.00, 200.00, 0.00, []),
    ('motion', 5, 199.74, 199.91, 0.01, [(1, 199.9, 199.9), (4, 199.9, 199.9)]),
    ('motion', 29, 198.42, 199.64, 0.03, [(11, 199.7, 199.8), (25, 198.8, 199.6)]),
    ('motion', 55, 196.22, 199.11, 0.07, [(35, 198.2, 199.5), (49, 196.5, 199.2)]),
    ('motion', 99, 193.49, 201.06, 0.07, [(58, 196.0, 199.1), (95, 193.8, 200.5)]),
    ('motion', 144, 188.56, 221.28, 0.07, [(104, 193.2, 201.6), (140, 188.9, 218.8)]),
    ('motion', 169, 190.41, 229.79, 0.08, [(150, 188.3, 223.4), (167, 189.6, 229.5)]),
    ('motion', 195, 198.24, 226.86, 0.08, [(174, 191.3, 229.8), (189, 196.7, 227.9)]),
    ('motion', 221, 206.16, 214.54, 0.08, [(199, 199.8, 225.5), (216, 205.6, 216.4)]),
    ('motion', 269, 197.36, 209.57, 0.11, [(224, 206.5, 212.6), (264, 198.8, 208.1)]),
    ('motion', 295, 188.12, 228.45, 0.14, [(273, 195.9, 211.5), (290, 188.8, 225.8)]),
    ('motion', 320, 195.51, 235.19, 0.18, [(301, 187.8, 230.6), (317, 193.1, 235.3)]),
    ('motion', 367, 231.41, 219.50, 0.26, [(324, 198.2, 234.7), (364, 229.5, 220.1)]),
    ('motion', 402, 238.09, 228.99, 0.31, [(370, 233.1, 219.4), (400, 237.9, 227.4)]),
    ('motion', 411, 238.89, 232.80, 0.33, [(408, 238.3, 230.4), (411, 238.5, 231.7)]),
    ('motion', 426, 241.61, 234.75, 0.02, [(416, 239.4, 233.6), (422, 240.7, 234.4)]),
    ('up', 429, 241.61, 234.75, 0.00, []),
]


class FakeMotion:
    """A motion controller with a pointer event, as GTK gives it on Wayland: the device says "mouse" for a pen
    too; only the event's tool tells them apart."""
    def __init__(self, pen, source=None): self.pen, self.source = pen, source or Gdk.InputSource.MOUSE
    def get_current_event_device(self): return self
    def get_current_event(self): return self
    def get_device_tool(self): return object() if self.pen else None
    def get_device(self): return self
    def get_source(self): return self.source


class FakePen:
    """What InkCanvas reads from its GestureStylus for one event."""
    T0 = 19828104

    class Coord:
        def __init__(self, t, x, y, p):
            self.time = t
            self.axes = [0.0] * 12
            self.axes[int(Gdk.AxisUse.X)], self.axes[int(Gdk.AxisUse.Y)] = x, y
            self.axes[int(Gdk.AxisUse.PRESSURE)] = p

    class Event:
        def __init__(self, t): self.t = t
        def get_time(self): return self.t

    def __init__(self, t, p, backlog=()):
        self.t, self.p = self.T0 + t, p
        self.backlog = [self.Coord(self.T0 + bt, bx, by, p) for bt, bx, by in backlog]

    def get_current_event(self): return self.Event(self.t)
    def get_axis(self, _axis): return True, self.p
    def get_backlog(self): return bool(self.backlog), self.backlog
    def get_device_tool(self): return None


def replay_pen(canvas, trace):
    """Feeds a probe trace through the canvas's stylus handlers; returns the samples a lossless canvas keeps."""
    want = []

    def keep(x, y, t):
        if not want or (x, y) != want[-1][:2]:   # an exact repeat only updates the last sample
            want.append((x, y, t))
    for kind, t, x, y, p, backlog in trace:
        pen = FakePen(t, p, backlog)
        if kind == 'down':
            canvas._on_proximity(pen, x, y)
            canvas._on_pen_down(pen, x, y)
            keep(x, y, t)
        elif kind == 'motion':
            canvas._on_pen_motion(pen, x, y)
            for bt, bx, by in backlog:
                keep(bx, by, bt)
            keep(x, y, t)
        else:
            canvas._on_pen_up(pen, x, y)
            keep(x, y, t)
    return want


class InkWindow(unittest.TestCase):
    size = (1180, 740)

    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_FIXTURE': str(ROOT / 'tests/fixtures/notes-v70.json'),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
            'LUMA_NOTES_PEN_TOOLS': os.path.join(tempfile.mkdtemp(prefix='notes-pen-tools-'), 'pen-tools.json'),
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
        Path(os.environ['LUMA_NOTES_PEN_TOOLS']).unlink(missing_ok=True)   # every test starts from the defaults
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

    def bar_control(self, name):
        found = [c for c in _descendants(self.w.format_toolbar.bar) if c.get_name() == name and c.get_mapped()]
        return found[0] if found else None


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
        tools = ['nt-tool-draw', 'nt-tool-undo', 'nt-tool-redo', 'nt-tool-take-photo', 'nt-tool-scan-documents',
                 'nt-tool-insert']
        # Done (the bar's end) is the way back to typing, with a pen or without.
        self.assertFalse(self.ink.has_pen())
        self.assertEqual([n for n in self.names() if n.startswith('nt-tool-')], tools + ['nt-tool-done'])
        # One bar: the pen tools' keys sit in its row, their details over it in the same glass (no island).
        bar = self.w.format_toolbar
        self.assertIs(bar.tools, self.w.markup)
        self.assertTrue(self.w.markup.keys.is_ancestor(bar.bar_row))
        self.assertTrue(self.w.markup.is_ancestor(bar.head_row))
        with mock.patch.object(self.ink, 'has_pen', return_value=True):   # a pen device too: a finger finds it
            self.w._render_tools()
            self.assertEqual([n for n in self.names() if n.startswith('nt-tool-')], tools + ['nt-tool-done'])
        self.w._render_tools()
        from prairie_apps.notes_lumaui import _children
        done = [c for c in _children(self.w.format_toolbar.bar_row) if c.get_name() == 'nt-tool-done'][0]
        done.bar_item.on_activate()
        pump()
        self.assertFalse(self.ink.tools_shown())
        self.assertFalse(self.w.markup.get_visible())
        self.w._toggle_draw()
        pump()
        self.w._toggle_draw()
        pump()
        self.assertFalse(self.w.markup.get_visible())
        self.assertFalse(self.ink.over.get_can_target())

    def test_corner_draw_toggle_for_any_pointer(self):
        toggle = self.w.draw_toggle
        self.assertEqual(toggle.get_name(), 'nt-draw')
        self.assertIs(toggle, self.w.corner.controls['states.0'])
        self.assertTrue(toggle.get_visible() and toggle.get_sensitive())
        self.assertFalse(toggle.get_active())
        toggle.set_active(True)              # markup without a pen: mouse, finger, any stylus
        pump()
        self.assertTrue(self.ink.drawing)
        self.assertTrue(self.ink.over.get_can_target())
        self.assertTrue(self.w.markup.get_visible())
        self.assertEqual(toggle.get_tooltip_text(), 'Type')
        toggle.set_active(False)             # typing
        pump()
        self.assertFalse(self.ink.tools_shown())
        self.assertFalse(self.w.markup.get_visible())
        self.ink.over.emit('pen-near', True)  # a pen that is noticed lights it too ...
        pump()
        self.assertTrue(toggle.get_active())
        self.w._toggle_draw()                 # ... and the toggle (or the bar's Draw) takes the tools away
        pump()
        self.assertFalse(toggle.get_active())
        self.assertFalse(self.ink.pen_mode)
        self.assertFalse(self.w.markup.get_visible())

    def test_pen_is_noticed_over_the_whole_note(self):
        # Hover: a look-only motion controller on the note's scroller, so a pen beside or below a short
        # note's text wakes the tools; a mouse does not.
        ctl = self.ink._pen_hover_ctl
        self.assertIs(ctl.get_widget(), self.w.body_scroll)

        self.ink._pen_hover(FakeMotion(pen=False), 5, 900)
        pump()
        self.assertFalse(self.w.markup.get_visible())
        self.ink._pen_hover(FakeMotion(pen=True), 5, 900)
        pump()
        self.assertTrue(self.w.markup.get_visible())

    def test_pen_keeps_every_sample_of_a_fast_real_stroke(self):
        # Nick's fast writing came out as gibberish: each motion event's own sample was dropped and a
        # smoothing filter lagged ~50 ms at every stroke start, then jumped to the lift point.
        from luma_appkit import InkCanvas
        canvas = InkCanvas()
        want = replay_pen(canvas, PEN_TRACE)
        strokes = canvas.layer.strokes()
        self.assertEqual(len(strokes), 1)
        got = strokes[0].points
        self.assertEqual(len(got), len(want))
        for (gx, gy, _p, _tilt, _dt), (wx, wy, _t) in zip(got, want):   # stored at 1/16 pt
            self.assertAlmostEqual(gx, wx, delta=1 / 32 + 1e-9)
            self.assertAlmostEqual(gy, wy, delta=1 / 32 + 1e-9)
        # timestamps: ms since the previous sample, from the pen's own clock
        self.assertEqual([p[4] for p in got], [0] + [b[2] - a[2] for a, b in zip(want, want[1:])])
        self.assertEqual(got[0][:2], (200.0, 200.0))        # starts where the tip touched
        for a, b in zip(got[-1][:2], (241.61, 234.75)):     # ends where it lifted
            self.assertAlmostEqual(a, b, delta=1 / 32)

    def test_light_pen_pressure_still_draws_a_solid_line(self):
        # The Slim Pen writes at pressure 0.02-0.6 (median 0.22): light writing must not thin to a hairline.
        from luma_appkit.ink import Stroke
        pen = Stroke('pen', 'ink', 3.0, ())
        self.assertGreater(pen.radius(0.02), 0.5 * pen.radius(1.0))
        self.assertGreater(pen.radius(0.22), 0.65 * pen.radius(1.0))
        self.assertAlmostEqual(pen.radius(1.0), 1.5)

    def test_pen_shows_no_cursor_and_no_hover_mark(self):
        from luma_appkit import InkCanvas
        canvas = InkCanvas()
        canvas._on_proximity(FakePen(0, 0.0), 10, 10)
        self.assertEqual(canvas.get_cursor().get_name(), 'none')
        self.assertFalse(hasattr(canvas, '_hover'))

        canvas._on_pointer_motion(FakeMotion(pen=True), 12, 12)
        self.assertEqual(canvas.get_cursor().get_name(), 'none')
        canvas._on_pointer_motion(FakeMotion(pen=False), 12, 12)
        self.assertIsNone(canvas.get_cursor())

    def test_a_pen_press_on_the_text_while_the_tools_show_is_ink(self):
        # The note's press gesture folds the tools for a mouse on the text. It took the pen for a mouse (its
        # device says so on Wayland), claimed the press, and the ink canvas never got a stroke over text.
        self.ink._pen_hover(FakeMotion(pen=True), 0, 0)
        pump()
        self.assertTrue(self.ink.tools_shown())
        (x, y, _w, h), _at = self.word_box('table')
        found = self.page.view.translate_coordinates(self.ink.frame, x + 4, y + h / 2)
        at = (found[1], found[2]) if len(found) == 3 else found

        class Press(FakeMotion):
            state = None
            def set_state(self, state): self.state = state
            def get_current_button(self): return 1
        pen, mouse = Press(pen=True), Press(pen=False)
        self.ink._edge_begin(pen, *at)
        self.assertEqual(pen.state, Gtk.EventSequenceState.DENIED, 'the pen press was kept from the ink')
        self.ink._edge_begin(mouse, *at)
        self.assertEqual(mouse.state, Gtk.EventSequenceState.CLAIMED)
        self.ink._edge = None

    def test_stylus_watch_steps_aside_for_the_ink_canvas(self):
        # GestureStylus stops every pen event it handles: while the tools show it must not see the pen,
        # or the ink canvas under it never gets a stroke.
        watch = self.ink._pen_watch_ctl
        self.assertEqual(watch.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.ink.over.emit('pen-near', True)
        pump()
        self.assertEqual(watch.get_propagation_phase(), Gtk.PropagationPhase.NONE)
        self.w._toggle_draw()                           # typing
        pump()
        self.assertEqual(watch.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.w._toggle_draw()                           # Draw with a mouse or finger
        self.assertEqual(watch.get_propagation_phase(), Gtk.PropagationPhase.NONE)

    def test_pen_press_sent_to_the_text_as_the_tools_come_up_is_ink(self):
        """The pen comes near and touches down at once: its first motion brought the tools (the ink canvas
        targetable), but GTK sends the press to the widget it picked at that motion, the text (no new pick
        until the next motion). The press reaches the text view's capture stylus gesture: ink, no caret."""
        class FakeStylus:                           # what GestureStylus hands its handlers
            def __init__(self, widget):
                self.widget, self.state = widget, None
            def get_widget(self):
                return self.widget
            def set_state(self, state):
                self.state = state
                return True
            def get_axis(self, _axis):
                return True, 0.7
            def get_current_event(self):
                return None
            def get_backlog(self):
                return False, []
        view, ink = self.page.view, self.ink
        late = ink._pen_late_ctl
        self.assertIs(late.get_widget(), view)
        self.assertEqual(late.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.assertTrue(late.get_stylus_only())
        self.w.set_focus(None)
        pump()
        caret = self.page.buffer.get_iter_at_mark(self.page.buffer.get_insert()).get_offset()
        strokes = len(ink.layer.strokes())
        ink._pen_hover(FakeMotion(pen=True), 0, 0)   # the first motion
        self.assertTrue(ink.tools_shown() and ink.over.get_can_target())
        (x, y, w, h), _at = self.word_box('table')
        gesture = FakeStylus(view)
        began = []
        begin = ink.over.begin
        with mock.patch.object(ink.over, 'begin', lambda *a, **k: (began.append(a[:2]), begin(*a, **k))):
            ink._pen_late_down(gesture, x, y + h / 2)
        self.assertEqual(gesture.state, Gtk.EventSequenceState.CLAIMED, 'the text kept the pen press')
        for k in range(1, 12):
            ink._pen_watch_motion(gesture, x + 6 * k, y + h / 2 + (k % 3))
        ink._pen_watch_up(gesture, x + 66, y + h / 2)
        pump()
        self.assertEqual(len(ink.layer.strokes()), strokes + 1, 'the pen press did not draw')
        fx, fy = view.translate_coordinates(ink.frame, x, y + h / 2)[-2:]
        sx, sy = ink.frame.to_sheet(fx, fy)
        self.assertEqual(len(began), 1)
        self.assertLess(math.hypot(began[0][0] - sx, began[0][1] - sy), 0.5, 'the stroke started away from the pen')
        self.assertFalse(view.is_focus(), 'the pen press put a caret in the text')
        self.assertEqual(self.page.buffer.get_iter_at_mark(self.page.buffer.get_insert()).get_offset(), caret)
        self.assertFalse(ink._forwarding)
        # with the tools away the watch on the note forwards a pen's first stroke: this one stays out
        ink._last_pen -= 10
        ink._key(None, Gdk.KEY_a, 0, 0)            # typing puts the tools away
        pump()
        self.assertFalse(ink.over.get_can_target())
        ink._pen_late_down(FakeStylus(view), x, y)
        self.assertFalse(ink._forwarding)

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

    def test_finger_tap_on_text_types_and_the_pen_brings_the_tools_back(self):
        # The pen woke the tools and was put away; a finger types (Apple Notes, only the pen draws).
        self.ink._pen_watch(None, 0, 0)            # GestureStylus proximity: the pen comes into range
        pump()
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())
        self.assertTrue(self.ink.has_pen())
        (x, y, w, h), at = self.word_box('table')
        fx, fy = self.page.view.translate_coordinates(self.ink.frame, x + w / 2, y + h / 2)[-2:]
        self.assertEqual(self.ink.touch_tap(fx, fy), 'none')    # the pen was just here: the writing hand
        self.assertTrue(self.ink.tools_shown())
        self.ink._last_pen -= 10
        self.assertEqual(self.ink.touch_tap(fx, fy), 'text')
        pump()
        self.assertFalse(self.ink.tools_shown())
        self.assertFalse(self.w.markup.get_visible())
        self.assertFalse(self.ink.over.get_can_target())
        self.assertTrue(self.page.view.is_focus())              # the keyboard
        caret = self.page.buffer.get_iter_at_mark(self.page.buffer.get_insert())
        self.assertEqual(caret.get_line(), self.page.buffer.get_iter_at_offset(at).get_line())
        self.ink._pen_watch(None, 0, 0)            # the pen comes back: just write
        pump()
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())
        self.assertTrue(self.ink.over.get_can_target())

    def test_mouse_click_on_text_folds_the_pen_tools(self):
        # The pen woke the tools; a mouse click on the text types again (as a finger tap does).
        self.ink._pen_watch(None, 0, 0)
        pump()
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())
        strokes = len(self.ink.layer.strokes())
        # Empty space: nothing.
        buffer, view = self.page.buffer, self.page.view
        top, line_h = view.get_line_yrange(buffer.get_end_iter())
        press_drag(self.ink, view.get_width() / 2, top + line_h + 400, 0, 0)
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())
        (x, y, w, h), at = self.word_box('table')
        press = press_drag(self.ink, x + w / 2, y + h / 2, 0, 0)
        self.assertEqual(press.state, Gtk.EventSequenceState.CLAIMED)
        self.assertFalse(self.ink.tools_shown())
        self.assertFalse(self.w.markup.get_visible())
        self.assertFalse(self.ink.over.get_can_target())
        self.assertTrue(view.is_focus())
        caret = buffer.get_iter_at_mark(buffer.get_insert())
        self.assertEqual(caret.get_line(), buffer.get_iter_at_offset(at).get_line())
        self.assertEqual(len(self.ink.layer.strokes()), strokes)    # the click left no dot
        # Draw mode: a mouse drag over the text still draws; a click on it folds the tools.
        self.w._toggle_draw()
        pump()
        self.assertTrue(self.ink.drawing)
        press_drag(self.ink, x, y + h + 2, 80, 6, steps=6)
        pump(.3)
        self.assertEqual(len(self.ink.layer.strokes()), strokes + 1)
        self.assertTrue(self.ink.tools_shown())
        press_drag(self.ink, x + w / 2, y + h / 2, 0, 0)
        self.assertFalse(self.ink.tools_shown())
        self.assertFalse(self.ink.drawing)
        self.assertTrue(view.is_focus())
        self.assertEqual(len(self.ink.layer.strokes()), strokes + 1)

    def test_tools_and_undo(self):
        self.w._toggle_draw()
        self.w._ink_tool('highlighter')
        self.assertEqual(self.ink.over.tool, 'highlighter')
        self.w._ink_colour('#3ccf7c')
        self.assertEqual(self.ink.over.ink, '#3ccf7c61')       # the highlighter's opacity (38 %) rides along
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
        self.assertTrue(self.bar_control('nt-tool-delete-selection').get_sensitive())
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
        self.assertEqual(len(self.w.markup.width_buttons), 3)   # widths and colours sit in the bar
        self.assertEqual(len(self.w.markup.colour_buttons), 3)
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
        self.assertEqual(self.ink.set_zoom(999), 64.0)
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

    def test_canvas_zoom_holds_the_point_under_the_fingers(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        frame, scroller = self.ink.frame, self.w.body_scroll
        h, v = scroller.get_hadjustment(), scroller.get_vadjustment()
        h.set_value(h.get_value() + 200)
        pump(.2)
        spot = (300.0, 200.0)                                   # in the window's view of the note
        def under():
            return self.ink.sheet_point(h.get_value() + spot[0], v.get_value() + spot[1])
        before = under()
        for zoom in (2.0, 3.1, 1.2):
            self.ink.set_zoom(zoom, at=(h.get_value() + spot[0], v.get_value() + spot[1]))
            pump(.4)
            self.assertAlmostEqual(frame.scale, zoom)
            self.assertEqual(frame.lag, (0.0, 0.0))
            for a, b in zip(under(), before):
                self.assertAlmostEqual(a, b, delta=1.5)
        # A tool's width looks the same at any zoom: the stroke stores width / zoom.
        self.ink.set_zoom(2.0)
        pump(.4)
        self.ink.set_style(width=6.0)
        x, y = frame.to_sheet(h.get_value() + 400, v.get_value() + 300)
        draw(self.ink.over, line(x, y, x + 40, y + 10))
        self.assertAlmostEqual(self.ink.layer.strokes()[-1].width, 3.0)

    def test_scroll_and_pages_zoom_scales_the_column_never_rewraps_it(self):
        """Zoomed in a little, Scroll and Pages show the same column bigger, in the middle: the text keeps
        its lines and the frame its zoomed column's width. The clamp around the note was lifted to the whole
        pane, the frame got the pane and the column sat at its left edge, so what was under the fingers
        jumped sideways when they lifted (64 px at 120 %)."""
        for layout in ('scroll', 'pages'):
            self.w._set_ink_layout(layout)
            pump(.5)
            self.ink.set_zoom(1.0)
            pump(.4)
            frame, view = self.ink.frame, self.ink.view
            column, lines = view.get_width(), self.page.buffer.get_line_count()
            first = view.get_iter_at_location(*view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, column - 4, 40))[1]
            for zoom in (1.2, 1.6):
                self.ink.set_zoom(zoom)
                pump(.5)
                self.assertEqual(view.get_width(), column, f'{layout} at {zoom}: the text wrapped again')
                again = view.get_iter_at_location(*view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, column - 4, 40))[1]
                self.assertEqual(again.get_offset(), first.get_offset(), f'{layout} at {zoom}: the lines moved')
                self.assertLessEqual(frame.get_width(), frame.measure(Gtk.Orientation.HORIZONTAL, -1)[1] + 1,
                                     f'{layout} at {zoom}: the frame is wider than its zoomed column')
            self.ink.set_zoom(1.0)
            pump(.4)
            self.assertEqual(self.page.buffer.get_line_count(), lines)

    def test_canvas_dots_are_drawn_once_not_every_frame(self):
        # A pen stroke redraws the ink canvas and GTK snapshots the frame again each frame: the dots
        # (thousands of nodes, ~6 ms in Python on a Surface) come from a cached node.
        self.w._set_ink_layout('canvas')
        pump(.5)
        frame = self.ink.frame
        calls = []
        dots = frame._dots
        frame._dots = lambda *a: (calls.append(1), dots(*a))
        try:
            frame._bg_key = None
            for _ in range(3):
                frame.do_snapshot(Gtk.Snapshot())
            self.assertEqual(len(calls), 1)
            first = frame._bg_node
            self.ink.set_zoom(2.0)
            pump(.4)
            frame.do_snapshot(Gtk.Snapshot())
            self.assertGreater(len(calls), 1)               # a zoom draws them again...
            self.assertIsNot(frame._bg_node, first)
            drawn = len(calls)
            frame.do_snapshot(Gtk.Snapshot())
            self.assertEqual(len(calls), drawn)             # ...once
        finally:
            del frame._dots

    def test_pinch_on_the_canvas_zooms_about_the_fingers(self):
        # The point under the fingers stays under them.
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, scroller = self.ink, self.w.body_scroll
        h, v = scroller.get_hadjustment(), scroller.get_vadjustment()
        h.set_value(h.get_value() + 200)
        pump(.2)
        at = (h.get_value(), v.get_value())

        # (real fingers: notes_touch_runtime.py under the touch rig)
        f0 = (h.get_value() + 300.0, v.get_value() + 200.0)
        held = ink.sheet_point(*f0)
        ink.pinch_begin(f0)
        ink.pinch_move(2.0, f0)
        ink.pinch_end()
        pump(.4)
        self.assertAlmostEqual(ink.frame.zoom, 2.0)
        frame = ink.frame
        fx, fy = frame.from_sheet(held[0] + frame.offset[0], held[1] + frame.offset[1])
        self.assertAlmostEqual(fx - h.get_value(), 300.0, delta=2)
        self.assertAlmostEqual(fy - v.get_value(), 200.0, delta=2)

    def test_there_is_always_a_way_out_of_typing(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        buffer, view = page.buffer, page.view
        top, line_h = view.get_line_yrange(buffer.get_end_iter())
        lines, blocks = buffer.get_line_count(), len(page.place_blocks())
        # A tap on empty space starts a block; leaving it empty takes it away again.
        self.assertTrue(ink.type_at(24, top + line_h + 3 * ink._body_line()))
        pump(.2)
        self.assertTrue(view.has_focus())
        self.assertEqual(len(page.place_blocks()), blocks + 1)
        self.assertTrue(ink.leave_text())
        pump(.2)
        self.assertFalse(view.has_focus())
        self.assertEqual((buffer.get_line_count(), len(page.place_blocks())), (lines, blocks))
        # A block written in stays; Esc leaves typing.
        ink.type_at(24, top + line_h + 3 * ink._body_line())
        buffer.insert_at_cursor('Kept')
        pump(.2)
        self.assertTrue(ink._key(None, Gdk.KEY_Escape, 0, 0))
        self.assertFalse(view.has_focus())
        self.assertIn('Kept', buffer.get_text(*buffer.get_bounds(), True))
        # The Draw toggle and a layout change leave typing too.
        view.grab_focus()
        pump(.1)
        ink.set_markup(True)
        self.assertFalse(view.has_focus())
        ink.set_markup(False)
        view.grab_focus()
        pump(.1)
        self.w._set_ink_layout('pages')
        pump(.3)
        self.assertFalse(view.has_focus())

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
        self.assertIn('at', under.anchor)                         # Canvas ink is free ink
        before = self.shown_at(under)
        k, bx, by, _bw = ink.block_at_edge(x + 1, y + 2)
        ink.move_block(k, bx - 203, by + 3 * row)
        pump(.8)
        _line, nx, ny, _nw = page.place_blocks()[-1]
        self.assertEqual((nx, ny), (bx - 200, by + 3 * row))
        under = ink.layer.strokes()[-1]
        after = self.shown_at(under)
        self.assertAlmostEqual(after[0] - before[0], -200, delta=3)
        self.assertAlmostEqual(after[1] - before[1], 3 * row, delta=3)
        self.w._set_ink_layout('scroll')
        pump(.4)
        self.assertEqual(self.w.document_layout.places, {})       # Scroll reads the blocks in order

    def test_caret_on_an_empty_last_line_in_a_block_shows_in_the_block(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        buffer, view = self.page.buffer, self.page.view
        top, height = view.get_line_yrange(buffer.get_end_iter())
        row = self.ink._body_line()

        def caret():
            where = view.get_iter_location(buffer.get_iter_at_mark(buffer.get_insert()))
            return view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, where.x, where.y)

        self.assertTrue(self.ink.type_at(611, top + height + 4.4 * row))
        pump(.8)
        _first, x, y, _w = self.page.place_blocks()[-1]
        shown_x, shown_y = caret()                      # before the first letter: where it will go
        self.assertAlmostEqual(shown_x, x, delta=2)
        self.assertAlmostEqual(shown_y, y, delta=3)
        buffer.insert_at_cursor('One line')
        pump(.6)
        _x, line_y = caret()
        buffer.insert_at_cursor('\n')                 # a new, empty last line in the block
        pump(.8)
        shown_x, shown_y = caret()
        self.assertAlmostEqual(shown_x, x, delta=2)
        self.assertGreater(shown_y, line_y + row / 2)
        buffer.insert_at_cursor('Two')
        pump(.6)
        self.assertAlmostEqual(caret()[1], shown_y, delta=3)   # typing does not move the line
        self.w._set_ink_layout('scroll')
        pump(.5)
        self.assertLess(caret()[0], x - 100)            # Scroll: the text column again

    def test_title_sits_on_the_first_page_not_the_canvas(self):
        head, frame = self.w.note_head, self.ink.frame
        self.assertIs(head.get_parent(), self.w.head_slot)
        self.w._set_ink_layout('canvas')          # Canvas: the window's header names the note, not the board
        pump(.4)
        self.assertFalse(head.get_visible())
        self.assertIsNot(head.get_parent(), frame)
        self.assertEqual(frame.head_h, 0.0)
        for layout in ('pages',):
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

    def test_a_line_started_above_open_space_ink_keeps_it_with_its_paragraph(self):
        (x, y, w, h), at = self.word_box('Two mics')
        draw(self.ink.over, line(x, y + h + 24, x + 120, y + h + 40))
        self.ink._last_stroke = None
        stroke = self.ink.layer.strokes()[-1]
        self.assertIn('after', stroke.anchor)
        before = self.shown_at(stroke)
        buffer = self.page.buffer
        buffer.insert(buffer.get_iter_at_offset(at), 'Fresh\n')   # a new line at the paragraph's start
        pump(.3)
        where = self.shown_at(stroke)
        (_x, y2, _w, h2), _ = self.word_box('Two mics')
        self.assertAlmostEqual(where[1] - before[1], y2 - y, delta=1)   # it went down with its paragraph
        note, _layer = self.saved_layer()
        self.page.load(note.body, note.runs)
        pump(.3)
        again = self.ink.layer.strokes()[-1]
        self.assertAlmostEqual(self.shown_at(again)[1], where[1], delta=2)

    def free_spot(self, stroke):
        x, y = self.shown_at(stroke)
        return x - self.ink.frame.offset[0], y - self.ink.frame.offset[1]

    def test_canvas_frees_text_anchored_ink_where_it_shows(self):
        """Ink saved anchored to a paragraph (an older Notes, or drawn in Scroll) is freed on a Canvas where
        it shows, found by its context like any anchor; once, and then it stays put."""
        self.w._set_ink_layout('canvas')
        pump(.5)
        ox, oy = self.ink.frame.offset
        draw(self.ink.over, line(ox + 40, oy + 300, ox + 160, oy + 320))
        self.ink._last_stroke = None
        stroke_id = self.ink.layer.strokes()[-1].id
        self.assertIn('at', self.ink.layer.items[stroke_id]['anchor'])
        note, layer = self.saved_layer()
        body = note.body
        room, mics = body.index('The room'), body.index('Two mics')
        # Saved by a Notes that kept the offset but not the context: the context is the "Two mics" paragraph.
        layer.items[stroke_id]['anchor'] = {'after': [room, make_ctx(body, mics)], 'd': [40, 6]}
        layer._strokes.clear()
        runs = tuple(write_run(layer, self.ink.directory) if r.get('style') == 'ink' else r for r in note.runs)
        self.page.load(body, runs)
        pump(1.2)
        anchor = self.ink.layer.items[stroke_id]['anchor']
        self.assertEqual(list(anchor), ['at'])
        (_x, my, _w, mh), _ = self.word_box('Two mics')
        self.assertGreater(anchor['at'][1], my + mh)                # below "Two mics", where it was drawn
        spot = self.free_spot(self.ink.layer.strokes()[-1])
        buffer = self.page.buffer
        buffer.insert(buffer.get_start_iter(), 'A new line\n\n')   # typing above never moves it
        pump(.5)
        self.assertEqual(self.free_spot(self.ink.layer.strokes()[-1]), spot)
        note, layer = self.saved_layer()
        self.assertEqual(layer.items[stroke_id]['anchor'], anchor)
        self.page.load(note.body, note.runs)                        # idempotent
        pump(1.0)
        self.assertEqual(self.ink.layer.items[stroke_id]['anchor'], anchor)
        self.assertEqual(self.free_spot(self.ink.layer.strokes()[-1]), spot)

    def test_canvas_growing_left_keeps_the_view_still(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        frame = self.ink.frame
        hadj = self.w.body_scroll.get_hadjustment()
        hadj.set_value(400)
        pump(.2)
        ox, oy = frame.offset
        before = hadj.get_value()
        left = frame._room[0] + ox                     # the room's left edge, in canvas coordinates
        draw(self.ink.over, line(left - 200, oy + 40, left - 120, oy + 60))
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

    def test_a_finger_tap_on_a_shrunk_drawing_opens_it(self):
        (x, y, w, h), _ = self.word_box('Two mics')
        draw(self.ink.over, line(x, y + h + 40, x + 560, y + h + 90))
        self.ink._last_stroke = None
        self.resize(600, 740)
        self.ink.shrunk_at(0, 0)
        self.assertTrue(self.ink.shrunk)
        (x0, y0, x1, y1), ids = self.ink.shrunk[0]
        fx, fy = self.ink.frame.from_sheet((x0 + x1) / 2, (y0 + y1) / 2)

        opened = []
        with mock.patch.object(self.ink, 'open_full_size', side_effect=opened.append):
            self.assertEqual(self.ink.touch_tap(fx, fy), 'drawing')   # a finger tap opens it full size
        self.assertEqual(opened, [ids])


class Press:
    """A press for the sheet's CAPTURE drag gesture, at (x, y) in the frame's coordinates (a mouse)."""
    def __init__(self, x, y, alt=False):
        self.x, self.y, self.state, self.alt = x, y, None, alt
    def get_current_button(self):
        return 1
    def get_device(self):
        return None
    def get_current_event_state(self):
        return Gdk.ModifierType.ALT_MASK if self.alt else Gdk.ModifierType(0)
    def set_state(self, state):
        self.state = state
    def get_start_point(self):
        return True, self.x, self.y


def press_drag(ink, x, y, dx, dy, steps=4, alt=False):
    """Press at (x, y) in the view's units and drag by (dx, dy) frame pixels; returns the press."""
    frame = ink.frame
    fx, fy = frame.from_sheet(frame.offset[0] + x, frame.offset[1] + y)
    press = Press(fx, fy, alt)
    ink._edge_begin(press, fx, fy)
    for k in range(1, steps + 1):
        ink._edge_update(press, dx * k / steps, dy * k / steps)
        pump(.1)
    ink._edge_end(press, dx, dy)
    pump(.4)
    return press


class MediaTest(InkWindow):
    """Pictures and recordings on Scroll, Pages and Canvas."""

    def saved(self):
        self.w._flush_save()
        return self.w.store.get_note('3')

    def empty_spot(self, x=320, rows=3):
        buffer, view = self.page.buffer, self.page.view
        top, line_h = view.get_line_yrange(buffer.get_end_iter())
        return x, top + line_h + rows * self.ink._body_line()

    def shown(self, picture):
        return self.ink._picture_at(*self.centre(picture))[1]

    def centre(self, picture):
        ok, b = picture.compute_bounds(self.page.view)
        line = self.page.picture_line(picture)
        return b.get_x() + b.get_width() / 2, b.get_y() + b.get_height() / 2 + self.ink._line_dy(line)

    def test_picture_dropped_on_canvas_is_a_block_you_move_and_resize(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        x, y = self.empty_spot()
        self.assertTrue(ink.place_at(x, y))
        self.w._choose_picture_file()                  # the fixture's Image command: a sample picture
        pump(.8)
        picture = page.pictures[-1]
        line = page.picture_line(picture)
        block = [b for b in page.place_blocks() if b[0] == line]
        self.assertEqual(len(block), 1)
        _line, bx, by, bw = block[0]
        self.assertAlmostEqual(bx, x, delta=4)
        self.assertLessEqual(picture.get_width(), bw)  # no wider than its block
        px, py, pw, ph = self.shown(picture)
        self.assertAlmostEqual(px, bx, delta=2)
        # Drag the picture: its block goes with it, on the grid.
        row = ink._body_line()
        scale = ink.frame.scale
        press = press_drag(ink, px + pw / 2, py + ph / 2, 96 * scale, 4 * row * scale)
        self.assertEqual(press.state, Gtk.EventSequenceState.CLAIMED)
        self.assertIs(page.chosen, picture)
        _line, nx, ny, nw = [b for b in page.place_blocks() if b[0] == line][0]
        self.assertEqual(nx, bx + 96)
        self.assertAlmostEqual(ny, by + 4 * row, delta=1)
        px, py, pw, ph = self.shown(picture)
        self.assertAlmostEqual(px, nx, delta=2)
        # Its corner scales it, the aspect kept (the drag projected on the diagonal); the block follows.
        press_drag(ink, px + pw - 2, py + ph - 2, -100 * scale, 0)
        pump(.4)
        self.assertAlmostEqual(picture.width, pw - 100 * pw * pw / (pw * pw + ph * ph), delta=2)
        self.assertAlmostEqual(picture.get_height() / picture.get_width(), ph / pw, delta=0.02)
        self.assertEqual(self.shown(picture)[:2], (px, py))         # the opposite corner stays put
        self.assertEqual([b for b in page.place_blocks() if b[0] == line][0][3], max(120, picture.width))
        self.assertAlmostEqual(picture.get_width(), picture.width, delta=1)
        # Saved as a picture in the text (older apps show it in reading order) inside a placed block.
        note = self.saved()
        image = [r for r in note.runs if r['style'] == 'image'][-1]
        place = [r for r in note.runs if r['style'] == 'place' and r['start'] <= image['start'] < r['end']]
        self.assertEqual(len(place), 1)
        self.assertEqual(image.get('width'), picture.width)
        self.assertEqual(note.body[image['start']], '\ufffc')

    def test_chosen_picture_turns_and_changes_layers(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        x, y = self.empty_spot()
        self.assertTrue(ink.place_at(x, y))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        px, py, pw, ph = self.shown(picture)
        press_drag(ink, px + pw / 2, py + ph / 2, 0, 0)
        self.assertIs(page.chosen, picture)
        names = {child.get_name() for child in _descendants(self.w.format_toolbar)}
        self.assertTrue({'nt-picture-rotate', 'nt-picture-bring-forward', 'nt-picture-send-backward',
                         'nt-picture-delete-picture', 'nt-picture-crop', 'nt-picture-style',
                         'nt-picture-done'} <= names, names)
        # The handle above its top turns it about its middle; near a right angle it settles on it.
        scale = ink.frame.scale
        gap = 30 / scale
        press_drag(ink, px + pw / 2, py - gap, (pw / 2 + 3) * scale, (ph / 2 + gap) * scale, steps=6)
        self.assertEqual(picture.rotation, 90)
        self.assertEqual(self.shown(picture), (px, py, pw, ph))   # the text keeps its box
        self.w._turn_picture(picture)
        self.assertEqual(picture.rotation, 180)
        self.assertTrue(page.restack(picture, 1))                   # in front of the text
        self.assertEqual(picture.z, 1)
        if os.environ.get('NOTES_INK_SHOTS'):
            page.restack(picture, -1)
            self.w._turn_picture(picture)                           # 270, behind the text, chosen
            picture.set_rotation(200)
            pump(.4)
            fx, fy = ink.frame.from_sheet(ink.frame.offset[0] + px - 300, ink.frame.offset[1] + py - 200)
            self.w.body_scroll.get_hadjustment().set_value(fx)
            self.w.body_scroll.get_vadjustment().set_value(fy)
            pump(.4)
            render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / 'picture-turned.png')
            picture.set_rotation(180)
            page.restack(picture, 1)
        note = self.saved()
        image = [r for r in note.runs if r['style'] == 'image'][-1]
        self.assertEqual((image.get('rot'), image.get('z')), (180, 1))
        self.page.load(note.body, note.runs)
        pump(.6)
        again = self.page.pictures[-1]
        self.assertEqual((again.rotation, again.z), (180, 1))
        self.assertTrue(page.restack(again, -1))                    # behind the text again
        self.assertEqual(again.z, 0)
        self.assertFalse(page.restack(again, -1))
        page.choose_picture(again, show_bar=False)
        ex, ey = self.empty_spot(x=40, rows=12)
        press_drag(ink, ex, ey, 0, 0)                               # a press elsewhere lets go of it
        self.assertIsNone(page.chosen)
        names = {child.get_name() for child in _descendants(self.w.format_toolbar)}
        self.assertNotIn('nt-picture-rotate', names)

    # ── picture editing (notes_picture_edit): the bar, the Style panel, crop, undo, snapping ──
    def sheet_picture(self, layout='canvas'):
        self.w._set_ink_layout(layout)
        pump(.5)
        x, y = self.empty_spot()
        self.assertTrue(self.ink.place_at(x, y))
        self.w._choose_picture_file()
        pump(.8)
        return self.page.pictures[-1]

    def shot(self, name):
        if os.environ.get('NOTES_INK_SHOTS'):
            pump(.7)                                   # a pan to keep the chosen picture in sight settles
            render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / name)

    def theme(self):
        return 'dark' if Adw.StyleManager.get_default().get_dark() else 'light'

    def look(self):
        return [r for r in self.saved().runs if r['style'] == 'image'][-1]

    def bar_names(self):
        return {child.get_name() for child in _descendants(self.w.format_toolbar)}

    def into_view(self, picture):
        cx, cy = self.centre(picture)
        fx, fy = self.ink.frame.from_sheet(self.ink.frame.offset[0] + cx, self.ink.frame.offset[1] + cy)
        s = self.w.body_scroll
        s.get_hadjustment().set_value(fx - s.get_width() / 2)
        s.get_vadjustment().set_value(fy - s.get_height() / 2)
        pump(.4)

    def test_picture_bar_style_crop_and_undo(self):
        picture = self.sheet_picture()
        ink, page, edit = self.ink, self.page, self.ink.pictures
        px, py, pw, ph = self.shown(picture)
        press_drag(ink, px + pw / 2, py + ph / 2, 0, 0)            # a click chooses it
        self.assertIs(page.chosen, picture)
        self.assertTrue({'nt-picture-delete-picture', 'nt-picture-replace-picture', 'nt-picture-crop',
                         'nt-picture-rotate', 'nt-picture-flip', 'nt-picture-style', 'nt-picture-duplicate',
                         'nt-picture-copy-picture', 'nt-picture-done'} <= self.bar_names(), self.bar_names())
        self.into_view(picture)
        self.shot(f'picture-{self.theme()}-chosen.png')
        # Style grows the bar into its panel; every choice shows at once and is one undo step.
        style = next(c for c in _descendants(self.w.format_toolbar) if c.get_name() == 'nt-picture-style')
        style.activate() if not isinstance(style, Gtk.Button) else style.emit('clicked')
        pump(.4)

        def press(name):
            found = [c for c in _descendants(self.w) if c.get_name() == name]
            self.assertTrue(found, name)
            found[0].set_active(True)
            pump(.05)
        press('nt-picture-border-medium')
        press('nt-picture-border-red')
        press('nt-picture-shadow-strong')
        press('nt-picture-rounding-large')
        self.assertEqual((picture.border, picture.shadow, picture.rounding), ((5, '#ff5a4f'), 2, 2))
        self.shot(f'picture-{self.theme()}-style.png')
        edit.flip(picture)
        run = self.look()
        self.assertEqual((run['border'], run['shadow'], run['round'], run['flip']), ([5, '#ff5a4f'], 2, 2, 1))
        for _ in range(5):
            self.assertTrue(self.w._picture_undo())
        self.assertEqual((picture.border[0], picture.shadow, picture.rounding, picture.flip), (0, 1, 1, False))
        self.assertTrue(self.w._picture_undo(redo=True))
        self.assertEqual(picture.border, (5, 'ink'))
        self.assertNotIn('shadow', self.look())
        # Crop: handles on the edges, Crop/Cancel in the bar; the part kept stays where it was.
        page.choose_picture(picture, show_bar=False)
        edit.crop_begin(picture)
        self.w._render_tools()
        self.assertIn('nt-picture-apply-crop', self.bar_names())
        px, py, pw, ph = self.shown(picture)
        scale = ink.frame.scale
        press_drag(ink, px + 1, py + ph / 2, pw * 0.4 * scale, 0)  # the left edge in by 40 %
        press_drag(ink, px + pw / 2, py + ph - 1, 0, -ph * 0.2 * scale)
        self.assertAlmostEqual(edit.crop['box'][0], 0.4, delta=0.02)
        self.assertAlmostEqual(edit.crop['box'][3], 0.8, delta=0.02)
        self.shot(f'picture-{self.theme()}-crop.png')
        self.w._picture_crop_apply()
        pump(.5)
        self.assertIsNone(edit.crop)
        self.assertAlmostEqual(picture.crop[0], 0.4, delta=0.02)
        nx, ny, nw, nh = self.shown(picture)
        self.assertAlmostEqual(nw, pw * 0.6, delta=3)
        self.assertAlmostEqual(nx, px + pw * 0.4, delta=3)          # the kept part did not move
        self.assertAlmostEqual(ny, py, delta=3)
        self.assertEqual(len(self.look()['crop']), 4)
        self.assertTrue(self.w._picture_undo())
        self.assertIsNone(picture.crop)
        # Duplicate, delete and their undo; Replace keeps size and turn.
        before = len(page.pictures)
        copy = edit.duplicate(picture)
        self.assertEqual(len(page.pictures), before + 1)
        self.assertIs(page.chosen, copy)
        self.assertEqual(copy.border, picture.border)
        self.assertTrue(self.w._picture_undo())
        self.assertEqual(len(page.pictures), before)
        edit.rotate_quarter(picture)
        edit.delete(picture)
        self.assertEqual(len(page.pictures), before - 1)
        self.assertTrue(self.w._picture_undo())
        pump(.4)
        back = page.pictures[-1]
        self.assertEqual((len(page.pictures), back.rotation, back.border), (before, 90, (5, 'ink')))
        import cairo, io
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 300, 100)
        out = io.BytesIO()
        surface.write_to_png(out)
        width, shown = back.width, back.get_width()
        edit.replace(back, page._store_picture(out.getvalue()))
        pump(.4)
        self.assertEqual((back.rotation, back.width, back.get_width()), (90, width, shown))
        self.assertAlmostEqual(back.natural[0] / back.natural[1], 3.0, delta=0.05)

    def key(self, keyval, state=Gdk.ModifierType(0)):
        return self.w.picture_keys.emit('key-pressed', keyval, 0, state)

    def test_chosen_picture_hides_the_caret_and_takes_the_keys(self):
        picture = self.sheet_picture()
        ink, page, view = self.ink, self.page, self.page.view
        view.grab_focus()
        pump(.1)
        self.assertTrue(view.get_cursor_visible())
        px, py, pw, ph = self.shown(picture)
        press_drag(ink, px + pw / 2, py + ph / 2, 0, 0)            # a click chooses it, the text keeps focus
        self.assertIs(page.chosen, picture)
        self.assertTrue(view.has_focus())
        self.assertFalse(view.get_cursor_visible())                 # no caret blinking beside it
        line = page.picture_line(picture)

        def place():
            return next((x, y) for first, x, y, _w in page.place_blocks() if first == line)
        x0, y0 = place()
        body = page.buffer.get_text(*page.buffer.get_bounds(), True)
        caret = page.buffer.get_iter_at_mark(page.buffer.get_insert()).get_offset()
        # Arrows nudge it 1 px, Shift 10 px (Freeform); each is one undo step. The caret never moves.
        self.assertTrue(self.key(Gdk.KEY_Right))
        self.assertTrue(self.key(Gdk.KEY_Down, Gdk.ModifierType.SHIFT_MASK))
        pump(.2)
        self.assertEqual(place(), (x0 + 1, y0 + 10))
        self.assertTrue(self.key(Gdk.KEY_Left, Gdk.ModifierType.SHIFT_MASK))
        self.assertEqual(place(), (x0 - 9, y0 + 10))
        self.assertTrue(self.w._picture_undo())
        self.assertEqual(place(), (x0 + 1, y0 + 10))
        # Typing goes to the picture, not into the text at a hidden caret.
        self.assertTrue(self.key(Gdk.KEY_a))
        self.assertTrue(self.key(Gdk.KEY_Return))
        self.assertEqual(page.buffer.get_text(*page.buffer.get_bounds(), True), body)
        self.assertEqual(page.buffer.get_iter_at_mark(page.buffer.get_insert()).get_offset(), caret)
        # Ctrl+D duplicates (the copy is chosen), Delete removes it, Esc lets go: the caret is back.
        count = len(page.pictures)
        self.assertTrue(self.key(Gdk.KEY_d, Gdk.ModifierType.CONTROL_MASK))
        pump(.3)
        self.assertEqual(len(page.pictures), count + 1)
        self.assertIsNot(page.chosen, picture)
        self.assertFalse(view.get_cursor_visible())
        self.assertTrue(self.key(Gdk.KEY_Delete))
        pump(.3)
        self.assertEqual(len(page.pictures), count)
        self.assertIsNone(page.chosen)
        self.assertTrue(view.get_cursor_visible())
        page.choose_picture(picture, show_bar=False)
        self.assertFalse(view.get_cursor_visible())
        self.assertTrue(self.key(Gdk.KEY_Escape))
        self.assertIsNone(page.chosen)
        self.assertTrue(view.get_cursor_visible())
        self.assertFalse(self.key(Gdk.KEY_a))                       # nothing chosen: typing as ever
        # A field keeps its own keys while a picture is chosen.
        page.choose_picture(picture, show_bar=False)
        with mock.patch.object(self.w, 'get_focus', return_value=Gtk.Entry()):
            self.assertFalse(self.key(Gdk.KEY_Delete))
            self.assertFalse(self.key(Gdk.KEY_Left))
        self.assertIs(page.chosen, picture)

    def bar_top(self):
        ok, bounds = self.w.format_toolbar.bar.compute_bounds(self.w.body_scroll)
        self.assertTrue(ok)
        return bounds.get_y()

    def picture_on_screen(self, picture):
        """(top, bottom) of the chosen picture in the note's scroller."""
        cx, cy, w, h, _rot = self.ink.pictures.box(picture)
        ok, top = self.page.view.compute_point(self.w.body_scroll, Graphene.Point().init(cx, cy - h / 2))
        ok2, bottom = self.page.view.compute_point(self.w.body_scroll, Graphene.Point().init(cx, cy + h / 2))
        self.assertTrue(ok and ok2)
        return top.y, bottom.y

    def picture_sides(self, picture):
        cx, cy, w, h, _rot = self.ink.pictures.box(picture)
        ok, left = self.page.view.compute_point(self.w.body_scroll, Graphene.Point().init(cx - w / 2, cy))
        ok2, right = self.page.view.compute_point(self.w.body_scroll, Graphene.Point().init(cx + w / 2, cy))
        self.assertTrue(ok and ok2)
        return left.x, right.x

    def style_keeps_the_picture_in_sight(self, picture):
        """Open Style with `picture` low on screen: the note pans it above the grown bar, never moving it;
        Style closed, the note pans back. Then the same for crop."""
        page, edit = self.page, self.ink.pictures
        line = page.picture_line(picture)
        block = [b for b in page.place_blocks() if b[0] == line]
        scroll = self.w.body_scroll.get_vadjustment()
        page.choose_picture(picture)
        pump(.4)
        before, sideways = scroll.get_value(), self.w.body_scroll.get_hadjustment().get_value()
        _top, bottom = self.picture_on_screen(picture)
        resting = self.bar_top()
        style = next(c for c in _descendants(self.w.format_toolbar) if c.get_name() == 'nt-picture-style')
        style.emit('clicked')
        pump(.8)
        self.assertIsNotNone(self.w.format_toolbar.grown)
        grown = self.bar_top()
        self.assertLess(grown, bottom)                               # the panel would cover it
        top, bottom = self.picture_on_screen(picture)
        self.assertLessEqual(bottom, grown - 15)                     # ... the note panned it above
        self.assertGreater(scroll.get_value(), before + 1)
        left, right = self.picture_sides(picture)
        if right - left < self.w.body_scroll.get_width() - 48:
            self.assertGreaterEqual(left, 0)                         # its sides on screen too
            self.assertLessEqual(right, self.w.body_scroll.get_width())
        self.assertEqual([b for b in page.place_blocks() if b[0] == line], block)   # the picture never moved
        self.assertIs(page.chosen, picture)
        style.emit('clicked')                                         # Style closes: the view comes back
        pump(.8)
        self.assertIsNone(self.w.format_toolbar.grown)
        self.assertAlmostEqual(scroll.get_value(), before, delta=1)
        self.assertAlmostEqual(self.w.body_scroll.get_hadjustment().get_value(), sideways, delta=1)
        self.assertEqual(self.ink.frame.lift, 0.0)
        return before, resting

    def test_style_panel_and_crop_keep_the_picture_in_sight(self):
        picture = self.sheet_picture()
        page, edit, scroll = self.page, self.ink.pictures, self.w.body_scroll.get_vadjustment()
        self.into_view(picture)
        # Low on screen: its bottom just above the resting bar.
        _top, bottom = self.picture_on_screen(picture)
        page.choose_picture(picture)
        pump(.4)
        scroll.set_value(scroll.get_value() - (self.bar_top() - 20 - bottom))
        pump(.4)
        self.style_keeps_the_picture_in_sight(picture)
        # Crop: the bar is the crop bar; the whole image shows above it, and the view comes back after.
        scroll.set_value(scroll.get_value() - (self.bar_top() + 40 - self.picture_on_screen(picture)[1]))
        pump(.4)
        before = scroll.get_value()
        self.w._picture_crop(picture)
        pump(.8)
        self.assertLessEqual(self.picture_on_screen(picture)[1], self.bar_top() - 15)
        self.w._picture_crop_cancel()
        pump(.8)
        self.assertAlmostEqual(scroll.get_value(), before, delta=1)
        # Too tall for the room above the grown bar: its bottom part shows, right above the bar.
        page.choose_picture(picture)
        pump(.3)
        picture.width = 900
        picture.fit()
        self.ink.picture_resized(picture)
        pump(.6)
        self.into_view(picture)
        page.choose_picture(picture)
        pump(.4)
        style = next(c for c in _descendants(self.w.format_toolbar) if c.get_name() == 'nt-picture-style')
        style.emit('clicked')
        pump(.8)
        top, bottom = self.picture_on_screen(picture)
        grown = self.bar_top()
        self.assertGreater(bottom - top, grown)                       # taller than the room
        self.assertLessEqual(bottom, grown - 15)
        self.assertGreater(bottom, grown - 60)
        style.emit('clicked')
        pump(.6)

    def test_style_panel_keeps_the_picture_in_sight_at_the_end_of_a_scroll_note(self):
        # Scroll: the last thing in the note; the note gets room under its end while Style shows.
        self.w._set_ink_layout('scroll')
        pump(.4)
        buffer = self.page.buffer
        buffer.place_cursor(buffer.get_end_iter())
        self.w._choose_picture_file()
        pump(.8)
        picture = self.page.pictures[-1]
        scroll = self.w.body_scroll.get_vadjustment()
        scroll.set_value(scroll.get_upper() - scroll.get_page_size())
        pump(.4)
        self.style_keeps_the_picture_in_sight(picture)

    def test_style_drawer_keeps_the_picture_in_sight_on_a_phone(self):
        self.w._set_ink_layout('canvas')
        pump(.4)
        self.resize(390, 844)
        self.w._flush_save()
        self.w._phone_open(self.w.store.get_note('3'))
        pump(.6)
        self.page, self.ink = self.w.page, self.w.page.ink
        page, ink = self.page, self.ink
        x, y = 40, page.view.get_line_yrange(page.buffer.get_end_iter())[0] + 80
        self.assertTrue(ink.place_at(x, y))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        page.choose_picture(picture)
        pump(.4)
        scroll = self.w.body_scroll.get_vadjustment()
        _top, bottom = self.picture_on_screen(picture)
        scroll.set_value(scroll.get_value() - (self.bar_top() - 20 - bottom))
        across = self.w.body_scroll.get_hadjustment()
        left, right = self.picture_sides(picture)
        across.set_value(across.get_value() - (self.w.body_scroll.get_width() + 30 - right))
        pump(.4)
        self.assertGreater(self.picture_sides(picture)[1], self.w.body_scroll.get_width())
        self.style_keeps_the_picture_in_sight(picture)

    @unittest.skipUnless(os.environ.get('NOTES_INK_SHOTS'), 'NOTES_INK_SHOTS not set')
    def test_picture_bar_on_a_phone(self):
        theme = 'dark' if Adw.StyleManager.get_default().get_dark() else 'light'
        self.w._set_ink_layout('canvas')
        pump(.4)
        self.resize(390, 844)
        self.w._flush_save()
        self.w._phone_open(self.w.store.get_note('3'))
        pump(.6)
        page, ink = self.w.page, self.w.page.ink
        x, y = 40, page.view.get_line_yrange(page.buffer.get_end_iter())[0] + 80
        self.assertTrue(ink.place_at(x, y))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        page.choose_picture(picture, show_bar=False)
        ok, b = picture.compute_bounds(page.view)
        cy = b.get_y() + b.get_height() / 2 + ink._line_dy(page.picture_line(picture))
        fx, fy = ink.frame.from_sheet(ink.frame.offset[0], ink.frame.offset[1] + cy)
        self.w.body_scroll.get_vadjustment().set_value(fy - 300)
        self.w.body_scroll.get_hadjustment().set_value(fx - 30)
        self.shot(f'picture-phone-{theme}-chosen.png')
        style = next(c for c in _descendants(self.w) if c.get_name() == 'nt-picture-style')
        style.emit('clicked')
        self.shot(f'picture-phone-{theme}-style.png')
        style.emit('clicked')
        ink.pictures.crop_begin(picture)
        self.w._render_tools()
        self.shot(f'picture-phone-{theme}-crop.png')

    def test_picture_move_snaps_to_the_page(self):
        picture = self.sheet_picture('pages')
        ink, edit = self.ink, self.ink.pictures
        from prairie_apps.notes_ink import PAGE_MARGIN, PAPER_SIZES
        middle = PAPER_SIZES[ink.frame.size][0] / 2 - PAGE_MARGIN
        px, py, pw, ph = self.shown(picture)
        self.page.choose_picture(picture, show_bar=False)
        cx = px + pw / 2
        scale = ink.frame.scale
        want = middle - cx + 3                                           # 3 px short of the page's middle
        frame = ink.frame
        fx, fy = frame.from_sheet(frame.offset[0] + cx, frame.offset[1] + py + ph / 2)
        press = Press(fx, fy)
        ink._edge_begin(press, fx, fy)
        ink._edge_update(press, want * scale, 0)
        self.assertTrue(edit.guides)                                     # a guide shows while it snaps
        self.shot(f'picture-{self.theme()}-snap.png')
        ink._edge_end(press, want * scale, 0)
        pump(.5)
        nx, _ny, nw, _nh = self.shown(picture)
        self.assertAlmostEqual(nx + nw / 2, middle, delta=1)
        self.assertTrue(self.w._picture_undo())
        pump(.3)
        self.assertAlmostEqual(self.shown(picture)[0], px, delta=1)
        press_drag(ink, cx, py + ph / 2, want * scale, 0, alt=True)     # Alt: no snapping
        nx, _ny, nw, _nh = self.shown(picture)
        self.assertAlmostEqual(nx + nw / 2, middle + 3, delta=1.5)

    def test_picture_turns_freely_and_settles_on_right_angles(self):
        picture = self.sheet_picture()
        ink, edit = self.ink, self.ink.pictures
        px, py, pw, ph = self.shown(picture)
        self.page.choose_picture(picture, show_bar=False)
        frame, scale = ink.frame, ink.frame.scale
        cx, cy = px + pw / 2, py + ph / 2
        top = py - 30 / scale
        fx, fy = frame.from_sheet(frame.offset[0] + cx, frame.offset[1] + top)
        r = cy - top
        press = Press(fx, fy)
        ink._edge_begin(press, fx, fy)
        to = (r * math.sin(math.radians(40)), r - r * math.cos(math.radians(40)))
        ink._edge_update(press, to[0] * scale, to[1] * scale)
        self.assertEqual(edit.readout, '40°')
        self.assertAlmostEqual(picture.live['rot'], 40, delta=0.5)
        self.assertEqual(self.shown(picture), (px, py, pw, ph))          # nothing laid out while turning
        self.into_view(picture)
        self.shot(f'picture-{self.theme()}-turning.png')
        to = (r * math.sin(math.radians(93)), r - r * math.cos(math.radians(93)))
        ink._edge_update(press, to[0] * scale, to[1] * scale)
        self.assertEqual(edit.readout, '90°')
        ink._edge_end(press, *to)
        self.assertEqual(picture.rotation, 90)
        self.assertIsNone(edit.readout)

    def test_scroll_picture_move_goes_between_paragraphs(self):
        ink, page, edit = self.ink, self.page, self.ink.pictures
        buffer = page.buffer
        buffer.place_cursor(buffer.get_end_iter())
        self.w._choose_picture_file()
        pump(.6)
        picture = page.pictures[-1]
        line = page.picture_line(picture)
        text = buffer.get_slice(*buffer.get_bounds(), True)
        px, py, pw, ph = self.shown(picture)
        top, _h = page.view.get_line_yrange(buffer.get_iter_at_line(1)[1])
        _x, wtop = page.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, top)
        press_drag(ink, px + pw / 2, py + ph / 2, 0, (wtop + 2 - (py + ph / 2)) * ink.frame.scale)
        moved = page.pictures[-1]
        self.assertLess(page.picture_line(moved), line)
        self.assertIs(page.chosen, moved)
        now = buffer.get_slice(*buffer.get_bounds(), True)
        self.assertEqual(now.replace('\ufffc\n', ''), text.replace('\ufffc\n', ''),
                         (now[:60], now[-12:], text[-12:]))              # the words are as they were
        self.assertTrue(self.w._picture_undo())
        self.assertEqual(page.picture_line(page.pictures[-1]), line)

    def test_pdf_pages_stack_on_the_canvas_to_write_on(self):
        import io
        import cairo
        out = io.BytesIO()
        surface = cairo.PDFSurface(out, 595, 842)
        context = cairo.Context(surface)
        for n in range(2):
            context.set_source_rgb(0.2, 0.3, 0.8)
            context.rectangle(60, 60 + 300 * n, 300, 120)
            context.fill()
            context.show_page()
        surface.finish()
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        before = len(page.pictures)
        finished = []
        self.assertTrue(page.import_pdf(out.getvalue(), finished.append))
        for _ in range(40):
            pump(.1)
            if finished:
                break
        self.assertEqual(finished, [2])
        pump(.5)
        pdf = page.pictures[before:]
        self.assertEqual([p.width for p in pdf], [595, 595])
        (x0, y0, w0), (x1, y1, w1) = (ink._block_of_line(page.picture_line(p))[2:] for p in pdf)
        self.assertEqual((x0, x1, w0, w1), (0, 0, 595, 595))
        self.assertGreaterEqual(y1 - y0, 842)                     # one under the other
        px, py, pw, ph = self.shown(pdf[0])
        self.assertAlmostEqual(pw, 595, delta=1)
        self.assertAlmostEqual(ph, 842, delta=2)
        ox, oy = ink.frame.offset
        draw(ink.over, line(ox + px + 80, oy + py + 100, ox + px + 300, oy + py + 140))
        ink._last_stroke = None
        self.assertIn('at', ink.layer.strokes()[-1].anchor)        # ink on the page stays where it is drawn
        if os.environ.get('NOTES_INK_SHOTS'):
            fx, fy = ink.frame.from_sheet(ox + px - 200, oy + py - 100)
            self.w.body_scroll.get_hadjustment().set_value(fx)
            self.w.body_scroll.get_vadjustment().set_value(fy)
            pump(.4)
            render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / 'pdf-pages.png')
        note = self.saved()
        self.assertEqual(sum(1 for r in note.runs if r['style'] == 'image'), before + 2)

    def test_picture_in_running_text_is_picked_out_where_it_is(self):
        self.w._set_ink_layout('pages')
        pump(.5)
        ink, page = self.ink, self.page
        buffer, view = page.buffer, page.view
        body = buffer.get_text(*buffer.get_bounds(), True)
        at = buffer.get_iter_at_offset(body.index('Two mics'))
        at.forward_to_line_end()
        buffer.place_cursor(at)
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        line = page.picture_line(picture)
        follows = line + 2
        it = buffer.get_iter_at_line(follows)[1]
        before = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, view.get_iter_location(it).y)[1]
        follow_text = buffer.get_text(it, buffer.get_iter_at_line(follows + 1)[1], True)
        self.assertEqual(page.place_blocks(), [])
        px, py, pw, ph = self.shown(picture)
        row = ink._body_line()
        press_drag(ink, px + pw / 2, py + ph / 2, 0, -2 * row * ink.frame.scale)
        blocks = {b[0]: b for b in page.place_blocks()}
        self.assertIn(line, blocks)
        self.assertIn(follows, blocks)                   # the text after it stays where it was
        boxes = {b[0]: b for b in ink.block_boxes()}
        self.assertAlmostEqual(boxes[follows][5] + boxes[follows][7], before, delta=2)
        it = buffer.get_iter_at_line(follows)[1]
        self.assertEqual(buffer.get_text(it, buffer.get_iter_at_line(follows + 1)[1], True), follow_text)
        self.assertLess(self.shown(picture)[1], py - row)

    def test_scroll_keeps_pictures_in_the_text(self):
        ink, page = self.ink, self.page
        self.assertFalse(ink.place_at(*self.empty_spot()))
        self.w._choose_picture_file()
        pump(.6)
        picture = page.pictures[-1]
        self.assertIsNone(ink.picture_room(picture))
        self.assertLessEqual(picture.get_width(), page.column_width())
        self.assertEqual(page.place_blocks(), [])

    def test_long_block_on_pages_continues_on_the_next_page(self):
        from prairie_apps.notes_ink import page_text_size
        self.w._set_ink_layout('pages')
        pump(.5)
        ink, page = self.ink, self.page
        buffer, view = page.buffer, page.view
        frame = ink.frame
        row = ink._body_line()
        text_h = page_text_size(frame.size)[1]
        lead_end = view.get_line_yrange(buffer.get_end_iter())
        pitch = frame.pitch()
        k = 0
        while k * pitch + text_h - 4 * row - frame.head_h < lead_end[0] + lead_end[1] + 2 * row:
            k += 1
        y = k * pitch + text_h - 4 * row - frame.head_h       # four rows above a page's foot
        ink.place_text(240, y)
        buffer.insert_at_cursor('\n'.join(f'Question {k} for Ari about the show' for k in range(12)))
        for _ in range(6):
            pump(.4)
        first = page.place_blocks()[-1][0]
        breaks = ink.page_breaks()
        self.assertTrue(any(first < n for n in breaks))
        self.assertNotIn(first, breaks)                      # the block itself stays where it was put
        box = [b for b in ink.block_boxes() if b[0] == first][0]
        self.assertAlmostEqual(page.place_blocks()[-1][2], math.floor(y / row) * row, delta=row)
        for n in range(first, box[1] + 1):
            it = buffer.get_iter_at_line(n)[1]
            loc = view.get_iter_location(it)
            top = loc.y + box[7] + frame.head_h
            p = int(top // pitch)
            self.assertLessEqual(top + loc.height, p * pitch + text_h + 1,
                                 (n, first, box, breaks, pitch, text_h, frame.head_h, top, y,
                                  view.get_line_yrange(it)))

    def test_a_block_put_in_the_gap_between_pages_starts_the_next_page(self):
        from prairie_apps.notes_ink import page_text_size
        self.w._set_ink_layout('pages')
        pump(.5)
        ink, frame = self.ink, self.ink.frame
        text_h = page_text_size(frame.size)[1]
        pitch = frame.pitch()
        ink.place_text(240, 2 * pitch + text_h + 10 - frame.head_h)
        y = self.page.place_blocks()[-1][2]
        self.assertGreaterEqual(y + frame.head_h, 3 * pitch)
        self.assertLess(y + frame.head_h, 3 * pitch + ink._body_line())

    def test_recording_records_into_the_note_and_plays_in_place(self):
        from prairie_apps import notes_recording
        from prairie_apps.notes_files import file_path
        with mock.patch.dict(os.environ, {'NOTES_RECORD_SOURCE': 'audiotestsrc',
                                          'NOTES_PLAYBACK_SINK': 'fakesink'}):
            self.w._start_recording()
            self.assertIsNotNone(self.w._recorder)
            pump(.1)
            chip = self.w._record_chip
            self.assertEqual(chip.get_name(), 'nt-recording-chip')
            pump(1.6)
            self.assertNotEqual(chip.time_label.get_label(), '0:00')
            self.w._finish_recording()
            self.assertIsNone(self.w._recorder)
            for _ in range(60):
                pump(.2)
                files = [m for _a, m in self.page.files if m.get('kind') == 'recording']
                if files:
                    break
            self.assertEqual(len(files), 1)
            metadata = files[0]
            self.assertTrue(metadata['name'].startswith('Recording ') and metadata['src'].endswith('.ogg'))
            self.assertAlmostEqual(metadata['seconds'], 1.7, delta=.8)
            self.assertTrue(notes_recording.unpack_peaks(metadata['peaks']))
            path = file_path(metadata['src'])
            self.assertTrue(path.is_file())
            self.assertEqual(list(notes_recording.recordings_scratch().iterdir()), [])
            # Shown with the shared VoiceClip; it plays the kept file in place.
            problems = []
            box = notes_recording.recording_clip(metadata, path, problems.append)
            holder = Gtk.Window(child=box)
            holder.present()
            box.clip.toggle()
            pump(1.0)
            self.assertEqual(problems, [])
            self.assertTrue(box.clip.playing)
            self.assertGreater(box.clip.position, 0)
            box.clip.toggle()
            holder.destroy()
            pump(.2)
        note = self.saved()
        run = [r for r in note.runs if r['style'] == 'file'][-1]
        self.assertEqual((run['kind'], run['src']), ('recording', metadata['src']))
        widget = [c for c in _descendants(self.page.view) if c.get_name() == 'nt-recording-' + run['src'][:12]]
        self.assertEqual(len(widget), 1)
        path.unlink()

    def test_recording_in_draw_mode_comes_back_to_drawing(self):
        def bar(name):
            found = [c for c in _descendants(self.w.format_toolbar.bar_row) if c.get_name() == name]
            return found[0] if found else None
        self.w._toggle_draw()
        pump(.3)
        self.assertIsNone(bar('nt-tool-record'))          # Recording lives in Insert, not the draw row
        with mock.patch.dict(os.environ, {'NOTES_RECORD_SOURCE': 'audiotestsrc'}):
            self.w._start_recording()                     # Insert › Recording
            pump(.5)
            self.assertIsNotNone(self.w._recorder)
            self.assertIsNone(bar('nt-tool-undo'))        # the bar is the recorder now
            self.w._cancel_recording()
            pump(.3)
        self.assertTrue(self.ink.drawing)
        self.assertIsNotNone(bar('nt-tool-undo'))         # back to the draw bar
        self.w._toggle_draw()
        pump(.2)

    def test_lasso_picks_up_handwriting_only(self):
        """Images are separate from writing: a lasso round ink, a picture and a recording takes the ink
        alone; the picture and the recording stay where they are (they move by a tap or a drag)."""
        import tempfile
        from prairie_apps import notes_recording
        from prairie_apps.notes_files import file_path
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        x, y = self.empty_spot()
        self.assertTrue(ink.place_at(x, y))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        self.assertTrue(ink.place_at(x, y + 18 * ink._body_line()))
        with tempfile.NamedTemporaryFile(suffix='.ogg', delete=False) as handle:
            handle.write(b'OggS' + bytes(64))
        metadata = notes_recording.keep_recording(Path(handle.name), [.2, .6, .4], 2.0)
        page.insert_file(metadata)
        pump(.8)
        anchor = [a for a, m in page.files if m.get('kind') == 'recording'][-1]
        boxes = ink.pick_boxes()
        self.assertEqual(set(boxes), {picture, anchor})
        self.assertIsNone(ink.over.pickables)
        self.w._toggle_draw()
        pump(.2)
        bx0, by0, bx1, by1 = boxes[picture]
        draw(ink.over, line(bx0 + 20, by0 + 20, bx1 - 20, by0 + 40))       # ink over the picture
        pump(.3)
        sid = ink.layer.ids()[-1]
        self.w._ink_tool('lasso')
        x0 = min(b[0] for b in boxes.values()) - 12
        y0 = min(b[1] for b in boxes.values()) - 12
        x1 = max(b[2] for b in boxes.values()) + 12
        y1 = max(b[3] for b in boxes.values()) + 12
        draw(ink.over, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0 + 1)])
        self.assertEqual((list(ink.over.selection), list(ink.over.picked)), ([sid], []))
        before = page.place_blocks()
        fx, fy, _k = ink._place(ink.layer.stroke(sid))
        self.assertTrue(self.bar_control('nt-tool-delete-selection').get_sensitive())
        row = ink._body_line()
        box = ink.over.selection_box()
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        draw(ink.over, line(cx, cy, cx + 96, cy + 4 * row, 6))      # drag inside the selection: the ink moves
        pump(.6)
        self.assertEqual(page.place_blocks(), before, 'a picture or recording moved with the lasso')
        self.assertIn(picture, page.pictures)
        self.assertFalse(anchor.get_deleted())
        self.assertTrue(ink.over.delete_selection())
        pump(.4)
        self.assertIn(picture, page.pictures)
        self.assertFalse(anchor.get_deleted())
        self.assertEqual(set(ink.pick_boxes()), {picture, anchor})
        self.w._toggle_draw()
        file_path(metadata['src']).unlink(missing_ok=True)

    # ── Nick's Surface session 2026-12-10: ink and pictures are separate; undo puts back all a picture moved ──
    def text_spots(self):
        """Where every paragraph's first character shows (view units, the block's dy in), and the blocks."""
        buffer, view = self.page.buffer, self.page.view
        spots = []
        for n in range(buffer.get_line_count()):
            it = buffer.get_iter_at_line(n)[1]
            rect = view.get_iter_location(it)
            x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
            spots.append((n, x, round(y + self.ink._line_dy(n), 1)))
        return spots, tuple(self.page.place_blocks()), buffer.get_text(*buffer.get_bounds(), True)

    def stroke_place(self, stroke_id):
        """Where a stroke shows: its frame's place and its own (lasso-moved) bounds."""
        self.ink._places = None
        stroke = self.ink.layer.stroke(stroke_id)
        fx, fy, k = self.ink._place(stroke)
        x0, y0, _x1, _y1 = stroke.bounds()
        return round(fx + x0 * k, 1), round(fy + y0 * k, 1), round(k, 3)

    def check_picture_undo(self, layout):
        self.w._set_ink_layout(layout)
        pump(.5)
        ink, page, buffer = self.ink, self.page, self.page.buffer
        body = buffer.get_text(*buffer.get_bounds(), True)
        at = buffer.get_iter_at_offset(body.index('Two mics'))
        at.forward_to_line_end()
        buffer.place_cursor(at)
        start = self.text_spots()
        count = len(page.pictures)
        self.w._choose_picture_file()                  # Insert > Picture, at the caret in running text
        pump(.8)
        picture = page.pictures[-1]
        inserted = self.text_spots()
        self.assertNotEqual(inserted[2], start[2])
        px, py, pw, ph = self.shown(picture)
        ox, oy = ink.frame.offset
        draw(ink.over, line(px + ox + 20, py + oy + 30, px + ox + pw - 20, py + oy + 40))   # ink on the picture
        pump(.3)
        sid = ink.layer.ids()[-1]
        drawn = self.stroke_place(sid)
        row = ink._body_line()
        press_drag(ink, px + pw / 2, py + ph / 2, 96 * ink.frame.scale, 3 * row * ink.frame.scale)
        moved = self.text_spots()
        self.assertNotEqual(moved[1], inserted[1], 'the picture did not move')
        self.assertEqual(self.stroke_place(sid), drawn, 'the ink went with the picture')
        self.assertTrue(ink.undo())                    # the move: picture, blocks and text exactly back
        pump(.5)
        self.assertEqual(self.text_spots(), inserted)
        self.assertEqual(self.stroke_place(sid), drawn)
        self.assertTrue(ink.redo())
        pump(.5)
        self.assertEqual(self.text_spots(), moved)
        self.assertTrue(ink.undo())
        pump(.3)
        self.assertTrue(ink.undo())                    # the stroke
        pump(.3)
        self.assertNotIn(sid, ink.layer.ids())
        self.assertTrue(ink.undo())                    # the insert: the note as it was before
        pump(.5)
        self.assertEqual(len(page.pictures), count)
        self.assertEqual(self.text_spots(), start)
        self.assertTrue(ink.redo())                    # and the picture back where it was put
        pump(.5)
        self.assertEqual(len(page.pictures), count + 1)
        self.assertEqual(self.text_spots(), inserted)

    def test_undo_puts_back_what_a_picture_moved_on_pages(self):
        self.check_picture_undo('pages')

    def test_undo_puts_back_what_a_picture_moved_on_the_canvas(self):
        self.check_picture_undo('canvas')

    def test_undo_of_a_picture_dropped_on_the_canvas_takes_its_block_too(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        page, edit = self.page, self.ink.pictures
        start = self.text_spots()
        with edit.adding():                            # what a drop does (_dropped): a block, then the picture
            self.assertTrue(self.ink.place_at(*self.empty_spot()))
            self.w._choose_picture_file()
        pump(.8)
        dropped = self.text_spots()
        picture = page.pictures[-1]
        before = edit.state(picture)
        edit.nudge(picture, 10, 0)
        edit.change(picture, rotation=90)
        pump(.3)
        self.assertTrue(self.ink.undo())
        self.assertTrue(self.ink.undo())
        pump(.4)
        self.assertEqual(edit.state(page.pictures[-1]), before)
        self.assertEqual(self.text_spots(), dropped)
        self.assertTrue(self.ink.undo())               # the drop, block and all, in one step
        pump(.5)
        self.assertEqual(self.text_spots(), start)
        self.assertTrue(self.ink.redo())
        pump(.5)
        self.assertEqual(self.text_spots(), dropped)

    def test_ink_and_pictures_move_on_their_own_and_survive_a_reload(self):
        from prairie_apps.notes_ink import ink_run
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        self.assertTrue(ink.place_at(*self.empty_spot()))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        line_no = page.picture_line(picture)
        px, py, pw, ph = self.shown(picture)
        ox, oy = ink.frame.offset
        self.w._toggle_draw()
        pump(.2)
        draw(ink.over, line(px + ox + 30, py + oy + 30, px + ox + pw - 30, py + oy + 50))   # ink on the picture
        pump(.3)
        sid = ink.layer.ids()[-1]
        drawn = self.stroke_place(sid)
        block = [b for b in page.place_blocks() if b[0] == line_no][0]
        # The lasso around the ink alone (not the picture's middle): only the ink moves.
        self.w._ink_tool('lasso')
        sx0, sy0, sx1, sy1 = ink.layer.stroke(sid).bounds()
        fx, fy, _k = ink._place(ink.layer.stroke(sid))
        x0, y0, x1, y1 = fx + sx0 - 6, fy + sy0 - 6, fx + sx1 + 6, fy + sy1 + 6
        draw(ink.over, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0 + 1)])
        self.assertEqual((list(ink.over.selection), list(ink.over.picked)), ([sid], []))
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        draw(ink.over, line(cx, cy, cx + 40, cy + 64, 6))
        pump(.5)
        self.assertEqual([b for b in page.place_blocks() if b[0] == line_no][0], block, 'the picture moved with the ink')
        alone = self.stroke_place(sid)
        self.assertNotEqual(alone, drawn)
        # A lasso round the ink and the picture takes the ink alone: the picture never moves with it.
        ink.over.clear_selection()
        boxes = ink.pick_boxes()
        bx0, by0, bx1, by1 = boxes[picture]
        x0, y0 = min(bx0, x0 + 40) - 12, min(by0, y0 + 64) - 12
        x1, y1 = max(bx1, x1 + 40) + 12, max(by1, y1 + 64) + 12
        draw(ink.over, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0 + 1)])
        self.assertEqual((list(ink.over.selection), list(ink.over.picked)), ([sid], []))
        box = ink.over.selection_box()
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        draw(ink.over, line(cx, cy, cx + 96, cy + 48, 6))
        pump(.6)
        self.assertEqual([b for b in page.place_blocks() if b[0] == page.picture_line(picture)][0], block)
        now = self.stroke_place(sid)
        self.assertAlmostEqual(now[0] - alone[0], 96, delta=8)
        self.assertAlmostEqual(now[1] - alone[1], 48, delta=8)
        self.assertEqual(len(ink.layer.strokes()), 1)
        # Saved and opened again: the same ink in the same place, the picture where it was put.
        self.w._toggle_draw()
        pump(.2)
        self.w._flush_save()
        note = self.saved()
        self.assertIsNotNone(ink_run(note.runs))
        blocks = page.place_blocks()
        page.load(note.body, note.runs)
        pump(.8)
        self.assertEqual(page.place_blocks(), blocks)
        self.assertEqual(len(ink.layer.strokes()), 1)
        self.assertEqual(self.stroke_place(ink.layer.ids()[0]), now)
        self.assertEqual(ink.layer.ids(), [sid])

    # ── Canvas: no walls; switching layouts keeps everything and comes back exactly ──
    def note_spot(self, picture):
        """A picture's top-left in the note's units (the Canvas's (0, 0), whatever the view reaches out to)."""
        px, py, _pw, _ph = self.shown(picture)
        sx, sy = self.ink.shift()
        return round(px - sx, 1), round(py - sy, 1)

    def test_picture_dropped_far_left_and_up_on_the_canvas_stays_there(self):
        picture = self.sheet_picture('canvas')
        ink, page = self.ink, self.page
        line_no = page.picture_line(picture)
        px, py, pw, ph = self.shown(picture)
        start = self.note_spot(picture)
        scale = ink.frame.scale
        dx, dy = -(px + 520), -(py + 360)                  # well past the text's left and top edges
        press_drag(ink, px + pw / 2, py + ph / 2, dx * scale, dy * scale, alt=True)
        pump(.4)
        _l, bx, by, _w = [b for b in page.place_blocks() if b[0] == line_no][0]
        self.assertLess(bx, -300)
        self.assertLess(by, -200)
        put = self.note_spot(picture)
        self.assertAlmostEqual(put[0], start[0] + dx, delta=2, msg='the picture snapped back across')
        self.assertAlmostEqual(put[1], start[1] + dy, delta=2, msg='the picture snapped back up')
        self.assertEqual(ink.shift(), (math.ceil(-bx), math.ceil(-by)))
        # The board (its dots) and the room hold it: what shows is what is there.
        qx, qy, qw, qh = self.shown(picture)
        bx0, by0, bx1, by1 = ink.frame.board()
        self.assertLessEqual(bx0, qx)
        self.assertLessEqual(by0, qy)
        self.assertGreaterEqual(bx1, qx + qw)
        room = ink.frame._room
        self.assertLessEqual(room[0], qx)
        self.assertLessEqual(room[1], qy)
        self.assertEqual(ink.frame.grid_origin(), (ink.frame.offset[0] + ink.shift()[0],
                                                   ink.frame.offset[1] + ink.shift()[1]))
        ink.relayout()
        pump(.5)
        self.assertEqual(self.note_spot(picture), put)
        self.w._flush_save()
        note = self.saved()
        blocks = page.place_blocks()
        page.load(note.body, note.runs)
        pump(.8)
        self.assertEqual(page.place_blocks(), blocks)
        picture = page.pictures[-1]
        self.assertEqual(self.note_spot(picture), put)
        # A text block goes into negative space too, on the grid.
        self.assertTrue(ink.place_at(*self.empty_spot()))
        page.buffer.insert_at_cursor('Up here')
        pump(.3)
        k = len(page.place_blocks()) - 1
        index = next(n for n, b in enumerate(ink.blocks()) if b[0] == page.place_blocks()[k][0])
        ink.move_block(index, -640, -480)
        pump(.4)
        moved = [b for b in ink.blocks() if b[1] < -600]
        self.assertEqual(len(moved), 1)
        self.assertLess(moved[0][2], -400)
        self.assertEqual(self.note_spot(picture), put)

    def canvas_note(self):
        """A Canvas note with text blocks, ink groups, a picture and things in negative space."""
        self.w._set_ink_layout('canvas')
        pump(.5)
        ink, page = self.ink, self.page
        row = ink._body_line()
        x, y = self.empty_spot(x=80)
        self.assertTrue(ink.place_at(x, y))
        page.buffer.insert_at_cursor('Block beside its drawing')
        self.assertTrue(ink.place_at(x + 520, y + 4 * row))
        page.buffer.insert_at_cursor('A wide block to the right')
        pump(.3)
        self.assertTrue(ink.place_at(x, y + 12 * row))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        self.assertTrue(ink.place_at(x, y + 40 * row))
        page.buffer.insert_at_cursor('Up in negative space')
        pump(.3)
        index = next(n for n, b in enumerate(ink.blocks()) if page.buffer.get_text(
            *page.buffer.get_bounds(), True).splitlines()[b[0]].startswith('Up in negative'))
        ink.move_block(index, -400, -240)
        pump(.4)
        self.w._toggle_draw()
        pump(.2)
        ox, oy = ink.ink_origin()
        boxes = {b[0]: b for b in ink.block_boxes()}
        first = [b for b in ink.blocks() if page.buffer.get_text(
            *page.buffer.get_bounds(), True).splitlines()[b[0]].startswith('Block beside')][0]
        bx = boxes[first[0]]
        sheet = ink.frame.offset
        draw(ink.over, line(sheet[0] + bx[3] + 16, sheet[1] + bx[5] + 4, sheet[0] + bx[3] + 140, sheet[1] + bx[5] + 12))
        pump(.3)
        draw(ink.over, line(ox - 900, oy - 500, ox - 500, oy - 420))           # far out in negative space
        pump(.3)
        draw(ink.over, line(ox + 60, oy + y + 60 * row, ox + 1500, oy + y + 62 * row))   # wider than a page
        pump(.3)
        self.w._toggle_draw()
        pump(.3)
        return picture

    def check_on_the_sheet(self, layout):
        ink, page, frame = self.ink, self.page, self.ink.frame
        column = ink._column()
        for box in ink.block_boxes():
            self.assertGreaterEqual(box[2], -0.5, f'{layout}: a block starts left of the column')
            self.assertLessEqual(box[3], column + 0.5, f'{layout}: a block runs off the column')
            self.assertGreaterEqual(box[5] + box[7], -0.5, f'{layout}: a block above the note')
        width = PAPER_SIZES[frame.size][0] if layout == 'pages' else frame.offset[0] * 2 + column
        for stroke in ink.layer.strokes():
            fx, fy, k = ink._place(stroke)
            x0, y0, x1, y1 = stroke.bounds()
            self.assertGreaterEqual(fx + x0 * k, -0.5, f'{layout}: ink off the left')
            self.assertLessEqual(fx + x1 * k, width + 0.5, f'{layout}: ink off the right')
            self.assertGreaterEqual(fy + y0 * k, -0.5, f'{layout}: ink above the sheet')
        for picture in page.pictures:
            px, _py, pw, _ph = self.shown(picture)
            self.assertGreaterEqual(px, -0.5, f'{layout}: a picture off the left')
            self.assertLessEqual(px + pw, column + 0.5, f'{layout}: a picture off the right')

    def test_canvas_to_pages_to_scroll_and_back_keeps_everything(self):
        picture = self.canvas_note()
        ink, page, buffer = self.ink, self.page, self.page.buffer
        text = buffer.get_text(*buffer.get_bounds(), True)
        blocks = page.place_blocks()
        anchors = {i: list(item['anchor']['at']) for i, item in ink.layer.items.items()
                   if isinstance(item.get('anchor'), dict) and 'at' in item['anchor']}
        self.assertEqual(len(anchors), 3)
        width = picture.width
        spot = self.note_spot(picture)
        counts = (len(page.pictures), len(ink.layer.strokes()), len(blocks))
        for layout in ('pages', 'scroll', 'pages', 'canvas', 'scroll', 'canvas'):
            self.w._set_ink_layout(layout)
            pump(.8)
            self.assertEqual(buffer.get_text(*buffer.get_bounds(), True), text, f'{layout}: the text changed')
            self.assertEqual((len(page.pictures), len(ink.layer.strokes()), len(page.place_blocks())), counts,
                             f'{layout}: something was lost')
            self.assertIn(picture, page.pictures)
            self.assertEqual(picture.width, width, f'{layout}: the picture was resized for good')
            if layout != 'canvas':
                self.assertEqual(ink.blocks(), [], f'{layout}: the Canvas places were used')
                self.check_on_the_sheet(layout)
                self.assertEqual(ink.frame.zoom, 1.0, f'{layout}: the whole note was shrunk')
            else:
                self.assertEqual(page.place_blocks(), blocks, 'the Canvas did not come back as it was')
                now = {i: list(item['anchor']['at']) for i, item in ink.layer.items.items()
                       if isinstance(item.get('anchor'), dict) and 'at' in item['anchor']}
                self.assertEqual(now, anchors, 'the ink did not go back where it was on the Canvas')
                self.assertEqual(self.note_spot(picture), spot)
        # Saved and opened as Pages, then the Canvas again: still the same board.
        self.w._set_ink_layout('pages')
        pump(.5)
        note = self.saved()
        page.load(note.body, note.runs)
        pump(.8)
        self.assertEqual(ink.layout, 'pages')
        self.w._set_ink_layout('canvas')
        pump(.8)
        self.assertEqual(page.place_blocks(), blocks)
        now = {i: list(item['anchor']['at']) for i, item in ink.layer.items.items()
               if isinstance(item.get('anchor'), dict) and 'at' in item['anchor']}
        self.assertEqual(now, anchors)

    def test_a_block_placed_on_pages_leaves_the_canvas_alone(self):
        self.canvas_note()
        ink, page = self.ink, self.page
        blocks = page.place_blocks()
        self.w._set_ink_layout('pages')
        pump(.6)
        self.assertTrue(ink.place_at(*self.empty_spot(x=40)))
        page.buffer.insert_at_cursor('Placed on a page')
        pump(.4)
        self.assertEqual(len(ink.blocks()), 1)
        self.check_on_the_sheet('pages')
        self.w._set_ink_layout('canvas')
        pump(.6)
        self.assertEqual([b[1:] for b in page.place_blocks()], [b[1:] for b in blocks])
        self.w._set_ink_layout('pages')
        pump(.6)
        self.assertEqual(len(ink.blocks()), 1, 'the pages lost their own arrangement')

    def test_click_on_a_picture_while_the_pen_tools_show_chooses_it_and_the_pen_still_writes(self):
        picture = self.sheet_picture('canvas')
        page, ink = self.page, self.ink
        page.choose_picture(None)
        self.w._toggle_draw()                          # the pen tools out
        pump(.3)
        self.assertTrue(ink.tools_shown())
        px, py, pw, ph = self.shown(picture)
        ox, oy = ink.frame.offset
        strokes = len(ink.layer.strokes())
        draw(ink.over, line(px + ox + 20, py + oy + 20, px + ox + pw - 20, py + oy + 30))   # the pen writes on it
        self.assertEqual(len(ink.layer.strokes()), strokes + 1)
        self.assertIsNone(page.chosen)
        self.assertTrue(ink.tools_shown())
        press = press_drag(ink, px + pw / 2, py + ph / 2, 0, 0)                           # a mouse click
        self.assertEqual(press.state, Gtk.EventSequenceState.CLAIMED)
        self.assertIs(page.chosen, picture, 'a click did not choose the picture under the pen tools')
        self.assertFalse(ink.tools_shown(), 'the pen tools stayed out over the chosen picture')
        self.assertIn('nt-picture-done', self.bar_names())

    def test_ink_saved_on_a_picture_by_an_earlier_build_stays_put_when_it_moves(self):
        picture = self.sheet_picture('pages')
        ink, page = self.ink, self.page
        px, py, pw, ph = self.shown(picture)
        ox, oy = ink.frame.offset
        with mock.patch.object(type(ink), '_picture_lines', lambda _self: set()):   # anchored as before
            draw(ink.over, line(px + ox + 20, py + oy + 40, px + ox + pw - 20, py + oy + 50))
        pump(.3)
        sid = ink.layer.ids()[-1]
        line_no = page.picture_line(picture)
        mark_line = lambda: page.buffer.get_iter_at_mark(ink._marks[sid]).get_line()
        self.assertEqual(mark_line(), line_no)
        drawn = self.stroke_place(sid)
        self.w._flush_save()
        note = self.saved()
        page.load(note.body, note.runs)
        pump(1.5)
        picture = page.pictures[-1]
        self.assertNotEqual(mark_line(), page.picture_line(picture), 'the ink is still saved after the picture')
        self.assertEqual(self.stroke_place(sid), drawn)
        px, py, pw, ph = self.shown(picture)
        press_drag(ink, px + pw / 2, py + ph / 2, 0, 3 * ink._body_line() * ink.frame.scale)
        self.assertGreater(self.shown(picture)[1], py + ink._body_line())
        self.assertEqual(self.stroke_place(sid), drawn, 'the ink went with the picture')

    def test_cancelled_recording_leaves_nothing(self):
        from prairie_apps import notes_recording
        with mock.patch.dict(os.environ, {'NOTES_RECORD_SOURCE': 'audiotestsrc'}):
            self.w._start_recording()
            pump(.5)
            self.w._cancel_recording()
            pump(.3)
        self.assertIsNone(self.w._recorder)
        self.assertEqual(list(notes_recording.recordings_scratch().iterdir()), [])
        self.assertEqual([m for _a, m in self.page.files if m.get('kind') == 'recording'], [])


def _descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _descendants(child)
        child = child.get_next_sibling()



def render_window(window, path):
    paintable = Gtk.WidgetPaintable.new(window)
    width, height = window.get_width(), window.get_height()
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    renderer = window.get_renderer() or Gsk.CairoRenderer.new()
    texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
    texture.save_to_png(str(path))


MEDIA_RECORDING = {'src': 'c' * 64 + '.ogg', 'name': 'Recording 7 Dec 14.02.ogg', 'size': 48000, 'kind': 'recording',
                   'seconds': 42.0, 'peaks': __import__('prairie_apps.notes_recording', fromlist=['x']).pack_peaks(
                       [0.2 + 0.6 * abs(math.sin(k * 0.37)) * (0.5 + 0.5 * abs(math.sin(k * 0.11))) for k in range(64)])}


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
        elif mode in ('media', 'media-scroll'):
            if mode == 'media':
                self.w._set_ink_layout('canvas')
                pump(.4)
            buffer, view = self.page.buffer, self.page.view
            top, line_h = view.get_line_yrange(buffer.get_end_iter())
            row = self.ink._body_line()
            if mode == 'media':
                self.ink.type_at(24, top + line_h + 6 * row)
            else:
                buffer.place_cursor(buffer.get_end_iter())
            buffer.insert_at_cursor('Ari, after the call:')
            self.page.insert_file(dict(MEDIA_RECORDING))
            pump(.4)
            if mode == 'media':
                first, bx, by, _bw = self.page.place_blocks()[-1]
                self.ink.size_block(len(self.page.place_blocks()) - 1, 320)
                pump(.3)
                self.ink.place_at(bx + 360, by)
            self.w._choose_picture_file()
            pump(.4)
            if mode == 'media':
                picture = self.page.pictures[-1]
                picture.width = 300
                self.ink.picture_resized(picture)
                picture.fit()
                pump(.3)
                self.page.choose_picture(picture, show_bar=False)
        elif mode == 'long-block':
            from prairie_apps.notes_ink import page_text_size
            self.w._set_ink_layout('pages')
            pump(.4)
            frame = self.ink.frame
            row = self.ink._body_line()
            self.ink.place_text(240, page_text_size(frame.size)[1] - frame.head_h - 4 * row)
            self.page.buffer.insert_at_cursor('\n'.join(f'Question {k} for Ari about the show' for k in range(1, 11)))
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
        if mode in ('canvas', 'grid-canvas', 'blocks', 'media'):
            frame = self.w.page.ink.frame
            pump(.4)
            self.w.body_scroll.get_hadjustment().set_value(frame.offset[0] * frame.scale - 60)
            scroll.set_value((frame.offset[1] - frame.head_h) * frame.scale - 40
                             + (560 if mode in ('blocks', 'media') else 0))
            if mode == 'blocks':   # the pointer on the side block's right edge: its width handle
                ink = self.w.page.ink
                box = ink.block_boxes()[-1]
                ink._edge_hover(None, *frame.from_sheet(frame.offset[0] + box[3],
                                                        frame.offset[1] + (box[5] + box[6]) / 2 + box[7]))
        elif mode == 'long-block':
            pump(1.2)
            frame = self.w.page.ink.frame
            scroll.set_value((frame.pitch() - 260) * frame.scale)
        elif mode == 'media-scroll':
            pump(.6)
            scroll.set_value(scroll.get_upper())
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

    def test_desktop_dark_canvas_blocks(self):
        self.shoot('desktop-dark-canvas-blocks', True, 1180, 740, 'blocks')

    def test_desktop_light_canvas_media(self):
        self.shoot('desktop-light-canvas-media', False, 1180, 740, 'media')

    def test_desktop_dark_canvas_media(self):
        self.shoot('desktop-dark-canvas-media', True, 1180, 740, 'media')

    def test_phone_light_media(self):
        self.shoot('phone-light-media', False, 390, 844, 'media-scroll')

    def test_desktop_light_pages_long_block(self):
        self.shoot('desktop-light-pages-long-block', False, 1180, 740, 'long-block')

    def test_phone_dark_layout_menu(self):
        self.shoot('phone-dark-layout-menu', True, 390, 844, 'menu')


if __name__ == '__main__':
    unittest.main()
