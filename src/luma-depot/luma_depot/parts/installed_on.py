# SPDX-License-Identifier: Apache-2.0
"""Installed on (8.5): one row per device on the person's Luma account.

Installed (green glyph) reveals a bin on hover; Not yet reveals Install (Fill, 28 px); a device that
can't run it is dimmed ("No phone version"), as is one whose CPU has no build yet ("No ARM version yet", with an
eye while Luma Connect watches for one). On touch both buttons always show. Parts of Luma never
show the bin.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from luma_appkit import Button, IconOnlyButton, Inset, Tooltip, icons

from ..model.world import Item, World
from ..pages.base import label

__all__ = ["installed_on"]


def installed_on(world: World, item: Item, *, on_install: Callable[[str], None],
                 on_uninstall: Callable[[str], None], touch: bool = False) -> Gtk.Widget:
    card = Inset(padding="card", spacing=2)  # rows 2 apart (.dq-iside .dq-mydevs)
    card.add_css_class("dq-mydevs")
    card.append(label("Installed on", "dq-aside-heading"))
    on = world.on_devices(item)
    for device in world.devices:
        has, can = device.id in on, device.form in item.runs
        # A device whose CPU has no build yet: said quietly, and watched while the app is on another device.
        not_yet = can and not has and not world.has_build(item, device.id)
        row = Gtk.Box()
        row.add_css_class("dq-md")
        row.add_css_class("m-has" if has else "m-no" if not_yet or not can else "m-can")
        if not_yet:
            row.add_css_class("m-notyet")
        if touch:
            row.add_css_class("touch")
        glyph = icons.image(device.icon)
        glyph.add_css_class("dq-md-glyph")
        row.append(glyph)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(label(device.name, "dq-md-name"))
        state = ("Installed" if has else world.not_yet(device.id) if not_yet else "Not yet" if can
                 else f"No {device.form_name.lower()} version")
        words.append(label(state, "dq-md-state"))
        row.append(words)
        if not_yet:
            if world.watched(item):
                watch = icons.image("eye")
                watch.add_css_class("dq-md-watch")
                watch.update_property([Gtk.AccessibleProperty.LABEL], ["Watching for one"])
                Tooltip.attach(watch, "Luma installs it there when one comes out", label=False)
                row.append(watch)
        elif has and not item.is_system:
            bin_ = IconOnlyButton("trash-2", f"Uninstall on {device.name}", size="row",
                                  on_click=lambda d=device.id: on_uninstall(d))
            bin_.add_css_class("dq-md-act")
            Tooltip.attach(bin_, "Uninstall", label=False)
            row.append(bin_)
        elif not has and can:
            add = Button("Install", variant=Button.KEY, size=Button.SM,  # .dq-mdadd: the key's colours, 28 high
                         icon="power" if item.kind == "tweak" else "download",
                         on_click=lambda d=device.id: on_install(d))
            add.add_css_class("dq-md-act")
            add.update_property([Gtk.AccessibleProperty.LABEL], [f"Install on {device.name}"])
            row.append(add)
        card.append(row)
    return card
