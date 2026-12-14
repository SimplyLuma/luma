# SPDX-License-Identifier: Apache-2.0
"""Fingers on a note, replayed through the compositor: real touch sequences recorded on a Surface Pro 12
(tests/fixtures/notes-touch-surface.json) go through headless mutter -> wl_touch -> GDK -> GTK's own
propagation, so every gesture controller in the window sees them as on the device.

Runs only under the touch rig (touchrig.TouchRig importable, WAYLAND_DISPLAY set): notes-ink-tools/touch/run-touch.sh.
"""
import json
import math
import unittest
from pathlib import Path

from notes_ink_runtime import ROOT, InkWindow, draw, line, pump
from prairie_apps.notes_ink import CANVAS_COLUMN

try:
    from touchrig import TouchRig
except ImportError:   # not under the rig
    TouchRig = None

TRACES = json.loads((ROOT / 'tests/fixtures/notes-touch-surface.json').read_text())['gestures']
RIG = None


def placed(name, at):
    """The recorded gesture moved so its first finger (or the first two fingers' middle) starts at `at`."""
    events = TRACES[name]
    begins = [e for e in events if e[1] == 'begin'][:2]
    if len(begins) == 2 and begins[1][0] - begins[0][0] < 50:
        sx, sy = (begins[0][3] + begins[1][3]) / 2, (begins[0][4] + begins[1][4]) / 2
    else:
        sx, sy = begins[0][3], begins[0][4]
    return [(t, kind, slot, x - sx + at[0], y - sy + at[1]) for t, kind, slot, x, y in events]


def cut(events, t0, t1):
    """The part of a one-finger recording between t0 and t1 ms, as a gesture of its own."""
    part = [e for e in events if t0 <= e[0] <= t1 and e[1] == 'update']
    first, last = part[0], part[-1]
    return ([(0, 'begin', first[2], first[3], first[4])] + [(t - t0, k, sl, x, y) for t, k, sl, x, y in part[1:]]
            + [(last[0] - t0 + 8, 'end', last[2], last[3], last[4])])


def middles(events):
    """Middle of the two fingers when both are first down, and when the first one lifts."""
    pos, first, last = {}, None, None
    for _t, kind, slot, x, y in events:
        if kind == 'end':
            if len(pos) == 2 and last is None:
                a, b = pos.values()
                last = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            pos.pop(slot, None)
            continue
        pos[slot] = (x, y)
        if len(pos) == 2:
            a, b = pos.values()
            if first is None:
                first = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return first, last


def spread(events):
    pos, d = {}, []
    for _t, kind, slot, x, y in events:
        if kind == 'end':
            pos.pop(slot, None)
            continue
        pos[slot] = (x, y)
        if len(pos) == 2:
            a, b = pos.values()
            d.append(math.hypot(a[0] - b[0], a[1] - b[1]))
    return d[-1] / d[0]


def synth_pinch(c, d0, d1, ms=720, steps=48, hold=0):
    """Two fingers about `c` (window px), d0 apart going to d1 apart (geometric, like a real spread);
    `hold` ms resting at d1 (0.01 px apart moves, so updates still come) before they lift."""
    cx, cy = c
    events = [(0, 'begin', 0, cx - d0 / 2, cy), (12, 'begin', 1, cx + d0 / 2, cy)]
    for k in range(1, steps + 1):
        t = int(12 + k * ms / steps)
        d = d0 * (d1 / d0) ** (k / steps)
        events += [(t, 'update', 0, cx - d / 2, cy), (t + 1, 'update', 1, cx + d / 2, cy)]
    for h in range(16, hold + 1, 16):
        t, j = int(12 + ms + h), (h // 16) % 2 * 0.01
        events += [(t, 'update', 0, cx - d1 / 2 + j, cy), (t + 1, 'update', 1, cx + d1 / 2 + j, cy)]
    t = int(12 + ms + hold + 16)
    return events + [(t, 'end', 0, cx - d1 / 2, cy), (t + 4, 'end', 1, cx + d1 / 2, cy)]


def synth_drag(a, b, ms=600, steps=40, hold=0, rest=120):
    """One finger from a to b (window px); `hold` ms still at b before it lifts, then `rest` ms without an
    update (a short rest: a flick)."""
    events = [(0, 'begin', 0, a[0], a[1])]
    for k in range(1, steps + 1):
        events.append((int(k * ms / steps), 'update', 0, a[0] + (b[0] - a[0]) * k / steps, a[1] + (b[1] - a[1]) * k / steps))
    for t in range(16, hold + 1, 16):
        events.append((ms + t, 'update', 0, b[0] + (t // 16) % 2 * 0.01, b[1]))
    return events + [(ms + hold + rest, 'end', 0, b[0], b[1])]


def scribble(ink, x, y, size, colour, width=40.0, rows=12):
    """A dense zig-zag filling (x, y)-(x + size, y + size) in sheet units less the offset, as free ink."""
    from luma_appkit.ink import Stroke
    pts = []
    for k in range(rows + 1):
        yy = size * k / rows
        pts += [(0.0, yy, 0.8, 0, 4), (size, yy + size / rows / 2, 0.8, 0, 4)]
    stroke = Stroke(tool='pen', ink=colour, width=width, points=tuple(pts), anchor={'at': [x, y]})
    ink.layer.add(stroke)
    ink.relayout()
    return stroke


def pixels(path):
    import cairo
    surface = cairo.ImageSurface.create_from_png(str(path))
    return surface.get_width(), surface.get_height(), surface.get_stride(), bytes(surface.get_data())


def count(png, rect, test):
    """Pixels in rect (x, y, w, h, window px) for which test(r, g, b) holds."""
    w, h, stride, data = png
    x0, y0, rw, rh = (int(v) for v in rect)
    n = 0
    for y in range(max(0, y0), min(h, y0 + rh)):
        row = y * stride
        for x in range(max(0, x0), min(w, x0 + rw)):
            b, g, r = data[row + 4 * x], data[row + 4 * x + 1], data[row + 4 * x + 2]
            n += bool(test(r, g, b))
    return n


def differ(a, b, rect, tol=40):
    """Share of pixels in rect that differ by more than tol on any channel."""
    w, h, stride, da = a
    db = b[3]
    x0, y0, rw, rh = (int(v) for v in rect)
    bad = total = 0
    where = []
    for y in range(max(0, y0), min(h, y0 + rh), 2):
        row = y * stride
        for x in range(max(0, x0), min(w, x0 + rw), 2):
            i = row + 4 * x
            total += 1
            if max(abs(da[i + c] - db[i + c]) for c in range(3)) > tol:
                bad += 1
                where.append((x // 40 * 40, y // 40 * 40))
    differ.where = sorted(set(where))[:12]
    return bad / max(1, total)


@unittest.skipIf(TouchRig is None, 'needs the touch rig (headless mutter)')
class TouchTest(InkWindow):
    size = (1280, 800)

    @classmethod
    def setUpClass(cls):
        global RIG
        if RIG is None:
            RIG = TouchRig()          # before any window: primes mutter's virtual touchscreen
        super().setUpClass()

    def setUp(self):
        super().setUp()
        buffer = self.page.buffer
        buffer.insert(buffer.get_end_iter(), ''.join(f'Line {k} of a note long enough to scroll.\n' for k in range(80)))
        self.w.fullscreen()
        pump(.9)
        self.w.set_focus(None)
        pump(.1)

    # helpers
    def win(self, widget, x, y):
        found = widget.translate_coordinates(self.w, x, y)
        return (found[1], found[2]) if len(found) == 3 else found

    def frame_xy(self, x, y):
        found = self.w.translate_coordinates(self.ink.frame, x, y)
        return (found[1], found[2]) if len(found) == 3 else found

    def scroll(self):
        s = self.w.body_scroll
        return s.get_hadjustment().get_value(), s.get_vadjustment().get_value()

    def adj(self, k):
        a = (self.w.body_scroll.get_hadjustment(), self.w.body_scroll.get_vadjustment())[k]
        return round(a.get_value()), round(a.get_upper()), round(a.get_page_size())

    def middle_of_note(self):
        s = self.w.body_scroll
        return self.win(s, s.get_width() / 2, s.get_height() / 2)

    def state(self):
        return (self.page.buffer.get_text(*self.page.buffer.get_bounds(), True), len(self.ink.layer.items),
                len(self.ink.blocks()))

    def trace(self):
        import sys
        from gi.repository import Gtk
        def walk(w):
            for c in list(w.observe_controllers()):
                if isinstance(c, Gtk.Gesture) and not getattr(c, '_t', False):
                    c._t = True
                    label = '%s@%s#%s/%s' % (type(c).__name__, type(w).__name__, w.get_name(), c.get_propagation_phase().value_nick)
                    c.connect('sequence-state-changed', lambda g, s, st, l=label: print('G', l, st.value_nick, file=sys.stderr))
                    c.connect('cancel', lambda g, s, l=label: print('G cancel', l, file=sys.stderr))
            ch = w.get_first_child()
            while ch is not None:
                walk(ch)
                ch = ch.get_next_sibling()
        walk(self.w)

    def play(self, events):
        if __import__('os').environ.get('NOTES_TOUCH_TRACE'):
            self.trace()
        RIG.run(events, settle_ms=500)
        pump(.3)

    def text_point(self, line_no=2):
        view, buffer = self.page.view, self.page.buffer
        it = buffer.get_iter_at_line(line_no)[1]
        rect = view.get_iter_location(it)
        x, y = view.buffer_to_window_coords(__import__('gi').repository.Gtk.TextWindowType.WIDGET,
                                            rect.x + 30, rect.y + rect.height // 2)
        return self.win(view, x, y), it.get_offset()

    # one finger, followed frame by frame (Nick's pans, recorded on the Surface)
    def follow(self, events, shots=None):
        """Play `events` and keep, at every painted frame, where the note's content sits in the window and
        where the first finger is (window px), plus the scroll after each finger update."""
        from gi.repository import Gdk
        s, frame, router = self.w.body_scroll, self.ink.frame, self.ink.touch
        h, v = s.get_hadjustment(), s.get_vadjustment()
        rec = {'paint': [], 'touch': [], 'finger': None}
        event0 = router._event

        def event(controller, ev):
            ev = ev or controller.get_current_event()
            out = event0(controller, ev)
            if ev is not None and ev.get_event_type() in (Gdk.EventType.TOUCH_BEGIN, Gdk.EventType.TOUCH_UPDATE):
                _ok, x, y = ev.get_position()
                rec['finger'] = (x, y)
                rec['touch'].append((ev.get_time(), x, y, h.get_value(), v.get_value(), router.mode))
            return out
        router._event = event
        router.legacy.disconnect_by_func(event0)
        router.legacy.connect('event', event)
        clock = s.get_frame_clock()

        def painted(_clock):
            at = self.win(frame, 0, 0)
            rec['paint'].append((at[0], at[1], h.get_value(), v.get_value(), rec['finger'], router.mode,
                                 h.get_lower(), h.get_upper() - h.get_page_size(),
                                 v.get_lower(), v.get_upper() - v.get_page_size()))
            if shots and len(rec['paint']) in (20, 50, 90):
                import os
                from notes_ink_runtime import render_window
                render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / f'pan-{shots}-{len(rec["paint"])}.png')
        hid = clock.connect('after-paint', painted)
        try:
            self.play(events)
        finally:
            clock.disconnect(hid)
            router.legacy.disconnect_by_func(event)
            router.legacy.connect('event', event0)
            router._event = event0
        return rec

    def dump(self, name, rec):
        import os, sys
        out = os.environ.get('NOTES_INK_SHOTS')
        if not out:
            return
        with open(f'{out}/pan-{name}.txt', 'w') as f:
            for row in rec['touch']:
                print('T', *[round(x, 2) if isinstance(x, float) else x for x in row], file=f)
            for row in rec['paint']:
                print('P', *[round(x, 2) if isinstance(x, float) else x for x in row], file=f)

    # one finger
    def check_drag(self):
        before, at = self.state(), self.scroll()
        events = placed('drag_long', self.middle_of_note())
        self.play(events)
        dx = events[-1][3] - events[0][3]
        dy = events[-1][4] - events[0][4]
        moved = (self.scroll()[0] - at[0], self.scroll()[1] - at[1])
        self.assertFalse(self.page.view.is_focus(), 'a finger drag focused the text (keyboard)')
        self.assertEqual(self.state(), before, 'a finger drag changed the note (ink, text or blocks)')
        # follows the finger (less the tap slop), then glides on: at least the finger's way, same direction
        self.assertGreater(-moved[1] * math.copysign(1, dy), abs(dy) - 15, (moved, dx, dy))

    def check_tap_on_text(self):
        (x, y), offset = self.text_point()
        self.play(placed('tap', (x, y)))
        self.assertTrue(self.page.view.is_focus(), 'a tap on text did not focus it')
        caret = self.page.buffer.get_iter_at_mark(self.page.buffer.get_insert())
        self.assertEqual(caret.get_line(), self.page.buffer.get_iter_at_offset(offset).get_line())

    def check_pinch(self, name='pinch'):
        before = self.state()
        z0 = self.ink.frame.zoom
        events = placed(name, self.middle_of_note())
        m0, m1 = middles(events)
        f0 = self.frame_xy(*m0)
        held = self.ink.sheet_point(*f0)
        self.play(events)
        low, high = self.ink.zoom_range()
        want = self.ink.settle_zoom(z0 * spread(events))
        self.assertAlmostEqual(self.ink.frame.zoom, want, delta=0.05 * want)
        self.assertFalse(self.page.view.is_focus(), 'two fingers focused the text (keyboard)')
        self.assertEqual(self.state(), before, 'a pinch changed the note (ink, text or blocks)')
        frame = self.ink.frame
        fx, fy = frame.from_sheet(held[0] + frame.offset[0], held[1] + frame.offset[1])
        now = self.win(frame, fx - frame.lag[0], fy - frame.lag[1])
        self.assertLess(math.hypot(now[0] - m1[0], now[1] - m1[1]), 12,
                        f'the point under the fingers moved away: {now} vs {m1} (zoom {frame.zoom}) h={self.adj(0)} v={self.adj(1)} frame={frame.get_width()}x{frame.get_height()} m0={m0}')
        self.assertIsNone(frame.pinch_from)

    def centre_scroll(self):
        for adj in (self.w.body_scroll.get_hadjustment(), self.w.body_scroll.get_vadjustment()):
            adj.set_value(adj.get_lower() + (adj.get_upper() - adj.get_page_size() - adj.get_lower()) / 2)
        pump(.3)

    def check_follows(self, rec, label):
        """Frame by frame while panning: the scroll moved by the finger's way (1:1, window px) and what was
        painted moved with it; never against the finger (no oscillation)."""
        rows = [r for r in rec['paint'] if r[5] == 'pan' and r[4] is not None]
        self.assertGreater(len(rows), 20, f'{label}: too few panning frames ({len(rows)})')
        worst = [0.0, 0.0]
        for a, b in zip(rows, rows[1:]):
            for k in (0, 1):
                lo, hi = b[6 + 2 * k], b[7 + 2 * k]
                if hi - lo < 1 or not (lo + 1 < b[2 + k] < hi - 1) or not (lo + 1 < a[2 + k] < hi - 1):
                    continue                                   # at an end of the scroll (or no room on this axis)
                finger = b[4][k] - a[4][k]
                scrolled = -(b[2 + k] - a[2 + k])
                painted = b[k] - a[k]
                worst[k] = max(worst[k], abs(scrolled - finger))
                self.assertLess(abs(scrolled - finger), 1.0,
                                f'{label}: axis {k} scrolled {scrolled:.2f} for a finger move of {finger:.2f}')
                self.assertLess(abs(painted - finger), 1.5,
                                f'{label}: axis {k} content painted {painted:.2f} for a finger move of {finger:.2f}')
        return worst

    def check_pans(self, layout):
        if layout != 'scroll':
            self.w._set_ink_layout(layout)
            pump(.6)
        before = self.state()
        for zoom in (3.08, 1.0):
            self.ink.set_zoom(zoom)
            pump(.6)
            self.centre_scroll()
            events = placed('pan_z3', self.middle_of_note())
            for t0, t1 in ((0, 2600), (11000, 14900)):
                shots = f'{layout}-{zoom}' if t0 == 0 and __import__('os').environ.get('NOTES_INK_SHOTS') else None
                rec = self.follow(cut(events, t0, t1), shots)
                self.dump(f'{layout}-{zoom}-{t0}', rec)
                self.check_follows(rec, f'{layout} zoom {zoom} pan_z3[{t0}:{t1}]')
                pump(.4)
            self.check_flick(f'{layout} zoom {zoom}')
            self.assertFalse(self.page.view.is_focus(), 'a pan focused the text (keyboard)')
            self.assertEqual(self.state(), before, 'a pan changed the note')
            for name in ('pan_z1', 'pan_z4'):
                self.centre_scroll()
                rec = self.follow(placed(name, self.middle_of_note()))
                self.check_follows(rec, f'{layout} zoom {zoom} {name}')

    def check_flick(self, label):
        """Nick's flick to the left (pan_z3 13.70-14.01 s, lifted while moving): the note glides on the
        same way after the finger lifts, slowing down."""
        self.centre_scroll()
        part = cut(TRACES['pan_z3'], 13700, 14010)
        mx, my = self.middle_of_note()
        events = [(t, k, sl, x - part[0][3] + mx + 150, y - part[0][4] + my) for t, k, sl, x, y in part]
        h = self.w.body_scroll.get_hadjustment()
        if h.get_upper() - h.get_page_size() - h.get_lower() < 400:
            return                                             # no room to glide sideways (Scroll at 100 %)
        rec = self.follow(events)        # play() settles 0.5 s + 0.3 s after the lift
        lifted = [r for r in rec['paint'] if r[5] == 'pan'][-1][2]
        finger = events[-1][3] - events[0][3]
        self.assertLess(finger, -100)
        glided = h.get_value() - lifted
        self.assertGreater(glided, 20, f'{label}: no glide after a flick to the left ({glided:.1f})')

    def test_pan_scroll(self):
        self.check_pans('scroll')

    def test_pan_pages(self):
        self.check_pans('pages')

    def test_pan_canvas(self):
        self.check_pans('canvas')

    def test_canvas(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        self.check_drag()
        before = self.state()
        # empty space on the Canvas: nothing happens
        s = self.w.body_scroll
        self.play(placed('tap2', self.win(s, s.get_width() - 40, s.get_height() - 40)))
        self.assertFalse(self.page.view.is_focus())
        self.assertEqual(self.state(), before)
        # The drag's glide ends a frame-timing-dependent way along, near the board's right edge; pinched from
        # there the zoomed view can leave the board and the rescue glide (frame.rescue) moves it on lift.
        # Pinch from the middle of the text column instead, well inside the board.
        self.show_at_middle(CANVAS_COLUMN / 2, 300)
        self.check_pinch('pinch')
        self.check_pinch('pinch_long')

    def show_at_middle(self, sx, sy):
        """Scroll so the sheet point (sx, sy) (sheet units less the offset) is under the middle of the note."""
        frame, s = self.ink.frame, self.w.body_scroll
        at = self.win(frame, *frame.from_sheet(sx + frame.offset[0], sy + frame.offset[1]))
        mid = self.middle_of_note()
        for adj, d in zip((s.get_hadjustment(), s.get_vadjustment()), (at[0] - mid[0], at[1] - mid[1])):
            adj.set_value(adj.get_value() + d)
        pump(.3)

    def test_scroll(self):
        self.check_tap_on_text()
        self.w.set_focus(None)
        pump(.2)
        self.check_pinch('pinch_long')
        self.check_drag()

    def test_pages(self):
        self.w._set_ink_layout('pages')
        pump(.6)
        self.check_pinch('pinch_long')
        self.check_drag()

    # ── the infinite Canvas ──
    _shots = None

    def shots_dir(self):
        import os, tempfile
        if TouchTest._shots is None:
            TouchTest._shots = os.environ.get('NOTES_INK_SHOTS') or tempfile.mkdtemp()
        return Path(TouchTest._shots)

    def render(self, name):
        from notes_ink_runtime import render_window
        path = self.shots_dir() / f'{name}.png'
        render_window(self.w, path)
        return path

    def scroller_rect(self):
        s = self.w.body_scroll
        x, y = self.win(s, 0, 0)
        return x, y, s.get_width(), s.get_height()

    def screen_of(self, sx, sy):
        """Where a point (sheet units less the offset) is drawn in the window now, pinch included."""
        frame = self.ink.frame
        scale, origin = frame.pinch_view()
        return self.win(frame, origin[0] + (sx + frame.offset[0]) * scale, origin[1] + (sy + frame.offset[1]) * scale)

    def zoom_on(self, zoom, point):
        """Zoom the Canvas to `zoom` with `point` (sheet units less the offset) in the window's middle."""
        s = self.w.body_scroll
        found = s.translate_coordinates(self.ink.frame, s.get_width() / 2, s.get_height() / 2)
        self.ink.set_zoom(zoom, at=(found[1], found[2]) if len(found) == 3 else found, hold=point)
        pump(.6)

    def pinch_frames(self, events, shots, last=True):
        """Play a pinch; render the window at every pinch frame (keeping the last) and at the first frame
        after the lift. Returns (rows, last pinch png, first after png, snapshot ms)."""
        import time
        frame = self.ink.frame
        clock = self.w.body_scroll.get_frame_clock()
        from prairie_apps import notes_ink
        rec = {'rows': [], 'last': None, 'after': None, 'n': 0, 'snap': []}
        notes_ink.PINCH_TIMES = rec['snap']

        def painted(_clock):
            if frame.pinch_from is not None:
                rec['n'] += 1
                rec['rows'].append((frame.pinch_scale, frame.pinch_view()))
                if shots(rec['n'], frame):
                    rec['rows'][-1] += (self.render(f'pinch-mid-{rec["n"]}'),)
                rec.setdefault('t', []).append(clock.get_frame_time() / 1000.0)
                if last:
                    rec['last'] = self.render('pinch-last')
            elif rec['n'] and rec['after'] is None and last:
                rec['after'] = self.render('pinch-after')
            elif rec['after'] is not None and rec.get('after2') is None:
                rec['after2'] = self.render('pinch-after2')     # the scroll has caught up (no lag)
        hid = clock.connect('after-paint', painted)
        try:
            self.play(events)
        finally:
            clock.disconnect(hid)
            notes_ink.PINCH_TIMES = None
        return rec

    def test_zoom_out_from_a_far_left_picture_is_live_and_stays(self):
        """Nick: zoomed in 3x on a picture at the far left, zooming way out drew nothing new until the
        fingers lifted, then threw everything left. Now: what comes into view is drawn under the fingers,
        and the lift changes nothing."""
        self.w._set_ink_layout('canvas')
        pump(.6)
        ink, page = self.ink, self.page
        buffer = page.buffer
        buffer.place_cursor(buffer.get_iter_at_line(2)[1])
        top = page.view.get_line_yrange(buffer.get_end_iter())[0] + 3 * ink._body_line()
        self.assertTrue(ink.place_at(0, top))
        self.w._choose_picture_file()
        pump(.8)
        picture = page.pictures[-1]
        page.choose_picture(None)                      # a chosen picture would take the finger
        self.w.set_focus(None)
        pump(.2)
        ok, b = picture.compute_bounds(page.view)
        centre = (b.get_x() + b.get_width() / 2, b.get_y() + b.get_height() / 2 + ink._line_dy(page.picture_line(picture)))
        red = scribble(ink, -2500.0, centre[1] - 300, 600.0, '#e01010')          # far out, past the left
        pump(.4)
        self.zoom_on(3.0, (centre[0] - 120, centre[1]))
        self.assertAlmostEqual(ink.frame.zoom, 3.0)
        rx, ry = self.screen_of(-2200.0, centre[1])
        sx, sy, sw, sh = self.scroller_rect()
        self.assertFalse(sx <= rx <= sx + sw, 'the far-left ink should start out of view')
        m = self.middle_of_note()
        d0 = min(900.0, sw - 80)
        # 3x -> 15 %, resting before the lift: the last frame under the fingers then shows where they lift
        # (a last move and the lift in one frame would compare the fingers' move, not the lift)
        events = synth_pinch(m, d0, d0 * 0.05, hold=400)
        m0, m1 = middles(events)
        held = ink.sheet_point(*self.frame_xy(*m0))

        probe, at = [], {}

        def keep(n, frame):
            x, y = self.screen_of(-2200.0, centre[1])
            probe.append((round(frame.pinch_scale, 3), round(x)))
            at[n] = self.screen_of(-2500.0, centre[1] - 300) + (frame.pinch_view()[0],)
            return frame.pinch_scale < 0.4 and sx + 20 < x < sx + sw - 20
        rec = self.pinch_frames(events, keep)
        self.assertAlmostEqual(ink.frame.zoom, 3.0 * 0.05, delta=0.01)
        # the point under the fingers stayed under them, to the pixel
        now = self.screen_of(*held)
        self.assertLess(math.hypot(now[0] - m1[0], now[1] - m1[1]), 1.5, f'moved at the lift: {now} vs {m1}')
        # the far-left ink was drawn while the fingers were down
        shots = [r for r in rec['rows'] if len(r) == 3]
        self.assertTrue(shots, f'no pinch frame had the far-left ink in view {probe[-6:]} {(sx, sw)}')
        shot = shots[-1]
        frame = ink.frame
        n = int(Path(shot[2]).stem.rsplit('-', 1)[1])
        bx, by, k = at[n]
        size = 600.0 * k
        reds = count(pixels(shot[2]), (bx, by, size, size), lambda r, g, b: r > 150 and g < 90 and b < 90)
        self.assertGreater(reds, size * size * 0.01, f'far-left ink not drawn mid-pinch ({reds} red px)')
        # the lift: the last frame under the fingers and the first after it match (dots, ink, picture)
        self.assertIsNotNone(rec['after'])
        self.assertAlmostEqual(rec['rows'][-1][0], ink.frame.zoom / 3.0, delta=1e-3,
                               msg='the last pinch frame painted is not where the fingers lifted')
        last, after = pixels(rec['last']), pixels(rec['after'])
        x, y, w, h = self.scroller_rect()
        frac = differ(last, after, (x, y, w - 14, h - 100))   # not the format bar (its zoom reads out) or scrollbar
        self.assertLess(frac, 0.002, f'{frac:.4f} of the window changed at the lift {differ.where}')
        # ...and when the scroll catches up with the new layout on the frame after (lag drawn back to none)
        self.assertIsNotNone(rec.get('after2'))
        frac = differ(after, pixels(rec['after2']), (x, y, w - 14, h - 100))
        self.assertLess(frac, 0.002, f'{frac:.4f} of the window changed as the scroll caught up {differ.where}')
        # no edge: the sheet covers the window
        fx, fy = self.win(frame, 0, 0)
        self.assertLessEqual(fx, sx)
        self.assertLessEqual(fy, sy)
        self.assertGreaterEqual(fx + frame.get_width(), sx + sw)
        self.assertGreaterEqual(fy + frame.get_height(), sy + sh)
        self.assertIn(red.id, ink.layer.items)

    def test_zoom_in_to_the_most(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        ink = self.ink
        low, high = ink.zoom_range()
        self.assertGreaterEqual(high, 64.0)
        self.assertLessEqual(low, 0.1)
        self.zoom_on(8.0, (200.0, 60.0))
        m = self.middle_of_note()
        events = synth_pinch(m, 100.0, 1000.0)             # 8x -> past the most, settles at it
        m0, m1 = middles(events)
        held = ink.sheet_point(*self.frame_xy(*m0))
        self.play(events)
        self.assertAlmostEqual(ink.frame.zoom, high)
        self.assertEqual(ink.over.view_scale, high)       # ink drawn as vectors at this scale
        now = self.screen_of(*held)
        self.assertLess(math.hypot(now[0] - m1[0], now[1] - m1[1]), 1.5, f'{now} vs {m1}')
        # and all the way out again
        ink.set_zoom(0.01)
        pump(.6)
        self.assertAlmostEqual(ink.frame.zoom, low)

    def test_pan_far_into_negative_space_and_draw_there(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        ink, frame = self.ink, self.ink.frame
        h = self.w.body_scroll.get_hadjustment()
        start = frame.view_box()
        sx, sy, sw, sh = self.scroller_rect()
        travel = 0.0
        lows = []
        h.connect('value-changed', lambda a: lows.append(a.get_value() - a.get_lower()))
        for _ in range(6):                                  # finger to the right: the view goes left
            a, b = (sx + 150, sy + sh / 2), (sx + sw - 150, sy + sh / 2 + 30)
            self.play(synth_drag(a, b, ms=500, rest=8))
            travel += b[0] - a[0]
        now = frame.view_box()
        self.assertGreater(min(lows), 0.5, 'the pan hit the edge of the canvas')
        self.assertLess(now[0], start[0] - travel * 0.9, (start, now, travel))
        x, y = now[0] + 200, now[1] + 200
        self.assertLess(x, -4000)
        ox, oy = frame.offset
        draw(ink.over, line(x + ox, y + oy, x + ox + 120, y + oy + 30))
        ink._last_stroke = None
        pump(.4)
        stroke = ink.layer.strokes()[-1]
        self.assertAlmostEqual(stroke.anchor['at'][0], x, delta=3)
        # it is drawn where it was drawn: under the same window point
        wx, wy = self.screen_of(*stroke.anchor['at'])
        self.assertTrue(sx <= wx <= sx + sw and sy <= wy <= sy + sh, (wx, wy))
        # saved and read back with its negative place
        self.w._flush_save()
        note = self.w.store.get_note(self.w.current.id if getattr(self.w, 'current', None) else '3')
        from prairie_apps.notes_ink import ink_run, read_layer
        layer = read_layer(ink_run(note.runs), ink.directory)
        self.assertAlmostEqual(layer.items[stroke.id]['anchor']['at'][0], x, delta=3)

    def test_pan_reveals_what_comes_into_view(self):
        """Nick: zoomed way into a picture, a one-finger pan left the rest blank until the finger lifted.
        Mid-pan, the window as drawn must match the note drawn afresh (nothing cached for an old view)."""
        from gi.repository import Gtk
        for layout in ('canvas', 'scroll', 'pages'):
            with self.subTest(layout=layout):
                if layout != self.ink.layout:
                    self.w._set_ink_layout(layout)
                    pump(.6)
                page, ink = self.page, self.ink
                buffer = page.buffer
                buffer.place_cursor(buffer.get_iter_at_line(4)[1])
                self.w._choose_picture_file()
                pump(.8)
                picture = page.pictures[-1]
                page.choose_picture(None)
                self.w.set_focus(None)
                pump(.2)
                ok, b = picture.compute_bounds(page.view)
                c = (b.get_x() + b.get_width() / 2, b.get_y() + b.get_height() / 2 + ink._line_dy(page.picture_line(picture)))
                if layout == 'canvas':
                    self.zoom_on(4.0, c)
                else:
                    ink.set_zoom(4.0)
                    pump(.6)
                    fx, fy = ink.frame.from_sheet(c[0] + ink.frame.offset[0], c[1] + ink.frame.offset[1])
                    s = self.w.body_scroll
                    for adj, v, size in ((s.get_hadjustment(), fx, s.get_width()), (s.get_vadjustment(), fy, s.get_height())):
                        adj.set_value(v - size / 2)
                    pump(.4)
                sx, sy, sw, sh = self.scroller_rect()
                frame = ink.frame

                def picture_rect():
                    ok, b = picture.compute_bounds(page.view)
                    dy = ink._line_dy(page.picture_line(picture))
                    x0, y0 = self.screen_of(b.get_x(), b.get_y() + dy)
                    x1, y1 = self.screen_of(b.get_x() + b.get_width(), b.get_y() + b.get_height() + dy)
                    return x0, y0, x1, y1
                p0 = picture_rect()
                clock = self.w.body_scroll.get_frame_clock()
                seen = []

                def painted(_clock):
                    if self.ink.touch.mode == 'pan':
                        seen[:] = [(picture_rect(), self.render(f'pan-{layout}-mid'))]
                hid = clock.connect('after-paint', painted)
                try:
                    self.play(synth_drag((sx + sw - 200, sy + sh - 150), (sx + 200, sy + 150), ms=900))
                finally:
                    clock.disconnect(hid)
                self.assertTrue(seen, 'no frames while panning')
                p1, shot = seen[0]
                png = pixels(shot)
                mx, my = p1[0] - p0[0], p1[1] - p0[1]
                new = drawn = 0
                for y in range(int(max(sy, p1[1])) + 4, int(min(sy + sh, p1[3])) - 4, 8):
                    for x in range(int(max(sx, p1[0])) + 4, int(min(sx + sw, p1[2])) - 4, 8):
                        if sx <= x - mx <= sx + sw and sy <= y - my <= sy + sh:
                            continue                       # was in view before the pan
                        new += 1
                        drawn += count(png, (x, y, 1, 1), lambda r, g, b: min(r, g, b) < 235 or max(r, g, b) - min(r, g, b) > 12)
                self.assertGreater(new, 50, f'{layout}: the pan revealed too little of the picture ({new})')
                self.assertGreater(drawn / new, 0.9, f'{layout}: {drawn}/{new} newly shown picture points drawn mid-pan')

    def board_on_screen(self):
        frame = self.ink.frame
        x0, y0, x1, y1 = frame.board()
        return self.screen_of(x0, y0) + self.screen_of(x1, y1)

    def test_a_corner_of_the_board_stays_where_it_is_put(self):
        """Nick: only the board's corner showing in the far bottom-right of the screen, zoomed out into
        the abyss: nothing snaps back when the finger lifts."""
        self.w._set_ink_layout('canvas')
        pump(.6)
        frame = self.ink.frame
        bx0, by0, bx1, by1 = frame.board()
        self.zoom_on(0.3, (bx0, by0))
        sx, sy, sw, sh = self.scroller_rect()
        c = self.screen_of(bx0, by0)
        target = (sx + sw - 120, sy + sh - 100)
        clock = self.w.body_scroll.get_frame_clock()
        last = []
        hid = clock.connect('after-paint', lambda _c: self.ink.touch.mode == 'pan' and last.append(self.screen_of(bx0, by0)))
        try:
            self.play(synth_drag(c, (target[0] + 10, target[1] + 8), ms=1400, steps=70, hold=200))
        finally:
            clock.disconnect(hid)
        pump(.8)
        now = self.screen_of(bx0, by0)
        self.assertTrue(last)
        self.assertGreater(now[0], sx + sw - 200, now)
        self.assertGreater(now[1], sy + sh - 180, now)
        self.assertLess(math.hypot(now[0] - last[-1][0], now[1] - last[-1][1]), 1.0, f'moved after the lift: {last[-1]} -> {now}')

    def test_a_board_thrown_out_of_sight_comes_back_a_little(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        frame = self.ink.frame
        bx0, by0, bx1, by1 = frame.board()
        self.zoom_on(0.12, (bx0, by0))
        sx, sy, sw, sh = self.scroller_rect()
        m = self.middle_of_note()
        width = (bx1 - bx0) * frame.scale
        travel = m[0] - sx + width + 60                    # the board's right edge ends 60 px past the left
        self.play(synth_drag((m[0] + travel / 2, m[1]), (m[0] - travel / 2, m[1]), ms=1400, steps=70, hold=200))
        pump(1.0)
        x0, y0, x1, y1 = self.board_on_screen()
        shown = min(x1, sx + sw) - max(x0, sx)
        part = frame.RESCUE_PART * sw
        self.assertGreater(shown, part - 2, f'not rescued: {shown:.1f} px of the board show')
        self.assertLess(shown, part + 12, f'moved more than needed: {shown:.1f} px show')

    def test_a_finger_at_rest_lifts_without_a_glide(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        m = self.middle_of_note()
        self.play(synth_drag((m[0] + 150, m[1]), (m[0] - 150, m[1]), ms=300, rest=8))
        self.assertIsNotNone(self.ink.touch._glide, 'a flick glides')
        self.ink.touch._stop_glide()
        self.play(synth_drag((m[0] + 150, m[1]), (m[0] - 150, m[1]), ms=300, rest=250))
        self.assertIsNone(self.ink.touch._glide, 'glided on from a finger at rest')

    def test_a_glide_caught_with_the_board_out_of_sight_brings_it_back(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        frame = self.ink.frame
        sx, sy, sw, sh = self.scroller_rect()
        for _ in range(5):                                          # flicks one after the other, to the left
            RIG.run(synth_drag((sx + sw - 60, sy + sh / 2), (sx + 60, sy + sh / 2), ms=220, rest=8), settle_ms=60)
        x1 = self.board_on_screen()[2]
        self.assertLess(x1, sx, 'the board is still in sight')
        self.play([(0, 'begin', 0, sx + sw / 2, sy + sh / 2), (60, 'end', 0, sx + sw / 2, sy + sh / 2)])
        pump(1.2)
        x1 = self.board_on_screen()[2]
        self.assertGreater(x1 - sx, frame.RESCUE_PART * sw - 2, 'the board stayed out of sight')

    def test_pinch_frame_times_on_a_heavy_note(self):
        """3000 handwritten strokes over a big board: a pinch from 100 % to 15 % and back draws every
        frame from the cached nodes (Python snapshot) within budget; render times are printed."""
        import random, sys, time
        from luma_appkit.ink import Stroke
        self.w._set_ink_layout('canvas')
        pump(.6)
        ink = self.ink
        rng = random.Random(7)
        for n in range(3000):
            x, y = rng.uniform(-4000, 4000), rng.uniform(-3000, 3000)
            pts, px, py = [], 0.0, 0.0
            for k in range(40):
                px += rng.uniform(0, 3)
                py = 6 * math.sin(k / 3 + n)
                pts.append((px, py, 0.6, 0, 8))
            ink.layer.add(Stroke(tool='pen', ink='ink', width=2.0, points=tuple(pts), anchor={'at': [x, y]}))
        ink.relayout()
        pump(1.0)
        m = self.middle_of_note()
        sx, sy, sw, sh = self.scroller_rect()
        d0 = min(900.0, sw - 80)
        renders = []

        def shots(n, frame):
            if n % 8 == 0:
                renderer = self.w.get_renderer()
                from gi.repository import Graphene, Gtk
                paintable = Gtk.WidgetPaintable.new(self.w)
                snap = Gtk.Snapshot()
                paintable.snapshot(snap, self.w.get_width(), self.w.get_height())
                node = snap.to_node()
                t = time.perf_counter()
                renderer.render_texture(node, Graphene.Rect().init(sx, sy, sw, sh))
                renders.append(round((time.perf_counter() - t) * 1000, 1))
            return False
        out = self.pinch_frames(synth_pinch(m, d0, d0 * 0.15), shots, last=False)
        back = self.pinch_frames(synth_pinch(m, d0 * 0.15, d0), shots, last=False)
        gaps = sorted(b - a for r in (out, back) for a, b in zip(r['t'], r['t'][1:]))
        snaps = sorted(out['snap'] + back['snap'])
        p95 = snaps[int(len(snaps) * 0.95) - 1]
        print(f'heavy pinch: {len(snaps)} frames, snapshot median {snaps[len(snaps) // 2]:.2f} ms, p95 {p95:.2f} ms, '
              f'max {snaps[-1]:.2f} ms; frame interval median {gaps[len(gaps) // 2]:.1f} ms, p95 {gaps[int(len(gaps) * .95) - 1]:.1f} ms; '
              f'{type(self.w.get_renderer()).__name__} render of the window: {renders} ms',
              file=sys.stderr)
        self.assertGreater(len(snaps), 20)
        self.assertLess(p95, 11.0)

    def test_second_finger_cancels_the_first(self):
        before = self.state()
        (x, y), _offset = self.text_point()
        self.play(placed('two_long', (x, y)))
        self.assertFalse(self.page.view.is_focus())
        self.assertEqual(self.state(), before)

    def bar_names(self):
        from prairie_apps.notes_lumaui import _children
        return [c.get_name() for c in _children(self.w.format_toolbar.bar_row)]

    def check_tap_types(self):
        """A finger tap on the text while the tools show: typing again (caret on that line, keyboard)."""
        self.ink.set_zoom(1.0)
        for adj in (self.w.body_scroll.get_hadjustment(), self.w.body_scroll.get_vadjustment()):
            adj.set_value(0)
        pump(.4)
        (x, y), offset = self.text_point()
        self.play(placed('tap', (x, y)))
        self.assertFalse(self.ink.tools_shown(), 'a finger tap on text left the pen tools up')
        self.assertFalse(self.w.markup.get_visible())
        self.assertNotIn('nt-tool-undo', self.bar_names())
        self.assertTrue(self.page.view.is_focus(), 'a finger tap on text did not bring the keyboard')
        caret = self.page.buffer.get_iter_at_mark(self.page.buffer.get_insert())
        self.assertEqual(caret.get_line(), self.page.buffer.get_iter_at_offset(offset).get_line())

    def test_finger_tap_on_text_while_the_pen_tools_show_types(self):
        import time
        self.ink._pen_watch(None, 0, 0)               # the pen came near: its tools show
        pump(.2)
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())
        (x, y), _offset = self.text_point()
        self.ink._last_pen = time.monotonic() + 30    # the pen is still writing: a touch is the hand
        self.play(placed('tap', (x, y)))
        self.assertTrue(self.ink.tools_shown())
        self.assertFalse(self.page.view.is_focus())
        self.ink._last_pen = time.monotonic() - 10    # the pen was put away
        before, at = self.state(), self.scroll()
        mx, my = self.middle_of_note()
        self.play(stroke((mx, my), (mx + 20, my - 220), ms=420))   # fingers still pan, never draw
        self.assertEqual(self.state(), before)
        self.assertGreater(self.scroll()[1] - at[1], 120, 'a finger did not pan with the pen tools up')
        self.assertTrue(self.ink.tools_shown())
        self.check_tap_types()
        self.ink._pen_watch(None, 0, 0)               # the pen comes back: the tools with it
        pump(.2)
        self.assertTrue(self.ink.tools_shown() and self.w.markup.get_visible())

    def test_finger_draws_without_a_pen_until_done_or_a_tap_on_text(self):
        self.assertFalse(self.ink.has_pen(), 'the rig has a pen')
        self.w._toggle_draw()
        pump(.3)
        self.assertIn('nt-tool-done', self.bar_names())
        strokes, at = len(self.ink.layer.strokes()), self.scroll()
        mx, my = self.middle_of_note()
        self.play(stroke((mx - 120, my), (mx + 60, my + 50)))
        self.assertEqual(len(self.ink.layer.strokes()), strokes + 1, 'a finger did not draw in Draw mode')
        self.assertEqual(self.scroll(), at, 'a finger drawing panned the note')
        self.play(twist((mx, my), 60, 120, 0, 0))     # two fingers never draw
        self.assertEqual(len(self.ink.layer.strokes()), strokes + 1)
        self.check_tap_types()


    def test_the_pen_coming_near_mid_pinch_ends_the_pinch(self):
        """A pinch is under way when the pen comes near (the router drops held fingers): the pinch ends
        where it shows, so the note is never left drawn stretched while the pen writes."""
        router = self.ink.touch
        mx, my = self.middle_of_note()
        router.mode, router._pinch_at = "pinch", (self.ink.frame.zoom, (mx, my))
        router.fingers = {object(): (mx - 50, my), object(): (mx + 50, my)}
        self.ink.pinch_begin((mx, my))
        self.ink.pinch_move(1.5, (mx, my))
        pump(.1)
        self.assertIsNotNone(self.ink.frame.pinch_from)
        router._pen_near()
        pump(.3)
        self.assertIsNone(self.ink.frame.pinch_from, 'the pinch picture stayed up after the pen came near')
        self.assertIsNone(router._pinch_at)
        self.assertGreater(self.ink.frame.zoom, 1.2, 'the pinch did not settle where it showed')

    def test_a_lift_a_menu_took_leaves_no_finger_behind(self):
        """A menu opens while fingers rest on the note and takes their lift: one finger pans again after.
        The third finger matters, one or two never come back to its place."""
        from gi.repository import Gtk
        router, (mx, my) = self.ink.touch, self.middle_of_note()
        menu = Gtk.Popover(autohide=True, child=Gtk.Label(label='Menu'))
        menu.set_parent(self.w.body_scroll)
        self.addCleanup(menu.unparent)
        down = [(k * 30, 'begin', k, mx + 40 * k, my) for k in range(3)]
        self.play(down + [(120, 'end', 0, mx, my), (150, 'end', 1, mx + 40, my)])
        self.assertEqual(len(router.fingers), 1)
        menu.popup()
        pump(.4)
        self.play([(0, 'end', 2, mx + 80, my)])
        menu.popdown()
        pump(.4)
        at = self.scroll()
        self.play([(0, 'begin', 0, mx, my)] + [(16 * k, 'update', 0, mx, my - 8 * k) for k in range(1, 16)]
                  + [(400, 'end', 0, mx, my - 120)])
        self.assertGreater(self.scroll()[1], at[1] + 60, 'one finger no longer pans')
        self.assertEqual(router.fingers, {})

    def test_a_pen_is_known_by_its_tool(self):
        """GTK gives a pen's events a device whose source is the mouse; only the tool tells."""
        from types import SimpleNamespace as Event
        from prairie_apps.notes_touch import TouchRouter
        self.assertTrue(TouchRouter._is_pen(Event(get_device_tool=lambda: object())))
        self.assertFalse(TouchRouter._is_pen(Event(get_device_tool=lambda: None)))

    def test_a_palm_pan_just_before_the_pen_is_undone(self):
        """The hand lands, the screen takes it for a finger and the note pans; the pen comes near within
        PALM_MS: the note slides back to where it was. A pan older than that stays."""
        from prairie_apps.notes_touch import PALM_MS
        router, (h, v) = self.ink.touch, (self.w.body_scroll.get_hadjustment(), self.w.body_scroll.get_vadjustment())
        for late, undone in ((PALM_MS // 2, True), (PALM_MS + 300, False)):
            at = self.scroll()
            router.mode, router._t0, router._scroll0 = "pan", 1000, at
            router.fingers = {object(): (0.0, 0.0)}
            h.set_value(at[0] + 60)
            v.set_value(at[1] + 110)
            moved = self.scroll()
            router._pen_near(1000 + late)
            pump(.4)
            if undone:
                self.assertEqual(self.scroll(), at, 'the palm\'s pan was not undone')
            else:
                self.assertEqual(self.scroll(), moved, 'an older pan was undone')
            self.assertIsNone(router.mode)

    def test_a_touch_outside_the_open_details_only_folds_them(self):
        """The pen tools' widths and colours are open: a finger on the note folds them and does nothing
        else (no stroke, no pan); the next one draws again (Apple Notes, GoodNotes)."""
        self.w._toggle_draw()
        pump(.3)
        self.w.markup.set_expanded(True)
        pump(.3)
        self.assertTrue(self.w.markup.expanded)
        strokes, at = len(self.ink.layer.strokes()), self.scroll()
        mx, my = self.middle_of_note()
        self.play(stroke((mx - 120, my), (mx + 60, my + 50)))
        self.assertFalse(self.w.markup.expanded, 'a finger on the note left the details open')
        self.assertEqual(len(self.ink.layer.strokes()), strokes, 'the folding touch also drew')
        self.assertEqual(self.scroll(), at, 'the folding touch also panned')
        self.assertTrue(self.ink.tools_shown())
        self.play(stroke((mx - 120, my), (mx + 60, my + 50)))
        self.assertEqual(len(self.ink.layer.strokes()), strokes + 1, 'the next touch did not draw')
        self.w._toggle_draw()
        pump(.3)

def stroke(a, b, ms=360, slot=0, steps=24):
    """One finger from a to b (window px), evenly in time."""
    out = [(0, 'begin', slot, a[0], a[1])]
    for k in range(1, steps + 1):
        f = k / steps
        out.append((int(ms * f), 'update', slot, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
    return out + [(ms + 8, 'end', slot, b[0], b[1])]


def twist(c, r0, r1, a0, a1, ms=480, steps=30):
    """Two fingers about c (window px): radius r0 -> r1, angle a0 -> a1 degrees (the second lands 30 ms later)."""
    out = []
    for slot, side in ((0, 0.0), (1, 180.0)):
        for k in range(steps + 1):
            f = k / steps
            r, a = r0 + (r1 - r0) * f, math.radians(a0 + (a1 - a0) * f + side)
            t = int(ms * f) + 30 * slot
            out.append((t, 'begin' if k == 0 else 'update', slot, c[0] + r * math.cos(a), c[1] + r * math.sin(a)))
        out.append((ms + 40 + 30 * slot, 'end', slot, out[-1][3], out[-1][4]))
    return sorted(out, key=lambda e: (e[0], e[2]))


class PictureTouchTest(TouchTest):
    """A finger on a picture: tap chooses it; on the chosen one a finger moves it, its corners scale it with
    the aspect kept, its top handle turns it; two fingers twist and scale it. Elsewhere fingers pan."""

    test_pan_scroll = test_pan_pages = test_pan_canvas = test_canvas = test_scroll = test_pages = None
    test_second_finger_cancels_the_first = None      # TouchTest's own, run there
    test_finger_tap_on_text_while_the_pen_tools_show_types = None
    test_finger_draws_without_a_pen_until_done_or_a_tap_on_text = None

    def setUp(self):
        super().setUp()
        self.w._set_ink_layout('canvas')
        pump(.6)
        top, height = self.page.view.get_line_yrange(self.page.buffer.get_end_iter())
        self.assertTrue(self.ink.place_at(80, top + height + 4 * self.ink._body_line()))
        self.w._choose_picture_file()
        pump(.8)
        self.picture = self.page.pictures[-1]
        self.page.choose_picture(None)
        self.w.set_focus(None)
        self.ink.set_zoom(1.0)
        pump(.4)
        box = self.ink.pictures.box(self.picture)
        fx, fy = self.ink.frame.from_sheet(self.ink.frame.offset[0] + box[0], self.ink.frame.offset[1] + box[1])
        s = self.w.body_scroll
        s.get_hadjustment().set_value(s.get_hadjustment().get_value() + fx - self.win(s, s.get_width() / 2, 0)[0]
                                      + self.win(self.ink.frame, 0, 0)[0] - self.win(s, 0, 0)[0])
        pump(.2)
        cx, cy = self.at(box[0], box[1])
        mx, my = self.middle_of_note()
        s.get_vadjustment().set_value(s.get_vadjustment().get_value() + cy - my)
        s.get_hadjustment().set_value(s.get_hadjustment().get_value() + cx - mx)
        pump(.4)

    def at(self, vx, vy):
        frame = self.ink.frame
        return self.win(frame, *frame.from_sheet(frame.offset[0] + vx, frame.offset[1] + vy))

    def box(self):
        return self.ink.pictures.box(self.picture)

    def choose(self):
        cx, cy, *_ = self.box()
        self.play(placed('tap', self.at(cx, cy)))
        self.assertIs(self.page.chosen, self.picture, 'a finger tap did not choose the picture')
        self.assertFalse(self.page.view.is_focus())

    def test_tap_chooses_and_corner_scales_with_the_aspect_kept(self):
        self.choose()
        cx, cy, w, h, _rot = self.box()
        corner = self.at(cx + w / 2, cy + h / 2)
        self.play(stroke(corner, (corner[0] + 90, corner[1] + 20)))
        ncx, ncy, nw, nh, _ = self.box()
        self.assertGreater(nw, w + 40)
        self.assertAlmostEqual(nh / nw, h / w, delta=0.01)          # never stretched
        self.assertAlmostEqual(ncx - nw / 2, cx - w / 2, delta=2)   # the opposite corner stays put
        self.assertAlmostEqual(ncy - nh / 2, cy - h / 2, delta=2)
        self.assertIs(self.page.chosen, self.picture)

    def test_finger_moves_the_chosen_picture(self):
        self.choose()
        cx, cy, w, h, _rot = self.box()
        scroll = self.scroll()
        start = self.at(cx, cy)
        self.play(stroke(start, (start[0] + 70, start[1] + 45)))
        ncx, ncy, *_ = self.box()
        zoom = self.ink.frame.scale
        self.assertAlmostEqual(ncx - cx, 70 / zoom, delta=3)
        self.assertAlmostEqual(ncy - cy, 45 / zoom, delta=3)
        self.assertEqual(self.scroll(), scroll, 'moving a picture panned the note')

    def test_turn_handle_snaps_to_a_right_angle(self):
        self.choose()
        cx, cy, w, h, _rot = self.box()
        zoom = self.ink.frame.scale
        handle = self.at(cx, cy - h / 2 - 30 / zoom)
        middle = self.at(cx, cy)
        r = middle[1] - handle[1]
        self.play(stroke(handle, (middle[0] + r * math.sin(math.radians(87)), middle[1] - r * math.cos(math.radians(87)))))
        self.assertEqual(self.picture.rotation, 90)
        self.assertEqual(self.box()[:2], (cx, cy))                  # turned about its middle

    def test_two_fingers_twist_the_chosen_picture_not_the_note(self):
        self.choose()
        zoom, scroll = self.ink.frame.zoom, self.scroll()
        cx, cy, w, h, _rot = self.box()
        r = min(w, h) * self.ink.frame.scale / 4
        self.play(twist(self.at(cx, cy), r, r * 1.4, 10, 40))
        self.assertAlmostEqual(self.picture.rotation, 30, delta=3)
        self.assertAlmostEqual(self.box()[2] / w, 1.4, delta=0.08)
        self.assertEqual(self.ink.frame.zoom, zoom, 'two fingers on the chosen picture zoomed the note')
        self.assertIsNone(self.ink.frame.pinch_from)
        self.assertEqual(self.scroll(), scroll)

    # ── Nick's Surface session 2026-12-10: pictures and ink are separate things ──
    def painted(self, events=None, act=None):
        """Play `events` (or run `act`) and keep, for every painted frame, the window point where the
        picture's middle was painted (None: not painted that frame)."""
        from gi.repository import Graphene
        from prairie_apps import notes_richtext
        frames, seen = [], {}
        paint0 = notes_richtext.paint_picture

        def paint(snapshot, picture, box, widget, *more):
            if picture is self.picture:
                ok, p = widget.compute_point(self.w, Graphene.Point().init(box[0], box[1]))
                seen['at'] = (round(p.x, 1), round(p.y, 1)) if ok else None
            return paint0(snapshot, picture, box, widget, *more)
        clock = self.w.body_scroll.get_frame_clock()

        def after(_clock):
            frames.append(seen.pop('at', None))
            self.scrolls.append(tuple(round(v) for v in self.scroll()))
        self.scrolls = []
        notes_richtext.paint_picture = paint
        hid = clock.connect('after-paint', after)
        try:
            if events is not None:
                self.play(events)
            else:
                act()
                pump(1.2)
        finally:
            clock.disconnect(hid)
            notes_richtext.paint_picture = paint0
        return frames

    def ink_over_picture(self):
        cx, cy, w, h, _rot = self.box()
        stroke = scribble(self.ink, cx - w / 4, cy - h / 4, min(w, h) / 2, '#d03030', width=6.0)
        pump(.3)
        return stroke.id

    def place_of(self, stroke_id):
        self.ink._places = None
        return tuple(round(v, 1) for v in self.ink._place(self.ink.layer.stroke(stroke_id)))

    def test_moving_turning_or_sizing_a_picture_leaves_the_ink_where_it_is(self):
        sid = self.ink_over_picture()
        before = self.place_of(sid)
        self.choose()
        cx, cy, w, h, _rot = self.box()
        start = self.at(cx, cy)
        self.play(stroke(start, (start[0] + 160, start[1] + 70)))       # a finger moves the picture
        self.assertGreater(self.box()[0] - cx, 100, 'the picture did not move')
        self.assertEqual(self.place_of(sid), before, 'the ink went with the picture')
        cx, cy, w, h, _rot = self.box()
        corner = self.at(cx + w / 2, cy + h / 2)
        self.play(stroke(corner, (corner[0] + 80, corner[1] + 20)))     # a corner scales it
        self.assertGreater(self.box()[2], w + 30)
        r = min(w, h) * self.ink.frame.scale / 4
        self.play(twist(self.at(*self.box()[:2]), r, r * 1.2, 0, 40))   # two fingers turn it
        self.assertNotEqual(self.picture.rotation, 0)
        self.assertTrue(self.ink.pictures.nudge(self.picture, 10, 10))  # the arrows nudge it
        self.ink.pictures.duplicate(self.picture)
        pump(.4)
        self.assertEqual(self.place_of(sid), before, 'a picture change moved the ink')
        self.assertIn(sid, self.ink.layer.items)
        self.assertEqual(len(self.ink.layer.strokes()), 1, 'a picture change added or dropped ink')

    def test_finger_tap_on_a_picture_while_the_pen_tools_show_chooses_it(self):
        import time
        self.ink._pen_watch(None, 0, 0)               # the pen came near: its tools show
        pump(.2)
        self.assertTrue(self.ink.tools_shown())
        self.ink._last_pen = time.monotonic() - 10    # the pen was put down a while ago
        cx, cy, *_ = self.box()
        self.play(placed('tap', self.at(cx, cy)))
        self.assertIs(self.page.chosen, self.picture, 'a finger tap did not choose the picture under the pen tools')
        self.assertFalse(self.ink.tools_shown(), 'the pen tools stayed out over the chosen picture')
        self.assertIn('nt-picture-done', self.bar_names(), self.bar_names())
        start = self.at(cx, cy)                       # chosen: a finger moves it at once
        self.play(stroke(start, (start[0] + 60, start[1] + 30)))
        self.assertGreater(self.box()[0] - cx, 30)

    def test_a_picture_let_go_is_painted_where_it_lands_from_the_first_frame(self):
        self.choose()
        for dx, dy in ((170, 60), (-120, -45)):       # right/down, then left/up
            cx, cy, *_ = self.box()
            start = self.at(cx, cy)
            end = (start[0] + dx, start[1] + dy)
            frames = self.painted(stroke(start, end, ms=420))
            pump(.8)
            final = self.at(*self.box()[:2])
            near = [k for k, f in enumerate(frames) if f is not None and math.hypot(f[0] - end[0], f[1] - end[1]) < 2]
            self.assertTrue(near, f'never painted under the finger {end} (frames {frames})')
            off = [(k, f) for k, f in enumerate(frames[near[0]:], near[0])
                   if f is not None and math.hypot(f[0] - final[0], f[1] - final[1]) > 1.5]
            self.assertEqual(off, [], f'painted away from where it landed {final} (frames {frames})')

    def test_a_dropped_picture_is_painted_where_it_is_put_from_the_first_frame(self):
        cx, cy, w, h, _rot = self.box()
        spot = (cx + w / 2 + 120, cy - h / 2)                 # empty space beside it, in sight
        before = len(self.page.pictures)

        def drop():
            self.assertTrue(self.ink.place_at(*spot))
            self.picture = self.page.insert_picture(self.picture.name)   # import_files, at the caret
        frames = self.painted(act=drop)
        self.assertEqual(len(self.page.pictures), before + 1)
        final = self.at(*self.box()[:2])
        shown = [f for f in frames if f is not None]
        self.assertTrue(shown, 'the dropped picture was never painted')
        off = [f for f in shown if math.hypot(f[0] - final[0], f[1] - final[1]) > 1.5]
        self.assertEqual(off, [], f'painted away from where it was put {final} (frames {frames})')

    def test_pan_starting_on_a_picture_not_chosen_pans_the_note(self):
        cx, cy, w, h, _rot = self.box()
        before, scroll = self.box(), self.scroll()
        start = self.at(cx, cy)
        self.play(stroke(start, (start[0] - 20, start[1] - 160), ms=420))
        self.assertIsNone(self.page.chosen)
        self.assertEqual(self.box(), before, 'the picture moved')
        self.assertGreater(self.scroll()[1] - scroll[1], 120, 'the note did not pan')


if __name__ == '__main__':
    unittest.main()
