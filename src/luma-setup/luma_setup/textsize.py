# SPDX-License-Identifier: Apache-2.0
"""The sheet at the person's text size (Larger text, org.gnome.desktop.interface text-scaling-factor).

GTK has that setting as gtk-xft-dpi and scales what is given in pt, em or rem
with it, never px. On Wayland it hears of it from the Settings portal alone
(GTK 4.22 reads no GSettings there), which a setup session need not have:
follow_setting() hands it over. setup.css therefore gives every text size, line height
and letter spacing in --px: a pixel at the normal size, larger with the text.

The rest is here, once for every page of both windows (SetupWindow and
WelcomeWindow). A page says how much room a part of it wants; suit() goes
over the sheet as a page is drawn, as the window changes size and as the
setting changes, in place, so nothing typed is lost:

    wide(widget, 440)     as wide as 440 pixels of normal text, where there is room
    stack(box, 520)       a row that becomes a column where less than that is left
    needs(widget, 280)    left out where less than that is left
    labels                wrap instead of ending in an ellipsis
    glyphs                grow half as fast as the text

"Where less is left" counts in pixels of normal text: 640 at twice the size is
320. At the normal size none of this does anything.
"""
from __future__ import annotations

from typing import Iterator, NamedTuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, Gtk, Pango  # noqa: E402

from . import system  # noqa: E402

__all__ = ("TextSize", "Picture", "Room", "Tiles", "Wide", "follow_setting", "needs", "scale", "stack", "whole_words", "wide")

SHEET = 720          # the desktop sheet, at the normal size
SIDE_BY_SIDE = 520   # what two columns, or a field's hint inside it, need


def scale() -> float:
    """How much larger than normal the text is: 1.0, 1.25 with Larger text on."""
    settings = Gtk.Settings.get_default()
    dpi = settings.get_property("gtk-xft-dpi") if settings is not None else 0
    return dpi / (96 * 1024) if dpi > 0 else 1.0


def follow_setting() -> Gio.Settings | None:
    """GTK's text size is the setting's from now on, for as long as what this returns is kept."""
    schema, key = system.ACCESSIBILITY["large-text"]
    setting = system._settings(schema)
    if setting is None:
        return None

    def tell(*_args) -> None:
        Gtk.Settings.get_default().set_property("gtk-xft-dpi", round(96 * 1024 * setting.get_double(key)))
    setting.connect(f"changed::{key}", tell)
    tell()
    return setting


class Room(NamedTuple):
    """The page's room: is the text larger than normal, and the width, in pixels of normal text."""
    large: bool
    width: float


class Wide(Gtk.Widget):
    """Its child, px of normal text wide where there is room for that, and never less than px."""

    __gtype_name__ = "LumaSetupWide"

    def __init__(self, child: Gtk.Widget, px: int) -> None:
        super().__init__(halign=child.get_halign(), valign=child.get_valign())
        child.set_halign(Gtk.Align.FILL)
        child.set_valign(Gtk.Align.FILL)
        child.set_parent(self)
        self.child = child
        self.px = px

    def do_dispose(self) -> None:
        if self.child is not None:
            self.child.unparent()
            self.child = None
        Gtk.Widget.do_dispose(self)

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        across = orientation == Gtk.Orientation.HORIZONTAL
        least, natural, first, last = self.child.measure(orientation, -1 if across else for_size)
        if across:
            least = max(least, self.px)
            natural = max(natural, least, round(self.px * scale()))
        return least, natural, first, last

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        self.child.allocate(width, height, baseline, None)


class Picture(Gtk.Widget):
    """A picture that fills its card, but no wider than px once the card has grown with the text."""

    __gtype_name__ = "LumaSetupPicture"

    def __init__(self, child: Gtk.Widget, px: int) -> None:
        super().__init__(halign=child.get_halign(), valign=child.get_valign())
        child.set_parent(self)
        self.child = child
        self.px = px

    def do_dispose(self) -> None:
        if self.child is not None:
            self.child.unparent()
            self.child = None
        Gtk.Widget.do_dispose(self)

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return self.child.get_request_mode()

    def _most(self, width: int) -> int:
        return min(width, self.px) if scale() > 1.0 else width

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.VERTICAL:
            return self.child.measure(orientation, self._most(for_size))
        least, natural, first, last = self.child.measure(orientation, for_size)
        return least, max(least, self._most(natural)), first, last

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        self.child.allocate(width, height, baseline, None)


def wide(widget: Gtk.Widget, px: int) -> Gtk.Widget:
    return Wide(widget, px)


def stack(row: Gtk.Box, below: int = SIDE_BY_SIDE) -> Gtk.Box:
    row.stack_below = below
    return row


def whole_words(label: Gtk.Label) -> Gtk.Label:
    """A heading beside something that can give way, or a name: its words are never split (as in a button)."""
    label.whole_words = True
    return label


def needs(widget: Gtk.Widget, room: int) -> Gtk.Widget:
    widget.needs_room = room
    return widget


class Tiles(Gtk.Grid):
    """Tiles of one width in a row; in as many columns as their names have room for."""

    __gtype_name__ = "LumaSetupTiles"
    TILE = 68   # a name of nine letters

    def __init__(self, tiles: list[Gtk.Widget]) -> None:
        super().__init__(column_homogeneous=True, column_spacing=4, row_spacing=4)
        self.tiles = tiles
        self.columns = 0
        self._lay(len(tiles))

    def _lay(self, columns: int) -> None:
        if columns == self.columns:
            return
        for tile in self.tiles if self.columns else ():
            self.remove(tile)
        self.columns = columns
        for i, tile in enumerate(self.tiles):
            self.attach(tile, i % columns, i // columns, 1, 1)

    def suit(self, room: Room) -> None:
        fit = int((room.width - 16) // self.TILE) if room.large else len(self.tiles)
        self._lay(max(1, min(len(self.tiles), fit)))


def _walk(widget: Gtk.Widget) -> Iterator[Gtk.Widget]:
    yield widget
    if isinstance(widget, Gtk.Text):
        return   # its own parts are GTK's
    child = widget.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        yield from _walk(child)
        child = following


def _suit_label(label: Gtk.Label, large: bool) -> None:
    """Larger text wraps, between words where it can: nothing of it is cut off."""
    normal = getattr(label, "normal_look", None)
    if normal is None:
        normal = label.normal_look = (label.get_ellipsize(), label.get_wrap(), label.get_wrap_mode(), label.get_justify())
    ellipsize, wrap, mode, justify = normal
    if large:
        whole = getattr(label, "whole_words", False) or isinstance(label.get_parent(), Gtk.Button)
        ellipsize, wrap, mode = Pango.EllipsizeMode.NONE, True, Pango.WrapMode.WORD if whole else Pango.WrapMode.WORD_CHAR
        if label.get_xalign() == 0.5:
            justify = Gtk.Justification.CENTER
    label.set_ellipsize(ellipsize)
    label.set_wrap(wrap)
    label.set_wrap_mode(mode)
    # It asks for its whole line first: in a row taller than one line GTK would fold it with room to spare.
    label.set_natural_wrap_mode(Gtk.NaturalWrapMode.NONE if large else Gtk.NaturalWrapMode.INHERIT)
    label.set_justify(justify)


def _suit_glyph(image: Gtk.Image) -> None:
    if not (image.get_icon_name() or "").endswith("-symbolic"):
        return   # an app's own picture
    normal = getattr(image, "normal_size", None)
    if normal is None:
        normal = image.normal_size = image.get_pixel_size()
    if normal > 0:
        image.set_pixel_size(round(normal * (1 + max(1.0, scale())) / 2))


def _suit_stack(row: Gtk.Box, down: bool) -> None:
    """A row, or its parts under each other, all from the same edge."""
    if down == (row.get_orientation() == Gtk.Orientation.VERTICAL):
        return
    row.set_orientation(Gtk.Orientation.VERTICAL if down else Gtk.Orientation.HORIZONTAL)
    row.set_valign(Gtk.Align.CENTER if down else Gtk.Align.FILL)
    child = row.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label) and (child.get_xalign() == 1.0 or hasattr(child, "at_the_end")):
            child.at_the_end = True
            child.set_xalign(0.0 if down else 1.0)
            child.set_visible(not down or bool(child.get_label()))
        child = child.get_next_sibling()


def suit(root: Gtk.Widget, room: Room) -> None:
    for widget in _walk(root):
        if isinstance(widget, Gtk.Label):
            _suit_label(widget, room.large)
        elif isinstance(widget, Gtk.Image):
            _suit_glyph(widget)
        elif hasattr(widget, "suit"):
            widget.suit(room)
        elif hasattr(widget, "stack_below"):
            _suit_stack(widget, room.large and room.width < widget.stack_below)
        if hasattr(widget, "needs_room"):
            widget.set_visible(not room.large or room.width >= widget.needs_room)


class TextSize:
    """For a window with a sheet (root, scaler, sheet, body, phone): the sheet fits the screen and the text."""

    MARGIN = {True: 40, False: 80}   # the page's own, both sides: phone, desktop (setup.css, su-body)
    _suited: Room | None = None

    def follow_text_size(self) -> None:
        settings = Gtk.Settings.get_default()
        following = []

        def begin(_window) -> None:
            following.append(settings.connect("notify::gtk-xft-dpi", lambda *_a: self._fit()))

        def end(_window) -> None:
            settings.disconnect(following.pop())
        self.root.connect("get-child-position", self._place)
        self.connect("realize", begin)
        self.connect("unrealize", end)

    def _place(self, room: Gtk.Overlay, child: Gtk.Widget, place: Gdk.Rectangle) -> bool:
        """The sheet where it always is, as high as its text needs at the sheet's own width. (GTK's own
        answer takes the height at the least width, right only for text that never wraps.)"""
        if child is not self.sheet or self._suited is None or not self._suited.large:
            return False
        across, down = room.get_width(), room.get_height()
        width = min(across, max(self.sheet_width(), child.measure(Gtk.Orientation.HORIZONTAL, -1)[0]))
        least, natural = child.measure(Gtk.Orientation.VERTICAL, width)[:2]
        height = min(down, max(least, natural))
        place.x, place.width, place.height = (across - width) // 2, width, height
        place.y = down - height if self.phone else (down - height) // 2
        return True

    def _screen(self) -> tuple[float, float]:
        """The window's size as the sheet sees it; before it has one, the screen's (it opens full screen)."""
        width, height = self.get_width(), self.get_height()
        if not width:
            width, height = self.get_default_size()
        if width <= 0:
            monitors = Gdk.Display.get_default().get_monitors()
            if monitors.get_n_items():
                width = monitors.get_item(0).get_geometry().width
        return width / self.scaler.factor, height / self.scaler.factor

    def sheet_width(self) -> int:
        width = self._screen()[0]
        if self.phone:
            return int(width)
        full = round(SHEET * max(1.0, scale()))
        return int(min(full, max(320, width - 32))) if width > 0 else full

    def suit(self, again: bool = True) -> None:
        """Fit what the sheet holds to the text size; again=False: only where the room has changed."""
        factor = scale()
        room = Room(factor > 1.0, max(1, self.sheet_width() - self.MARGIN[self.phone]) / factor)
        was = self._suited
        if not room.large and (was is None or not was.large):
            return   # as it was built
        if again or room != was:
            self._suited = room
            (self.root.add_css_class if room.large else self.root.remove_css_class)("su-large")
            # A list in the page keeps its height and the page scrolls (else the list shrinks to a row).
            self.body.get_child().set_vscroll_policy(
                Gtk.ScrollablePolicy.NATURAL if room.large else Gtk.ScrollablePolicy.MINIMUM)
            suit(self.sheet, room)

    def _besides_body(self) -> int:
        """What the sheet needs besides the body (grab, head, foot), measured: the foot's height
        differs per page and on a phone it is about 160, so fixed guesses overflowed a short window."""
        others, width = 0, self.sheet_width()
        child = self.sheet.get_first_child()
        while child is not None:
            if child is not self.body and child.get_visible():
                least = child.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                others += child.measure(Gtk.Orientation.VERTICAL, max(width, least) if width > 0 else -1)[0]
            child = child.get_next_sibling()
        return others

    def _fit(self) -> None:
        """The sheet is never taller than the screen less 40 (phone: 48); the page scrolls inside."""
        self.suit(again=False)
        height = self._screen()[1]
        if height <= 0:
            return
        others = self._besides_body()
        # Over a keyboard, with a tall head and foot, the gap above the sheet goes first: at a fixed
        # 200 the sheet was taller than the window, its head outside it.
        self.body.set_max_content_height(max(min(200, height - others), height - (48 if self.phone else 40) - others, 1))
        if not self.phone:
            self.sheet.set_size_request(self.sheet_width(), -1)
