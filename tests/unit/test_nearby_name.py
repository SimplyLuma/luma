# SPDX-License-Identifier: Apache-2.0
"""Polish calls Nearby, the feature, by one name.

"Nearby" is also the plain word on a device that is close by; that use has its
own context, so its translation does not rename the feature.
"""
import re
import unittest
from pathlib import Path

PATCHES = Path(__file__).resolve().parents[2] / "patches"
CONTEXT = "close to this device"
NAMED = {
    "gnome-shell": ("Open Nearby", "Nearby settings", "Nearby: %s"),
    "nautilus": ("Nearby is off", "Only files on this device can go to Nearby"),
}


def catalog(path):
    text = path.read_text(encoding="utf-8").replace('"\n"', "")
    entries = re.findall(r'^(?:msgctxt "(.*)"\n)?msgid "(.*)"\nmsgstr "(.*)"$', text, re.M)
    return {(context, msgid): msgstr for context, msgid, msgstr in entries}


class NearbyName(unittest.TestCase):
    def test_the_feature_has_one_name(self):
        for component, strings in NAMED.items():
            polish = catalog(PATCHES / component / "po/pl.po")
            for msgid in strings:
                with self.subTest(component=component, msgid=msgid):
                    self.assertIn(polish["", "Nearby"], polish["", msgid])

    def test_a_close_device_is_translated_apart_from_the_feature(self):
        for path in sorted(path for component in NAMED for path in (PATCHES / component / "po").glob("*.po")):
            with self.subTest(catalog=f"{path.parts[-3]}/{path.name}"):
                self.assertTrue(catalog(path).get((CONTEXT, "Nearby")))


if __name__ == "__main__":
    unittest.main()
