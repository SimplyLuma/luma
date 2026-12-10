# SPDX-License-Identifier: Apache-2.0
"""Take Photo and Scan Documents in a real Notes window (fixture library, a stand-in camera).

The bar's camera and scan open the capture view over the note; shots stack in a tray, can be retaken
or deleted, and Done puts them all in: one after another at the caret (Scroll), a scanned page per page
(Pages), a tidy row in the middle of what shows (Canvas). Scan outlines the page, takes it by itself
when it holds still (Auto), shows the corners after a manual shot, and offers four filters. Without a
camera the view offers Choose from Photos / Choose a File.
NOTES_INK_SHOTS=<dir> also writes pictures (desktop and phone; DARK=1 for dark).
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notes_ink_runtime import InkWindow, pump, render_window  # noqa: E402  (sets the gi versions)
from notes_capture_unit import FLAT, SKEWED, TILTED, page_photo  # noqa: E402
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from prairie_apps import notes_capture  # noqa: E402
from prairie_apps.notes_capture_insert import scan_page_width  # noqa: E402

FIXTURE_DIR = Path(tempfile.mkdtemp(prefix='notes-capture-camera-'))


def frames():
    paths = []
    for name, corners in (('tilted', TILTED), ('skewed', SKEWED), ('flat', FLAT)):
        path = FIXTURE_DIR / f'{name}.png'
        if not path.exists():
            page_photo(corners).savev(str(path), 'png', [], [])
        paths.append(str(path))
    return os.pathsep.join(paths)


def find(widget, name):
    if widget.get_name() == name:
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = find(child, name)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


class Capture(InkWindow):
    camera = True

    def setUp(self):
        self.camera_env = mock.patch.dict(os.environ, {'LUMA_NOTES_CAMERA_FIXTURE': frames()} if self.camera else {})
        self.camera_env.start()
        if not self.camera:
            os.environ.pop('LUMA_NOTES_CAMERA_FIXTURE', None)
        super().setUp()

    def tearDown(self):
        view = getattr(self.w, 'capture_view', None)
        if view is not None:
            view.close()
        super().tearDown()
        self.camera_env.stop()

    def open(self, mode='photo'):
        view = self.w._take_photo() if mode == 'photo' else self.w._scan_documents()
        pump(.4)
        self.assertIs(self.w.capture_view, view)
        return view

    def finish(self, view):
        view.finish()
        for _ in range(60):
            pump(.1)
            if self.w.capture_view is None:
                break
        self.assertIsNone(self.w.capture_view)
        pump(.4)

    def put_caret_at_end(self):
        buffer = self.page.buffer
        buffer.place_cursor(buffer.get_end_iter())


class CameraAndScan(Capture):
    def test_the_bar_has_camera_and_scan_in_the_insert_group(self):
        bar = self.w.format_toolbar.bar_row
        names = []
        child = bar.get_first_child()
        while child is not None:
            names.append(child.get_name())
            child = child.get_next_sibling()
        draw = names.index('nt-tool-draw')
        self.assertEqual(names[draw + 1:draw + 4], ['nt-tool-take-photo', 'nt-tool-scan-documents', 'nt-tool-insert'])
        menu = self.w._insert_menu()
        pump(.2)
        self.assertIsNotNone(find(menu, 'nt-insert-photo'))
        self.assertIsNotNone(find(menu, 'nt-insert-scan'))
        menu.close()

    def test_burst_of_photos_goes_in_one_after_another_at_the_caret(self):
        self.put_caret_at_end()
        before = len(self.page.pictures)
        view = self.open('photo')
        self.assertEqual(view.stage.get_visible_child_name(), 'live')
        self.assertIsNotNone(view.viewfinder.get_paintable())
        self.assertFalse(self.w.format_toolbar.get_visible())        # the note's bar steps aside
        for k in range(3):
            view.frames.show(k)
            view.shutter.emit('clicked')
        pump(.2)
        self.assertEqual(len(view.session.shots), 3)
        self.assertEqual(view.done_button.get_label(), 'Add 3 photos')
        self.assertIsNotNone(find(view, 'nt-capture-shot-2'))
        view.review(1)                                               # retake the second
        self.assertEqual(view.foot.get_visible_child_name(), 'review')
        self.assertFalse(view.crop_button.get_visible())             # a photo has no corners or filters
        first_thumb = view.session.shots[1].thumb
        view.retake()
        view.frames.show(0)
        view.shutter.emit('clicked')
        self.assertEqual(len(view.session.shots), 3)
        self.assertIsNot(view.session.shots[1].thumb, first_thumb)
        view.review(2)
        view.delete()
        self.assertEqual(len(view.session.shots), 2)
        self.finish(view)
        self.assertTrue(self.w.format_toolbar.get_visible())
        added = self.page.pictures[before:]
        self.assertEqual(len(added), 2)
        lines = [self.page.picture_line(p) for p in added]
        self.assertEqual(lines[1], lines[0] + 1)                     # one after another
        self.assertGreaterEqual(min(p.natural[0] for p in added), 1600)   # full resolution kept

    def test_scan_outlines_the_page_and_takes_it_when_still(self):
        view = self.open('scan')
        self.assertTrue(view.auto_switch.get_visible())
        GLib.source_remove(view._timer)                               # results come from the test alone
        view._timer = 0
        pump(.3)
        view.live_corners, view._steady_since = None, None
        corners = [(x / 1600, y / 1200) for x, y in TILTED]
        view.page_seen(corners, now=100.0)
        self.assertEqual(view.live_outline.corners, corners)
        self.assertEqual(view.hint.get_label(), 'Hold still…')
        view.page_seen(corners, now=100.5)
        self.assertEqual(len(view.session.shots), 0)
        view.page_seen([(x + 0.005, y) for x, y in corners], now=101.1)     # held still: taken
        self.assertEqual(len(view.session.shots), 1)
        self.assertEqual(view.stage.get_visible_child_name(), 'live')       # Auto keeps scanning
        view.page_seen(corners, now=101.4)
        view.page_seen(corners, now=102.3)
        self.assertEqual(len(view.session.shots), 1)                         # resting after a capture
        view.page_seen(None, now=103.0)
        self.assertIsNone(view.live_outline.corners)
        self.assertEqual(view.hint.get_label(), 'Point at a page')

    def test_live_finding_runs_on_the_frames(self):
        view = self.open('scan')
        for _ in range(30):
            pump(.1)
            if view.live_corners is not None:
                break
        self.assertIsNotNone(view.live_corners)
        expected = [(x / 1600, y / 1200) for x, y in TILTED]
        for (fx, fy), (ex, ey) in zip(view.live_corners, expected):
            self.assertAlmostEqual(fx, ex, delta=0.02)
            self.assertAlmostEqual(fy, ey, delta=0.02)

    def test_manual_scan_shows_corners_then_filters_and_pages_get_a_page_each(self):
        self.w._set_ink_layout('pages')
        pump(.4)
        self.put_caret_at_end()
        before = len(self.page.pictures)
        view = self.open('scan')
        view.set_auto(False)
        view.frames.show(1)
        view.shutter.emit('clicked')
        pump(.3)
        self.assertEqual(view.stage.get_visible_child_name(), 'review')
        self.assertTrue(view.review_outline.editable)
        self.assertEqual(view.keep_button.get_label(), 'Keep Scan')
        outline = view.review_outline
        x, y = outline.points()[0]
        outline._begin(None, x, y)
        outline._update(None, -12, -8)
        moved = view.session.shots[0].corners[0]
        self.assertLess(moved[0], SKEWED[0][0] / 1600)
        view.set_filter('grey')
        self.assertEqual(view.session.shots[0].filter, 'grey')
        self.assertFalse(view.review_outline.editable)
        view.back_to_camera()
        view.frames.show(2)
        view.shutter.emit('clicked')
        view.back_to_camera()
        self.assertEqual(view.done_button.get_label(), 'Add 2 pages')
        self.finish(view)
        added = self.page.pictures[before:]
        self.assertEqual(len(added), 2)
        from prairie_apps.notes_capture_insert import Capture as Item
        for picture in added:
            self.assertEqual(picture.width, scan_page_width(self.page, Item(b'', *picture.natural, True)))
        pump(.6)
        breaks = self.ink.page_breaks()
        self.assertIn(self.page.picture_line(added[1]), breaks)          # the second scan starts a page

    def test_canvas_puts_a_tidy_row_in_the_middle_of_what_shows(self):
        self.w._set_ink_layout('canvas')
        pump(.5)
        view = self.open('photo')
        for k in range(3):
            view.frames.show(k)
            view.shutter.emit('clicked')
        before = len(self.page.pictures)
        self.finish(view)
        added = self.page.pictures[before:]
        self.assertEqual(len(added), 3)
        blocks = [self.ink._block_of_line(self.page.picture_line(p)) for p in added]
        ys = {round(b[3]) for b in blocks}
        xs = [b[2] for b in blocks]
        self.assertEqual(len(ys), 1)                                     # one row
        self.assertEqual(xs, sorted(xs))
        self.assertTrue(all(b - a >= 320 for a, b in zip(xs, xs[1:])))  # side by side, not overlapping

    def test_cancel_with_shots_asks_in_place(self):
        view = self.open('photo')
        view.shutter.emit('clicked')
        view.cancel()
        self.assertEqual(view.cancel_button.get_label(), 'Discard 1?')
        self.assertIs(self.w.capture_view, view)
        view.cancel()
        self.assertIsNone(self.w.capture_view)


class NoCamera(Capture):
    camera = False

    def test_without_a_camera_the_view_offers_photos_and_files(self):
        view = self.open('scan')
        self.assertEqual(view.stage.get_visible_child_name(), 'empty')
        self.assertFalse(view.shutter.get_visible())
        self.assertTrue(view.photos_button.get_visible())
        view.add_pictures([page_photo(SKEWED)])                         # what the file chooser hands back
        self.assertEqual(len(view.session.shots), 1)
        self.assertTrue(view.session.shots[0].scan)
        self.assertEqual(view.done_button.get_label(), 'Add 1 page')
        self.put_caret_at_end()
        before = len(self.page.pictures)
        self.finish(view)
        self.assertEqual(len(self.page.pictures), before + 1)


@unittest.skipUnless(os.environ.get('NOTES_INK_SHOTS'), 'NOTES_INK_SHOTS not set')
class Pictures(Capture):
    def shoot(self, name, width, height, state):
        dark = Adw.StyleManager.get_default().get_dark()
        out = Path(os.environ['NOTES_INK_SHOTS'])
        self.resize(width, height)
        if width < 560:
            self.w._flush_save()
            self.w._phone_open(self.w.store.get_note('3'))
            pump(.6)
            self.page, self.ink = self.w.page, self.w.page.ink
        if state == 'result':
            self.w._set_ink_layout('pages')
            pump(.4)
            self.put_caret_at_end()
            self.page.buffer.insert_at_cursor('\nRoom walk-through\n')
            view = self.open('scan')
            view.set_auto(False)
            view.frames.show(1)
            view.shutter.emit('clicked')
            view.back_to_camera()
            view.frames.show(0)
            view.shutter.emit('clicked')
            view.back_to_camera()
            before = len(self.page.pictures)
            self.finish(view)
            pump(.6)
            picture = self.page.pictures[before - 2] if before >= 2 else self.page.pictures[-2]
            ok, bounds = picture.compute_bounds(self.page.view)
            found = self.page.view.translate_coordinates(self.w.body_scroll.get_child(), 0, bounds.get_y())
            fy = found[2] if len(found) == 3 else found[1]
            adjustment = self.w.body_scroll.get_vadjustment()
            adjustment.set_value(adjustment.get_value() + fy - 140)
            pump(.6)
            render_window(self.w, out / f'notes-capture-{name}-{"dark" if dark else "light"}.png')
            return
        view = self.open('photo' if state == 'camera' else 'scan')
        if state == 'camera':
            for k in range(3):
                view.frames.show(k)
                view.shutter.emit('clicked')
            view.frames.show(2)
        elif state == 'quad':
            view.frames.show(1)
            for _ in range(30):
                pump(.1)
                if view.live_corners is not None:
                    break
            view.session.add(page_photo(TILTED), [(x / 1600, y / 1200) for x, y in TILTED])
            view._tray_changed()
        elif state == 'corners':
            view.set_auto(False)
            view.frames.show(1)
            view.shutter.emit('clicked')
        elif state.startswith('filter-'):
            view.set_auto(False)
            view.frames.show(0)
            view.shutter.emit('clicked')
            view.set_filter(state[len('filter-'):])
            pump(1.5)
        elif state == 'empty':
            view.close()
            os.environ.pop('LUMA_NOTES_CAMERA_FIXTURE', None)
            view = self.w._scan_documents()
        pump(.8)
        render_window(self.w, out / f'notes-capture-{name}-{"dark" if dark else "light"}.png')

    def test_desktop_camera(self):
        self.shoot('desktop-camera', 1180, 740, 'camera')

    def test_desktop_scan_quad(self):
        self.shoot('desktop-scan', 1180, 740, 'quad')

    def test_desktop_corners(self):
        self.shoot('desktop-corners', 1180, 740, 'corners')

    def test_desktop_filters(self):
        for kind in ('colour', 'grey', 'mono', 'photo'):
            self.shoot(f'desktop-filter-{kind}', 1180, 740, f'filter-{kind}')
            if self.w.capture_view is not None:
                self.w.capture_view.close()

    def test_desktop_result(self):
        self.shoot('desktop-result', 1180, 740, 'result')

    def test_desktop_no_camera(self):
        self.shoot('desktop-no-camera', 1180, 740, 'empty')

    def test_phone_camera(self):
        self.shoot('phone-camera', 390, 844, 'camera')

    def test_phone_scan_quad(self):
        self.shoot('phone-scan', 390, 844, 'quad')

    def test_phone_corners(self):
        self.shoot('phone-corners', 390, 844, 'corners')

    def test_phone_filter(self):
        self.shoot('phone-filter-mono', 390, 844, 'filter-mono')

    def test_phone_result(self):
        self.shoot('phone-result', 390, 844, 'result')


del Capture

if __name__ == '__main__':
    unittest.main()
