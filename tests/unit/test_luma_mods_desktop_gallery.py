#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The gallery of desktops: where the cards stand, how they move, what each one is."""
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-mods"))
try:
    import gi
    gi.require_version("Gtk", "4.0")
    from luma_mods import desktop_change as change, desktop_gallery as gallery, desktops, unsaved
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
        with mock.patch.object(desktops, "left_out", return_value=True):
            item = change.items_of((one(on=True),))[1]
        self.assertEqual((item.state, item.line), ("ready", "COSMIC didn’t start twice. Try again?"))

    def test_the_controller_says_where_one_is(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "ask")
            self.assertEqual(desktops.held_now(path), "")
            server = socket.socket(socket.AF_UNIX)
            server.bind(path)
            server.listen()

            def answer():
                for _ in range(2):
                    with server.accept()[0] as one:
                        one.recv(100)
                        one.sendall(b"now kde cosmic gnome hyprland kde prairie\n")
            thread = threading.Thread(target=answer)
            thread.start()
            self.assertEqual(desktops.held_now(path), "kde-plasma")
            door = change.Door.open(lambda *_words: None, path)
            self.assertEqual(door.ask("now")[:2], ["now", "kde"])
            door.close()
            thread.join()
            server.close()

    def test_only_a_system_that_can_do_it_has_the_gallery(self):
        try:
            from luma_mods import desktops_view as view
        except (ImportError, ValueError):
            self.skipTest("no LumaUI here")
        one = lambda keeps: desktops.Desktop(name="gnome", title="GNOME", summary="", on=True, size=0, keeps_apps=keeps)
        self.assertFalse(view.has_gallery(False, "", (one(False),)))
        self.assertTrue(view.has_gallery(False, "", (one(False), one(True))))
        self.assertTrue(view.has_gallery(False, "gnome", ()))
        self.assertFalse(view.has_gallery(True, "gnome", (one(True),)))

    def test_apps_that_are_not_saved_are_named(self):
        known = {"org.example.Letters": "Letters"}
        name = lambda identifier: known.get(identifier, "")
        self.assertEqual(unsaved.words("org.example.Letters", "x", name), "Letters")
        self.assertEqual(unsaved.words("", "Letter to\n Mum", name), "an app (“Letter to Mum”)")
        self.assertEqual(unsaved.app_name("../../etc/passwd"), "")
        apps = {"/i/1": (1, "org.example.Letters", ""), "/i/2": (8, "org.example.Film", ""), "/i/3": (5, "org.example.Letters", "")}

        class Bus:
            def call_sync(self, _service, path, _interface, method, *_rest):
                value = list(apps) if method == "GetInhibitors" else apps[path][("GetFlags", "GetAppId", "GetReason").index(method)]
                return type("V", (), {"unpack": lambda _self: (value,)})()
        self.assertEqual(unsaved.unsaved(Bus(), name), ["Letters"])
        named = gallery.DesktopGallery._named
        self.assertEqual(named(type("G", (), {"unsaved": ["A"]})()), "A")
        self.assertEqual(named(type("G", (), {"unsaved": ["A", "B", "C"]})()), "A, B and C")
        self.assertEqual(named(type("G", (), {"unsaved": ["A", "B", "C", "D"]})()), "A, B and 2 more")


if __name__ == "__main__":
    unittest.main()
