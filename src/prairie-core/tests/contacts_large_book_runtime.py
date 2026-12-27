#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""An address book of some hundred people: rows are made as they come on screen (ScrollFill)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

os.environ.setdefault("PRAIRIE_EDS_MODE", "disabled")
os.environ.setdefault("GSK_RENDERER", "cairo")
_home = tempfile.mkdtemp(prefix="contacts-large-")
for variable, leaf in (("HOME", ""), ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                       ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache")):
    os.environ[variable] = os.path.join(_home, leaf)
    os.makedirs(os.environ[variable], exist_ok=True)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib  # noqa: E402

from prairie_apps import contacts as contacts_module, faces  # noqa: E402
from prairie_apps.contacts_fixture import FixtureSource  # noqa: E402

PEOPLE = 312
context = GLib.MainContext.default()


def pump(seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


class Application(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="org.projectluma.Test.ContactsLargeBook")


APP = Application()
APP.register(None)


class LargeBookTests(unittest.TestCase):
    size = (1180, 740)

    def setUp(self):
        path = Path(_home, "contacts.json")
        path.write_text(json.dumps({"contacts": [
            {"uid": f"u{n}", "name": f"{chr(65 + n // 12)}na Person {n:03}", "email": f"p{n}@example.org"}
            for n in range(PEOPLE)]}), encoding="utf-8")
        self.window = contacts_module.ContactsWindow(APP, source=FixtureSource(path))
        self.window.set_default_size(*self.size)
        self.window.present()
        pump(0.2)
        self.window._reload(wait=True, then=self.window._open_first)
        pump(0.4)

    def tearDown(self):
        self.window.close()
        pump(0.05)

    def test_a_computer_makes_the_rows_near_the_screen(self):
        window = self.window
        self.assertEqual(len(window.records), PEOPLE)
        self.assertLess(len(window._rows_by_uid), 120)
        self.assertEqual(window.selected.uid, "u0")
        self.assertEqual(window.rows.get_selected_row().record.uid, "u0")

    def test_scrolling_makes_the_rest(self):
        adjustment = self.window._fill._adjustment
        for _ in range(60):
            adjustment.set_value(adjustment.get_upper())
            pump(0.02)
        self.assertEqual(list(self.window._rows_by_uid), list(self.window.records))
        self.assertEqual(self.window.selected.uid, "u0", "scrolling opens nobody")

    def test_a_row_made_later_is_marked_and_opens_nothing_again(self):
        window, last = self.window, f"u{PEOPLE - 1}"
        window._show_contact(window.records[last])
        window._select_uid(last)
        with mock.patch.object(window, "_show_contact", side_effect=AssertionError("shown twice")):
            window._fill.finish()
            pump(0.05)
        self.assertEqual(window.rows.get_selected_row().record.uid, last)

    def test_the_search_finds_people_without_a_row(self):
        self.window._search_changed("Person 300")
        pump(0.05)
        self.assertEqual(list(self.window._rows_by_uid), ["u300"])


class FaceTests(unittest.TestCase):
    def test_a_photo_is_made_small_once_and_drawn_when_it_is(self):
        photo = Gdk.MemoryTexture.new(300, 200, Gdk.MemoryFormat.R8G8B8A8,
                                      GLib.Bytes.new(b"\x20\x80\xf0\xff" * 60000), 1200).save_to_png_bytes().get_data()
        face = faces.avatar("Ann Example", 26, photo)
        picture = faces.small(photo)
        deadline = time.monotonic() + 5
        while picture.texture is None and time.monotonic() < deadline:
            pump(0.02)
        self.assertEqual((picture.texture.get_width(), picture.texture.get_height()), (faces.SIDE, faces.SIDE))
        self.assertTrue(face.has_css_class("picture"))
        self.assertIs(faces.small(photo), picture)

    def test_what_is_no_photo_stays_initials(self):
        self.assertFalse(faces.avatar("Ann Example", 26, b"nonsense").has_css_class("picture"))
        self.assertFalse(faces.avatar("Ann Example", 26, b"").has_css_class("picture"))


class PhoneBookTests(LargeBookTests):
    size = (402, 874)

    def test_everybody_is_there_for_the_index(self):
        deadline = time.monotonic() + 5
        while self.window._fill.waiting and time.monotonic() < deadline:
            pump(0.05)
        pump(0.1)
        self.assertEqual(len(self.window._rows_by_uid), PEOPLE)
        self.assertEqual(len(self.window.index.headings()), 26)

    test_a_computer_makes_the_rows_near_the_screen = None
    test_a_row_made_later_is_marked_and_opens_nothing_again = None


if __name__ == "__main__":
    unittest.main()
