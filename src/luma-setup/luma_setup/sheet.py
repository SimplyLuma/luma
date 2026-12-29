# SPDX-License-Identifier: Apache-2.0
"""First-boot setup: the "Set up this Luma" sheet over the softened wallpaper.

One window, full screen and undecorated, that draws the room itself (the
wallpaper, softened) and one flat sheet on it: the head (the Luma mark, "Set
up this Luma", accessibility, the page dots), the page, and the foot (Back,
Skip where a page may be skipped, and the key). Desktop: a centred sheet 720
wide. Phone: the same sheet as a drawer from the bottom edge, full width,
lists in one column, a full-width 50 px key. TV: sheet_tv, from LumaUI's TV
layer, driven by the remote (posture()).

Nothing here can be left for good: the device cannot run without an
account. The only skip is on Get online. Esc does nothing; Return presses
the key, except where it joins a network.
"""
from __future__ import annotations

import enum
import functools
import logging
import os
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import catalog, system  # noqa: E402
from .connect import ConnectFlow  # noqa: E402
from .model import Setup, mismatch, strength, username_problem  # noqa: E402
from .session import COMMUNITY  # noqa: E402
from .textsize import SIDE_BY_SIDE, Picture, Room, TextSize, Tiles, needs, stack, whole_words, wide  # noqa: E402
from . import i18n  # noqa: E402
from .i18n import N_, _, ngettext  # noqa: E402

__all__ = ("SetupWindow", "Posture", "posture", "Field", "icon", "load_style")

log = logging.getLogger("luma-setup")

HEAD = N_("Set up this Luma")
OWNER = N_("You’re this Luma’s owner. Signing in also unlocks your saved passwords.")
FACES = Path(os.environ.get("LUMA_SETUP_FACES", "/usr/share/pixmaps/faces"))
WALLPAPERS = Path("/usr/share/backgrounds/luma")


class Posture(enum.Enum):
    DESKTOP = "desktop"
    PHONE = "phone"
    TV = "tv"


def posture() -> Posture:
    """LUMA_SETUP_POSTURE, else TV where LumaUI's TV layer says so (and has its parts), phone on a phone."""
    forced = os.environ.get("LUMA_SETUP_POSTURE", "").strip().lower()
    if forced in {p.value for p in Posture}:
        return Posture(forced)
    try:
        from luma_appkit import lumaui
    except ImportError:
        return Posture.DESKTOP
    tv = getattr(lumaui, "tv_posture", None)
    if tv is not None and tv():
        try:
            from luma_appkit.tv_parts import TvField  # noqa: F401 - the TV pages need it
            return Posture.TV
        except ImportError:
            pass
    if lumaui.mobile_form_factor():
        return Posture.PHONE
    return Posture.DESKTOP


def on_tablet() -> bool:
    """A tablet: the desktop's sheet under a finger, with a browser of its own (LumaUI's device class)."""
    try:
        from luma_appkit.context import AppContext
    except ImportError:
        return False
    return AppContext.from_environment().device_class == "tablet"


def trace(*parts) -> None:
    """LUMA_SETUP_TRACE=<file>: focus and key events, one line each (device test runs only)."""
    path = os.environ.get("LUMA_SETUP_TRACE", "")
    if path:
        import time
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.monotonic():.3f} " + " ".join(str(p) for p in parts) + "\n")


def describe(widget: Gtk.Widget | None) -> str:
    if widget is None:
        return "-"
    owner = widget
    while owner is not None and not owner.get_name().startswith("su-") and not isinstance(owner, Gtk.Button):
        owner = owner.get_parent()
    owner = owner or widget
    text = owner.get_label() if isinstance(owner, Gtk.Button) else ""
    return f"{type(widget).__name__}<{type(owner).__name__}#{owner.get_name()}.{'.'.join(owner.get_css_classes())} {text!r}>"


# -- small parts ------------------------------------------------------------------
def icon(name: str, size: int = 16, *classes: str) -> Gtk.Image:
    """A Lucide glyph (LumaUI's lumaui-<name>-symbolic)."""
    image = Gtk.Image(icon_name=f"lumaui-{name}-symbolic", pixel_size=size)
    for css in classes:
        image.add_css_class(css)
    return image


def label(text: str, *classes: str, xalign: float = 0.0, wrap: bool = False, **props) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, **props)
    for css in classes:
        widget.add_css_class(css)
    return widget


def box(*children: Gtk.Widget, vertical: bool = False, spacing: int = 0, css: tuple = (), **props) -> Gtk.Box:
    widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                     spacing=spacing, **props)
    for name in css:
        widget.add_css_class(name)
    for child in children:
        if child is not None:
            widget.append(child)
    return widget


def button(text: str, *classes: str, on_click: Callable[[], None] | None = None, **props) -> Gtk.Button:
    widget = Gtk.Button(label=text, **props)
    for css in classes:
        widget.add_css_class(css)
    if on_click is not None:
        widget.connect("clicked", lambda _b: on_click())
    return widget


class Field(Gtk.Box):
    """The design's field: a recessed well with an optional lead, the text, and a trailing glyph.

    Larger text leaves a narrow field no room for what it asks beside what is typed: there the
    hint (or the prefix) is a line of its own over the text, and stays while they type.
    """

    __gtype_name__ = "LumaSetupField"

    def __init__(self, placeholder: str = "", *, value: str = "", prefix: str = "", lead: str = "",
                 trail: str = "", password: bool = False, purpose: Gtk.InputPurpose = Gtk.InputPurpose.FREE_FORM,
                 on_changed: Callable[[str], None] | None = None, on_activate: Callable[[], None] | None = None,
                 name: str = "", accessible: str = "") -> None:
        super().__init__(spacing=6)
        self.add_css_class("su-field")
        if lead:
            self.append(icon(lead, 15, "su-lead"))
        self.prefix = whole_words(label(prefix, "su-pre")) if prefix else None
        if self.prefix is not None:
            self.append(self.prefix)
        self.text = Gtk.Text(text=value, placeholder_text=placeholder, hexpand=True, visibility=not password,
                             input_purpose=Gtk.InputPurpose.PASSWORD if password else purpose,
                             accessible_role=Gtk.AccessibleRole.TEXT_BOX)
        self.text.update_property([Gtk.AccessibleProperty.LABEL], [accessible or placeholder or prefix])
        if name:
            self.text.set_name(name)
        self.placeholder = placeholder
        self.hint_room = SIDE_BY_SIDE   # what the hint needs to be beside or in place of what is typed
        self.caption = label(prefix or accessible or placeholder, "su-cap", visible=False)
        self.text.set_vexpand(True)
        self.append(box(self.caption, self.text, vertical=True))
        self.trail = icon(trail, 16 if trail == "check" else 13, "su-ok" if trail == "check" else "su-pen") if trail else None
        if self.trail is not None:
            self.trail.set_visible(trail != "check")
            self.append(self.trail)
        self._quiet = False
        # Leaving a field leaves no selection drawn in it.
        leave = Gtk.EventControllerFocus()
        leave.connect("leave", lambda _c: self.text.select_region(self.text.get_position(), self.text.get_position()))
        self.text.add_controller(leave)
        if on_changed is not None:
            self.text.connect("changed", lambda t: None if self._quiet else on_changed(t.get_text()))
        if on_activate is not None:
            self.text.connect("activate", lambda _t: on_activate())

    @property
    def value(self) -> str:
        return self.text.get_text()

    def set_value(self, value: str) -> None:
        """Set without telling on_changed (the username following the name)."""
        if value != self.text.get_text():
            self._quiet = True
            position = len(value)
            self.text.set_text(value)
            self.text.set_position(position)
            self._quiet = False

    def set_mark(self, good: bool = False, bad: bool = False) -> None:
        (self.add_css_class if bad else self.remove_css_class)("su-bad")
        if self.trail is not None and self.trail.has_css_class("su-ok"):
            self.trail.set_visible(good)

    def suit(self, room: Room) -> None:
        capped = room.large and room.width < self.hint_room and bool(self.caption.get_label())
        self.caption.set_visible(capped)
        (self.add_css_class if capped else self.remove_css_class)("su-capped")
        if self.prefix is not None:
            self.prefix.set_visible(not capped)
        else:
            self.text.set_placeholder_text("" if capped else self.placeholder)

    def do_grab_focus(self) -> bool:
        return self.text.grab_focus_without_selecting()


class ChoiceList(Gtk.Box):
    """A recessed list of rows; the chosen one is a raised chip with a tick (su-list, su-li)."""

    __gtype_name__ = "LumaSetupChoiceList"

    def __init__(self, label_text: str, *, max_height: int = 0, name: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("su-list")
        self.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
        if name:
            self.set_name(name)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.rows.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
        if max_height:
            self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                             max_content_height=max_height - 8, child=self.rows)
            self.append(self.scroll)
        else:
            self.scroll = None
            self.append(self.rows)
        self.buttons: dict[str, Gtk.Button] = {}

    def add(self, key: str, text: str, *, lead: str = "", sub: str = "", chosen: bool = False,
            on_pick: Callable[[str], None] | None = None) -> Gtk.Button:
        inner = box(spacing=10)
        words = box(spacing=9, hexpand=True)
        if lead:
            words.append(icon(lead, 16, "su-lead"))
        words.append(label(text, ellipsize=Pango.EllipsizeMode.END))
        if sub:
            sub_label = label(sub, "su-sub", xalign=1.0, hexpand=True)
            words.append(sub_label)
            stack(words, 300)
        inner.append(words)
        inner.append(icon("check", 16, "su-tick"))
        row = Gtk.Button(child=inner)
        row.fkey = f"li:{self.get_name()}:{key}"   # the same row after a redraw keeps the focus
        row.add_css_class("su-li")
        row.update_property([Gtk.AccessibleProperty.LABEL], [text])
        if chosen:
            row.add_css_class("su-on")
        if on_pick is not None:
            row.connect("clicked", lambda _b: on_pick(key))
        self.rows.append(row)
        self.buttons[key] = row
        return row

    def divider(self) -> None:
        """A hairline between the rows for where the person lives and the rest."""
        line = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        line.add_css_class("su-div")
        self.rows.append(line)

    def choose(self, key: str) -> None:
        for name, row in self.buttons.items():
            (row.add_css_class if name == key else row.remove_css_class)("su-on")

    def clear(self) -> None:
        while (child := self.rows.get_first_child()) is not None:
            self.rows.remove(child)
        self.buttons.clear()

    def reveal(self, key: str) -> None:
        """Scroll the chosen row into view (the list opens at the language already picked)."""
        row = self.buttons.get(key)
        if row is None or self.scroll is None:
            return

        def scroll() -> bool:
            ok, bounds = row.compute_bounds(self.rows)
            if ok:
                adjustment = self.scroll.get_vadjustment()
                top = bounds.get_y() - (adjustment.get_page_size() - bounds.get_height()) / 2
                adjustment.set_value(max(0, top))
            return False
        GLib.idle_add(scroll)


class Turn(Gtk.Widget):
    """A spinner whose turn is known (process-working, one turn a second in twelve steps).

    Held, it is drawn at its first angle: the setup holds the step still for the
    frame it hands to the first session, which draws it held and turns it on from
    there, so the hand-over frame is the same in both and the step keeps moving.
    """

    __gtype_name__ = "LumaSetupTurn"

    def __init__(self, size: int = 16) -> None:
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.set_size_request(size, size)
        self.add_css_class("su-spin")
        self.angle = 0.0
        self._tick = 0
        self._start = 0
        self._size = size
        self._icon = None

    def turn(self) -> None:
        if not self._tick:
            self._start = 0
            self._tick = self.add_tick_callback(self._step)

    def hold(self) -> None:
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0
        self.angle = 0.0
        self.queue_draw()

    def _step(self, _widget, clock) -> bool:
        now = clock.get_frame_time()
        if not self._start:
            self._start = now
        # Twelve steps a turn, one turn a second: a 4K sheet is redrawn twelve times a
        # second, not sixty, while the first session starts beside it.
        angle = float(int((now - self._start) * 12 / 1_000_000) % 12 * 30)
        if angle != self.angle:
            self.angle = angle
            self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_snapshot(self, snapshot) -> None:
        if self._icon is None:
            theme = Gtk.IconTheme.get_for_display(self.get_display())
            self._icon = theme.lookup_icon("process-working-symbolic", None, self._size, 1,
                                           Gtk.TextDirection.NONE, 0)
        width, height = self.get_width(), self.get_height()
        snapshot.save()
        snapshot.translate(Graphene.Point().init(width / 2, height / 2))
        snapshot.rotate(self.angle)
        snapshot.translate(Graphene.Point().init(-width / 2, -height / 2))
        self._icon.snapshot_symbolic(snapshot, width, height, [self.get_color()])
        snapshot.restore()


@functools.lru_cache(maxsize=2)
def _qr_texture(text: str) -> Gdk.Texture | None:
    from .connect import qr_modules
    rows = qr_modules(text)
    if not rows:
        return None
    unit, quiet = 8, 4                       # pixels a module; the quiet zone, in modules
    size = (len(rows) + 2 * quiet) * unit
    data = bytearray(b"\xff" * size * size)
    for y, row in enumerate(rows):
        for x, dark in enumerate(row):
            if dark:
                for dy in range(unit):
                    start = ((y + quiet) * unit + dy) * size + (x + quiet) * unit
                    data[start:start + unit] = b"\x00" * unit
    return Gdk.MemoryTexture.new(size, size, Gdk.MemoryFormat.G8, GLib.Bytes.new(bytes(data)), size)


def qr_picture(text: str, accessible: str) -> Gtk.Widget | None:
    """A QR code of text, black on white with its quiet zone (su-qr), or None without libqrencode."""
    texture = _qr_texture(text) if text else None
    if texture is None:
        return None
    picture = Gtk.Picture.new_for_paintable(texture)
    picture.set_can_shrink(True)
    picture.set_size_request(168, 168)
    picture.set_halign(Gtk.Align.CENTER)
    picture.add_css_class("su-qr")
    picture.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
    return picture


class Settle(Gtk.Widget):
    """Its child comes to rest: it fades in and rises the last few pixels, once, as it is first shown.

    Drawn only (the layout never moves). With animations off it is simply there.
    """

    __gtype_name__ = "LumaSetupSettle"

    def __init__(self, child: Gtk.Widget, delay: int = 0, rise: int = 14) -> None:
        super().__init__(layout_manager=Gtk.BinLayout())
        child.set_parent(self)
        self.child = child
        self.rise = rise
        self.value = 1.0
        if not self.get_settings().get_property("gtk-enable-animations"):
            return
        self.value = 0.0
        self._delay = delay
        self._mapped = self.connect("map", self._begin)

    def do_dispose(self) -> None:
        if self.child is not None:
            self.child.unparent()
            self.child = None
        Gtk.Widget.do_dispose(self)

    def _begin(self, _widget) -> None:
        self.disconnect(self._mapped)
        self.animation = Adw.TimedAnimation.new(self, 0.0, 1.0, 620, Adw.CallbackAnimationTarget.new(self._to))
        self.animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        GLib.timeout_add(self._delay, lambda: (self.animation.play(), False)[1])

    def _to(self, value: float) -> None:
        self.value = value
        self.queue_draw()

    def do_snapshot(self, snapshot) -> None:
        if self.child is None:
            return
        if self.value >= 1.0:
            self.snapshot_child(self.child, snapshot)
            return
        snapshot.push_opacity(self.value)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(0, (1.0 - self.value) * self.rise))
        self.snapshot_child(self.child, snapshot)
        snapshot.restore()
        snapshot.pop()


# -- the last page ------------------------------------------------------------------
def done_words(first: str) -> tuple[str, str]:
    """The last page's title and line, with their first name where there is one."""
    return (_("You’re all set, {name}.").format(name=first) if first else _("You’re all set.")), _("Welcome to Luma.")


def community_words(kind: str) -> tuple[str, str]:
    """The invitation's heading and text, for a "desktop", "phone", "tablet" or "tv"."""
    text = {
        "desktop": _("Scan this with your phone. Ask a question, see what’s coming next, or show us your desktop."),
        "phone": _("Ask a question, see what’s coming next, or show us your home screen."),
        "tablet": _("Scan this with your phone. Ask a question, see what’s coming next, or show us your home screen."),
        "tv": _("Scan this with your phone. Ask a question, see what’s coming next, or show us your setup."),
    }[kind]
    return _("Come hang out on Discord"), text


def community_address() -> str:
    """The address as people read and type it."""
    return COMMUNITY.partition("://")[2]


def community_code(size: int) -> Gtk.Widget | None:
    """The code for a phone's camera, size pixels square, or None without libqrencode."""
    code = qr_picture(COMMUNITY, _("QR code for {address}").format(address=community_address()))
    if code is None:
        return None
    code.set_size_request(size, size)
    return Adw.Clamp(child=code, maximum_size=size, tightening_threshold=size, unit=Adw.LengthUnit.PX,
                     valign=Gtk.Align.CENTER)


#: Discord's symbol, unaltered, in a 24-unit square (it fills 0 2.85 24 18.3). It is a trademark of
#: Discord Inc., used here only to point to Discord: one colour, never over the code, no effects.
DISCORD = (
    "M20.317 4.3698a19.7913 19.7913 0 00-4.8851-1.5152.0741.0741 0 00-.0785.0371c-.211.3753-.4447.8648-.6"
    "083 1.2495-1.8447-.2762-3.68-.2762-5.4868 0-.1636-.3933-.4058-.8742-.6177-1.2495a.077.077 0 00-.0785"
    "-.037 19.7363 19.7363 0 00-4.8852 1.515.0699.0699 0 00-.0321.0277C.5334 9.0458-.319 13.5799.0992 18."
    "0578a.0824.0824 0 00.0312.0561c2.0528 1.5076 4.0413 2.4228 5.9929 3.0294a.0777.0777 0 00.0842-.0276c"
    ".4616-.6304.8731-1.2952 1.226-1.9942a.076.076 0 00-.0416-.1057c-.6528-.2476-1.2743-.5495-1.8722-.892"
    "3a.077.077 0 01-.0076-.1277c.1258-.0943.2517-.1923.3718-.2914a.0743.0743 0 01.0776-.0105c3.9278 1.79"
    "33 8.18 1.7933 12.0614 0a.0739.0739 0 01.0785.0095c.1202.099.246.1981.3728.2924a.077.077 0 01-.0066."
    "1276 12.2986 12.2986 0 01-1.873.8914.0766.0766 0 00-.0407.1067c.3604.698.7719 1.3628 1.225 1.9932a.0"
    "76.076 0 00.0842.0286c1.961-.6067 3.9495-1.5219 6.0023-3.0294a.077.077 0 00.0313-.0552c.5004-5.177-."
    "8382-9.6739-3.5485-13.6604a.061.061 0 00-.0312-.0286zM8.02 15.3312c-1.1825 0-2.1569-1.0857-2.1569-2."
    "419 0-1.3332.9555-2.4189 2.157-2.4189 1.2108 0 2.1757 1.0952 2.1568 2.419 0 1.3332-.9555 2.4189-2.15"
    "69 2.4189zm7.9748 0c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9554-2.4189 2.1569-2.4189 1.2108 0"
    " 2.1757 1.0952 2.1568 2.419 0 1.3332-.946 2.4189-2.1568 2.4189Z")


class DiscordMark(Gtk.Widget):
    """Discord's symbol, size pixels wide, in the text colour; the heading beside it says the name."""

    __gtype_name__ = "LumaSetupDiscordMark"

    def __init__(self, size: int) -> None:
        super().__init__(accessible_role=Gtk.AccessibleRole.PRESENTATION, valign=Gtk.Align.CENTER)
        self.size = size
        self.path = Gsk.Path.parse(DISCORD)
        self.add_css_class("su-mark")

    def do_measure(self, orientation, _for_size):
        size = self.size if orientation == Gtk.Orientation.HORIZONTAL else round(self.size * 18.3 / 24)
        return size, size, -1, -1

    def do_snapshot(self, snapshot) -> None:
        unit = self.size / 24
        snapshot.save()
        snapshot.translate(Graphene.Point().init((self.get_width() - self.size) / 2,
                                                 self.get_height() / 2 - 12 * unit))
        snapshot.scale(unit, unit)
        snapshot.append_fill(self.path, Gsk.FillRule.WINDING, self.get_color())
        snapshot.restore()


def community_card(phone: bool, on_open: Callable[[], None]) -> Gtk.Widget:
    """The last page's one card, in Discord's colour: its logo, the invitation and the code to scan
    with a phone; on a phone, the button that opens it instead of the code."""
    tablet = not phone and on_tablet()
    heading, text = community_words("phone" if phone else "tablet" if tablet else "desktop")
    align = {"xalign": 0.5, "justify": Gtk.Justification.CENTER} if phone else {"xalign": 0.0}
    words = box(label(heading, "su-jt", wrap=True, **align), label(text, "su-jl", wrap=True, **align),
                vertical=True, valign=Gtk.Align.CENTER, hexpand=True)
    address = label(community_address(), "su-ja", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True, **align)
    if phone:
        words.append(button(_("Open Discord"), "su-out", on_click=on_open))
        words.append(address)
        return box(DiscordMark(88), words, vertical=True, spacing=20, css=("su-join",))
    words.append(address)
    if tablet:
        words.append(button(_("Open it on this tablet"), "su-out", on_click=on_open, halign=Gtk.Align.START))
    # Too narrow for all three (a small screen at 200 %, larger text): the logo and the words, then the
    # code under them. The words keep room for 15 letters of the heading, whatever its size.
    words.get_first_child().set_width_chars(15)
    card = Adw.WrapBox(child_spacing=26, line_spacing=20, wrap_policy=Adw.WrapPolicy.MINIMUM)
    card.append(DiscordMark(96))
    card.append(words)
    code = community_code(185)   # five pixels a module: sharp at every whole scale
    if code is not None:
        card.append(code)
    card.set_justify(Adw.JustifyMode.FILL)
    card.set_justify_last_line(True)
    card.add_css_class("su-join")
    return card


def light_dot(title: Gtk.Label, light: bool) -> None:
    """The title's full stop takes the colour of the one in Luma's name, last of all as the page settles."""
    text = title.get_text()
    if not text.endswith("."):
        return   # a language that ends its sentences another way
    ink, accent = ((20, 22, 26) if light else (242, 243, 245)), (232, 103, 58)
    end = len(text.encode())

    def paint(value: float) -> None:
        colour = Pango.attr_foreground_new(*(round((a + (b - a) * value) * 257) for a, b in zip(ink, accent)))
        colour.start_index, colour.end_index = end - 1, end
        attributes = Pango.AttrList()
        attributes.insert(colour)
        title.set_attributes(attributes)
    if not title.get_settings().get_property("gtk-enable-animations"):
        paint(1.0)
        return
    paint(0.0)
    animation = Adw.TimedAnimation.new(title, 0.0, 1.0, 450, Adw.CallbackAnimationTarget.new(paint))

    def begin(_title) -> None:
        title.disconnect(handler)
        GLib.timeout_add(650, lambda: (animation.play(), False)[1])
    handler = title.connect("map", begin)


def describe_done(key: Gtk.Widget, first: str, kind: str = "desktop") -> None:
    """The key has the focus as the last page opens: a screen reader says the page with it."""
    key.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                        [" ".join((*done_words(first), *community_words(kind), community_address()))])


def avatar(initial: str, size: str, face: str = "") -> Gtk.Widget:
    """Their initial on the accent, or a picture: su-av."""
    if face:
        picture = Gtk.Picture.new_for_filename(face)
        picture.set_content_fit(Gtk.ContentFit.COVER)
        frame = Gtk.Frame(child=picture)
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        widget = frame
        widget.add_css_class("su-photo")
    else:
        widget = Gtk.Label(label=initial) if initial else icon("user", 36 if size == "su-big" else 20)
    holder = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN)
    holder.add_css_class("su-av")
    holder.add_css_class(size)
    if face:
        holder.add_css_class("su-photo")
    widget.set_hexpand(True)
    widget.set_halign(Gtk.Align.FILL if face else Gtk.Align.CENTER)
    widget.set_valign(Gtk.Align.FILL if face else Gtk.Align.CENTER)
    holder.append(widget)
    return holder


def _logo(light: bool) -> Gtk.Widget:
    """The Luma mark (luma-logos' wordmark), or the word itself where the logos are not installed."""
    name = "luma-logo-text" if light else "luma-logo-text-dark"
    if Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon(name):
        logo = Gtk.Image(icon_name=name, pixel_size=38)
        logo.set_size_request(38, 12)
    else:
        logo = Gtk.Label(use_markup=True, label="luma<span foreground=\"#e8673a\">.</span>")
        logo.add_css_class("su-wordmark")
    logo.update_property([Gtk.AccessibleProperty.LABEL], ["Luma"])
    logo.add_css_class("su-logo")
    return logo


def load_style(display: Gdk.Display | None = None) -> None:
    display = display or Gdk.Display.get_default()
    provider = Gtk.CssProvider()
    provider.load_from_path(str(Path(__file__).with_name("setup.css")))
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)


def prefers_light() -> bool:
    forced = os.environ.get("LUMA_SETUP_THEME", "")
    if forced:
        return forced == "light"
    source = Gio.SettingsSchemaSource.get_default()
    if source is not None and source.lookup("org.gnome.desktop.interface", True) is not None:
        return Gio.Settings.new("org.gnome.desktop.interface").get_string("color-scheme") == "prefer-light"
    return False


# The softened room: one definition for the setup's sheet and for the first session's
# cover (luma-setup --cover, gnome-shell 0321), so the two are the same picture.
SOFTEN = {"read": 640, "width": 160, "radius": 4, "passes": 3, "saturation": {"dark": 1.15, "light": 1.05}}


def wallpaper_for(light: bool) -> str | None:
    """The picture the room is made from: LUMA_SETUP_WALLPAPER(_LIGHT), else the session's wallpaper."""
    return (os.environ.get("LUMA_SETUP_WALLPAPER_LIGHT" if light else "LUMA_SETUP_WALLPAPER")
            or _wallpaper_path(light))


@functools.lru_cache(maxsize=4)
def softened_wallpaper(light: bool, path: str | None = None) -> Gdk.Texture | None:
    """The wallpaper as it is behind the sheet: blurred once, small, then drawn full screen.

    A 4K picture blurred every frame is too much for a Pi; one small copy,
    blurred once here (three box passes, close to a gaussian) and scaled up
    smoothly, is the same softness for nothing. Pure integer work on the same
    file gives the same texture in any session (SOFTEN is the whole recipe).
    """
    path = path or wallpaper_for(light)
    if not path:
        return None
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, SOFTEN["read"], -1, True)
    except GLib.Error as error:
        log.info("no wallpaper: %s", error.message)
        return None
    width = SOFTEN["width"]
    height = max(1, (width * pixbuf.get_height() + pixbuf.get_width() // 2) // pixbuf.get_width())
    small = pixbuf.scale_simple(width, height, GdkPixbuf.InterpType.HYPER)
    saturated = small.copy()
    small.saturate_and_pixelate(saturated, SOFTEN["saturation"]["light" if light else "dark"], False)
    blurred = _blur(saturated, radius=SOFTEN["radius"], passes=SOFTEN["passes"])
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(blurred), width * 3)


def _blur(pixbuf: GdkPixbuf.Pixbuf, radius: int, passes: int) -> bytes:
    """A separable box blur, `passes` times, over a small RGB picture; edges clamp."""
    width, height, stride = pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_rowstride()
    channels = pixbuf.get_n_channels()
    data = pixbuf.get_pixels()
    planes = [[[data[y * stride + x * channels + c] for x in range(width)] for y in range(height)] for c in range(3)]

    def run(line: list, n: int) -> list:
        span = 2 * radius + 1
        total = sum(line[min(max(i, 0), n - 1)] for i in range(-radius, radius + 1))
        out = [0.0] * n
        for i in range(n):
            out[i] = total / span
            total += line[min(i + radius + 1, n - 1)] - line[max(i - radius, 0)]
        return out

    for plane in planes:
        for _pass in range(passes):
            for y in range(height):
                plane[y] = run(plane[y], width)
            for x in range(width):
                column = run([plane[y][x] for y in range(height)], height)
                for y in range(height):
                    plane[y][x] = column[y]
    out = bytearray(width * height * 3)
    for y in range(height):
        for x in range(width):
            base = (y * width + x) * 3
            for c in range(3):
                out[base + c] = max(0, min(255, int(planes[c][y][x] + 0.5)))
    return bytes(out)


def _wallpaper_path(light: bool) -> str | None:
    source = Gio.SettingsSchemaSource.get_default()
    if source is not None and source.lookup("org.gnome.desktop.background", True) is not None:
        settings = Gio.Settings.new("org.gnome.desktop.background")
        uri = settings.get_string("picture-uri" if light else "picture-uri-dark") or settings.get_string("picture-uri")
        try:
            path = GLib.filename_from_uri(uri)[0] if uri else None
        except GLib.Error:
            path = None
        if path and os.path.exists(path):
            return path
    fallback = WALLPAPERS / ("meadow.png" if light else "prism.png")
    return str(fallback) if fallback.exists() else None


class ScaleBin(Gtk.Widget):
    """Draws its child larger on a big screen at scale 1 (a 4K TV's login screen), from the first frame.

    The child is laid out at the window size divided by the factor and drawn
    through a scale transform, which GTK also applies to input. The factor
    keeps the layout near 1600 x 1000 logical pixels; at a normal size it is 1.
    """

    __gtype_name__ = "LumaSetupScaleBin"

    def __init__(self, child: Gtk.Widget) -> None:
        super().__init__(hexpand=True, vexpand=True)
        self.child = child
        child.set_parent(self)
        self.factor = 1.0
        self.size = (0, 0)
        self.on_resize = None

    @staticmethod
    def factor_for(width: int, height: int) -> float:
        forced = os.environ.get("LUMA_SETUP_SCALE", "")
        if forced:
            return max(1.0, float(forced))
        raw = min(width / 1600, height / 1000)
        return max(1.0, int(raw * 4) / 4)

    def do_dispose(self) -> None:
        if self.child is not None:
            self.child.unparent()
            self.child = None
        Gtk.Widget.do_dispose(self)

    def do_measure(self, orientation, for_size):
        return 0, 0, -1, -1

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        self.factor = self.factor_for(width, height)
        if (width, height) != self.size:
            self.size = (width, height)
            if self.on_resize is not None:
                GLib.idle_add(lambda: (self.on_resize(), False)[1])
        transform = Gsk.Transform.new().scale(self.factor, self.factor)
        self.child.allocate(round(width / self.factor), round(height / self.factor), -1, transform)


def snapshot(window: Gtk.Window, name: str) -> None:
    """LUMA_SETUP_SNAPSHOTS=<dir>: a PNG of the window as each page settles (device test runs only)."""
    folder = os.environ.get("LUMA_SETUP_SNAPSHOTS", "")
    if not folder:
        return

    def save() -> bool:
        width, height = window.get_width(), window.get_height()
        renderer = window.get_renderer()
        if not width or not height or renderer is None:
            return False
        paintable = Gtk.WidgetPaintable.new(window)
        snap = Gtk.Snapshot()
        paintable.snapshot(snap, width, height)
        node = snap.to_node()
        if node is not None:
            os.makedirs(folder, exist_ok=True)
            renderer.render_texture(node, None).save_to_png(os.path.join(folder, f"{name}.png"))
        return False
    GLib.timeout_add(1200, save)


# -- the window -------------------------------------------------------------------
class StepGate:
    """One press, one step. A page takes Continue, Back or Skip only once it has been on
    screen for SETTLE: the second click of a double click lands on the next page's key,
    which can sit where the last one was, and a press queued while a page was built
    belongs to the page it was meant for. Either would skip a page unseen. SETTLE is the
    double-click time (at least 400 ms): a second click inside it is part of the first."""

    NO_FRAME_US = 1_000_000   # a window that draws no frame (unmapped) opens after this

    def __init__(self, widget: Gtk.Widget) -> None:
        self.widget = widget
        self.drawn = 0
        self.seen = 0

    def shown(self) -> None:
        """A new page: closed until its first frame is on screen, then for SETTLE."""
        stamp = self.drawn = GLib.get_monotonic_time()
        self.seen = 0

        def painted() -> None:
            if self.drawn == stamp:
                self.seen = GLib.get_monotonic_time()
        after_frames(self.widget, 1, painted)

    @staticmethod
    def settle_us() -> int:
        settings = Gtk.Settings.get_default()
        clicks = settings.get_property("gtk-double-click-time") if settings is not None else 0
        return max(400, clicks or 0) * 1000

    def open(self) -> bool:
        now = GLib.get_monotonic_time()
        if self.seen:
            return now - self.seen >= self.settle_us()
        return now - self.drawn >= self.NO_FRAME_US


# A held key repeats (the compositor sends repeats as presses); only a new press acts.
REPEAT_GUARDED = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter, Gdk.KEY_space, Gdk.KEY_KP_Space)


class SetupWindow(TextSize, Gtk.ApplicationWindow):
    """The room and the sheet (desktop and phone); sheet_tv.SetupTV is the TV's."""

    __gtype_name__ = "LumaSetupWindow"

    def __init__(self, application: Gtk.Application, setup: Setup, form: Posture,
                 on_signed_in: Callable[[], None] | None = None, *, frame: dict | None = None) -> None:
        super().__init__(application=application, title=_(HEAD), decorated=False)
        self.add_css_class("su-window")
        self.setup = setup
        self.form = form
        self.phone = form == Posture.PHONE
        # frame: the last frame of a finished setup, drawn again (luma-setup --cover)
        self.frame = frame
        self.light = bool(frame["light"]) if frame else prefers_light()
        self.wallpaper = (frame.get("wallpaper") or None) if frame else wallpaper_for(self.light)
        self._on_signed_in = on_signed_in
        if frame is None:
            self.network = system.Network(self._network_changed)
            if not setup.network:
                setup.network = "wired" if self.network.wired() else self.network.connected_name()
            self.pages = setup.pages(wired=self.network.wired(), wifi=self.network.has_wifi())
            # One sheet for everything: the desk, Luma Connect and apps follow in this
            # session, and the person is signed in once, at the very end.
            from . import welcome as later
            self.later_mod = later
            self.groups = later.collections()
            self.pages += later.page_names(self.phone, self.groups)
            self.tiling = later.tiling_on()
            self.connect_flow = ConnectFlow(self._connect_changed)
        else:
            self.network = None
            self.pages = ["hello"]
        self.later = 0
        self.dash = "luma"
        self.chosen: set[str] = set()
        self.community = False   # Open Discord was pressed
        self.index = 0
        self.open_network = ""
        self.joining = ""
        self.join_problem = ""
        self.zone_open = False
        self.zone_query = ""
        self.faces_open = False
        self._zone_asked = False
        self._finishing = False
        self.page_parts: dict[str, Gtk.Widget] = {}
        self._gate = StepGate(self)
        self._down: dict[int, int] = {}   # REPEAT_GUARDED keys held: keyval -> last press (µs)

        root = Gtk.Overlay()
        root.add_css_class("su")
        root.set_name("su")
        if self.light:
            root.add_css_class("su-light")
        if self.phone:
            root.add_css_class("su-ph")
        self.root = root
        cover = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.COVER, hexpand=True, vexpand=True)
        texture = softened_wallpaper(self.light, self.wallpaper)
        if texture is not None:
            cover.set_paintable(texture)
        cover.set_name("su-cover")
        root.set_child(cover)
        dim = Gtk.Box(hexpand=True, vexpand=True, can_target=False)
        dim.add_css_class("su-cover-dim")
        root.add_overlay(dim)
        scrim = Gtk.Box(hexpand=True, vexpand=True)
        scrim.add_css_class("su-scrim")
        root.add_overlay(scrim)

        self.sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, overflow=Gtk.Overflow.HIDDEN)
        self.sheet.add_css_class("su-sheet")
        self.sheet.set_name("su-sheet")
        if self.phone:
            self.sheet.set_halign(Gtk.Align.FILL)
            self.sheet.set_valign(Gtk.Align.END)
            grab = Gtk.Box(halign=Gtk.Align.CENTER)
            grab.add_css_class("su-grab")
            self.sheet.append(grab)
        else:
            self.sheet.set_halign(Gtk.Align.CENTER)
            self.sheet.set_valign(Gtk.Align.CENTER)
            self.sheet.set_size_request(720, -1)
        self.sheet.append(self._head())
        self.body = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        self.body.set_name("su-body")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=220,
                               vhomogeneous=False, interpolate_size=True)
        self.body.set_child(self.stack)
        self.sheet.append(self.body)
        self.foot = Gtk.Box(spacing=8)
        self.foot.add_css_class("su-foot")
        self.foot.set_name("su-foot")
        self.sheet.append(self.foot)
        root.add_overlay(self.sheet)
        self.scaler = ScaleBin(root)
        self.scaler.on_resize = self._fit
        self.set_child(self.scaler)

        self.connect("notify::focus-widget", lambda *_a: trace("focus", self.page if self.pages else "-",
                                                               describe(self.get_focus())))
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        keys.connect("key-released", self._key_released)
        self.add_controller(keys)
        self.connect("notify::default-height", lambda *_a: self._fit())
        self._page_size = 0.0
        self.body.get_vadjustment().connect("changed", self._body_resized)
        self.follow_text_size()
        # Each page has its own footer: fit again once the new page's is in place.
        self.stack.connect("notify::visible-child", lambda *_a: GLib.idle_add(lambda: (self._fit(), False)[1]))
        self.connect("realize", lambda *_a: GLib.idle_add(lambda: (self._fit(), False)[1]))
        if frame is not None:
            self._finishing = True
            self._dots()
            self._foot()
            self._finished_pane(frame["first"], frame.get("face", ""), frame["rows"], frame.get("marks") or {})
            return
        self.draw()
        if os.environ.get("LUMA_SETUP_SNAPSHOTS"):
            import signal
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: (self._snap("-now"), True)[1])

    # -- head ----------------------------------------------------------------------
    def _head(self) -> Gtk.Widget:
        head = Gtk.Box(spacing=10)
        head.add_css_class("su-head")
        head.set_name("su-head")
        logo = needs(_logo(self.light), 280)   # the words beside it say Luma too
        sep = needs(Gtk.Box(valign=Gtk.Align.CENTER), 280)
        sep.add_css_class("su-sep")
        self.head_label = label(_(HEAD), "su-hl")
        spacer = Gtk.Box(hexpand=True)
        self.a11y = Gtk.MenuButton(child=icon("accessibility", 16), valign=Gtk.Align.CENTER,
                                   tooltip_text=_("Accessibility"))
        self.a11y.add_css_class("su-a11y")
        self.a11y.update_property([Gtk.AccessibleProperty.LABEL], [_("Accessibility")])
        self.a11y.set_popover(self._a11y_popover())
        self.dots = Gtk.Box(spacing=5, valign=Gtk.Align.CENTER)
        self.dots.add_css_class("su-dots")
        self.dots.set_name("su-dots")
        for part in (logo, sep, self.head_label, spacer, self.a11y, self.dots):
            head.append(part)
        return head

    def _a11y_popover(self) -> Gtk.Popover:
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for key, text in (("screen-reader", _("Screen reader")), ("large-text", _("Larger text")), ("zoom", _("Zoom"))):
            switch = Gtk.Switch(active=system.accessibility(key), valign=Gtk.Align.CENTER)
            switch.update_property([Gtk.AccessibleProperty.LABEL], [text])

            def toggled(widget, _param, name=key) -> None:
                system.set_accessibility(name, widget.get_active())
                self.setup.accessibility[name] = widget.get_active()
            switch.connect("notify::active", toggled)
            rows.append(box(label(text, hexpand=True), switch, spacing=16, css=("su-row",)))
        popover = Gtk.Popover(child=rows)
        popover.add_css_class("su-pop")
        return popover

    def _dots(self) -> None:
        while (child := self.dots.get_first_child()) is not None:
            self.dots.remove(child)
        if self._finishing:
            return
        for i in range(len(self.pages) + self.later):
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("su-dot")
            if i == self.index:
                dot.add_css_class("su-on")
            elif i < self.index:
                dot.add_css_class("su-past")
            self.dots.append(dot)
        self.dots.update_property([Gtk.AccessibleProperty.LABEL],
                                  [_("Step {number} of {count}").format(number=self.index + 1, count=len(self.pages) + self.later)])

    # -- size (textsize.TextSize._fit) ---------------------------------------------------
    def _body_resized(self, adjustment: Gtk.Adjustment) -> None:
        """The body got taller or shorter (keyboard up, window resized): GTK scrolls only on a focus
        change, so the focused field could be left outside the visible part."""
        if adjustment.get_page_size() != self._page_size:
            self._page_size = adjustment.get_page_size()
            GLib.idle_add(lambda: (self._reveal_focus(), False)[1])

    def _reveal_focus(self) -> None:
        focus = self.get_focus()
        if focus is None or not focus.is_ancestor(self.stack):
            return
        ok, bounds = focus.compute_bounds(self.stack)
        if not ok:
            return
        adjustment = self.body.get_vadjustment()
        # 12 clear of the edges, less where the page is hardly taller than the field: with more than
        # fits, each edge undid the other and the field stayed cut off.
        clear = max(0, min(12, (adjustment.get_page_size() - bounds.get_height()) / 2))
        top, bottom = bounds.get_y() - clear, bounds.get_y() + bounds.get_height() + clear
        if top < adjustment.get_value():
            adjustment.set_value(top)
        elif bottom > adjustment.get_value() + adjustment.get_page_size():
            adjustment.set_value(bottom - adjustment.get_page_size())

    # -- pages -------------------------------------------------------------------------
    @property
    def page(self) -> str:
        return self.pages[self.index]

    def draw(self, forward: bool = True) -> None:
        self.page_parts = {}
        build = {"hello": self._hello, "wifi": self._wifi, "you": self._you, "device": self._device,
                 "desk": self._desk, "connect": self._connect_page, "apps": self._apps,
                 "done": self._done}[self.page]
        title, lede, body, extra = build()
        pane = self._pane(title, lede, body, extra)
        old = self.stack.get_visible_child()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_child(pane)
        self.suit()
        self.stack.set_visible_child(pane)
        if old is not None:
            GLib.timeout_add(self.stack.get_transition_duration() + 40, lambda: (self._drop(old), False)[1])
        self._dots()
        self.set_focus(None)
        self._build_foot()
        self._gate.shown()
        if self.page == "wifi":
            self.network.start_scanning()
        else:
            self.network.stop_scanning()
        if self.page == "device" and self.setup.online and not self._zone_asked:
            self._ask_zone()
        # The new page's first place, now: a key pressed in the crossfade lands there, never on
        # whatever GTK would pick when the focused button went (Back). Again once laid out.
        self._first_focus()
        GLib.idle_add(lambda: (self._first_focus(only_if_lost=True), False)[1])
        self._snap()

    def _snap(self, suffix: str = "") -> None:
        self._shots = getattr(self, "_shots", 0) + 1
        snapshot(self, f"{self._shots:02d}-{self.page}{suffix}")

    def redraw(self) -> None:
        """The same page again (a choice changed), keeping the scroll and the focus."""
        kept = self._focus_key()
        adjustment = self.body.get_vadjustment()
        value = adjustment.get_value()
        self.page_parts = {}
        build = {"hello": self._hello, "wifi": self._wifi, "you": self._you, "device": self._device,
                 "desk": self._desk, "connect": self._connect_page, "apps": self._apps,
                 "done": self._done}[self.page]
        title, lede, body, extra = build()
        pane = self._pane(title, lede, body, extra)
        old = self.stack.get_visible_child()
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.add_child(pane)
        self.suit()
        self.stack.set_visible_child(pane)
        if old is not None:
            self.stack.remove(old)
        self._build_foot()
        self._restore_focus(kept)
        GLib.idle_add(lambda: (adjustment.set_value(value), False)[1])
        self._snap("-change")

    def _drop(self, child: Gtk.Widget) -> None:
        if child.get_parent() is self.stack and child is not self.stack.get_visible_child():
            self.stack.remove(child)

    def _pane(self, title: str, lede: str, body: Gtk.Widget, extra: str = "") -> Gtk.Widget:
        app_icon = ""
        if extra.startswith("icon:"):
            app_icon, extra = extra[5:], ""
        done = self.page == "done"
        pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pane.add_css_class("su-pane")
        pane.add_css_class(f"su-k-{self.page}")
        pane.add_css_class("su-body")
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        heading.add_css_class("su-hg")
        if extra:
            heading.add_css_class(extra)
        heading.set_name("su-hg")
        if app_icon:
            picture = Gtk.Image(icon_name=app_icon, pixel_size=52 if self.phone else 60)
            picture.add_css_class("su-app")
            heading.append(picture)
        title_label = label(title, "su-title", xalign=0.5, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                            justify=Gtk.Justification.CENTER)
        if done:
            light_dot(title_label, self.light)
        heading.append(title_label)
        heading.append(label(lede, "su-lede", xalign=0.5, wrap=True, justify=Gtk.Justification.CENTER))
        pane.append(Settle(heading, 120) if done else heading)
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.add_css_class("su-main")
        main.append(body)
        pane.append(Settle(main, 300) if done else main)
        self.page_parts["title"] = title_label
        return pane

    def _first_focus(self, only_if_lost: bool = False) -> None:
        """The page's first place: its field, else the key (Return goes on), else its first control."""
        if only_if_lost and self._focus_in(self.stack.get_visible_child()) or only_if_lost and self._focus_in(self.foot):
            return
        target = self.page_parts.get("focus") or getattr(self, "key", None)   # nothing to type: Return goes on
        if target is not None and not target.get_sensitive():
            target = self._first_focusable(self.stack.get_visible_child())
        trace("first-focus", self.page, describe(target), target is not None and target.get_mapped(),
              target is not None and target.get_sensitive())
        if target is None:
            return
        if isinstance(target, Field):
            target.text.grab_focus_without_selecting()
        else:
            target.grab_focus()

    def _focus_in(self, ancestor: Gtk.Widget | None) -> bool:
        focus = self.get_focus()
        return ancestor is not None and focus is not None and (focus is ancestor or focus.is_ancestor(ancestor))

    def _focus_key(self) -> str | None:
        """What has the focus, in words that survive a rebuild: a row's or option's key, a field's name, a button's label."""
        widget = self.get_focus()
        while widget is not None and widget is not self:
            if getattr(widget, "fkey", None):
                return widget.fkey
            if isinstance(widget, (Gtk.Text, Gtk.Button)) and widget.get_name().startswith("su-"):
                return "name:" + widget.get_name()
            if isinstance(widget, Gtk.Button) and widget.get_label():
                return "label:" + widget.get_label()
            widget = widget.get_parent()
        return None

    def _restore_focus(self, kept: str | None) -> None:
        found = self._find_focus(kept) if kept else None
        if found is None:
            self._first_focus()
        elif isinstance(found, Gtk.Text):
            found.grab_focus_without_selecting()
        else:
            found.grab_focus()

    def _find_focus(self, kept: str) -> Gtk.Widget | None:
        kind, _sep, value = kept.partition(":")
        todo = [self.stack.get_visible_child(), self.foot]
        while todo:
            widget = todo.pop()
            if widget is None:
                continue
            if widget.get_sensitive() and (
                    getattr(widget, "fkey", None) == kept
                    or kind == "name" and isinstance(widget, (Gtk.Text, Gtk.Button)) and widget.get_name() == value
                    or kind == "label" and isinstance(widget, Gtk.Button) and widget.get_label() == value):
                return widget
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()
        return None

    @staticmethod
    def _first_focusable(root: Gtk.Widget | None) -> Gtk.Widget | None:
        todo = [root]
        while todo:
            widget = todo.pop(0)
            if widget is None:
                continue
            if widget.get_focusable() and widget.get_sensitive() and widget.get_visible() and \
                    isinstance(widget, (Gtk.Text, Gtk.Button)):
                return widget
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()
        return None

    # Hello -----------------------------------------------------------------------------
    def _hello(self):
        s = self.setup
        languages = ChoiceList(_("Language"), max_height=196 if self.phone else 286, name="su-languages")
        found, native = catalog.ranked_languages(s.timezone)
        for index, lang in enumerate(found):
            if index == native and native:
                languages.divider()
            languages.add(lang.locale, lang.name, chosen=lang.locale == s.locale, on_pick=self._pick_language)
        languages.reveal(s.locale)
        keyboards = ChoiceList(_("Keyboard"), name="su-keyboards")
        found, native = catalog.ranked_keyboards(s.locale, s.timezone)
        for index, kb in enumerate(found):
            if index == native and native:
                keyboards.divider()
            keyboards.add(kb.layout, kb.name, lead="keyboard", chosen=kb.layout == s.layout,
                          on_pick=self._pick_keyboard)
        trial = Field(_("Type here to try it"), name="su-try")
        trial.add_css_class("su-try")
        column = box(label(_("Keyboard"), "su-lab"), keyboards, trial, vertical=True)
        column.set_hexpand(True)
        if self.phone:
            body = box(languages, column, vertical=True, spacing=16)
        else:
            languages.set_valign(Gtk.Align.START)
            column.set_valign(Gtk.Align.START)
            body = stack(box(wide(languages, 334), column, spacing=16))
        body.add_css_class("su-lk")
        self.page_parts.update(languages=languages, keyboards=keyboards,
                               focus=languages.buttons.get(s.locale))
        return catalog.greeting(s.locale), _("Choose your language and keyboard."), body, "su-greet"

    def _pick_language(self, locale: str) -> None:
        self.setup.locale = locale
        i18n.use(locale)
        self.head_label.set_label(_(HEAD))
        self.set_title(_(HEAD))
        self.setup.layout = catalog.keyboards(locale)[0].layout
        system.set_live_layout(self.setup.layout)
        self.redraw()
        button = self.page_parts["languages"].buttons.get(locale)
        if button is not None:
            button.grab_focus()

    def _pick_keyboard(self, layout: str) -> None:
        self.setup.layout = layout
        system.set_live_layout(layout)
        self.page_parts["keyboards"].choose(layout)

    # Get online ------------------------------------------------------------------------
    def _wifi(self):
        nets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, halign=Gtk.Align.CENTER)
        nets.add_css_class("su-nets")
        nets.set_name("su-nets")
        if self.phone:
            nets.set_halign(Gtk.Align.FILL)
        first = None
        for net in self.network.networks():
            row = self._net_row(net.ssid, net.bars, net.secured, net.connected)
            nets.append(row)
            first = first or row
        nets.append(self._other_row())
        note = label(_("You can do this later in Settings. The time zone is set for you once you’re online."),
                     "su-note", xalign=0.5, wrap=True)
        self.page_parts["focus"] = self.page_parts.get("open-field") or (first and first.get_first_child())
        return _("Get online"), _("No cable found. Pick a Wi-Fi network."), \
            box(nets if self.phone else wide(nets, 440), note, vertical=True), ""

    def _net_row(self, ssid: str, bars: int, secured: bool, connected: bool) -> Gtk.Widget:
        is_open = self.open_network == ssid and not connected
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row.add_css_class("su-net")
        if is_open:
            row.add_css_class("su-open")
        if connected:
            row.add_css_class("su-on")
        inner = box(label(ssid, hexpand=True, ellipsize=Pango.EllipsizeMode.END), spacing=10)
        if connected:
            inner.append(label(_("Connected"), "su-con"))
        if secured:
            inner.append(icon("lock", 13, "su-lock"))
        inner.append(self._signal(bars))
        head = Gtk.Button(child=inner)
        head.add_css_class("su-nh")
        head.update_property([Gtk.AccessibleProperty.LABEL],
                             [(_("{network}, secured") if secured else _("{network}, open")).format(network=ssid)
                              + (_(", connected") if connected else "")])
        head.connect("clicked", lambda _b: self._tap_network(ssid, secured, connected))
        row.append(head)
        if is_open:
            join = lambda: self._join(ssid)  # noqa: E731
            field = Field(_("Password for {network}").format(network=ssid), password=True, on_activate=join, name="su-wpw")
            field.set_hexpand(True)
            field.hint_room = 1000   # a network's name can be long
            self.page_parts["wpw"] = field
            self.page_parts["open-field"] = field
            key = self._join_button(join)
            row.append(stack(box(field, key, spacing=8, css=("su-nf",)), 240))
            if self.join_problem:
                row.append(label(self.join_problem, "su-why", wrap=True))
        return row

    def _other_row(self) -> Gtk.Widget:
        is_open = self.open_network == "*"
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row.add_css_class("su-net")
        if is_open:
            row.add_css_class("su-open")
        head = Gtk.Button(child=box(icon("plus", 15), label(_("Other network")), spacing=8, css=("su-other",)))
        head.add_css_class("su-nh")
        head.connect("clicked", lambda _b: self._tap_network("*", True, False))
        row.append(head)
        if is_open:
            join = lambda: self._join("*")  # noqa: E731
            name = Field(_("Network name"), name="su-hid", on_activate=lambda: self.page_parts["hidpw"].grab_focus())
            password = Field(_("Password (leave empty if open)"), password=True, on_activate=join)
            self.page_parts.update(hid=name, hidpw=password, **{"open-field": name})
            column = box(name, password, self._join_button(join), vertical=True, spacing=8, css=("su-nf",))
            row.append(column)
            if self.join_problem:
                row.append(label(self.join_problem, "su-why", wrap=True))
        return row

    def _join_button(self, join: Callable[[], None]) -> Gtk.Button:
        key = Gtk.Button()
        key.add_css_class("su-bt")
        key.add_css_class("su-key")
        if self.joining:
            spinner = Gtk.Spinner(spinning=True)
            spinner.add_css_class("su-spin")
            key.set_child(spinner)
            key.update_property([Gtk.AccessibleProperty.LABEL], [_("Joining")])
        else:
            key.set_label(_("Join"))
            key.connect("clicked", lambda _b: join())
        return key

    @staticmethod
    def _signal(bars: int) -> Gtk.Widget:
        sig = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER)
        sig.add_css_class("su-sig")
        for i, height in enumerate((5, 9, 13)):
            bar = Gtk.Box(valign=Gtk.Align.END)
            bar.set_size_request(3, height)
            bar.add_css_class("su-bar")
            if i < bars:
                bar.add_css_class("su-lit")
            sig.append(bar)
        sig.set_size_request(-1, 13)
        return sig

    def _tap_network(self, ssid: str, secured: bool, connected: bool) -> None:
        if connected or self.joining:
            return
        self.join_problem = ""
        if not secured and ssid != "*":
            self._join(ssid)
            return
        self.open_network = "" if self.open_network == ssid else ssid
        self.redraw()
        GLib.idle_add(lambda: (self._first_focus(), False)[1])

    def _join(self, ssid: str) -> None:
        hidden = ssid == "*"
        if hidden:
            name = self.page_parts["hid"].value.strip()
            password = self.page_parts["hidpw"].value
            if not name:
                self.page_parts["hid"].grab_focus()
                return
        else:
            name = ssid
            field = self.page_parts.get("wpw") if self.open_network == ssid else None
            password = field.value if field is not None else ""
        self.joining = name
        self.join_problem = ""
        self.redraw()

        def done(ok: bool, why: str) -> None:
            self.joining = ""
            if ok:
                self.setup.network = name
                self.open_network = ""
                self._ask_zone()
            else:
                self.join_problem = why
            if self.page == "wifi":
                self.redraw()
        self.network.join(name, password, done, hidden=hidden)

    def _network_changed(self) -> None:
        if self.network.wired():
            self.setup.network = self.setup.network or "wired"
        elif not self.joining:
            self.setup.network = self.network.connected_name()
        if self.page == "wifi" and not self.joining and not self.open_network:
            self.redraw()
        else:
            self._foot()

    # About you -------------------------------------------------------------------------
    def _you(self):
        s = self.setup
        face = Gtk.Button()
        face.add_css_class("su-avb")
        face.update_property([Gtk.AccessibleProperty.LABEL], [_("Choose a photo")])
        face_overlay = Gtk.Overlay(child=avatar(s.first[:1].upper(), "su-big", s.face))
        self.page_parts["face-overlay"] = face_overlay
        cam = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.END)
        cam.add_css_class("su-cam")
        glyph = icon("x" if self.faces_open else "camera", 14)
        glyph.set_hexpand(True)
        cam.append(glyph)
        face_overlay.add_overlay(cam)
        face.set_child(face_overlay)
        face.set_halign(Gtk.Align.CENTER)
        face.connect("clicked", lambda _b: self._toggle_faces())
        face_column = box(face, vertical=True, spacing=10, css=("su-face",), valign=Gtk.Align.START)
        face_column.set_hexpand(False)
        if self.faces_open:
            picker = Gtk.Popover(child=self._faces(), has_arrow=False, position=Gtk.PositionType.BOTTOM,
                                 autohide=True)
            picker.add_css_class("su-faces-pop")
            picker.set_parent(face)
            face.connect("destroy", lambda _w, p=picker: p.unparent())
            picker.connect("closed", lambda _p: self._faces_closed())
            GLib.idle_add(lambda: (picker.popup(), False)[1])
            self.page_parts["picker"] = picker

        name = Field(_("Full name"), value=s.name, purpose=Gtk.InputPurpose.NAME, name="su-name",
                     on_changed=self._typed_name)
        user = Field("sam", value=s.username, prefix=_("Username"), trail="pencil", name="su-uname",
                     on_changed=self._typed_username)
        user.add_css_class("su-un")
        password = Field(_("Password"), value=s.password, password=True, name="su-pw",
                         on_changed=lambda v: self._typed_password("password", v))
        again = Field(_("Password again"), value=s.again, password=True, trail="check", name="su-pw2",
                      on_changed=lambda v: self._typed_password("again", v))
        bars = Gtk.Box(spacing=3, valign=Gtk.Align.CENTER)
        for _i in range(4):
            bar = Gtk.Box()
            bar.add_css_class("su-bar")
            bars.append(bar)
        hint = label("", hexpand=True, wrap=True)
        meter = box(bars, hint, spacing=10, css=("su-str",))
        meter.set_name("su-str")
        form = box(name, user, password, again, meter, vertical=True, spacing=8, css=("su-form",))
        form.set_hexpand(True)
        if self.phone:
            you = box(face_column, form, vertical=True, spacing=24)
        else:
            face_column.set_size_request(112, -1)
            you = box(face_column, form, spacing=24, halign=Gtk.Align.CENTER)
        you.add_css_class("su-you")
        owner = box(icon("key-round", 14), label(_(OWNER), wrap=True, hexpand=self.phone), spacing=8,
                    css=("su-owner",), halign=Gtk.Align.FILL if self.phone else Gtk.Align.CENTER)
        self.page_parts.update(name=name, user=user, password=password, again=again, meter=meter, bars=bars,
                               hint=hint, face=face, focus=name if not s.name else password)
        self._update_you()
        return _("About you"), _("You’ll sign in to this Luma with these."), \
            box(you if self.phone else wide(you, 520), owner, vertical=True), ""

    def _faces(self) -> Gtk.Widget:
        grid = Gtk.FlowBox(max_children_per_line=3, min_children_per_line=3, selection_mode=Gtk.SelectionMode.NONE,
                           column_spacing=6, row_spacing=6, halign=Gtk.Align.CENTER)
        grid.add_css_class("su-faces")
        choices = [""] + [str(p) for p in sorted(FACES.glob("*.jpg"))[:4]] if FACES.is_dir() else [""]
        for face in choices:
            pick = Gtk.Button(child=avatar((self.setup.first[:1] or "A").upper(), "su-small", face))
            pick.update_property([Gtk.AccessibleProperty.LABEL],
                                 [_("Your initial") if not face else Path(face).stem.replace("-", " ")])
            if face == self.setup.face:
                pick.add_css_class("su-on")
            pick.connect("clicked", lambda _b, f=face: self._pick_face(f))
            grid.append(pick)
        return grid

    def _toggle_faces(self) -> None:
        self.faces_open = not self.faces_open
        self.redraw()

    def _faces_closed(self) -> None:
        if self.faces_open:
            self.faces_open = False
            GLib.idle_add(lambda: (self.redraw(), False)[1])

    def _pick_face(self, face: str) -> None:
        self.setup.face = face
        self.faces_open = False
        picker = self.page_parts.get("picker")
        if picker is not None:
            picker.popdown()
        self.redraw()

    def _typed_name(self, value: str) -> None:
        had = self.setup.first[:1].upper()
        self.setup.set_name(value)
        self.page_parts["user"].set_value(self.setup.username)
        initial = self.setup.first[:1].upper()
        overlay = self.page_parts.get("face-overlay")
        if overlay is not None and not self.setup.face and initial != had:
            overlay.set_child(avatar(initial, "su-big"))   # the initial on the photo follows the name
        self._update_you()

    def _typed_username(self, value: str) -> None:
        cleaned = self.setup.set_username(value)
        if cleaned != value:
            self.page_parts["user"].set_value(cleaned)
        self._update_you()

    def _typed_password(self, which: str, value: str) -> None:
        setattr(self.setup, which, value)
        self._update_you()

    def _update_you(self) -> None:
        s, parts = self.setup, self.page_parts
        score, hint = strength(s.password)
        miss = mismatch(s.password, s.again)
        problem = username_problem(s.username, _taken) if s.username else ""
        meter = parts["meter"]
        for i in range(5):
            meter.remove_css_class(f"s{i}")
        meter.add_css_class(f"s{score}")
        bar = parts["bars"].get_first_child()
        i = 0
        while bar is not None:
            (bar.add_css_class if i < score else bar.remove_css_class)("su-lit")
            bar, i = bar.get_next_sibling(), i + 1
        parts["hint"].set_label(problem or (_("The passwords don’t match.") if miss else hint or _("Pick something only you know.")))
        parts["user"].set_mark(bad=bool(problem))
        parts["again"].set_mark(good=bool(s.again) and s.password == s.again, bad=miss)
        # the initial on the photo follows the name
        self._foot()

    # Name this Luma ------------------------------------------------------------------
    def _device(self):
        s = self.setup
        name = Field("Luma", value=s.device_name, name="su-dev", on_changed=self._typed_device,
                     accessible=_("Device name"))
        host = label(f"{_host(s.device_name)}.local", "su-note")
        zone = catalog.zone(s.timezone)
        automatic = s.online and s.timezone_automatic and not self.zone_open
        line = f"{zone.name} · {zone.city}" + (_(" · set automatically") if automatic else "")
        card = stack(box(spacing=12, css=("su-tz",)), 240)
        glyph = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        glyph.add_css_class("su-tzi")
        globe = icon("globe", 16)
        globe.set_hexpand(True)
        glyph.append(globe)
        glyph.set_hexpand(False)
        card.append(glyph)
        card.append(box(label(_("Time zone"), "su-tzt"), label(line, "su-tzs", ellipsize=Pango.EllipsizeMode.END), vertical=True,
                        spacing=1, hexpand=True, valign=Gtk.Align.CENTER))
        picking = self.zone_open or not s.online
        if s.online:
            change = button(_("Done") if self.zone_open else _("Change"), "su-all", on_click=self._toggle_zones,
                            valign=Gtk.Align.CENTER)
            card.append(change)
        column = box(name, host, card, vertical=True, css=("su-narrow",), halign=Gtk.Align.CENTER)
        if self.phone:
            column.set_halign(Gtk.Align.FILL)
        if picking:
            column.append(self._zone_picker())
        self.page_parts.update(dev=name, host=host, focus=name)
        return _("Name this Luma"), _("Your other devices and your network will see it by this name."), \
            column if self.phone else wide(column, 400), ""

    def _zone_picker(self) -> Gtk.Widget:
        search = Field(_("Search for a city"), value=self.zone_query, lead="search", name="su-tzq",
                       on_changed=self._typed_zone)
        search.add_css_class("su-search")
        listing = ChoiceList(_("Time zone"), max_height=196, name="su-zones")
        self.page_parts.update(tzq=search, zones=listing)
        self._fill_zones(listing)
        return box(search, listing, vertical=True, spacing=8, css=("su-tzpick",))

    def _fill_zones(self, listing: ChoiceList) -> None:
        listing.clear()
        found = catalog.search_zones(self.zone_query)
        for z in found:
            listing.add(z.id, z.city, sub=z.name, chosen=z.id == self.setup.timezone, on_pick=self._pick_zone)
        empty = self.page_parts.get("zones-empty")
        if empty is not None and empty.get_parent() is not None:
            empty.get_parent().remove(empty)
        if not found:
            note = label(_("No city by that name."), "su-note", xalign=0.5)
            listing.rows.append(note)
            self.page_parts["zones-empty"] = note
        self.suit()

    def _typed_zone(self, value: str) -> None:
        self.zone_query = value
        self._fill_zones(self.page_parts["zones"])

    def _toggle_zones(self) -> None:
        self.zone_open = not self.zone_open
        self.zone_query = ""
        self.redraw()

    def _pick_zone(self, zone_id: str) -> None:
        self.setup.timezone = zone_id
        self.setup.timezone_automatic = False
        self.zone_open = False
        self.zone_query = ""
        self.redraw()

    def _typed_device(self, value: str) -> None:
        self.setup.set_device(value)
        self.page_parts["host"].set_label(f"{_host(value)}.local")
        self._foot()

    def _ask_zone(self) -> None:
        self._zone_asked = True

        def found(zone: str | None) -> None:
            if zone and not self.zone_open:
                self.setup.timezone = zone
                self.setup.timezone_automatic = True
            elif not zone:
                self.zone_open = True   # online, but nowhere found: pick it, as offline
            if self.page == "device" and not self._finishing:
                self.redraw()
        system.detect_timezone(found)

    # Make it yours -------------------------------------------------------------------
    def _option(self, group: str, key: str, name: str, line: str, on: bool) -> Gtk.Button:
        glyph = Gtk.Box(valign=Gtk.Align.CENTER)
        glyph.add_css_class("su-gl")
        glyph.add_css_class(f"g-{key}")
        for _i in range(3 if key == "luma" else 2 if key in ("stack", "tile") else 1):
            glyph.append(Gtk.Box())
        words = box(label(name, "su-optn"), label(line, "su-optl"), vertical=True, valign=Gtk.Align.CENTER)
        option = Gtk.Button(child=box(glyph, words, spacing=11), hexpand=True)
        option.fkey = f"opt:{group}:{key}"
        option.add_css_class("su-opt")
        if on:
            option.add_css_class("su-on")
        option.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}, {line}"])
        option.connect("clicked", lambda _b: self._choose(group, key))
        return option

    def _choose(self, group: str, key: str) -> None:
        if group == "win":
            self.tiling = key == "tile"
        else:
            self.dash = key
        self.redraw()
        GLib.idle_add(lambda: (self.key.grab_focus(), False)[1])  # chosen; Return goes on

    def _desk(self):
        """A live miniature of their desk; the choices apply as the session starts, before the reveal."""
        preview = self.later_mod.MiniDesktop(self.tiling, self.dash, self.light)
        preview.set_halign(Gtk.Align.CENTER)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        rows.set_margin_top(26)
        for title, group, options in (
                (_("Windows"), "win", (("stack", _("Stacking"), _("Overlap freely"), not self.tiling),
                                    ("tile", _("Tiling"), _("Side by side"), self.tiling))),
                (_("Dash"), "dash", (("luma", "Luma", _("Islands"), self.dash == "luma"),
                                  ("cupertino", _("Cupertino"), _("One dock"), self.dash == "cupertino"),
                                  ("redmond", _("Redmond"), _("Taskbar"), self.dash == "redmond")))):
            seg = Gtk.Box(spacing=3, homogeneous=True, hexpand=True)
            seg.add_css_class("su-seg")
            for key, name, line, on in options:
                seg.append(self._option(group, key, name, line, on))
            heading = whole_words(label(title, "su-rowb"))
            rows.append(stack(box(wide(heading, 76), seg, spacing=12, css=("su-row",))))
        return _("Make it yours."), _("How should Luma feel?"), box(preview, rows, vertical=True), ""

    # Luma Connect ---------------------------------------------------------------------
    def _connect_page(self):
        flow = self.connect_flow
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        card.add_css_class("su-card")
        if flow.done:
            card.append(label(f"@{flow.account}" if flow.account else _("Signed in"), "su-meb", xalign=0.5))
            card.append(label(_("Your Luma Connect account"), "su-mee", xalign=0.5))
        elif flow.code:
            # The main path is the phone's camera: nothing to type. The code is there for
            # another device, large, in a face where O, I and L cannot be taken for 0, 1 and l.
            qr = qr_picture(flow.url, _("QR code to sign in to Luma Connect"))
            if qr is not None:
                card.append(label(_("Scan with your phone's camera"), "su-note", "su-c", xalign=0.5, wrap=True))
                # With larger text the card grows; a code as large as that would only push the words off the page.
                card.append(Picture(qr, 200))
                card.append(label(_("or open {address} and enter").format(address=flow.url_short), "su-note", "su-c", xalign=0.5, wrap=True))
            else:
                card.append(label(_("On your phone or another device, open"), "su-note", "su-c", xalign=0.5, wrap=True))
                card.append(label(flow.url_short, "su-meb", xalign=0.5, selectable=True))
                card.append(label(_("and enter this code"), "su-note", "su-c", xalign=0.5))
            code = label(flow.code, "su-code", xalign=0.5, selectable=True)
            code.update_property([Gtk.AccessibleProperty.LABEL], [" ".join(flow.code)])
            card.append(code)
            spinner = Gtk.Spinner(spinning=True)
            spinner.add_css_class("su-spin")
            card.append(box(spinner, label(_("Waiting for you to approve it"), "su-note"), spacing=8,
                            halign=Gtk.Align.CENTER))
            card.append(label(_("This device then appears in your list of devices."), "su-note", "su-c", xalign=0.5, wrap=True))
        else:
            card.append(label(flow.why or _("Sign in to Luma Connect from your desktop once Luma starts."),
                              "su-note", "su-c", xalign=0.5, wrap=True))
            if flow.available:
                card.append(button(_("Sign in with a code"), "su-link", on_click=flow.start, halign=Gtk.Align.CENTER))
        if not flow.started and flow.available and self.setup.online and not flow.why:
            GLib.idle_add(lambda: (flow.start(), False)[1])
        return ("Luma Connect", _("Your notes, contacts and calendar on every device, when you choose them. They’re kept on Luma’s server, and aren’t end-to-end encrypted yet."),
                card if self.phone else wide(card, 360), "icon:org.projectluma.Connect")

    def _skip_connect(self) -> None:
        if not self._gate.open():
            return
        self.connect_flow.later = True
        self.connect_flow.stop()
        self.go(1)

    def _connect_changed(self) -> None:
        if self.page == "connect" and not self._finishing:
            self.redraw()

    # Add apps ------------------------------------------------------------------------
    def _apps(self):
        groups = Gtk.Box(spacing=12, orientation=Gtk.Orientation.VERTICAL) if self.phone else stack(Gtk.Box(spacing=12), 640)
        groups.add_css_class("su-groups")
        for group in self.groups:
            ids = [a["id"] for a in group["apps"]]
            every = all(i in self.chosen for i in ids)
            head = stack(box(box(label(group["name"], "su-gn"),
                           label(ngettext("{count} app", "{count} apps", len(ids)).format(count=len(ids)), "su-ge"),
                           vertical=True, hexpand=True),
                       button(_("Clear") if every else _("Add all"), "su-all", valign=Gtk.Align.CENTER,
                              on_click=lambda ids=ids, every=every: self._all_apps(ids, every)),
                       spacing=10, css=("su-ghead",)), 240)
            tiles = []
            for app in group["apps"]:
                tile = Gtk.Button(child=box(Gtk.Image(icon_name=app["icon"], pixel_size=48),
                                            whole_words(label(app["name"], "su-tn", xalign=0.5)), vertical=True, spacing=3))
                tile.add_css_class("su-tile")
                if app["id"] in self.chosen:
                    tile.add_css_class("su-on")
                tile.update_property([Gtk.AccessibleProperty.LABEL], [app["name"]])
                tile.connect("clicked", lambda _b, i=app["id"]: self._toggle_app(i))
                tiles.append(tile)
            tiles = Tiles(tiles)
            tiles.add_css_class("su-tiles")
            groups.append(box(head, tiles, vertical=True, css=("su-group",), hexpand=True))
        count = len(self.chosen)
        summary = label(ngettext("{count} app, installed once Luma starts", "{count} apps, installed once Luma starts",
                                 count).format(count=count) if count else "",
                        "su-sum", xalign=0.5)
        summary.set_visible(bool(count))
        return _("Add apps"), _("Free tools for your next project."), box(groups, summary, vertical=True), \
            "icon:org.projectluma.Depot"

    def _toggle_app(self, app_id: str) -> None:
        self.chosen.symmetric_difference_update({app_id})
        self.redraw()

    def _all_apps(self, ids: list[str], every: bool) -> None:
        (self.chosen.difference_update if every else self.chosen.update)(ids)
        self.redraw()

    # Done -------------------------------------------------------------------------------
    def _done(self):
        title, lede = done_words(self.setup.first)
        return title, lede, community_card(self.phone, self._open_community), "su-greet"

    def _open_community(self) -> None:
        """Open Discord: the key's press, and the browser opens in their first session."""
        if self._gate.open():
            self.community = True
            self.finish()

    # -- the foot ------------------------------------------------------------------------
    def _foot(self) -> None:
        kept = self._focus_key() if self._focus_in(self.foot) else None
        self._build_foot()
        if kept is not None:
            self._restore_focus(kept)

    def _build_foot(self) -> None:
        while (child := self.foot.get_first_child()) is not None:
            self.foot.remove(child)
        if self._finishing:
            return  # the foot stays, empty, under the steps
        page = self.page
        back = button(_("Back"), "su-bt", "su-fill", on_click=lambda: self.go(-1)) if self.index > 0 else None
        skip = None
        if page == "wifi" and not self.setup.online:
            skip = button(_("Skip"), "su-bt", "su-quiet", on_click=lambda: self.go(1))
        last = self.index == len(self.pages) - 1
        key_text = _("Start using Luma") if last else _("Continue")
        if page == "connect" and not self.connect_flow.done:
            skip = button(_("Skip"), "su-bt", "su-quiet", on_click=self._skip_connect)
        key = button(key_text, "su-bt", "su-key", on_click=self._press_key)
        key.set_name("su-key")
        key.set_sensitive(self.setup.ready(page, _taken))
        if page == "done":
            describe_done(key, self.setup.first, "phone" if self.phone else "desktop")
        self.key = key
        if self.phone:
            self.foot.set_orientation(Gtk.Orientation.VERTICAL)
            self.foot.set_spacing(4)
            self.foot.append(key)
            if back or skip:
                pair = box(back, skip, spacing=0)   # each grows by the same share, as flex: 1
                for child in (back, skip):
                    if child is not None:
                        child.set_hexpand(True)
                self.foot.append(pair)
        else:
            self.foot.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.foot.append(Gtk.Box(hexpand=True))
            for part in (back, skip, key):
                if part is not None:
                    self.foot.append(part)
        self.suit()

    def _press_key(self) -> None:
        if not self.key.get_sensitive() or not self._gate.open():
            return
        if self.index == len(self.pages) - 1:
            self.finish()
        else:
            self.go(1)

    def go(self, step: int) -> None:
        if not self._gate.open():
            trace("step-early", self.page, step)
            return
        self.index = max(0, min(len(self.pages) - 1, self.index + step))
        self.open_network = ""
        self.faces_open = False
        self.zone_open = False
        self.draw(forward=step > 0)

    def _key(self, _controller, keyval: int, _code: int, state: Gdk.ModifierType) -> bool:
        trace("key", Gdk.keyval_name(keyval), self.page, describe(self.get_focus()))
        if keyval in REPEAT_GUARDED and not (keyval in (Gdk.KEY_space, Gdk.KEY_KP_Space)
                                             and isinstance(self.get_focus(), Gtk.Text)):
            # A press long after the last one of a key whose release was lost counts as new.
            now = GLib.get_monotonic_time()
            last = self._down.get(keyval)
            self._down[keyval] = now
            if last is not None and now - last < 800_000:
                return True
        if keyval == Gdk.KEY_Escape:
            return True  # a system sheet waits for an answer
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not self._finishing:
            focus = self.get_focus()
            # Return in a network's password joins it (the field's own activate); on a row it picks the row.
            if isinstance(focus, Gtk.Text) and self.page == "wifi":
                return False
            # On a row already chosen, Return goes on; on any other button it presses that button.
            chosen_row = (isinstance(focus, Gtk.Button) and focus.has_css_class("su-on")
                          and (focus.has_css_class("su-li") or focus.has_css_class("su-opt")))
            if isinstance(focus, Gtk.Button) and focus is not getattr(self, "key", None) and not chosen_row:
                return False
            self._press_key()
            return True
        return False

    def _key_released(self, _controller, keyval: int, _code: int, _state: Gdk.ModifierType) -> None:
        self._down.pop(keyval, None)

    # -- Finish ----------------------------------------------------------------------------
    def finish(self) -> None:
        """The account is made and everything applied; then they are signed straight in."""
        s = self.setup
        self._finishing = True
        self.network.stop_scanning()
        # Nothing keeps the focus (no ring in the last frame): the first session draws this frame again.
        self.set_focus(None)
        self._dots()
        self._foot()
        rows = [["account", _("Creating your account"), f"@{s.username}"],
                ["language", _("Language and keyboard"), _keyboard_name(s)],
                ["timezone", _("Time zone"), catalog.zone(s.timezone).city],
                ["name", _("Naming this Luma"), s.device_name],
                ["signin", _("Signing you in"), ""]]   # turns until the desktop is up (the first session's cover)
        self._finished_pane(s.first, s.face, rows, {})
        self._shots = getattr(self, "_shots", 0) + 1
        snapshot(self, f"{self._shots:02d}-finish")
        payload = s.payload()
        payload["first_session"] = {
            "desk": {"tiling": self.tiling, "dash": self.dash} if "desk" in self.pages else None,
            "apps": sorted(self.chosen),
            "connect_later": not self.connect_flow.done,
            "community": self.community,
        }
        payload["connect_token"] = self.connect_flow.token   # sealed for the account by the helper, never stored plain
        # What the last frame is made of (not a picture of it): the first session draws it again.
        payload["last_frame"] = last_frame(self.form, self.light, self.wallpaper, s.first, s.face, rows)
        self.connect_flow.stop()
        s.password = s.again = ""  # the sheet keeps no copy once the helper has it
        password = payload["password"]
        system.Applier(self._step_done, lambda ok, why: self._applied(ok, why, payload["username"], password)
                       ).run(payload)

    def _finished_pane(self, first: str, face: str, rows: list, marks: dict) -> None:
        """Welcome, the photo and the four steps; marks says which have ticked (else a spinner)."""
        steps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, halign=Gtk.Align.CENTER)
        steps.add_css_class("su-steps")
        steps.set_name("su-steps")
        self._step_rows: dict[str, Gtk.Box] = {}
        for key, text, detail in rows:
            mark = Gtk.Box(valign=Gtk.Align.CENTER)
            mark.set_size_request(20, 20)
            words = stack(box(label(text), label(detail, "su-sub", xalign=1.0, hexpand=True, ellipsize=Pango.EllipsizeMode.END),
                              spacing=12), 300)
            row = box(mark, words, spacing=12, css=("su-step",))
            row.mark = mark
            steps.append(row)
            self._step_rows[key] = row
            if key in marks:
                self._step_done(key, bool(marks[key]))
            else:
                spinner = Turn()
                mark.append(spinner)
                if not self.frame:
                    spinner.turn()   # the first session's copy turns once it is on screen
        pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pane.add_css_class("su-body")
        heading = box(avatar(first[:1].upper(), "su-mid", face),
                      label(_("Welcome, {name}.").format(name=first), "su-title", xalign=0.5),
                      label(_("Getting Luma ready for you."), "su-lede", xalign=0.5),
                      vertical=True, css=("su-hg",))
        heading.get_first_child().set_margin_bottom(14)
        pane.append(heading)
        steps = wide(steps, 300)
        steps.set_margin_top(22)
        pane.append(steps)
        old = self.stack.get_visible_child()
        self.stack.add_child(pane)
        self.suit()
        self.stack.set_visible_child(pane)
        if old is not None:
            GLib.timeout_add(300, lambda: (self._drop(old), False)[1])

    def _step_done(self, key: str, ok: bool) -> None:
        # The keyring is enrolled with the account; its row is the account's.
        row = self._step_rows.get(key)
        if row is None:
            return
        while (child := row.mark.get_first_child()) is not None:
            row.mark.remove(child)
        row.mark.append(icon("check" if ok else "x", 16, "su-done" if ok else "su-lead"))
        row.add_css_class("su-past")

    def _applied(self, ok: bool, why: str, username: str, password: str) -> None:
        if not ok:
            # Back to About you with the reason: nothing was made.
            self._finishing = False
            self.community = False
            self.index = self.pages.index("you") if "you" in self.pages else 0
            self.draw(forward=False)
            self.page_parts["hint"].set_label(why)
            return
        # Signed in once the last tick is on screen (two frames drawn after it, so the
        # compositor has shown the first): the first session draws this same frame again.
        after_frames(self, 2, lambda: GLib.timeout_add(
            650, lambda: (hand_over(self, self, lambda: self._sign_in(username, password)), False)[1]))

    def _turns(self) -> list:
        return [row.mark.get_first_child() for row in getattr(self, "_step_rows", {}).values()
                if isinstance(row.mark.get_first_child(), Turn)]

    def hold_steps(self) -> None:
        for turn in self._turns():
            turn.hold()

    def turn_steps(self) -> None:
        for turn in self._turns():
            turn.turn()

    def _sign_in(self, username: str, password: str) -> None:
        """Signed in with the sheet still up: the first session opens on this same frame (--cover)."""
        system.sign_in(username, password, self._sign_in_problem)
        if self._on_signed_in is not None:
            self._on_signed_in()

    def _sign_in_problem(self, message: str) -> None:
        log.warning("sign-in: %s", message)


def hand_over(widget: Gtk.Widget, sheet, sign_in: Callable[[], None]) -> None:
    """Sign in and give the screen to the first session, whose first frame is this one.

    With Luma's gdm the setup keeps the screen, its last step turning, until the
    session's cover has drawn; then it holds the step at its first angle, draws
    that, and lets gdm switch (handover.py). Without it, the step is held before
    signing in, as gdm switches at once.
    """
    from . import handover
    if not handover.supported():
        sheet.hold_steps()
        after_frames(widget, 2, sign_in)
        return
    sign_in()
    started = GLib.get_monotonic_time()

    def check() -> bool:
        late = GLib.get_monotonic_time() - started > handover.WAIT_S * 1_000_000
        if not handover.waiting():
            return False   # gdm has switched already (its own time limit)
        if handover.cover_is_ready() or late:
            sheet.hold_steps()
            after_frames(widget, 2, handover.go)
            return False
        return True
    GLib.timeout_add(50, check)


def after_frames(widget: Gtk.Widget, count: int, then: Callable[[], None]) -> None:
    """then() once the widget's window has drawn count more frames (3 s at most)."""
    clock = widget.get_frame_clock()
    state = {"left": count, "done": False}

    def finish() -> None:
        if not state["done"]:
            state["done"] = True
            if clock is not None and state.get("handler"):
                clock.disconnect(state["handler"])
            then()

    def painted(_clock) -> None:
        state["left"] -= 1
        if state["left"] <= 0:
            GLib.idle_add(lambda: (finish(), False)[1])
        else:
            widget.queue_draw()
    if clock is None:
        finish()
        return
    state["handler"] = clock.connect("after-paint", painted)
    widget.queue_draw()
    GLib.timeout_add(3000, lambda: (finish(), False)[1])


def last_frame(form: Posture, light: bool, wallpaper: str | None, first: str, face: str, rows: list) -> dict:
    """The setup's last frame as data: the first session draws it again from this (luma-setup --cover).

    The text settings go with it, so the same words are drawn the same way in
    the person's own session, whatever their own settings are.
    """
    settings = Gtk.Settings.get_default()
    text = {}
    for name in ("gtk-font-name", "gtk-xft-dpi", "gtk-xft-antialias", "gtk-xft-hinting", "gtk-xft-hintstyle",
                 "gtk-xft-rgba", "gtk-hint-font-metrics", "gtk-icon-theme-name", "gtk-theme-name"):
        try:
            value = settings.get_property(name)
        except TypeError:
            continue
        if isinstance(value, (bool, int, str)):
            text[name] = value
    try:
        text["gtk-font-rendering"] = int(settings.get_property("gtk-font-rendering"))
    except TypeError:
        pass
    return {"posture": form.value, "light": bool(light), "wallpaper": wallpaper or "", "first": first,
            "face": face or "", "rows": [list(row) for row in rows], "settings": text,
            "scale": os.environ.get("LUMA_SETUP_SCALE", "")}


def _later_pages(phone: bool) -> int:
    try:
        from .welcome import page_names
        return len(page_names(phone))
    except Exception as error:  # noqa: BLE001 - no welcome to count: the dots are first boot's own
        log.info("welcome pages unknown: %s", error)
        return 0


def _taken(name: str) -> bool:
    import pwd

    data = system.fixture()
    if data is not None:
        return name in data.get("taken", ())
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def _host(text: str) -> str:
    from .model import host_name

    return host_name(text)


def _keyboard_name(setup: Setup) -> str:
    for kb in catalog.ranked_keyboards(setup.locale, setup.timezone)[0]:
        if kb.layout == setup.layout:
            return kb.name
    return setup.layout
