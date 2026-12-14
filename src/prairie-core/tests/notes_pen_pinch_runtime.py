# SPDX-License-Identifier: Apache-2.0
"""The pen after a pinch whose fingers were lost (touch rig: real touch through headless mutter).

On the Surface the touch screen drops resting fingers when the pen nears, and no touch-end reaches the app.
A pinch begun by such a finger stayed open: the note kept showing the picture taken when it began, every
stroke drawn meanwhile showed nothing and the frame clock stopped (the ink canvas's redraws never reached
the window), until the next touch ended the pinch and all of them appeared at once. The pen's first event
ends the pinch; the stroke then shows frame by frame.

Runs only under the touch rig (touchrig.TouchRig importable, WAYLAND_DISPLAY set): notes-ink-tools/touch/run-touch.sh.
"""
import math
import time
import unittest

import notes_ink_heavy_bench as bench
import notes_touch_runtime as touch
from notes_ink_runtime import InkWindow, pump
from gi.repository import Gdk


class _PenEvent:
    """What the stylus sends first as it nears the glass (a proximity motion), as the router sees it."""
    def get_event_type(self):
        return Gdk.EventType.MOTION_NOTIFY

    def get_device_tool(self):
        return object()                    # what tells a pen from a mouse (its device does not, on Wayland)


class PenAfterLostPinch(InkWindow):
    size = (1280, 800)

    @classmethod
    def setUpClass(cls):
        if touch.TouchRig is None:
            raise unittest.SkipTest('needs the touch rig')
        if touch.RIG is None:
            touch.RIG = touch.TouchRig()
        super().setUpClass()

    def test_pen_ends_a_pinch_whose_fingers_were_lost(self):
        self.w._set_ink_layout('canvas')
        pump(.6)
        self.w.set_focus(None)
        frame, over = self.ink.frame, self.ink.over
        s = self.w.body_scroll
        found = s.translate_coordinates(self.w, s.get_width() / 2, s.get_height() / 2)
        at = (found[1], found[2]) if len(found) == 3 else found
        events = touch.placed('pinch', at)
        ends = [e for e in events if e[1] == 'end']
        held = [e for e in events if e[1] != 'end'][:len(events) // 2]   # mid-pinch, the fingers' ends never come
        lifted = False
        try:
            touch.RIG.run(held, settle_ms=300)
            self.assertIsNotNone(frame.pinch_from, 'the pinch did not begin')
            self.ink.touch._event(self.ink.touch.legacy, _PenEvent())
            pump(.4)
            self.assertIsNone(frame.pinch_from, 'the pen left the note showing the pinch picture')
            frames = bench.Frames(self.w)
            try:
                for k, pts in zip(range(3), bench.digit_strokes(frame.offset)):
                    del frames.frames[:]
                    t0 = time.perf_counter()
                    over.begin(*pts[0], 0.6, tool='pen', t_ms=0)
                    for i in range(1, len(pts), 3):
                        for x, y in pts[i:i + 3]:
                            over.extend(x, y, 0.5 + 0.3 * math.sin(i / 5) ** 2, t_ms=i * 4)
                        tick = time.perf_counter() + 0.012
                        bench.run_until(lambda: time.perf_counter() >= tick, 0.012)
                    t1 = time.perf_counter()
                    live = [f for f in frames.frames if f['live'] and f['t1'] <= t1]
                    self.assertGreaterEqual(len(live), (t1 - t0) / 0.05,
                                            f'stroke {k}: {len(live)} frames showed it in {(t1 - t0) * 1000:.0f} ms')
                    over.end()
                    pump(.1)
            finally:
                frames.close()
            touch.RIG.run([(0, 'end', e[2], e[3], e[4]) for e in ends], settle_ms=300)
            lifted = True
        finally:
            if not lifted:
                touch.RIG.run([(0, 'end', e[2], e[3], e[4]) for e in ends], settle_ms=300)


if __name__ == '__main__':
    unittest.main()
