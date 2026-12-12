# SPDX-License-Identifier: Apache-2.0
"""InkCanvas: pen, pencil and highlighter strokes, stroke and partial erasing, undo, roles and the frame cost.
LUMA_INK_SHOTS=<dir> also writes the pictures of a note page with typed text and ink, light and dark."""
import math
import os
import time
import unittest

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gdk, Graphene, Gsk, Gtk, Pango

from luma_appkit import InkCanvas
from luma_appkit.ink import InkLayer, InkHistory

W, H = 760, 520


def render(*parts, dark=False, text=None, scale=1):
    snap = Gtk.Snapshot()
    snap.scale(scale, scale)
    paper = Gdk.RGBA()
    paper.parse('#1e2026' if dark else '#ffffff')
    snap.append_color(paper, Graphene.Rect().init(0, 0, W, H))
    for part in parts:
        if part == 'text' and text:
            text(snap)
        elif part != 'text':
            part.do_snapshot(snap)
    renderer = Gsk.CairoRenderer.new()
    renderer.realize_for_display(Gdk.Display.get_default())
    texture = renderer.render_texture(snap.to_node(), Graphene.Rect().init(0, 0, W * scale, H * scale))
    renderer.unrealize()
    return texture


def pixels(texture):
    d = Gdk.TextureDownloader.new(texture)
    d.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = d.download_bytes()
    raw = data.get_data()
    return lambda x, y: tuple(raw[int(y) * stride + int(x) * 4:int(y) * stride + int(x) * 4 + 4])


def pen(canvas, pts, tool=None, hz=240.0):
    """Synthetic pen input at `hz`: (x, y, pressure) samples through the canvas's stroke API."""
    x, y, p = pts[0]
    canvas.begin(x, y, p, tool=tool, t_ms=0)
    for i, (x, y, p) in enumerate(pts[1:], 1):
        canvas.extend(x, y, p, t_ms=i * 1000 / hz)
    canvas.end()


def hline(x0, x1, y, p=0.8, n=120):
    return [(x0 + (x1 - x0) * i / (n - 1), y, p) for i in range(n)]


def scribble(x0, y0, word_w, n=200, seed=0.0):
    """Cursive-like loops moving right, pressure rising into each down stroke."""
    out = []
    for i in range(n):
        t = i / n
        a = t * (word_w / 9) * math.pi + seed
        out.append((x0 + t * word_w + 6 * math.cos(a), y0 - 11 * math.sin(a) + 4 * math.sin(a / 3),
                    0.35 + 0.6 * max(0.0, math.sin(a))))
    return out


def ellipse(cx, cy, rx, ry, turns=1.08, n=160):
    return [(cx + rx * math.cos(-2.6 + 2 * math.pi * turns * i / n) * (1 + 0.05 * i / n),
             cy + ry * math.sin(-2.6 + 2 * math.pi * turns * i / n), 0.5 + 0.4 * math.sin(i / 20)) for i in range(n)]


class InkCanvasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def canvas(self, **kw):
        c = InkCanvas(**kw)
        c.set_size_request(W, H)
        return c

    def test_pen_stroke_draws_where_it_went(self):
        c = self.canvas()
        pen(c, hline(100, 400, 200, p=1.0))
        px = pixels(render(c))
        self.assertLess(px(250, 200)[0], 80)    # dark ink on the line
        self.assertEqual(px(250, 230)[:3], (255, 255, 255))
        self.assertEqual(len(c.layer.strokes()), 1)

    def test_pressure_makes_wider_ink(self):
        c = self.canvas()
        c.set_style(width=10)
        pen(c, hline(100, 300, 100, p=1.0))
        pen(c, hline(100, 300, 300, p=0.05))
        px = pixels(render(c))
        thick = sum(px(200, 100 + d)[0] < 128 for d in range(-8, 9))
        thin = sum(px(200, 300 + d)[0] < 128 for d in range(-8, 9))
        self.assertGreater(thick, thin + 3)

    def test_highlighter_is_translucent_and_pencil_lighter_than_pen(self):
        c = self.canvas()
        c.set_style(ink='#ffb020', width=14)
        pen(c, hline(100, 400, 100), tool='highlighter')
        c.set_style(ink='ink', width=4)
        pen(c, hline(100, 400, 200, p=1.0), tool='pencil')
        pen(c, hline(100, 400, 300, p=1.0), tool='pen')
        px = pixels(render(c))
        hl = px(250, 100)
        self.assertGreater(hl[0], 230)   # the paper shows through
        self.assertLess(hl[2], 200)
        self.assertGreater(px(250, 200)[0], px(250, 300)[0])

    def test_stroke_eraser_and_undo(self):
        c = self.canvas()
        pen(c, hline(100, 400, 200))
        pen(c, hline(100, 400, 300))
        c.set_tool('eraser')
        pen(c, [(250, 150, 1), (250, 250, 1)])
        self.assertEqual(len(c.layer.strokes()), 1)
        self.assertTrue(c.undo())
        self.assertEqual(len(c.layer.strokes()), 2)
        self.assertTrue(c.redo())
        self.assertEqual(len(c.layer.strokes()), 1)

    def test_partial_eraser_leaves_both_ends(self):
        c = self.canvas()
        c.set_style(width=4)
        pen(c, hline(100, 400, 200, p=1.0))
        c.eraser = 'partial'
        pen(c, [(250, 170, 1), (250, 230, 1)], tool='eraser')
        px = pixels(render(c))
        self.assertEqual(px(250, 200)[:3], (255, 255, 255))
        self.assertLess(px(150, 200)[0], 80)
        self.assertLess(px(350, 200)[0], 80)
        self.assertEqual(len(c.layer.strokes()), 2)
        c.undo()
        self.assertEqual(len(c.layer.strokes()), 1)
        self.assertLess(pixels(render(c))(250, 200)[0], 80)

    def test_roles_split_highlighter_from_ink(self):
        layer = InkLayer()
        history = InkHistory(layer)
        under, over = self.canvas(layer=layer, history=history, role='under'), self.canvas(layer=layer, history=history, role='over')
        over.set_style(ink='#ffb020', width=14)
        pen(over, hline(100, 400, 100), tool='highlighter')
        over.set_style(ink='ink', width=4)
        pen(over, hline(100, 400, 300, p=1.0))
        under.refresh(); over.refresh()
        u, o = pixels(render(under)), pixels(render(over))
        self.assertNotEqual(u(250, 100)[:3], (255, 255, 255))
        self.assertEqual(u(250, 300)[:3], (255, 255, 255))
        self.assertEqual(o(250, 100)[:3], (255, 255, 255))
        self.assertLess(o(250, 300)[0], 80)

    def test_pair_draws_live_highlighter_under_and_erases_both(self):
        under, over = self.canvas(role='under'), self.canvas(role='over')
        over.pair(under)
        self.assertIs(under.layer, over.layer)
        over.set_style(ink='#ffb020', width=14)
        over.begin(100, 100, 1.0, tool='highlighter')
        for x in range(110, 400, 10):
            over.extend(x, 100, 1.0)
        # the live highlighter shows on the canvas behind the text, not on top
        self.assertNotEqual(pixels(render(under))(250, 100)[:3], (255, 255, 255))
        self.assertEqual(pixels(render(over))(250, 100)[:3], (255, 255, 255))
        over.end()
        over.set_tool('eraser')
        pen(over, [(250, 60, 1.0), (250, 140, 1.0)], tool='eraser')
        self.assertEqual(over.layer.strokes(), [])

    def test_placement_moves_drawing_and_erasing(self):
        c = self.canvas()
        offset = {'x': 0.0}
        def anchoring(stroke):
            # stored relative to a frame at (100, 0)
            return stroke.copy([(x - 100, y, p, t, dt) for x, y, p, t, dt in stroke.points])
        c.anchoring = anchoring
        c.placement = lambda stroke: (100 + offset['x'], 0.0, 1.0)
        pen(c, hline(150, 300, 200, p=1.0))
        self.assertLess(min(p[0] for p in c.layer.strokes()[0].points), 60)
        px = pixels(render(c))
        self.assertLess(px(200, 200)[0], 80)
        offset['x'] = 200.0  # the words it sits on moved right
        c.refresh()
        px = pixels(render(c))
        self.assertEqual(px(200, 200)[:3], (255, 255, 255))
        self.assertLess(px(400, 200)[0], 80)
        c.placement = lambda stroke: (300.0, 0.0, 0.5)  # shrunk to fit
        c.refresh()
        self.assertLess(pixels(render(c))(350, 100)[0], 160)  # half as thick
        c.set_tool('eraser')
        pen(c, [(325, 90, 1.0), (325, 110, 1.0)], tool='eraser')  # rub where it is shown
        self.assertEqual(c.layer.strokes(), [])

    def test_lasso_moves_and_resizes_with_undo(self):
        c = self.canvas()
        c.set_style(width=4)
        pen(c, hline(100, 200, 100, p=1.0))
        pen(c, hline(100, 200, 300, p=1.0))
        c.set_tool('lasso')
        pen(c, [(80, 80, 1), (220, 80, 1), (220, 120, 1), (80, 120, 1), (80, 82, 1)])
        self.assertEqual(len(c.selection), 1)
        x0, y0, x1, y1 = c.selection_box()
        pen(c, [(150, 100, 1), (350, 200, 1)])   # drag inside: move
        px = pixels(render(c))
        self.assertLess(px(400, 200)[0], 80)
        self.assertEqual(px(150, 100)[:3], (255, 255, 255))
        bx = c.selection_box()
        pen(c, [(bx[2], bx[3], 1), (bx[0] + 2 * (bx[2] - bx[0]), bx[1] + 2 * (bx[3] - bx[1]), 1)])  # resize x2
        nb = c.selection_box()
        self.assertAlmostEqual(nb[2] - nb[0], 2 * (bx[2] - bx[0]), delta=2)
        self.assertTrue(c.undo())
        self.assertTrue(c.undo())
        self.assertAlmostEqual(c.selection_box()[0], x0, delta=0.5)
        self.assertTrue(c.delete_selection())
        self.assertEqual(len(c.layer.strokes()), 1)

    def test_lasso_move_follows_placement(self):
        c = self.canvas()
        c.placement = lambda s: (100.0, 50.0, 0.5)
        c.set_style(width=4)
        pen(c, hline(200, 400, 250, p=1.0))  # stored in canvas coordinates; shown at 100 + x/2
        c.set_tool('lasso')
        pen(c, [(180, 150, 1), (320, 150, 1), (320, 200, 1), (180, 200, 1)])
        self.assertEqual(len(c.selection), 1)
        box = c.selection_box()
        pen(c, [(250, 175, 1), (270, 195, 1)])
        moved = c.selection_box()
        self.assertAlmostEqual(moved[0] - box[0], 20, delta=0.1)
        self.assertAlmostEqual(moved[1] - box[1], 20, delta=0.1)

    def test_lasso_picks_up_the_apps_things(self):
        class Things:
            def __init__(self):
                self.boxes = {'photo': (400.0, 100.0, 480.0, 160.0), 'far': (700.0, 700.0, 720.0, 720.0)}
                self.moves, self.deleted = [], []
            def pick_boxes(self):
                return dict(self.boxes)
            def pick_carried(self, keys):
                return [carried_id]
            def pick_move(self, keys, m, final):
                self.moves.append((list(keys), m, final))
                if final:
                    x0, y0, x1, y1 = self.boxes['photo']
                    self.boxes['photo'] = (x0 + m[4], y0 + m[5], x1 + m[4], y1 + m[5])
            def pick_delete(self, keys):
                self.deleted += keys
                for key in keys:
                    self.boxes.pop(key, None)
        c = self.canvas()
        things = Things()
        c.set_pickables(things)
        c.set_style(width=4)
        pen(c, hline(100, 200, 130, p=1.0))
        pen(c, hline(420, 460, 150, p=1.0))         # moves with the photo (carried)
        # (by place: two strokes stamped in the same millisecond have no set drawing order)
        carried_id = next(s.id for s in c.layer.strokes() if s.bounds()[0] > 300)
        c.set_tool('lasso')
        pen(c, [(80, 80, 1), (500, 80, 1), (500, 180, 1), (80, 180, 1), (80, 82, 1)])
        self.assertEqual(c.picked, ['photo'])
        self.assertEqual(len(c.selection), 1)          # the carried stroke is not picked twice
        self.assertTrue(c.has_selection)
        self.assertEqual(c.selection_box()[2], 480.0)
        pen(c, [(300, 120, 1), (330, 140, 1)])         # drag inside: ink and photo move together
        live = [m for m in things.moves if not m[2]]
        self.assertTrue(live)
        keys, m, final = things.moves[-1]
        self.assertEqual((keys, final), (['photo'], True))
        self.assertAlmostEqual(m[4], 30, delta=0.5)
        self.assertAlmostEqual(m[5], 20, delta=0.5)
        self.assertTrue(c.delete_selection())
        self.assertEqual(things.deleted, ['photo'])
        self.assertFalse(c.has_selection)
        self.assertEqual(len(c.layer.strokes()), 1)

    def test_held_stroke_snaps_and_shapes_tool_straightens(self):
        c = self.canvas()
        corners = [(100, 100), (300, 102), (298, 220), (102, 218), (104, 104)]
        pts = []
        for (ax, ay), (bx, by) in zip(corners, corners[1:]):
            pts += [(ax + (bx - ax) * i / 60, ay + (by - ay) * i / 60 + math.sin(i), 1.0) for i in range(60)]
        c.begin(*pts[0], t_ms=0)
        for i, (x, y, p) in enumerate(pts[1:], 1):
            c.extend(x, y, p, t_ms=i * 4)
        self.assertTrue(c.hold())
        c.extend(400, 400, 1.0)       # after the snap the pen's drift is ignored
        c.end()
        (s,) = c.layer.strokes()
        self.assertEqual(s.shape, 'rect')
        self.assertLess(max(p[0] for p in s.points), 301)
        c.set_tool('shapes')
        pen(c, [(100, 400, 1), (180, 430, 1), (300, 410, 1)])
        line = next(s for s in c.layer.strokes() if s.bounds()[1] > 300)   # (same-millisecond strokes: by place)
        self.assertEqual(line.shape, 'line')

    def test_eraser_mode_toggle(self):
        c = self.canvas()
        c.set_eraser('partial')
        self.assertEqual(c.eraser, 'partial')
        c.set_eraser('stroke')
        self.assertEqual(c.eraser, 'stroke')

    def test_draw_mode_starts_off(self):
        c = self.canvas()
        self.assertFalse(c.drawing)
        c.set_drawing(True)
        self.assertTrue(c.drawing)
        self.assertFalse(c.pen_seen)

    def test_dark_ink_is_light(self):
        c = self.canvas()
        c.set_dark(True)
        pen(c, hline(100, 400, 200, p=1.0))
        self.assertGreater(pixels(render(c, dark=True))(250, 200)[0], 200)

    def test_a_new_stroke_adds_one_node_to_the_finished_ink(self):
        """A full page: finishing a stroke fills only that stroke; the others keep their nodes (the renderer
        sees the same objects and repaints only the new one), also when the canvas's place is asked for
        and stays put. A change of place, or anything but adding, places every stroke again."""
        c = self.canvas()
        fills = []
        fill = c._fill
        c._fill = lambda *a, **k: (fills.append(1), fill(*a, **k))
        token = object()
        c.placement = lambda stroke: (10.0, 0.0, 1.0)
        c.placement_token = lambda: token
        for k in range(60):
            pen(c, scribble(20 + (k % 10) * 70, 30 + (k // 10) * 16, 50, n=40, seed=k))
        c.do_snapshot(Gtk.Snapshot())
        before = list(c._nodes)
        del fills[:]
        pen(c, scribble(20, 400, 50, n=40))
        c.do_snapshot(Gtk.Snapshot())
        self.assertEqual(len(fills), 1)
        self.assertEqual(len(c._nodes), 61)
        self.assertTrue(all(a is b for a, b in zip(before, c._nodes)))
        token = object()                               # the app placed its strokes again
        del fills[:]
        pen(c, scribble(90, 400, 50, n=40))
        c.do_snapshot(Gtk.Snapshot())
        self.assertEqual(len(fills), 1)                # same places: the nodes are kept all the same
        c.placement = lambda stroke: (30.0, 0.0, 1.0)  # moved: kept shapes, moved
        c.refresh()
        c.do_snapshot(Gtk.Snapshot())
        self.assertEqual(len(fills), 1)
        c.set_tool('eraser')
        pen(c, [(20 + 30 + 25, 390, 1.0), (20 + 30 + 25, 410, 1.0)], tool='eraser')
        c.do_snapshot(Gtk.Snapshot())
        self.assertEqual(len(c._nodes), 61)
        c.set_dark(True)                               # the ink's colour changed: every stroke filled again
        del fills[:]
        c.do_snapshot(Gtk.Snapshot())
        self.assertEqual(len(fills), 61)

    def test_live_frame_cost(self):
        """Each frame appends the cached ink node and fills the live stroke: measured with 300 finished
        strokes on the page and a 4-second live stroke at 240 Hz."""
        c = self.canvas()
        for k in range(300):
            pen(c, scribble(20 + (k % 10) * 70, 30 + (k // 10) * 16, 50, n=60, seed=k))
        c.begin(10, 500, 0.5, t_ms=0)
        for i in range(960):
            c.extend(10 + i * 0.7, 500 + 10 * math.sin(i / 15), 0.5, t_ms=i * 1000 / 240)
        snap = Gtk.Snapshot()
        c.do_snapshot(snap)  # builds the cache
        t0 = time.perf_counter()
        for _ in range(10):
            snap = Gtk.Snapshot()
            c.do_snapshot(snap)
            snap.to_node()
        frame = (time.perf_counter() - t0) / 10
        c.end()
        print(f'\nink frame: {frame * 1000:.2f} ms (300 strokes cached, 960-sample live stroke)')
        self.assertLess(frame, 0.016)

    def test_pictures(self):
        out = os.environ.get('LUMA_INK_SHOTS')
        if not out:
            self.skipTest('LUMA_INK_SHOTS not set')
        os.makedirs(out, exist_ok=True)
        for dark in (False, True):
            layer = InkLayer()
            history = InkHistory(layer)
            under = self.canvas(layer=layer, history=history, role='under')
            over = self.canvas(layer=layer, history=history, role='over')
            for c in (under, over):
                c.set_dark(dark)
            ink_rgb = '#f2f2f4' if dark else '#1d1d22'

            def text(snap):
                lines = [('Podcast interview', 26, Pango.Weight.BOLD, 70),
                         ('Talking points for Thursday. Recording at 2 at the studio on', 15, Pango.Weight.NORMAL, 120),
                         ('Leonard Street, about forty minutes, audio only.', 15, Pango.Weight.NORMAL, 145),
                         ('Free, and why that isn’t a catch. Nothing phones home. Your files', 15, Pango.Weight.NORMAL, 300),
                         ('stay on your machine unless you send them somewhere.', 15, Pango.Weight.NORMAL, 325)]
                colour = Gdk.RGBA()
                colour.parse(ink_rgb)
                for s, size, weight, y in lines:
                    layout = over.create_pango_layout(s)
                    fd = Pango.FontDescription.from_string(f'Figtree {size}px')
                    fd.set_weight(weight)
                    layout.set_font_description(fd)
                    snap.save()
                    snap.translate(Graphene.Point().init(60, y - size))
                    snap.append_layout(layout, colour)
                    snap.restore()

            over.set_style(ink='#ffb020', width=16)
            pen(over, hline(428, 496, 296, p=1.0, n=40), tool='highlighter')   # highlighter under words
            pen(over, hline(56, 198, 321, p=1.0, n=60), tool='highlighter')
            over.set_style(ink='#ff5a4f', width=3)
            pen(over, ellipse(211, 113, 38, 13))                              # a circled word
            over.set_style(ink='#3d8bff', width=3)
            pen(over, hline(272, 426, 305, p=0.9, n=80))                        # underline
            over.set_style(ink='ink', width=3)
            for k, (x, wd) in enumerate(((60, 90), (165, 120), (300, 70))):   # a handwritten line, pressure
                pen(over, scribble(x, 205, wd, n=int(wd * 1.6), seed=k))
            pen(over, hline(60, 380, 232, p=0.5, n=100), tool='pencil')       # pencil rule under it
            over.set_style(ink='#3ccf7c', width=6)
            for k in range(5):                                                # pressure ramp
                pen(over, [(560 + k * 30, 380 + i, 0.1 + 0.9 * i / 99) for i in range(100)])
            over.set_style(ink='ink', width=8)
            pen(over, hline(60, 480, 420, p=1.0))                             # partial-erased stroke
            over.eraser = 'partial'
            pen(over, [(200, 400, 1), (215, 440, 1)], tool='eraser')
            pen(over, [(330, 400, 1), (330, 440, 1)], tool='eraser')
            over.set_style(ink='#ff5a4f', width=3)
            pen(over, hline(60, 480, 470, p=0.8))
            pen(over, [(250, 455, 1), (250, 485, 1)], tool='eraser')
            over.eraser = 'stroke'
            pen(over, [(400, 455, 1), (400, 485, 1)], tool='eraser')          # the whole red line goes...
            over.undo()                                                       # ...and comes back
            under.refresh(); over.refresh()
            render(under, 'text', over, dark=dark, text=text, scale=2).save_to_png(
                os.path.join(out, f'ink-engine-{"dark" if dark else "light"}.png'))


if __name__ == '__main__':
    unittest.main()

