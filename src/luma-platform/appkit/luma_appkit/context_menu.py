# SPDX-License-Identifier: Apache-2.0
"""LumaUI's one context menu: what you can do with the thing under the pointer, pen or finger.

    menu = ContextMenu([
        ContextItem("New note here", icon="plus", on_activate=new_note),
        ContextItem("Pinned", icon="pin", checked=True, on_activate=toggle_pin),
        ContextItem("Move to", icon="folder", submenu=[ContextItem("Inbox", on_activate=...)]),
        SEPARATOR,
        ContextItem("Delete", icon="trash-2", destructive=True, on_activate=delete),
    ], label="Folder")
    menu.popup_at(row, x, y)

    ContextMenu.attach(row, lambda x, y: items_for_row)   # right-click, long-press, pen barrel, Menu key

Apps say what is in the menu; the kit owns how it looks and where it goes. Every row is 36 tall
(5 px padding, 10 px radius, a 16 px icon, 13 px Figtree), the card has 6 px padding and a 16 px
radius, and it is 220 to 320 wide: long labels wrap rather than widen it (lumakit Menus /
Context menus). On a phone it is a bottom drawer with 44+ rows.

It opens at the press point: `popup_at` sets a 1x1 `pointing_to` rectangle at the press position
(as `Gtk.Popover.set_pointing_to`), and the card's corner sits there. It flips to the other side
of the point, or shifts, so the whole card stays inside the window, at least `EDGE_MARGIN` (24 px)
from every edge: those are the edges where a tablet's system gestures live, and a row in them
would go home instead of acting.

Custom content stays possible on purpose: pass a `MenuSection` (any widget) as an item.
"""

from __future__ import annotations

from typing import Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from ._weakly import kept
from .action_bubble import FloatingMenu, MenuItem  # noqa: E402
from .rows_menu import RichMenuItem  # noqa: E402

__all__ = ["ContextItem", "ContextMenu", "ContextHeading", "SEPARATOR",
           "CONTEXT_MENU_ROW_HEIGHT", "CONTEXT_MENU_PADDING", "CONTEXT_MENU_MIN_WIDTH",
           "CONTEXT_MENU_MAX_WIDTH", "CONTEXT_MENU_ICON_SIZE", "CONTEXT_MENU_FONT_SIZE",
           "CONTEXT_MENU_RADIUS", "CONTEXT_MENU_ROW_RADIUS", "CONTEXT_MENU_PHONE_ROW_HEIGHT",
           "EDGE_MARGIN", "on_context_press", "is_context_button"]

# The metrics (lumakit .menu / .mi). The stylesheet's box.lumaui-context-menu rules carry the same values.
CONTEXT_MENU_ROW_HEIGHT = 36
CONTEXT_MENU_ROW_RADIUS = 10
CONTEXT_MENU_PADDING = 6
CONTEXT_MENU_RADIUS = 16
CONTEXT_MENU_MIN_WIDTH = 220
CONTEXT_MENU_MAX_WIDTH = 320
CONTEXT_MENU_ICON_SIZE = 16
CONTEXT_MENU_FONT_SIZE = 13
CONTEXT_MENU_PHONE_ROW_HEIGHT = 44
#: The least distance from any window edge: tablets put system gestures in the outer 20 px.
EDGE_MARGIN = 24


class ContextHeading(str):
    """A group's name over its rows (11/600, muted): only when a menu has more than one group."""


#: A hairline between groups.
SEPARATOR = None


class ContextItem(RichMenuItem):
    """One semantic row: a label, an icon, and whether it is destructive, checked, enabled or a submenu."""

    def __init__(self, label: str, *, icon: str | None = None,
                 on_activate: Callable[[], None] | None = None, destructive: bool = False,
                 checked: bool | None = None, enabled: bool = True,
                 submenu: Sequence[object] | None = None, shortcut: str | None = None,
                 name: str | None = None) -> None:
        super().__init__(label, icon=icon, on_activate=on_activate, danger=destructive,
                         checked=bool(checked), radio=None)
        if submenu is not None and on_activate is not None:
            raise ValueError("a row that opens a submenu has no action of its own")
        self.destructive, self.enabled, self.name = destructive, enabled, name
        self.submenu = list(submenu) if submenu is not None else None
        self.shortcut = shortcut

    def menu_widget(self, close: Callable[[], None]) -> Gtk.Widget:
        row = super().menu_widget(close)
        row.set_sensitive(self.enabled)
        if self.name:
            row.set_name(self.name)
        return row

    def cascade(self) -> MenuItem:
        """A submenu row: the menu's own cascading row (opens beside on hover or →, drills on a phone)."""
        return MenuItem(self.label, icon=self.icon, submenu=[_row(child) for child in self.submenu])


def _row(item: object) -> object:
    if isinstance(item, ContextItem) and item.submenu is not None:
        return item.cascade()
    return ContextHeading(item) if isinstance(item, str) else item


class _BoundedLayout(Gtk.BoxLayout):
    """The menu's column, never narrower than 220 nor wider than 320 (long labels wrap instead)."""

    __gtype_name__ = "LumaUIContextMenuLayout"

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)

    def do_measure(self, widget, orientation, for_size):
        minimum, natural, min_base, nat_base = Gtk.BoxLayout.do_measure(self, widget, orientation, for_size)
        if orientation == Gtk.Orientation.HORIZONTAL and not widget.has_css_class("drawer"):
            # The layout measures the content box: the card's 6 px padding is added around it.
            low, high = (CONTEXT_MENU_MIN_WIDTH - 2 * CONTEXT_MENU_PADDING,
                         CONTEXT_MENU_MAX_WIDTH - 2 * CONTEXT_MENU_PADDING)
            minimum = max(min(minimum, high), low)
            natural = max(min(natural, high), minimum)
        return minimum, natural, min_base, nat_base


class ContextMenu(FloatingMenu):
    """The standard context menu. Open it with `popup_at` (a press point) or `attach` it to a widget."""

    __gtype_name__ = "LumaUIContextMenu"

    def __init__(self, items: Sequence[object], *, label: str = "Menu", title: str | None = None) -> None:
        super().__init__([_row(item) for item in items], label=label, title=title)
        self.add_css_class("lumaui-context-menu")
        self.pointing_to: Gdk.Rectangle | None = None
        # A Gtk.Box measures through its layout manager, so the width bounds live there.
        self.set_layout_manager(_BoundedLayout())

    def _items(self):
        # Only cascading rows are the menu's plain rows; every other row is a ContextItem (a rich row).
        rows = [r for r in self._rows if isinstance(r, MenuItem) and not isinstance(r, RichMenuItem)]
        plain = [b for b in self.buttons if b.has_css_class("lumaui-menu-item") and not b.has_css_class("lumaui-menu-rich")]
        return list(zip(plain, rows)) if len(plain) == len(rows) else []

    @classmethod
    def from_registry(cls, registry, *, label: str = "Menu", names: Callable[[object], str] | None = None
                      ) -> "ContextMenu":
        """The menu for a CommandRegistry: one group per section, its label as the heading."""
        items: list[object] = []
        for group in registry.visible_groups():
            if items:
                items.append(SEPARATOR)
            if group.label:
                items.append(ContextHeading(group.label))
            for command in group.commands:
                items.append(ContextItem(
                    command.label, icon=command.icon, destructive=command.destructive,
                    checked=bool(command.checked and command.checked()),
                    enabled=bool(command.enabled()), name=names(command) if names else None,
                    on_activate=lambda cid=command.id: registry.invoke(cid)))
        return cls(items, label=label)

    # ── opening ──
    def set_pointing_to(self, rectangle: Gdk.Rectangle) -> None:
        """The point the menu opens at, in its window layer's coordinates (a 1x1 rectangle)."""
        self.pointing_to = rectangle

    def get_pointing_to(self) -> Gdk.Rectangle | None:
        return self.pointing_to

    def popup_at(self, widget: Gtk.Widget, x: float, y: float) -> "ContextMenu":
        """Open at the press point (`x`, `y` in `widget`'s coordinates); a drawer on a phone."""
        self.popup(widget, x=x, y=y, edge=EDGE_MARGIN)
        return self

    def _point_placed(self, px: float, py: float) -> None:
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(round(px)), int(round(py)), 1, 1
        self.set_pointing_to(rect)

    @classmethod
    def attach(cls, widget: Gtk.Widget, items_for: Callable[[float | None, float | None], Sequence[object] | None],
               *, label: str = "Menu", long_press: bool = True,
               opened: Callable[["ContextMenu"], None] | None = None) -> tuple[Gtk.EventController, ...]:
        """Give `widget` its context menu (see `on_context_press`). `items_for(x, y)` returns the rows for
        that point (x and y are None from the keyboard), or None to let the press through: a blank
        list's menu under a row that has its own."""

        def press(gesture, x, y):
            items = items_for(x, y)
            if items is None:
                return False
            if gesture is not None:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            menu = cls(items, label=label)
            if x is None:
                menu.popup(widget, edge=EDGE_MARGIN)
            else:
                menu.popup_at(widget, x, y)
            if opened is not None:
                opened(menu)
            return True

        return on_context_press(widget, press, long_press=long_press)


def on_context_press(widget: Gtk.Widget, callback: Callable[[Gtk.Gesture | None, float | None, float | None], bool],
                     *, long_press: bool = True) -> tuple[Gtk.EventController, ...]:
    """Every way a person asks for a context menu, as one callback: the mouse's right button, either
    barrel button of a pen (GDK reports BTN_STYLUS as 2 and BTN_STYLUS2 as 3; a mouse's middle button
    stays paste), a touch long-press, and the Menu key or Shift+F10. `callback(gesture, x, y)` gets the
    press point in `widget`'s coordinates (gesture, x and y are None from the keyboard); it claims the
    gesture when it opens a menu and returns whether it did."""
    callback = kept(widget, callback)       # it usually closes over the widget
    controllers: list[Gtk.EventController] = []
    click = Gtk.GestureClick(button=0)

    def pressed(gesture, _count, x, y):
        if is_context_button(gesture):
            callback(gesture, x, y)

    click.connect("pressed", pressed)
    widget.add_controller(click)
    controllers.append(click)
    if long_press:
        hold = Gtk.GestureLongPress(touch_only=True)
        hold.connect("pressed", lambda gesture, x, y: callback(gesture, x, y))
        widget.add_controller(hold)
        controllers.append(hold)
    keys = Gtk.EventControllerKey()

    def key(_controller, keyval, _code, state):
        if keyval == Gdk.KEY_Menu or (keyval == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK):
            return bool(callback(None, None, None))
        return False

    keys.connect("key-pressed", key)
    widget.add_controller(keys)
    controllers.append(keys)
    return tuple(controllers)


def is_context_button(gesture: Gtk.GestureSingle) -> bool:
    """Whether the press asks for a context menu: the right button, or a pen's barrel button."""
    button = gesture.get_current_button()
    if button == Gdk.BUTTON_SECONDARY:
        return True
    event = gesture.get_current_event()
    # A pen is known by its tool: on Wayland GTK's device for it says "mouse".
    return button == Gdk.BUTTON_MIDDLE and event is not None and event.get_device_tool() is not None
