#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""LumaUI ActionCenter on a TV: the bar on demand (action_center_tv)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src/luma-platform/appkit"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from luma_appkit import ActionCenter, BarAction, BarSearch, ToastHost, install_appkit  # noqa: E402
from luma_appkit.action_center_tv import words_for  # noqa: E402
from luma_appkit.bar_panel import PanelRow, panel_list  # noqa: E402

NONE = Gdk.ModifierType(0)


def settle(ms=150):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, lambda: loop.quit() or False)
    loop.run()


def press(center, keyval):
    return center._tv._key(None, keyval, 0, NONE)


class BarOnDemand(unittest.TestCase):
    def setUp(self):
        install_appkit()
        self.page = Gtk.Button(label="Page", vexpand=True)
        region = ToastHost(self.page)
        self.window = Gtk.Window(child=region, default_width=1920, default_height=1080)
        self.addCleanup(self.window.destroy)
        self.center = ActionCenter().attach(region)
        self.acted = []
        self.more = panel_list([PanelRow("History", icon="history", on_activate=lambda: self.acted.append("history")),
                                PanelRow("Find on page", icon="search", on_activate=lambda: self.acted.append("find"))],
                               label="More")
        self.center.show_bar([
            BarAction("chevron-left", tooltip="Back", sensitive=False),
            BarAction("rotate-cw", tooltip="Reload", on_activate=lambda: self.acted.append("reload")),
            BarAction("minus", tooltip="Zoom out", stays=True, on_activate=lambda: self.acted.append("zoom")),
            BarAction("share-2", tooltip="Share", on_activate=lambda: self.acted.append("share")),
            BarAction("ellipsis", tooltip="More", panel=lambda: self.more),
        ])
        self.window.present()
        settle()
        self.center._tv.set_demand(True)
        settle()

    def buttons(self):
        return [w for w in self.center._tv.row()]

    def focus(self):
        return self.window.get_focus()

    def test_hidden_until_asked_then_holds_the_remote(self):
        self.assertTrue(self.center.tv_demand)
        self.assertTrue(self.center.has_css_class("lumaui-tv-demand"))
        self.assertFalse(self.center.get_visible())
        self.assertEqual(self.center.tv_covered(), 0)
        self.page.grab_focus()
        self.assertTrue(press(self.center, Gdk.KEY_Menu))
        settle()
        self.assertTrue(self.center.get_visible())
        self.assertTrue(self.center.tv_opened)
        reload, zoom, share, more = self.buttons()
        self.assertIs(self.focus(), reload)        # Back is insensitive: the first item that can act
        self.assertGreater(self.center.tv_covered(), 0)
        press(self.center, Gdk.KEY_Right)
        self.assertIs(self.focus(), zoom)
        press(self.center, Gdk.KEY_Left)
        press(self.center, Gdk.KEY_Left)          # no wrap
        self.assertIs(self.focus(), reload)
        press(self.center, Gdk.KEY_Down)           # nothing below
        self.assertTrue(self.center.tv_opened)
        press(self.center, Gdk.KEY_Up)
        settle()
        self.assertFalse(self.center.tv_opened)
        self.assertFalse(self.center.get_visible())
        self.assertIs(self.focus(), self.page)      # the remote returns
        self.assertEqual(self.center.tv_covered(), 0)

    def test_an_action_puts_it_away_unless_it_stays(self):
        self.center.tv_open(self.page)
        settle()
        reload, zoom, share, more = self.buttons()
        zoom.emit("clicked")
        settle()
        self.assertEqual(self.acted, ["zoom"])
        self.assertTrue(self.center.tv_opened)
        share.emit("clicked")
        settle()
        self.assertFalse(self.center.tv_opened)
        self.assertIs(self.focus(), self.page)

    def test_words_on_tv(self):
        reload, zoom, share, more = self.buttons()
        self.assertEqual(words_for(share), "Share")
        self.assertEqual(words_for(reload), "")
        self.assertTrue(share.has_css_class("lumaui-tv-words"))
        self.assertFalse(reload.has_css_class("lumaui-tv-words"))
        self.center._tv.set_demand(False)
        self.assertIsInstance(share.get_child(), Gtk.Image)
        self.assertFalse(self.center.has_css_class("lumaui-tv-demand"))

    def test_grown_row_and_back(self):
        self.center.tv_open(self.page)
        settle()
        more = self.buttons()[-1]
        more.grab_focus()
        more.emit("clicked")
        settle()
        self.assertEqual(self.center.grown, "ellipsis")
        panel = self.center.panel.get_child()
        panel = panel.get_child() if isinstance(panel, Gtk.Viewport) else panel
        self.assertEqual(panel.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertTrue(self.focus().is_ancestor(self.center.panel))
        first = self.focus()
        press(self.center, Gdk.KEY_Right)
        self.assertIsNot(self.focus(), first)
        self.assertTrue(self.focus().is_ancestor(self.center.panel))
        press(self.center, Gdk.KEY_Down)          # folds; the remote back on ⋯
        settle()
        self.assertIsNone(self.center.grown)
        self.assertIs(self.focus(), more)
        self.assertTrue(self.center.tv_opened)
        press(self.center, Gdk.KEY_Escape)
        settle()
        self.assertFalse(self.center.tv_opened)

    def test_a_field_that_replaces_the_row(self):
        self.center.tv_open(self.page)
        settle()
        item = BarSearch("Find on page", label="Find on page")
        self.center.open_search(item)
        settle()
        self.assertFalse(press(self.center, Gdk.KEY_Up))     # the field's row is the app's
        self.assertFalse(press(self.center, Gdk.KEY_Escape))
        self.assertTrue(press(self.center, Gdk.KEY_Menu))     # Menu does nothing while it is open
        self.assertTrue(self.center.tv_opened)
        self.center.close_search()
        settle()
        self.assertFalse(self.center.tv_opened)

    def test_peek(self):
        self.center.tv_peek(100)
        settle(20)
        self.assertTrue(self.center.get_visible())
        self.assertFalse(self.center.tv_opened)
        settle(250)
        self.assertFalse(self.center.get_visible())

    def test_layout_on_a_tv(self):
        self.center.tv_open(self.page)
        settle(300)
        host = self.center.host
        unit = self.center._tv.unit()
        ok, bounds = self.center.compute_bounds(host)
        self.assertTrue(ok)
        bottom = host.get_height() - (bounds.get_y() + bounds.get_height())
        self.assertAlmostEqual(bottom, 56 * unit, delta=1, msg=(host.get_width(), host.get_height(), unit))
        self.assertLessEqual(bounds.get_width(), host.get_width() - 2 * 96 * unit + 1)
        self.assertAlmostEqual(bounds.get_x(), (host.get_width() - bounds.get_width()) / 2, delta=1)
        self.assertEqual(self.center.tv_covered(), round(host.get_height() - bounds.get_y()))

if __name__ == "__main__":
    unittest.main()
