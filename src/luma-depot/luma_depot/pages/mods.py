# SPDX-License-Identifier: Apache-2.0
"""Mods: Luma's built-in Mods (Android on Luma), Uninstall and Reinstall in the bar (mods_view)."""
from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from .base import Page, intro


class ModsPage(Page):
    place = "mods"

    def __init__(self, shell) -> None:
        super().__init__(shell)
        self._controller = None

    @property
    def controller(self):
        if self._controller is None:
            from ..mods_client import fixture_scene
            from ..mods_view import ModsController, make_client
            from ..model.store import SampleStore
            scene = None
            if isinstance(self.shell.store, SampleStore):  # the design fixture, a preview, a screenshot run
                scene = fixture_scene(os.environ.get("LUMA_DEPOT_FIXTURE_STATE", "")) or "installed"
            self._controller = ModsController(make_client(scene), center=lambda: self.shell.center,
                                              toast=self.shell.toast, changed=self._changed,
                                              open_sheet=scene == "remove-sheet")
        return self._controller

    def _changed(self) -> None:
        shell = self.shell
        if shell.tv is not None or shell.place != "mods" or shell.item is not None or shell.center.grown is not None:
            return
        shell.refresh_bar()
        shell.refresh_body()

    def build(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.add_css_class("p-mods")
        page.append(intro("Mods", "Parts of Luma you can uninstall and bring back."))
        page.append(self.controller.build())
        return page

    def bar_items(self) -> list:
        return self.controller.bar_items()

    def demo_remove_sheet(self) -> None:
        self.controller.open_remove_sheet()

    def demo_uninstall(self) -> None:
        """Uninstall at once (keeping the data), for a screenshot of the run and its toast."""
        from gi.repository import GLib

        def start() -> bool:
            if not self.controller.loaded:
                return GLib.SOURCE_CONTINUE  # the list is still on its way
            self.controller.remove(self.controller.selected, False)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(100, start)
