# SPDX-License-Identifier: Apache-2.0
"""Notes' scan maths on generated photos: finding the page, the homography, flattening, the filters,
and the capture tray (burst, retake, delete, what goes in the note)."""
import math
import unittest

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('GdkPixbuf', '2.0')
import cairo  # noqa: E402
from gi.repository import GdkPixbuf  # noqa: E402

from prairie_apps import notes_scan as scan  # noqa: E402

DESK = (0.36, 0.30, 0.25)
RED, GREEN, BLUE, YELLOW = (0.9, 0.1, 0.1), (0.1, 0.75, 0.2), (0.1, 0.25, 0.9), (0.95, 0.8, 0.1)


def page_photo(corners, size=(1600, 1200), shadow=0.0, text=True, marks=False, desk=DESK):
    """A photo of a sheet of paper on a desk: `corners` in pixels (TL, TR, BR, BL), ruled with text lines
    drawn through the same perspective; `shadow` darkens the page towards its right edge; `marks` puts a
    coloured square in each of the page's corners (to check the flattened page's orientation)."""
    w, h = size
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    cr = cairo.Context(surface)
    grain = cairo.LinearGradient(0, 0, w, h)
    grain.add_color_stop_rgb(0, *desk)
    grain.add_color_stop_rgb(1, *(c * 0.8 for c in desk))
    cr.set_source(grain)
    cr.paint()
    cr.move_to(*corners[0])
    for p in corners[1:]:
        cr.line_to(*p)
    cr.close_path()
    paper = cairo.LinearGradient(corners[0][0], 0, corners[1][0], 0)
    paper.add_color_stop_rgb(0, 0.96, 0.95, 0.93)
    paper.add_color_stop_rgb(1, 0.96 - shadow, 0.95 - shadow, 0.93 - shadow)
    cr.set_source(paper)
    cr.fill()
    to_photo = scan.homography([(0, 0), (1, 0), (1, 1), (0, 1)], corners)
    if text:
        cr.set_line_width(3)
        for k in range(14):
            v = 0.12 + k * 0.055
            cr.set_source_rgb(*(BLUE if k == 0 else (0.15, 0.15, 0.17)))
            cr.move_to(*scan.project(to_photo, 0.1, v))
            cr.line_to(*scan.project(to_photo, 0.9 - 0.25 * (k % 3 == 2), v))
            cr.stroke()
    if marks:
        for (u, v), colour in zip(((0.02, 0.02), (0.88, 0.02), (0.88, 0.88), (0.02, 0.88)), (RED, GREEN, BLUE, YELLOW)):
            square = [scan.project(to_photo, u + du, v + dv) for du, dv in ((0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1))]
            cr.move_to(*square[0])
            for p in square[1:]:
                cr.line_to(*p)
            cr.close_path()
            cr.set_source_rgb(*colour)
            cr.fill()
    return scan._pixbuf_from_surface(surface)


def pixel(pixbuf, x, y):
    data = pixbuf.read_pixel_bytes().get_data()
    i = int(y) * pixbuf.get_rowstride() + int(x) * pixbuf.get_n_channels()
    return tuple(data[i:i + 3])


def near(colour, expected, tolerance=60):
    return all(abs(a - b * 255) <= tolerance for a, b in zip(colour, expected))


TILTED = [(330, 210), (1290, 150), (1390, 1060), (250, 1110)]
SKEWED = [(520, 120), (1180, 260), (1080, 1120), (300, 980)]
FLAT = [(400, 200), (1200, 200), (1200, 1000), (400, 1000)]


class FindPage(unittest.TestCase):
    def found(self, photo):
        grey, w, h = scan.grey_thumbnail(photo)
        return scan.find_page(grey, w, h)

    def assertCorners(self, found, expected, size=(1600, 1200), tolerance=0.015):
        self.assertIsNotNone(found)
        for (fx, fy), (ex, ey) in zip(found, expected):
            self.assertLess(math.hypot(fx - ex / size[0], fy - ey / size[1]), tolerance, (found, expected))

    def test_tilted_page_with_text(self):
        self.assertCorners(self.found(page_photo(TILTED)), TILTED)

    def test_skewed_page_in_perspective(self):
        self.assertCorners(self.found(page_photo(SKEWED)), SKEWED)

    def test_shadowed_page(self):
        self.assertCorners(self.found(page_photo(FLAT, shadow=0.3)), FLAT)

    def test_corners_come_top_left_first_clockwise(self):
        tl, tr, br, bl = self.found(page_photo(TILTED))
        self.assertLess(tl[0], tr[0])
        self.assertLess(tr[1], br[1])
        self.assertGreater(br[0], bl[0])
        self.assertGreater(bl[1], tl[1])

    def test_no_page(self):
        self.assertIsNone(scan.find_page(bytes([128]) * (160 * 120), 160, 120))
        blank = page_photo([(0, 0), (1600, 0), (1600, 1200), (0, 1200)], text=False)
        self.assertIsNone(self.found(blank))                      # all paper: nothing to outline

    def test_a_round_thing_is_not_a_page(self):
        w, h = 160, 120
        grey = bytes(220 if (x - 80) ** 2 + (y - 60) ** 2 < 45 ** 2 else 50 for y in range(h) for x in range(w))
        self.assertIsNone(scan.find_page(grey, w, h))

    def test_detection_is_quick_enough_for_live_frames(self):
        import time
        grey, w, h = scan.grey_thumbnail(page_photo(TILTED))
        start = time.perf_counter()
        for _ in range(5):
            scan.find_page(grey, w, h)
        self.assertLess((time.perf_counter() - start) / 5, 0.12)

    def test_steady(self):
        a = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        self.assertTrue(scan.steady(a, [(x + 0.01, y) for x, y in a]))
        self.assertFalse(scan.steady(a, [(x + 0.05, y) for x, y in a]))
        self.assertFalse(scan.steady(None, a))


class Geometry(unittest.TestCase):
    def test_homography_maps_the_corners(self):
        rect = [(0, 0), (800, 0), (800, 600), (0, 600)]
        h = scan.homography(rect, SKEWED)
        for (x, y), (u, v) in zip(rect, SKEWED):
            pu, pv = scan.project(h, x, y)
            self.assertAlmostEqual(pu, u, places=6)
            self.assertAlmostEqual(pv, v, places=6)
        # lines stay lines: the middle of the rectangle goes where the quad's diagonals cross
        cx, cy = scan.project(h, 400, 300)
        h_inverse = scan.homography(SKEWED, rect)
        self.assertAlmostEqual(scan.project(h_inverse, cx, cy)[0], 400, places=4)

    def test_degenerate_corners_are_refused(self):
        with self.assertRaises(ValueError):
            scan.homography([(0, 0), (1, 0), (2, 0), (3, 0)], FLAT)

    def test_flat_size(self):
        self.assertEqual(scan.flat_size(FLAT), (800, 800))
        self.assertEqual(scan.flat_size([(0, 0), (6000, 0), (6000, 4000), (0, 4000)]), (3000, 2000))
        w, h = scan.flat_size(SKEWED)
        self.assertEqual((w, h), (round(max(math.dist(SKEWED[0], SKEWED[1]), math.dist(SKEWED[3], SKEWED[2]))),
                                  round(max(math.dist(SKEWED[0], SKEWED[3]), math.dist(SKEWED[1], SKEWED[2])))))

    def test_flatten_output_size_and_corners(self):
        photo = page_photo(SKEWED, text=False, marks=True)
        corners = [(x / 1600, y / 1200) for x, y in SKEWED]
        flat = scan.flatten(photo, corners)
        self.assertEqual((flat.get_width(), flat.get_height()), scan.flat_size(SKEWED))
        w, h = flat.get_width(), flat.get_height()
        for (u, v), colour in zip(((0.07, 0.07), (0.93, 0.07), (0.93, 0.93), (0.07, 0.93)), (RED, GREEN, BLUE, YELLOW)):
            self.assertTrue(near(pixel(flat, u * w, v * h), colour), (u, v, pixel(flat, u * w, v * h)))
        self.assertTrue(near(pixel(flat, w / 2, h / 2), (0.95, 0.95, 0.93), 25))   # paper, not desk
        self.assertTrue(near(pixel(flat, 2, h / 2), (0.95, 0.95, 0.93), 40))       # the page's own edge

    def test_flatten_has_no_seams(self):
        photo = page_photo(FLAT, text=False)
        flat = scan.flatten(photo, [(x / 1600, y / 1200) for x, y in FLAT])
        row = [pixel(flat, x, 400)[0] for x in range(0, flat.get_width(), 3)]
        self.assertLess(max(row) - min(row), 30)                 # a gradient, no dark hairlines


class Filters(unittest.TestCase):
    def setUp(self):
        photo = page_photo(FLAT, shadow=0.3)
        self.flat = scan.flatten(photo, [(x / 1600, y / 1200) for x, y in FLAT])

    def test_photo_is_untouched(self):
        self.assertIs(scan.apply_filter(self.flat, 'photo'), self.flat)

    def test_colour_whitens_the_shadow_and_keeps_coloured_ink(self):
        colour = scan.apply_filter(self.flat, 'colour')
        w = colour.get_width()
        self.assertLess(pixel(self.flat, w - 20, 40)[0], 200)      # the shadowed paper
        self.assertGreater(min(pixel(colour, w - 20, 40)), 225)    # now white
        heading = pixel(colour, w * 0.4, 0.12 * colour.get_height())
        self.assertGreater(heading[2], heading[0] + 40)            # the blue heading stays blue

    def test_greyscale_and_black_and_white(self):
        grey = scan.apply_filter(self.flat, 'grey')
        r, g, b = pixel(grey, grey.get_width() * 0.4, 0.12 * grey.get_height())
        self.assertEqual(r, g)
        self.assertEqual(g, b)
        mono = scan.apply_filter(self.flat, 'mono')
        values = set(mono.read_pixel_bytes().get_data()[:mono.get_rowstride() * 50:3])
        self.assertLessEqual(values, {0, 255})

    def test_unknown_filter(self):
        with self.assertRaises(ValueError):
            scan.apply_filter(self.flat, 'sepia')


class Tray(unittest.TestCase):
    def test_burst_retake_delete_and_output(self):
        from prairie_apps.notes_capture import FULL_FRAME, CaptureSession
        session = CaptureSession('photo')
        photos = [page_photo(FLAT, desk=(0.1 * k, 0.3, 0.3)) for k in range(3)]
        for photo in photos:
            session.add(photo)
        self.assertEqual(len(session.shots), 3)
        session.retake(1)
        self.assertEqual(session.add(page_photo(TILTED)), 1)        # the retake replaces the second
        self.assertEqual(len(session.shots), 3)
        session.delete(0)
        self.assertEqual(len(session.shots), 2)
        out = session.captures()
        self.assertEqual([c.scan for c in out], [False, False])
        self.assertTrue(all(c.data[:2] == b'\xff\xd8' for c in out))   # JPEG
        big = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 4000, 3000)
        big.fill(0x808080ff)
        session.add(big)
        capture = session.captures()[-1]
        self.assertEqual((capture.width, capture.height), (3000, 2250))    # max edge 3000
        scans = CaptureSession('scan')
        scans.add(page_photo(SKEWED), [(x / 1600, y / 1200) for x, y in SKEWED])
        scans.add(page_photo(FLAT), FULL_FRAME)
        scans.shots[0].filter = 'mono'
        pages = scans.captures()
        self.assertEqual([c.scan for c in pages], [True, True])
        self.assertEqual((pages[0].width, pages[0].height), scan.flat_size(SKEWED))


if __name__ == '__main__':
    unittest.main()
