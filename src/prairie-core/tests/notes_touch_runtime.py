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

from notes_ink_runtime import ROOT, InkWindow, pump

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
        self.check_pinch('pinch')
        self.check_pinch('pinch_long')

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

    def test_second_finger_cancels_the_first(self):
        before = self.state()
        (x, y), _offset = self.text_point()
        self.play(placed('two_long', (x, y)))
        self.assertFalse(self.page.view.is_focus())
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
