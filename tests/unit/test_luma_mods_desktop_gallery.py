#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The gallery of desktops: where the cards stand, how they move, what each one is."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-mods"))
try:
    import gi
    gi.require_version("Gtk", "4.0")
    from luma_mods import desktop_change as change, desktop_gallery as gallery, desktops
except (ImportError, ValueError):
    gallery = None


@unittest.skipIf(gallery is None, "no GTK here")
class Gallery(unittest.TestCase):
    def test_cards_stand_around_the_one_in_front(self):
        self.assertEqual([gallery.slot(i, 0, 5) for i in range(5)], [0, 1, 2, -2, -1])
        self.assertEqual([gallery.slot(i, 1, 2) for i in range(2)], [1, 0])

    def test_motion_begins_at_rest_and_arrives(self):
        self.assertEqual(gallery.spring(0, 17, .86), 0)
        self.assertGreater(gallery.spring(1 / 60, 17, .86), 0)
        self.assertAlmostEqual(gallery.spring(.7, 17, .86), 1, places=2)
        self.assertGreater(gallery.crit(gallery.M().done, gallery.M().grow) * 1.004, .99)

    def test_the_light_goes_all_the_way_round(self):
        around = [gallery.edge_point(0, 0, 160, 90, s / 100) for s in range(100)]
        self.assertTrue(all(x in (0, 160) or y in (0, 90) for x, y in around))
        self.assertEqual(around[0], (0, 0))

    def test_what_a_desktop_is(self):
        def one(**more):
            return desktops.Desktop(**{"name": "cosmic", "title": "COSMIC", "summary": "", "on": False, "size": 340_000_000, **more})
        items = change.items_of((one(), one(on=True), one(on=True, needs_repair=True)))
        self.assertEqual([(i.state, i.note) for i in items],
                         [("ready", ""), ("missing", "340 MB"), ("ready", ""), ("broken", "Needs repair · turn it on again.")])


if __name__ == "__main__":
    unittest.main()
