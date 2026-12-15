# SPDX-License-Identifier: Apache-2.0
"""Hello lists the languages and keyboards of the time zone's country first, the rest after a divider."""
import os
import unittest
from unittest import mock

os.environ.setdefault("LUMA_SETUP_FIXTURE", "1")
from luma_setup import catalog


class FakeRegion:
    """LumaRegion's contract: the native entries first, how many they are, the rest in order."""

    @staticmethod
    def country_for_timezone(zone):
        return {"Europe/Zurich": "CH", "America/Detroit": "US"}.get(zone)

    @staticmethod
    def _rank(country, entries, native):
        own = [e for e in entries if native(e)]
        return own + [e for e in entries if e not in own], len(own)

    @classmethod
    def rank_locales(cls, country, locales):
        return cls._rank(country, locales, lambda locale: locale.split(".")[0].endswith("_" + country))

    @classmethod
    def rank_layouts(cls, country, layouts):
        return cls._rank(country, layouts, lambda layout: layout.split("+")[0] == country.lower())


class Ranked(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(catalog, "_region", return_value=FakeRegion)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_country_keeps_the_order(self):
        for zone in ("UTC", "Etc/UTC", ""):
            self.assertEqual(catalog.ranked_languages(zone), (catalog.languages(), 0))
            self.assertEqual(catalog.ranked_keyboards("de_DE.UTF-8", zone), (catalog.keyboards("de_DE.UTF-8"), 0))

    def test_country_first(self):
        found, native = catalog.ranked_languages("America/Detroit")
        self.assertEqual(native, 1)
        self.assertEqual(found[0].locale, "en_US.UTF-8")
        self.assertEqual(sorted(found, key=lambda lang: lang.locale),
                         sorted(catalog.languages(), key=lambda lang: lang.locale))
        found, native = catalog.ranked_keyboards("de_DE.UTF-8", "Europe/Zurich")
        self.assertEqual(native, 1)
        self.assertEqual([kb.layout for kb in found], ["ch", "de", "us"])

    def test_picking_a_language_still_picks_its_own_keyboard(self):
        self.assertEqual(catalog.keyboards("de_DE.UTF-8")[0].layout, "de")


if __name__ == "__main__":
    unittest.main()
