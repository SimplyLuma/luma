# SPDX-License-Identifier: Apache-2.0
"""The Updates page: Luma's card is as tall as its words, and the lines count devices in plain English."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent), str(ROOT / "src/luma-platform/appkit"), str(ROOT / "src/luma-installer")]

from luma_depot.model import rules  # noqa: E402
from luma_depot.model.world import load_fixture  # noqa: E402

FIXTURE = next((path for path in (ROOT / "tests/fixtures/depot-redesign/world.json",
                                  HERE / "fixtures/depot-redesign/world.json") if path.is_file()),
               ROOT / "tests/fixtures/depot-redesign/world.json")


@unittest.skipUnless(FIXTURE.is_file(), "the approved sample is not here")
class AppsCurrentLine(unittest.TestCase):
    def setUp(self) -> None:
        self.world = load_fixture(FIXTURE)

    def only(self, *ids: str):
        return replace(self.world, devices=tuple(d for d in self.world.devices if d.id in ids))

    def test_every_device(self) -> None:
        self.assertEqual(rules.apps_current_line(self.world), "Every app is up to date on all 5 devices.")

    def test_one_device_is_this_one(self) -> None:
        self.assertEqual(rules.apps_current_line(self.only("xps")), "Every app is up to date on this computer.")
        self.assertEqual(rules.apps_current_line(self.only("fp6")), "Every app is up to date on this phone.")

    def test_two_devices_are_both(self) -> None:
        self.assertEqual(rules.apps_current_line(self.only("xps", "fp6")), "Every app is up to date on both devices.")

    def test_no_devices(self) -> None:
        self.assertEqual(rules.apps_current_line(self.only()), "Every app is up to date.")

    def test_a_sample_can_say_luma_is_current(self) -> None:
        self.assertFalse(self.world.system.up_to_date)
        data = json.loads(FIXTURE.read_text())
        data["system"]["ok"] = True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "world.json")
            path.write_text(json.dumps(data))
            self.assertTrue(load_fixture(path).system.up_to_date)


def _gtk():
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gtk
    except (ImportError, ValueError):
        return None
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        return None
    return Gtk


class CardGround(unittest.TestCase):
    """A card's blurred ground fills its overlay but never claims a short page's spare height."""

    def test_the_ground_does_not_stretch_its_card(self) -> None:
        Gtk = _gtk()
        if Gtk is None:
            self.skipTest("needs a display")
        from luma_depot.parts.face import Backdrop
        art = Gtk.Overlay()
        art.set_child(Backdrop(None))
        card = Gtk.Box()
        card.append(art)
        card.append(Gtk.Label(label="Luma is up to date"))
        self.assertFalse(card.compute_expand(Gtk.Orientation.VERTICAL))
        self.assertFalse(art.compute_expand(Gtk.Orientation.HORIZONTAL))


if __name__ == "__main__":
    unittest.main()
