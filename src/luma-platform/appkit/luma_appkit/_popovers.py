# SPDX-License-Identifier: Apache-2.0
"""A popover leaves with the widget it opens from.

``popover.set_parent(widget)`` makes the popover a child the widget knows
nothing about. A widget that goes with the popover still on it leaves the
popover pointing at freed memory ("Finalizing ... still has children left"),
and the next ``popdown`` or ``unparent`` ends the app.
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402


def _let_go(widget: Gtk.Widget) -> None:
    child = widget.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        if isinstance(child, Gtk.Popover):
            child.unparent()
        child = following


def lets_go(widget: Gtk.Widget) -> None:
    """Take every popover off ``widget`` while it is disposed."""
    if widget.__dict__.get("_lumaui_lets_go"):
        return
    widget._lumaui_lets_go = True
    # A module function: when the collector frees the widget, a lambda is already emptied.
    widget.connect("destroy", _let_go)


def install() -> None:
    """Every popover an app puts on a widget leaves with it, GTK's own and the kit's alike."""
    if "set_parent" in Gtk.Popover.__dict__:
        return
    set_parent = Gtk.Widget.set_parent

    def set_popover_parent(popover: Gtk.Popover, parent: Gtk.Widget) -> None:
        set_parent(popover, parent)
        lets_go(parent)
    Gtk.Popover.set_parent = set_popover_parent
