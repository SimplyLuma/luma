# SPDX-License-Identifier: Apache-2.0
"""Panning a heavy Canvas note costs a small frame at every zoom (real Notes window).

A Canvas note with PDF pages placed as pictures, handwriting over them and some text is panned one
finger's way per frame (the scroll set, as the touch router sets it), with the frame clock running. Per
frame: the paint phase (snapshot and render of the whole window: on the X11 rig every frame redraws the
window, about 6-10 ms for an empty note), the note's own snapshot and its parts, and view_ms: the note's
view drawn by the Cairo renderer at the end of the pan, what a frame costs the note where only the scrolled
view is drawn again. view_ms must stay under the budget (NOTES_PAN_BUDGET_MS, default 5 ms for notes of
up to 200 strokes, 12 ms above): before mipmapped pictures, banded scroll fades and ink kept near the view,
the two-page note took 36 ms at 39 %.
ScrollBench: plain scrolling of long text and Pages notes (with a caret, around an autosave).
NOTES_PAN_BENCH=<pages>x<strokes>[,...] picks the notes (default 2x109 and 10x2000), NOTES_PAN_ZOOMS the
zooms (default 0.39, 1.0, 2.0), NOTES_PAN_BENCH_OUT=<file> also writes the table.
"""
import io
import os
import statistics
import time
import unittest

from notes_ink_runtime import InkWindow, pump  # noqa: E402  (sets the gi versions)
import notes_ink_heavy_bench as heavy  # noqa: E402
from gi.repository import Gtk  # noqa: E402
from prairie_apps import notes_ink as ni  # noqa: E402

NOTES = [tuple(int(v) for v in spec.split('x'))
         for spec in (os.environ.get('NOTES_PAN_BENCH') or '2x109,10x2000').split(',')]
ZOOMS = [float(z) for z in (os.environ.get('NOTES_PAN_ZOOMS') or '0.39,1.0,2.0').split(',')]
BUDGET_MS = os.environ.get('NOTES_PAN_BUDGET_MS')
FRAMES = 40


def pdf_bytes(pages: int) -> bytes:
    """A PDF of `pages` A4 pages: a heading, paragraphs of text and a few shapes, like a handout."""
    import cairo
    out = io.BytesIO()
    surface = cairo.PDFSurface(out, 595, 842)
    cr = cairo.Context(surface)
    for n in range(pages):
        cr.set_source_rgb(0.15, 0.2, 0.5)
        cr.rectangle(48, 48, 499, 60)
        cr.fill()
        cr.set_source_rgb(0.1, 0.1, 0.1)
        cr.select_font_face('Sans')
        cr.set_font_size(10)
        for row in range(52):
            cr.move_to(56, 140 + row * 13)
            cr.show_text('Page %d line %d: the quick brown fox jumps over the lazy dog, again and again.' % (n, row))
        cr.set_source_rgb(0.8, 0.3, 0.2)
        cr.arc(450, 760, 40, 0, 6.283)
        cr.fill()
        cr.show_page()
    surface.finish()
    return out.getvalue()


class Phases:
    """The frame clock's phases per painted frame, and the note's snapshot inside it, by part."""

    def __init__(self, window, frame_cls):
        self.frames, self._cur = [], None
        clock = window.get_frame_clock()
        self._ids = [clock.connect('before-paint', self._before), clock.connect('layout', self._layout),
                     clock.connect('paint', self._paint), clock.connect('after-paint', self._after)]
        self._clock = clock
        self._cls = frame_cls
        self._orig = {}
        phases = self

        def timed(owner, name, key):
            f0 = getattr(owner, name)
            phases._orig[(owner, name)] = vars(owner).get(name)

            def w(*a, **k):
                t = time.perf_counter()
                try:
                    return f0(*a, **k)
                finally:
                    if phases._cur is not None:
                        kk = key(a) if callable(key) else key
                        phases._cur[kk] = phases._cur.get(kk, 0.0) + (time.perf_counter() - t) * 1000
            setattr(owner, name, w)

        def child_key(a):
            frame, child = a[0], a[1]
            ink = frame.ink
            return {id(ink.under): 'under', id(ink.over): 'over', id(ink.view): 'text'}.get(id(child), 'head')
        timed(frame_cls, '_paint', 'snapshot')
        timed(frame_cls, '_background', 'paper')
        timed(frame_cls, 'snapshot_child', child_key)
        timed(ni.NoteInk, 'paint_pictures', 'pictures')

    def close(self):
        for i in self._ids:
            self._clock.disconnect(i)
        for (owner, name), f in self._orig.items():
            if f is None:
                delattr(owner, name)
            else:
                setattr(owner, name, f)

    def _before(self, _c):
        self._cur = {'t0': time.perf_counter()}

    def _layout(self, _c):
        if self._cur is not None:
            self._cur['tl'] = time.perf_counter()

    def _paint(self, _c):
        if self._cur is not None:
            self._cur['tp'] = time.perf_counter()

    def _after(self, _c):
        if self._cur is not None and 'tp' in self._cur:
            self.frames.append(self._cur)
        self._cur = None


class PanBench(InkWindow):
    size = (1280, 860)

    def _build(self, pages, strokes):
        self.w._set_ink_layout('canvas')
        pump(.5)
        page, ink = self.page, self.ink
        if pages:
            finished = []
            self.assertTrue(page.import_pdf(pdf_bytes(pages), finished.append))
            heavy.run_until(lambda: bool(finished), 60.0)
            self.assertEqual(finished, [pages])
            pump(.5)
        over = ink.over
        over.set_tool('pen')
        ox, oy = ink.frame.offset
        it = heavy.digit_strokes((ox, oy))
        quick = heavy.HeavyPageBench._quick
        for _ in range(strokes):
            quick(self, over, next(it))
        ink._last_stroke = None
        pump(.5)

    def _pan(self, zoom):
        ink, scroller = self.ink, self.w.body_scroll
        ink.set_zoom(zoom)
        pump(.8)
        h, v = scroller.get_hadjustment(), scroller.get_vadjustment()
        # over the pages: the first page's corner a little in from the window's
        ox, oy = ink.frame.offset
        fx, fy = ink.frame.from_sheet(ox - 40, oy + 300)
        h.set_value(fx)
        v.set_value(fy)
        pump(.4)
        phases = Phases(self.w, ni._frame_class())
        skip = [s for s in (os.environ.get('NOTES_PAN_SKIP') or '').split(',') if s]
        held = []
        if 'pictures' in skip:
            held.append((ni.NoteInk, 'paint_pictures', vars(ni.NoteInk)['paint_pictures']))
            ni.NoteInk.paint_pictures = lambda *a: None
        for part in ('under', 'over', 'text', 'head'):
            if part in skip:
                child = {'under': ink.under, 'over': ink.over, 'text': ink.view, 'head': ink.frame.head}[part]
                child.set_child_visible(False)
                held.append(child)
        try:
            x0, y0 = h.get_value(), v.get_value()
            for i in range(FRAMES + 5):
                k = i % 20
                d = (k if k < 10 else 20 - k) * 9.0       # back and forth, 9 px a frame
                seen = len(phases.frames)
                h.set_value(x0 + d * 0.6)
                v.set_value(y0 + d)
                heavy.run_until(lambda: len(phases.frames) > seen, 0.5)
            frames = phases.frames[5:]
        finally:
            phases.close()
            for item in held:
                if isinstance(item, tuple):
                    setattr(*item)
                else:
                    item.set_child_visible(True)
        view = self._render_view(scroller)
        self._check_near(ink.over)
        med = statistics.median

        def col(key, f=med):
            vals = [fr.get(key, 0.0) for fr in frames]
            return f(vals) if vals else -1
        paint = [(fr['tp'] - fr.get('tl', fr['t0'])) * 1000 for fr in frames]
        return {'zoom': zoom, 'n': len(frames), 'view': view, 'paint': med(paint),
                'p90': sorted(paint)[int(len(paint) * .9)],
                'layout': med([(fr.get('tl', fr['t0']) - fr['t0']) * 1000 for fr in frames]),
                'snapshot': col('snapshot'), 'paper': col('paper'), 'under': col('under'), 'text': col('text'),
                'pictures': col('pictures'), 'over': col('over')}

    def _check_near(self, canvas):
        """Ink kept near the view (many strokes): every stroke that shows is drawn, in order."""
        from luma_appkit.ink_canvas import _meets
        canvas._ink_near()
        near, view = canvas._near, canvas._view_box()
        if near is None or view is None:
            return
        picked = {id(n) for n in near[4]}
        showing = [n for n in canvas._nodes if _meets(canvas._box(n), view)]
        self.assertTrue(showing)
        self.assertTrue(all(id(n) in picked for n in showing))
        order = [id(n) for n in canvas._nodes if id(n) in picked]
        self.assertEqual(order, [id(n) for n in near[4]])

    def _render_view(self, scroller):
        """The note's view as the Cairo renderer draws it on a frame of the pan (ms, best of 5): what the
        frame costs the note on a device where only the scrolled view is drawn again."""
        from gi.repository import Gdk, Graphene, Gsk
        paintable = Gtk.WidgetPaintable.new(scroller)
        snap = Gtk.Snapshot()
        w, h = scroller.get_width(), scroller.get_height()
        paintable.snapshot(snap, w, h)
        node = snap.to_node()
        renderer = Gsk.CairoRenderer.new()
        renderer.realize_for_display(Gdk.Display.get_default())
        times = []
        try:
            for _ in range(5):
                t = time.perf_counter()
                renderer.render_texture(node, Graphene.Rect().init(0, 0, w, h))
                times.append((time.perf_counter() - t) * 1000)
        finally:
            renderer.unrealize()
        return min(times)

    def test_pan_frames_stay_in_budget(self):
        rows = []
        for pages, strokes in NOTES:
            with self.subTest(pages=pages, strokes=strokes):
                if rows:                                    # a fresh window for each note
                    self.tearDown()
                    self.setUp()
                self._build(pages, strokes)
                for zoom in ZOOMS:
                    r = self._pan(zoom)
                    r['note'] = '%dx%d' % (pages, strokes)
                    rows.append(r)
        lines = ['note       zoom  frames  paint_ms  p90_ms  layout_ms  view_ms  snap_ms  paper  under   text'
                 '  pictures   over']
        for r in rows:
            lines.append('%-9s %5.2f  %6d  %8.2f  %6.2f  %9.2f  %7.2f  %7.2f  %5.2f  %5.2f  %5.2f  %8.2f  %5.2f' % (
                r['note'], r['zoom'], r['n'], r['paint'], r['p90'], r['layout'], r['view'], r['snapshot'], r['paper'],
                r['under'], r['text'], r['pictures'], r['over']))
        table = '\n'.join(lines)
        print('\n' + table, flush=True)
        out = os.environ.get('NOTES_PAN_BENCH_OUT')
        if out:
            with open(out, 'w') as f:
                f.write(table + '\n')
        for r in rows:
            self.assertGreaterEqual(r['n'], FRAMES // 2, table)        # the pan drew (nearly) every frame
            strokes = int(r['note'].split('x')[1])
            budget = float(BUDGET_MS) if BUDGET_MS else (5.0 if strokes <= 200 else 12.0)
            self.assertLess(r['view'], budget, '%s at %.2f\n%s' % (r['note'], r['zoom'], table))



class Counts:
    """Per painted frame: the frame clock's phases and how often the note laid itself out (_geometry: the
    sheet measured, _text_height: the whole text measured) or drew itself again (_paint), and the gap since
    the frame before (a main-loop stall shows there)."""

    def __init__(self, window, frame_cls):
        self.frames, self._cur, self._last = [], None, None
        self._clock = window.get_frame_clock()
        self._ids = [self._clock.connect('before-paint', self._before), self._clock.connect('layout', self._layout),
                     self._clock.connect('paint', self._paint), self._clock.connect('after-paint', self._after)]
        self._orig = []
        counts = self
        for owner, name in ((frame_cls, '_geometry'), (frame_cls, '_text_height'), (frame_cls, '_paint'),
                            (ni.NoteInk, 'paint_pictures'), (ni.NoteInk, 'relayout')):
            f0 = getattr(owner, name)
            self._orig.append((owner, name, vars(owner).get(name)))

            def w(*a, f0=f0, name=name, **k):
                t = time.perf_counter()
                try:
                    return f0(*a, **k)
                finally:
                    cur = counts._cur if counts._cur is not None else counts._idle
                    cur[name] = cur.get(name, 0) + 1
                    cur[name + '_ms'] = cur.get(name + '_ms', 0.0) + (time.perf_counter() - t) * 1000
            setattr(owner, name, w)
        self._idle = {}

    def close(self):
        for i in self._ids:
            self._clock.disconnect(i)
        for owner, name, f in self._orig:
            if f is None:
                delattr(owner, name)
            else:
                setattr(owner, name, f)

    def _before(self, _c):
        now = time.perf_counter()
        self._cur = dict(self._idle, t0=now, gap=(now - self._last) * 1000 if self._last else 0.0)
        self._idle = {}
        self._last = now

    def _layout(self, _c):
        if self._cur is not None:
            self._cur['tl'] = time.perf_counter()

    def _paint(self, _c):
        if self._cur is not None:
            self._cur['tp'] = time.perf_counter()

    def _after(self, _c):
        if self._cur is not None and 'tp' in self._cur:
            self._cur['ta'] = time.perf_counter()
            self.frames.append(self._cur)
        self._cur = None


LONG_TEXT = ''.join(f'Paragraph {k}: notes from the meeting, a list of things to do this week and the reasons '
                    'behind each of them, written out in full sentences.\n' for k in range(600))


class ScrollBench(InkWindow):
    """Plain scrolling of a long text note (Scroll and Pages), one finger's way per frame as the touch router
    sets it: without a caret, with a caret in the text (its blink drew the whole note again on every other
    frame of a scroll), with the autosave falling due mid-scroll (a save of a long page holds the main loop
    8 to 15 ms: it waits for the scroll to stop) and after the save. Per frame the note must neither lay
    itself out again nor draw itself again (its drawing is reused; only the scroll moves it).
    NOTES_SCROLL_BENCH_OUT=<file> also writes the table."""
    size = (1280, 860)

    def _long(self, layout):
        buffer = self.page.buffer
        buffer.insert(buffer.get_end_iter(), LONG_TEXT)
        if layout != 'scroll':
            self.w._set_ink_layout(layout)
        pump(1.0)
        self.w._flush_save()
        pump(.3)

    def _scroll(self, during=None, frames=FRAMES, step=14.0):
        scroller = self.w.body_scroll
        v = scroller.get_vadjustment()
        v.set_value(400)
        pump(.4)
        counts = Counts(self.w, ni._frame_class())
        try:
            y0 = v.get_value()
            for i in range(frames + 5):
                if during is not None:
                    during(i)
                seen = len(counts.frames)
                v.set_value(y0 + i * step)
                heavy.run_until(lambda: len(counts.frames) > seen, 0.5)
            out = counts.frames[5:]
        finally:
            counts.close()
        return out

    @staticmethod
    def row(label, frames):
        med = statistics.median
        layout = [(f.get('tl', f['t0']) - f['t0']) * 1000 for f in frames]
        paint = [(f['ta'] - f.get('tl', f['t0'])) * 1000 for f in frames]
        return {'label': label, 'n': len(frames), 'layout': med(layout), 'layout_max': max(layout),
                'paint': med(paint), 'gap_max': max(f['gap'] for f in frames),
                'geometry': sum(f.get('_geometry', 0) for f in frames),
                'text_height': sum(f.get('_text_height', 0) for f in frames),
                'text_ms': max(f.get('_text_height_ms', 0.0) for f in frames),
                'paint_calls': sum(f.get('_paint', 0) for f in frames),
                'relayout': sum(f.get('relayout', 0) for f in frames)}

    def _table(self, rows):
        lines = ['case                 frames  layout_ms  layout_max  paint_ms  gap_max  geometry  text_h  text_ms'
                 '  note_draws  relayouts']
        for r in rows:
            lines.append('%-20s %6d  %9.2f  %10.2f  %8.2f  %7.1f  %8d  %6d  %7.2f  %10d  %9d' % (
                r['label'], r['n'], r['layout'], r['layout_max'], r['paint'], r['gap_max'], r['geometry'],
                r['text_height'], r['text_ms'], r['paint_calls'], r['relayout']))
        table = '\n'.join(lines)
        print('\n' + table, flush=True)
        out = os.environ.get('NOTES_SCROLL_BENCH_OUT')
        if out:
            with open(out, 'a') as f:
                f.write(table + '\n')
        return table

    def _check(self, layout):
        from unittest import mock
        from prairie_apps import notes as notes_module
        self._long(layout)
        w, buffer, view = self.w, self.page.buffer, self.page.view
        rows = [self.row(layout, self._scroll())]
        # a caret in the text (out of sight once scrolled): its blink must not draw the note again
        w.present()
        buffer.place_cursor(buffer.get_start_iter())
        view.grab_focus()
        pump(.3)
        self.assertTrue(view.has_focus() and w.is_active(), 'the caret does not blink on this rig')
        rows.append(self.row(layout + ' caret', self._scroll()))
        put_away = not view.get_cursor_visible()
        pump(.4)
        back = view.get_cursor_visible()
        # typing makes the autosave due mid-scroll: it waits for the scroll to stop, then saves
        saves = []
        real_save = w._save

        def save():
            saves.append(time.monotonic())
            return real_save()

        def edit(i):
            if i == 8:
                buffer.insert(buffer.get_end_iter(), 'x')
        with mock.patch.object(notes_module, 'AUTOSAVE_DELAY_MS', 60), mock.patch.object(w, '_save', save):
            start = time.monotonic()
            rows.append(self.row(layout + ' +autosave', self._scroll(during=edit)))
            ended = time.monotonic()
            pump(.6)
        rows.append(self.row(layout + ' after save', self._scroll()))
        table = self._table(rows)
        for r in rows:
            self.assertGreaterEqual(r['n'], FRAMES // 2, table)
        plain, caret, saving, after = rows
        for r in (plain, caret, after):
            self.assertEqual(r['geometry'] + r['text_height'], 0, 'the note laid itself out while scrolling\n' + table)
            self.assertEqual(r['paint_calls'], 0, 'the note drew itself again while scrolling\n' + table)
        self.assertTrue(put_away and back, 'the caret out of sight was not put away while scrolling, or did '
                        'not come back after (put away %s, back %s)' % (put_away, back))
        self.assertTrue(saves and all(t > ended for t in saves),
                        'the autosave ran mid-scroll (%s)\n%s' % ([round(t - start, 2) for t in saves], table))
        self.assertEqual(w._saved_state, w._page_state(), 'the autosave did not run after the scroll')
        # the edit lays the note out and draws it once, never once per frame
        self.assertLessEqual(saving['text_height'], 4, 'a relayout storm around the edit\n' + table)
        self.assertLessEqual(saving['paint_calls'], 2, 'a redraw storm around the edit\n' + table)

    def test_caret_in_sight_stays_while_scrolling(self):
        """The note following the typing (the caret in sight) keeps its caret showing."""
        self._long('scroll')
        buffer, view, v = self.page.buffer, self.page.view, self.w.body_scroll.get_vadjustment()
        self.w.present()
        v.set_value(400)
        pump(.3)
        from gi.repository import Graphene
        scroller = self.w.body_scroll
        _ok, at = scroller.compute_point(view, Graphene.Point().init(scroller.get_width() / 2,
                                                                      scroller.get_height() / 2))
        _ok, it = view.get_iter_at_location(*view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET,
                                                                          int(at.x), int(at.y)))
        buffer.place_cursor(it)
        view.grab_focus()
        pump(.3)
        for i in range(6):
            v.set_value(400 + i * 4)
            pump(.03)
            self.assertTrue(view.get_cursor_visible(), 'a caret in sight was put away')
        self.assertTrue(self.w._caret_in_sight())

    def test_scroll_long_text(self):
        self._check('scroll')

    def test_scroll_long_pages(self):
        self._check('pages')

if __name__ == '__main__':
    unittest.main()
