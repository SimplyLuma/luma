# SPDX-License-Identifier: Apache-2.0
"""luma_appkit.ink: strokes, smoothing, outlines, erasing, undo and the ink layer format (no GTK)."""
import importlib.util
import math
import sys
import time
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[2] / 'src/luma-platform/appkit/luma_appkit/ink.py'
spec = importlib.util.spec_from_file_location('luma_ink_under_test', path)
ink = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ink
spec.loader.exec_module(ink)


def wave(builder, n=240, hz=240.0, x0=10.0, y0=50.0, pressure=None, jitter=0.0):
    for i in range(n):
        p = (0.3 + 0.7 * i / n) if pressure is None else pressure
        builder.add(x0 + i * 0.8 + jitter * math.sin(i * 2.7), y0 + 15 * math.sin(i / 25) + jitter * math.cos(i * 3.1),
                    p, 0.0, i * 1000.0 / hz)
    return builder.finish()


def line(n=100, x0=0.0, x1=100.0, y=0.0, pressure=0.8):
    return tuple((x0 + (x1 - x0) * i / (n - 1), y, pressure, 0.0, 4) for i in range(n))


class EncodingTests(unittest.TestCase):
    def test_points_round_trip_within_a_sixteenth_point(self):
        stroke = wave(ink.StrokeBuilder('pen', 'ink', 3))
        back = ink.decode_points(ink.encode_points(stroke.points))
        self.assertEqual(len(back), len(stroke.points))
        for a, b in zip(stroke.points, back):
            self.assertLessEqual(abs(a[0] - b[0]), 1 / 32 + 1e-9)
            self.assertLessEqual(abs(a[1] - b[1]), 1 / 32 + 1e-9)
            self.assertLessEqual(abs(a[2] - b[2]), 1 / 255)
            self.assertEqual(a[4], b[4])

    def test_negative_coordinates_and_large_jumps(self):
        pts = ((-500.25, 12000.5, 1.0, 0.5, 0), (3000.0, -42.0, 0.0, 0.0, 70000))
        back = ink.decode_points(ink.encode_points(pts))
        self.assertAlmostEqual(back[0][0], -500.25)
        self.assertAlmostEqual(back[1][1], -42.0)
        self.assertEqual(back[1][4], 70000)

    def test_compact(self):
        stroke = wave(ink.StrokeBuilder('pen', 'ink', 3), n=480)
        self.assertLess(len(ink.encode_points(stroke.points)) / len(stroke.points), 9)  # base64 bytes per sample


class SmoothingTests(unittest.TestCase):
    def test_one_euro_removes_jitter_when_slow(self):
        f = ink.OneEuro()
        raw = [100 + (1 if i % 2 else -1) * 0.8 for i in range(200)]
        out = [f(v, i / 240) for i, v in enumerate(raw)]
        self.assertLess(max(out[100:]) - min(out[100:]), 0.5)

    def test_one_euro_follows_fast_motion_closely(self):
        f = ink.OneEuro()
        out = [f(i * 4.0, i / 240) for i in range(120)]  # 960 pt/s
        self.assertLess(120 * 4.0 - 4.0 - out[-1], 12.0)

    def test_stroke_ends_where_the_pen_lifted(self):
        b = ink.StrokeBuilder('pen', 'ink', 3)
        for i in range(60):
            b.add(i * 3.0, 0.0, 1.0, 0.0, i * 4.0)
        s = b.finish()
        self.assertAlmostEqual(s.points[-1][0], 59 * 3.0)
        self.assertAlmostEqual(s.points[0][0], 0.0)

    def test_tap_is_a_dot(self):
        b = ink.StrokeBuilder('pen', 'ink', 4)
        b.add(5, 5, 1.0, 0, 0)
        s = b.finish()
        self.assertGreaterEqual(len(s.points), 2)
        x0, y0, x1, y1 = s.bounds()
        self.assertLess(x1 - x0, 8)

    def test_mouse_pressure_comes_from_speed(self):
        slow, fast = ink.StrokeBuilder(), ink.StrokeBuilder()
        for i in range(40):
            slow.add(i * 0.5, 0, None, 0, i * 8.0)
            fast.add(i * 6.0, 0, None, 0, i * 8.0)
        self.assertGreater(slow.points[-1][2], fast.points[-1][2])

    def test_close_samples_update_pressure_without_adding_points(self):
        b = ink.StrokeBuilder()
        b.add(0, 0, 0.2, 0, 0)
        b.add(0.01, 0, 1.0, 0, 4)
        self.assertEqual(len(b.points), 1)
        self.assertGreater(b.points[0][2], 0.2)


class OutlineTests(unittest.TestCase):
    def test_pressure_changes_width(self):
        s = ink.Stroke('pen', 'ink', 6, line(pressure=1.0))
        t = ink.Stroke('pen', 'ink', 6, line(pressure=0.1))
        h = lambda st: max(y for _, y in st.outline()) - min(y for _, y in st.outline())
        self.assertAlmostEqual(h(s), 6, delta=0.2)
        self.assertLess(h(t), 3)

    def test_round_caps_for_pen_flat_for_highlighter(self):
        pen = ink.Stroke('pen', 'ink', 6, line()).outline()
        hl = ink.Stroke('highlighter', 'ink', 6, line()).outline()
        self.assertLess(min(x for x, _ in pen), -1)  # the cap reaches past the first sample
        self.assertGreater(min(x for x, _ in hl), -0.01)

    def test_sharp_turn_stays_one_shape(self):
        pts = line(20, 0, 50) + tuple((50 - i * 2.5, 0.5, 0.8, 0, 4) for i in range(20))
        shape = ink.Stroke('pen', 'ink', 4, pts).outline()
        self.assertGreater(len(shape), 40)
        self.assertTrue(all(math.isfinite(x) and math.isfinite(y) for x, y in shape))


class EraseTests(unittest.TestCase):
    def test_hits(self):
        s = ink.Stroke('pen', 'ink', 4, line())
        self.assertTrue(ink.hits(s, (50, 5), radius=4))
        self.assertFalse(ink.hits(s, (50, 30), radius=4))
        self.assertTrue(ink.hits(s, (50, -30), (50, 30), radius=1))  # a fast swipe across it

    def test_partial_erase_cuts_cleanly_at_the_eraser_edge(self):
        s = ink.Stroke('pen', 'ink', 2, line(5))  # samples 25 pt apart: the cut is interpolated
        pieces = ink.erase_partial(s, (50, 0), radius=10)
        self.assertEqual(len(pieces), 2)
        self.assertAlmostEqual(pieces[0].points[-1][0], 40, delta=0.05)
        self.assertAlmostEqual(pieces[1].points[0][0], 60, delta=0.05)
        self.assertNotEqual(pieces[0].id, s.id)

    def test_partial_erase_at_an_end_and_misses(self):
        s = ink.Stroke('pen', 'ink', 2, line())
        self.assertEqual(len(ink.erase_partial(s, (0, 0), radius=10)), 1)
        self.assertIsNone(ink.erase_partial(s, (50, 40), radius=10))
        self.assertEqual(ink.erase_partial(s, (0, 0), (100, 0), radius=10), [])


class LayerTests(unittest.TestCase):
    def layer(self, device='a'):
        layer = ink.InkLayer('L', device=device)
        for k in range(3):
            layer.add(ink.Stroke('pen', 'ink', 3, line(y=k * 10.0)), stamp=f'{1000 + k}.{device}')
        return layer

    def test_blob_round_trip_and_stable_name(self):
        layer = self.layer()
        back = ink.InkLayer.from_blob(layer.to_blob())
        self.assertEqual(back.to_json(), layer.to_json())
        self.assertEqual(back.blob_name(), layer.blob_name())
        self.assertTrue(layer.blob_name().endswith('.ink'))
        self.assertEqual([s.points for s in back.strokes()], [s.points for s in layer.strokes()])

    def test_rejects_other_formats(self):
        with self.assertRaises(ValueError):
            ink.InkLayer.from_json({'lumaink': 2})

    def test_layout_choice_is_kept_and_the_latest_wins_in_a_merge(self):
        a, b = self.layer('a'), self.layer('b')
        self.assertNotIn('view_at', a.to_json())   # an older blob stays byte-identical
        a.set_view(layout='pages', size='letter', stamp='2000.a')
        b.set_view(layout='canvas', paper='dots', stamp='3000.b')
        back = ink.InkLayer.from_blob(a.to_blob())
        self.assertEqual((back.layout, back.size, back.view_at), ('pages', 'letter', '2000.a'))
        for merged in (a.merge(b), b.merge(a)):
            self.assertEqual((merged.layout, merged.paper, merged.view_at), ('canvas', 'dots', '3000.b'))
        self.assertEqual(a.merge(ink.InkLayer('L')).layout, 'pages')
        with self.assertRaises(ValueError):
            a.set_view(layout='spiral')

    def test_merge_is_a_union_commutative_and_idempotent(self):
        a, b = self.layer('a'), self.layer('b')
        b.erase([next(iter(b.items))], stamp='2000.b')
        a.moved['x'] = ['1500.a', 1, 0, 0, 1, 5, 5]
        b.moved['x'] = ['1600.b', 1, 0, 0, 1, 9, 9]
        ab, ba = a.merge(b), b.merge(a)
        self.assertEqual(ab.to_json()['items'], ba.to_json()['items'])
        self.assertEqual(ab.erased, ba.erased)
        self.assertEqual(ab.moved, ba.moved)
        self.assertEqual(ab.moved['x'][0], '1600.b')
        self.assertEqual(len(ab.strokes()), 5)
        self.assertEqual(ab.merge(ab).to_json(), ab.to_json())
        self.assertEqual(ab.merge(a).to_json()['items'], ab.to_json()['items'])

    def test_drawing_order_follows_clocks(self):
        layer = ink.InkLayer()
        late = ink.Stroke('pen', 'red', 3, line())
        early = ink.Stroke('pen', 'blue', 3, line())
        layer.add(late, stamp='2000.a')
        layer.add(early, stamp='1000.b')
        self.assertEqual([s.ink for s in layer.strokes()], ['blue', 'red'])

    def test_drawing_order_kept_as_strokes_come_and_go(self):
        layer, made = ink.InkLayer(), []
        for k, stamp in enumerate((5, 1, 9, 3, 9, 7, 2, 8)):   # asked for after each: kept, not sorted again
            made.append(layer.add(ink.Stroke('pen', 'ink', 3, line(y=k)), stamp=f'{stamp}000.d{k % 2}'))
            self.assertEqual(layer.ids(), sorted(layer.items, key=lambda i: (ink._clock_key(layer.items[i]['at']), i)))
        layer.erase(made[:2])
        self.assertNotIn(made[0], layer.ids())
        merged = layer.merge(ink.InkLayer())
        self.assertEqual(merged.ids(), layer.ids())

    def test_blob_is_the_plain_encoding_however_the_layer_changes(self):
        import gzip
        import json

        def plain(layer):
            text = json.dumps(layer.to_json(), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            return gzip.compress(text.encode('utf-8'), mtime=0)
        layer, made = ink.InkLayer('L', device='a'), []
        for k in range(40):
            anchor = {'at': [1.5, k]} if k % 2 else {'on': [k, 'café'], 'd': [0, 1]}
            made.append(layer.add(ink.Stroke('pen', 'ink', 2.5, line(y=k), anchor=anchor), stamp=f'{1000 + k}.a'))
            if k % 7 == 0:
                self.assertEqual(layer.to_blob(), plain(layer))
        layer.items[made[4]]['anchor']['on'][0] = 99            # anchors are brought up to date in place
        self.assertEqual(layer.to_blob(), plain(layer))
        layer.items[made[6]]['anchor'] = {'at': [3, 4]}
        self.assertEqual(layer.to_blob(), plain(layer))
        layer.erase(made[:3])
        layer.move(made[10:12], ink.affine(2.0, 1, 1))
        layer.set_view(paper='grid', paper_colour='cream')
        self.assertEqual(layer.to_blob(), plain(layer))
        self.assertEqual(layer.blob_name(), ink.InkLayer.from_blob(layer.to_blob()).blob_name())


class HistoryTests(unittest.TestCase):
    def test_recorded_app_steps_undo_and_redo_in_order(self):
        layer = ink.InkLayer()
        h = ink.InkHistory(layer)
        log = []
        h.draw(ink.Stroke('pen', 'ink', 3, line()))
        h.begin()
        h.record(lambda: log.append('undo a'), lambda: log.append('redo a'))
        h.record(lambda: log.append('undo b'), lambda: log.append('redo b'))
        h.commit()
        self.assertTrue(h.undo())
        self.assertEqual(log, ['undo b', 'undo a'])
        self.assertEqual(len(layer.strokes()), 1)
        self.assertTrue(h.redo())
        self.assertEqual(log[2:], ['redo a', 'redo b'])
        self.assertTrue(h.undo())
        self.assertEqual(log[4:], ['undo b', 'undo a'])

    def test_undo_redo_drawing(self):
        layer = ink.InkLayer()
        h = ink.InkHistory(layer)
        h.draw(ink.Stroke('pen', 'ink', 3, line()))
        h.draw(ink.Stroke('pen', 'ink', 3, line(y=10)))
        self.assertTrue(h.undo())
        self.assertEqual(len(layer.strokes()), 1)
        self.assertTrue(h.redo())
        self.assertEqual(len(layer.strokes()), 2)
        h.undo(); h.undo()
        self.assertEqual(layer.strokes(), [])
        self.assertFalse(h.undo())

    def test_undo_partial_erase_restores_the_whole_stroke(self):
        layer = ink.InkLayer()
        h = ink.InkHistory(layer)
        sid = h.draw(ink.Stroke('pen', 'ink', 3, line()))
        h.split(sid, ink.erase_partial(layer.stroke(sid), (50, 0), radius=8))
        self.assertEqual(len(layer.strokes()), 2)
        h.undo()
        [back] = layer.strokes()
        self.assertEqual(back.points, layer.stroke(sid).points)
        h.redo()
        self.assertEqual(len(layer.strokes()), 2)

    def test_one_gesture_is_one_step(self):
        layer = ink.InkLayer()
        h = ink.InkHistory(layer)
        ids = [h.draw(ink.Stroke('pen', 'ink', 3, line(y=k * 10.0))) for k in range(3)]
        h.begin()
        h.erase(ids[:2])
        h.erase(ids[2:])
        h.commit()
        self.assertEqual(layer.strokes(), [])
        h.undo()
        self.assertEqual(len(layer.strokes()), 3)

    def test_history_survives_a_merge_from_another_device(self):
        mine = ink.InkLayer('L', device='a')
        h = ink.InkHistory(mine)
        sid = h.draw(ink.Stroke('pen', 'ink', 3, line()))
        theirs = ink.InkLayer.from_blob(mine.to_blob(), device='b')
        theirs.add(ink.Stroke('pen', 'red', 3, line(y=20)))
        h.undo()
        merged = mine.merge(theirs)
        self.assertEqual([s.ink for s in merged.strokes()], ['red'])
        self.assertIn(sid, merged.erased)


def hand(xy, wobble=0.6):
    """Hand-drawn samples through `xy` (dense polyline) with a little wobble."""
    return tuple((x + wobble * math.sin(i * 1.7), y + wobble * math.cos(i * 2.3), 0.7, 0.0, 4)
                 for i, (x, y) in enumerate(xy))


def poly(corners, step=2.0):
    out = [corners[0]]
    for (ax, ay), (bx, by) in zip(corners, corners[1:]):
        n = max(1, int(math.hypot(bx - ax, by - ay) / step))
        out += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(1, n + 1)]
    return out


class ShapeTests(unittest.TestCase):
    def test_recognises_line_rect_ellipse_triangle_arrow(self):
        cases = {
            'line': poly([(10, 10), (200, 60)]),
            'rect': poly([(10, 10), (210, 12), (208, 110), (12, 108), (14, 14)]),
            'ellipse': [(100 + 80 * math.cos(2 * math.pi * i / 90 - 2.4), 60 + 40 * math.sin(2 * math.pi * i / 90 - 2.4))
                        for i in range(95)],
            'triangle': poly([(100, 10), (190, 150), (12, 148), (98, 14)]),
            'arrow': poly([(10, 100), (200, 100), (178, 88)]),
        }
        for want, xy in cases.items():
            found = ink.recognize(hand(xy))
            self.assertIsNotNone(found, want)
            self.assertEqual(found[0], want)

    def test_scribble_is_not_a_shape(self):
        xy = [(10 + i * 0.8, 50 + 15 * math.sin(i / 6)) for i in range(240)]
        self.assertIsNone(ink.recognize(hand(xy)))

    def test_snap_keeps_style_and_marks_the_shape(self):
        s = ink.Stroke('pen', 'red', 4, hand(poly([(10, 10), (210, 12), (208, 110), (12, 108), (14, 14)])))
        clean = ink.snap(s)
        self.assertEqual((clean.shape, clean.ink, clean.width), ('rect', 'red', 4))
        xs = [p[0] for p in clean.points]
        self.assertAlmostEqual(min(xs), min(p[0] for p in s.points), delta=0.01)
        back = ink.Stroke.from_item('x', clean.to_item())
        self.assertEqual(back.shape, 'rect')
        scribble = ink.Stroke('pen', 'ink', 3, hand([(10 + i * 0.8, 50 + 15 * math.sin(i / 6)) for i in range(240)]))
        self.assertIsNone(ink.snap(scribble))
        self.assertEqual(ink.snap(scribble, straight=True).shape, 'line')


class MoveTests(unittest.TestCase):
    def test_move_composes_and_scales_width(self):
        layer = ink.InkLayer(device='a')
        sid = layer.add(ink.Stroke('pen', 'ink', 2, line()))
        layer.move([sid], ink.affine(dx=10, dy=5), stamp='1.a')
        layer.move([sid], ink.affine(2.0, about=(0, 0)), stamp='2.a')
        s = layer.stroke(sid)
        self.assertAlmostEqual(s.points[0][0], 20)
        self.assertAlmostEqual(s.points[0][1], 10)
        self.assertAlmostEqual(s.width, 4)
        self.assertAlmostEqual(layer.base(sid).points[0][0], 0)
        back = ink.InkLayer.from_blob(layer.to_blob())
        self.assertAlmostEqual(back.stroke(sid).points[-1][0], 220, places=2)

    def test_concurrent_moves_latest_wins(self):
        a = ink.InkLayer(device='a')
        sid = a.add(ink.Stroke('pen', 'ink', 2, line()))
        b = ink.InkLayer.from_json(a.to_json(), device='b')
        a.move([sid], ink.affine(dx=10), stamp='5.a')
        b.move([sid], ink.affine(dx=-30), stamp='9.b')
        for m in (a.merge(b), b.merge(a)):
            self.assertAlmostEqual(m.stroke(sid).points[0][0], -30)

    def test_undo_redo_move_and_erase_after_move(self):
        layer = ink.InkLayer()
        h = ink.InkHistory(layer)
        sid = h.draw(ink.Stroke('pen', 'ink', 2, line()))
        h.move([sid], ink.affine(dx=50))
        self.assertAlmostEqual(layer.stroke(sid).points[0][0], 50)
        h.undo()
        self.assertAlmostEqual(layer.stroke(sid).points[0][0], 0)
        h.redo()
        self.assertAlmostEqual(layer.stroke(sid).points[0][0], 50)
        h.erase([sid])
        h.undo()  # the copy comes back where it was moved to
        (copy,) = layer.strokes()
        self.assertAlmostEqual(copy.points[0][0], 50)
        h.undo()  # and the move undoes on the copy
        self.assertAlmostEqual(layer.strokes()[0].points[0][0], 0)

    def test_lasso_encircles(self):
        s = ink.Stroke('pen', 'ink', 2, line(x0=20, x1=80, y=50))
        self.assertTrue(ink.encircled(s, [(10, 30), (90, 30), (90, 70), (10, 70)]))
        self.assertFalse(ink.encircled(s, [(10, 30), (40, 30), (40, 70), (10, 70)]))


class LatencyTests(unittest.TestCase):
    def test_240hz_input_fits_in_a_frame(self):
        """Ten seconds of 240 Hz pen input: each sample is cheap, and the live stroke's whole outline (what
        one frame draws) stays well under a 60 Hz frame."""
        b = ink.StrokeBuilder('pen', 'ink', 3)
        t0 = time.perf_counter()
        for i in range(2400):
            b.add(10 + i * 0.5, 50 + 20 * math.sin(i / 40), 0.5 + 0.5 * math.sin(i / 30), 0, i * 1000 / 240)
        per_sample = (time.perf_counter() - t0) / 2400
        t0 = time.perf_counter()
        b.stroke().outline()
        frame = time.perf_counter() - t0
        self.assertLess(per_sample, 0.0005)
        self.assertLess(frame, 0.012)


if __name__ == '__main__':
    unittest.main()
