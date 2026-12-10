# SPDX-License-Identifier: Apache-2.0
"""Writing on a full page stays as fast as on an empty one (real Notes window, fixture library).

A Canvas page fills with handwritten digits (NOTES_INK_BENCH_N strokes, default 1500). At checkpoints six
strokes are written in real time with the main loop and the frame clock running, as a pen would: samples
arrive every few ms and each frame should show the live stroke, while the autosave falls due mid-stroke.
Per checkpoint: frames that showed the live stroke per 100 ms of writing and the longest wait for one, the
stroke commit (end() and its handlers), the first frame after the stroke (finished ink drawn again, layout),
a save, and saves that ran while the pen was down (none may). The cost of a stroke must not grow with the
page. NOTES_INK_BENCH_OUT=<file> also writes the table.
"""
import math
import os
import statistics
import time
import unittest

from notes_ink_runtime import InkWindow, pump  # noqa: E402  (sets the gi versions)
from gi.repository import GLib  # noqa: E402
from luma_appkit import ink_canvas as icm  # noqa: E402

N = int(os.environ.get('NOTES_INK_BENCH_N') or 1500)
CHECKPOINTS = [c for c in (0, 100, 250, 500, 750, 1000, 1250, 1500, 2000, 3000) if c <= N]

# Digits as pen paths in a 10 x 16 box (y down); a few take two strokes, like handwriting.
_DIGITS = {
    0: [[(5 + 5 * math.cos(a / 12 * 2 * math.pi), 8 + 8 * math.sin(a / 12 * 2 * math.pi)) for a in range(13)]],
    1: [[(3, 3), (6, 0), (6, 8), (6, 16)]],
    2: [[(0, 4), (2, 1), (5, 0), (8, 1), (9, 4), (7, 8), (3, 12), (0, 16), (5, 16), (10, 16)]],
    3: [[(0, 1), (5, 0), (9, 3), (5, 7), (9, 11), (8, 15), (4, 16), (0, 15)]],
    4: [[(7, 0), (3, 6), (0, 11), (5, 11), (10, 11)], [(7, 4), (7, 10), (7, 16)]],
    5: [[(9, 0), (5, 0), (1, 0)], [(1, 0), (0, 7), (5, 6), (9, 9), (9, 13), (5, 16), (0, 15)]],
    6: [[(8, 0), (4, 3), (1, 8), (0, 13), (3, 16), (7, 15), (9, 12), (6, 9), (2, 10), (0, 13)]],
    7: [[(0, 0), (5, 0), (10, 0), (7, 6), (4, 12), (3, 16)], [(3, 8), (6, 8), (9, 8)]],
    8: [[(5, 8), (1, 5), (2, 1), (5, 0), (8, 1), (9, 5), (5, 8), (1, 11), (1, 15), (5, 16), (9, 15), (9, 11),
         (5, 8)]],
    9: [[(9, 5), (6, 8), (2, 7), (0, 4), (2, 0), (6, 0), (9, 3), (9, 9), (7, 14), (4, 16)]],
}


def _dense(path, per=3.0):
    """Samples along a digit path about `per` units apart (a 240 Hz pen writing small)."""
    out = []
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        n = max(1, int(math.hypot(x1 - x0, y1 - y0) / per))
        out += [(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n) for i in range(n)]
    return out + [path[-1]]


def digit_strokes(origin=(0.0, 0.0)):
    """Endless handwritten numbers in rows below the text (canvas coordinates from `origin`, the sheet's
    corner), 2.2x size, each stroke a list of (x, y)."""
    k = 0
    while True:
        d = k % 10
        row, col = divmod(k, 12)
        ox, oy = origin[0] + 40 + col * 34 + (row % 3) * 2, origin[1] + 400 + row * 46
        for path in _DIGITS[d]:
            pts = [(ox + 2.2 * x + 0.4 * math.sin(i + k), oy + 2.2 * y) for i, (x, y) in enumerate(_dense(path))]
            yield pts
        k += 1


class Frames:
    """The window's frame clock: each painted frame's start, end, and whether the ink canvas drew in it
    (live = with the live stroke, built = finished ink rebuilt)."""

    def __init__(self, window):
        self.frames = []
        self._cur = None
        clock = window.get_frame_clock()
        clock.connect('before-paint', self._before)
        clock.connect('layout', self._layout)
        clock.connect('after-paint', self._after)
        self._orig = icm.InkCanvas._ink_node
        frames = self

        def ink_node(canvas):
            cur = frames._cur
            t = time.perf_counter()
            rebuilt = canvas._node is None
            out = frames._orig(canvas)
            if cur is not None and canvas.role == 'over':
                cur['over'] = True
                cur['live'] = cur['live'] or canvas._builder is not None or (
                    canvas._partner is not None and canvas._partner._builder is not None)
            if cur is not None and rebuilt:
                cur['built_ms'] += (time.perf_counter() - t) * 1000
            return out
        icm.InkCanvas._ink_node = ink_node

    def close(self):
        icm.InkCanvas._ink_node = self._orig

    def _before(self, _clock):
        self._cur = {'t0': time.perf_counter(), 'over': False, 'live': False, 'built_ms': 0.0}

    def _layout(self, _clock):
        if self._cur is not None:
            self._cur['tl'] = time.perf_counter()

    def _after(self, _clock):
        if self._cur is not None:
            self._cur['t1'] = time.perf_counter()
            self.frames.append(self._cur)
            self._cur = None


def run_until(cond, timeout=0.5):
    ctx = GLib.MainContext.default()
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline and not cond():
        if not ctx.iteration(False):
            time.sleep(0.0005)


class HeavyPageBench(InkWindow):
    size = (1280, 860)

    def test_writing_cost_stays_flat_as_the_page_fills(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        over = self.ink.over
        over.set_tool('pen')
        frames = Frames(self.w)
        saves = []
        save0 = self.w._save

        def save():
            t = time.perf_counter()
            out = save0()
            saves.append((t, time.perf_counter()))
            return out
        self.w._save = save
        strokes = digit_strokes(self.ink.frame.offset)
        rows, drawn = [], 0
        try:
            for checkpoint in CHECKPOINTS:
                while drawn < checkpoint:
                    self._quick(over, next(strokes))
                    drawn += 1
                pump(.4)                          # lay out and draw the page as it is now
                rows.append(self._measure(over, strokes, frames, saves, checkpoint))
                drawn += 6
        finally:
            frames.close()
            del self.w._save
        lines = ['strokes  live/100ms  worst_gap_ms  commit_ms  first_frame_ms  rebuild_ms  layout_ms  save_ms'
                 '  saves_mid_stroke']
        for r in rows:
            lines.append('%7d  %10.1f  %12.1f  %9.2f  %14.2f  %10.2f  %9.2f  %7.2f  %16d' % (
                r['n'], r['fps'], r['gap'], r['commit'], r['first'], r['rebuild'], r['layout'], r['save'], r['mid']))
        table = '\n'.join(lines)
        print('\n' + table, flush=True)
        out = os.environ.get('NOTES_INK_BENCH_OUT')
        if out:
            with open(out, 'w') as f:
                f.write(table + '\n')
        self.assertGreaterEqual(len(self.ink.layer.strokes()), CHECKPOINTS[-1])
        first, last = rows[0], rows[-1]
        # flat: writing on a full page costs what it costs on an empty one, give or take noise
        self.assertLess(last['commit'], first['commit'] + 2.0, table)
        self.assertLess(last['first'], first['first'] + 5.0, table)
        self.assertLess(last['rebuild'], 2.0, table)
        self.assertGreater(last['fps'], 0.7 * first['fps'], table)
        self.assertEqual(sum(r['mid'] for r in rows), 0, table)

    def _quick(self, canvas, pts):
        x, y = pts[0]
        canvas.begin(x, y, 0.6, tool='pen', t_ms=0)
        for i, (x, y) in enumerate(pts[1:], 1):
            canvas.extend(x, y, 0.5 + 0.3 * math.sin(i / 5) ** 2, t_ms=i * 4)
        canvas.end()

    def _measure(self, canvas, strokes, frames, saves, n):
        live_fps, gaps, commits, firsts, rebuilds, layouts, mid = [], [], [], [], [], [], 0
        for _ in range(6):
            pts = next(strokes)
            del frames.frames[:]
            del saves[:]
            x, y = pts[0]
            t0 = time.perf_counter()
            canvas.begin(x, y, 0.6, tool='pen', t_ms=0)
            # the autosave falls due now (it has waited its longest), in the middle of the stroke
            self.w._dirty_since = GLib.get_monotonic_time() - 10_000_000
            self.w._content_changed()
            # a 240 Hz pen: 3 samples every 12 ms, the main loop runs in between (as it does on the device)
            i = 1
            while i < len(pts):
                for x, y in pts[i:i + 3]:
                    canvas.extend(x, y, 0.5 + 0.3 * math.sin(i / 5) ** 2, t_ms=i * 4)
                i += 3
                tick = time.perf_counter() + 0.012
                run_until(lambda: time.perf_counter() >= tick, 0.012)
            t_end = time.perf_counter()
            live = [f['t1'] for f in frames.frames if f['live'] and f['t1'] <= t_end]
            live_fps.append(len(live) / max(0.001, t_end - t0) * 0.1)
            gaps.append(max(b - a for a, b in zip([t0] + live, live + [t_end])) * 1000)
            mid += sum(1 for a, _b in saves if a < t_end)
            seen = len(frames.frames)
            t = time.perf_counter()
            canvas.end()
            commits.append((time.perf_counter() - t) * 1000)
            run_until(lambda: len(frames.frames) > seen, 1.0)
            after = frames.frames[seen:]
            if after:
                f = after[0]
                firsts.append((f['t1'] - f['t0']) * 1000)
                rebuilds.append(f['built_ms'])
                layouts.append((f.get('tl', f['t0']) - f['t0']) * 1000)
            pump(.1)
        t = time.perf_counter()
        self.w._content_changed()
        self.w._save()
        save = (time.perf_counter() - t) * 1000
        med = statistics.median
        return {'n': n, 'fps': med(live_fps), 'gap': max(gaps), 'commit': med(commits),
                'first': med(firsts) if firsts else -1, 'rebuild': med(rebuilds) if rebuilds else -1,
                'layout': med(layouts) if layouts else -1, 'save': save, 'mid': mid}


if __name__ == '__main__':
    unittest.main()
