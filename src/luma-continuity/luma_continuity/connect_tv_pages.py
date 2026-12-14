# SPDX-License-Identifier: Apache-2.0
"""Luma Connect on a TV (Design Center mockups/apps/connect/tv.html): the same places and data in LumaUI's TV frame.

The kit's TV frame lifts the sidebar into the floating island (Overview, the account, a hairline, every device) and
lays the page beside it at TV size; these are the pages it shows there. Overview keeps the desktop's order: the state
with Sync now and the quota, the devices, what needs a look, what syncs (one mark per device, the switch for this
TV), and using the devices together. A device's page says what reaches that device. Sizes are TV units (one pixel of
1920 x 1080, scaled to the screen), styled by sheet() through Connect's own provider above the frame's.

The remote: the frame moves the focus spatially; OK on a category flips this TV's switch, on a device card opens its
page, on a problem does its one action, on a shortcut opens it.
"""
from __future__ import annotations

import math
import re

from gi.repository import Gdk, GLib, Gtk, Pango

from . import connect_apps as W
from . import connect_overview as V
from .connect_app_pages import BACK_KEYS, LiveCard, SAYS, _hours24
from .connect_pages import TOGETHER, ic

# The TV materials (Design Center mockups/tv/lumaui-tv.css, LumaUI's TV tokens) and Connect's marks (tv.html).
INK, INK2, INK3 = "rgba(247, 248, 250, 1)", "rgba(255, 255, 255, 0.74)", "rgba(255, 255, 255, 0.52)"
BAR, CHIP, WELL = "rgba(34, 36, 40, 0.62)", "rgba(74, 77, 83, 0.9)", "rgba(4, 6, 9, 0.45)"
KEY = "linear-gradient(180deg, rgba(244, 245, 247, 1), rgba(208, 209, 212, 1))"
KEY_INK = "rgba(21, 22, 25, 1)"
BAD_KEY = "rgba(190, 30, 36, 1)"     # on the key
OK, WARN, BAD, FILL, ON = "#69c27e", "#f2af48", "#f66d67", "#5aa3ec", "#2f8adc"
BAR_EDGE = "inset 0 1.5tv 0 rgba(255, 255, 255, 0.14), 0 0 0 1.5tv rgba(0, 0, 0, 0.45), 0 18tv 44tv -10tv rgba(0, 0, 0, 0.55)"
CHIP_EDGE = "inset 0 1.5tv 0 rgba(255, 255, 255, 0.16), 0 0 0 1.5tv rgba(0, 0, 0, 0.32), 0 2tv 5tv rgba(0, 0, 0, 0.35)"
KEY_EDGE = "inset 0 1.5tv 0 rgba(255, 255, 255, 0.85), 0 0 0 1.5tv rgba(0, 0, 0, 0.45), 0 3tv 10tv rgba(0, 0, 0, 0.4)"
WELL_EDGE = "inset 0 0 0 1.5tv rgba(0, 0, 0, 0.42), inset 0 2tv 4tv rgba(0, 0, 0, 0.38), 0 1.5tv 0 rgba(255, 255, 255, 0.07)"
# A device's page: what each mark says there (tv.html).
STATUS = {"ok": "Synced", "wait": "Waiting", "bad": "Needs a look", "own": "Keeps its own", "soon": "Not syncing yet",
          "paused": "Paused", "new": "Not synced yet", None: "Hasn’t said yet"}


def _line(size: float) -> int:
    """Figtree's own line box at `size` (ascent .95, descent .25, each to a whole pixel), as the mockup sets it."""
    return int(math.floor(0.95 * size + 0.5) + math.floor(0.25 * size + 0.5))


def _lines(css: str) -> str:
    """Every rule that sets a font size and no line height gets Figtree's whole-pixel line box (Pango's natural
    line is taller than the browser's)."""
    def fix(match: re.Match) -> str:
        body = match.group(0)
        size = re.search(r"font-size: ([0-9.]+)tv;", body)
        if size is None or "line-height" in body:
            return body
        return body[:-1].rstrip() + f" line-height: {_line(float(size.group(1)))}tv; }}"
    return re.sub(r"\{[^{}]*\}", fix, css)


def sheet() -> str:
    """Connect's TV page parts in TV units (`tv`), scoped to a Connect window in TV posture (window.cn.cn-tv)."""
    return _lines(_rules())


def _rules() -> str:
    w = "window.cn.cn-tv"
    return f"""
{w} box.cn-tv-page {{ padding: 0; color: white; font-family: Figtree, sans-serif; }}
{w} .cn-tv-page label {{ letter-spacing: 0; }}
{w} box.cn-tv-page image {{ color: inherit; }}

/* the state, Sync now and the quota (tv.html .hero) */
{w} box.cn-tv-hero {{ padding: 28tv 30tv; border-radius: 30tv; background-color: {BAR}; box-shadow: {BAR_EDGE}; }}
{w} box.cn-tv-hero-line {{ border-spacing: 26tv; }}
{w} box.cn-tv-big {{ min-width: 80tv; min-height: 80tv; border-radius: 24tv; background-color: rgba(255, 255, 255, 0.08); color: {WARN}; }}
{w} box.cn-tv-big.ok {{ color: {OK}; }}
{w} box.cn-tv-big.spin {{ color: {FILL}; }}
{w} box.cn-tv-big.dim {{ color: {INK3}; }}
{w} box.cn-tv-big image {{ -gtk-icon-size: 40tv; }}
{w} label.cn-tv-hero-title {{ margin-top: 2tv; font-size: 34tv; font-weight: 700; letter-spacing: -0.68tv; color: white; }}
{w} label.cn-tv-hero-sub {{ margin-top: 8tv; font-size: 22tv; font-weight: 400; color: {INK3}; }}
{w} box.cn-tv-quota {{ margin-top: 24tv; }}
{w} .cn-tv-trough {{ min-height: 10tv; border-radius: 5tv; background-color: {WELL}; box-shadow: {WELL_EDGE}; }}
{w} .cn-tv-trough > box {{ min-height: 10tv; border-radius: 5tv 0 0 5tv; background-color: {FILL}; }}
{w} box.cn-tv-quota-line {{ margin-top: 10tv; }}
{w} label.cn-tv-small {{ font-size: 19tv; font-weight: 400; color: {INK3}; }}

/* a TV button (lumaui-tv.css .tv-btn): a chip, the key while it holds the focus */
{w} button.cn-tv-btn {{ min-height: 66tv; min-width: 0; padding: 0 30tv; border-radius: 22tv; border: none; outline: none;
  background-color: {CHIP}; background-image: none; color: {INK}; box-shadow: {CHIP_EDGE}; }}
{w} button.cn-tv-btn > box {{ border-spacing: 12tv; }}
{w} button.cn-tv-btn image {{ -gtk-icon-size: 26tv; color: inherit; }}
{w} button.cn-tv-btn label {{ font-size: 25tv; font-weight: 650; color: inherit; }}
{w} button.cn-tv-btn:focus-visible {{ background-image: {KEY}; color: {KEY_INK}; box-shadow: {KEY_EDGE}; }}

/* a group's heading (tv.html .h6), with one glyph per device over the marks */
{w} box.cn-tv-h6 {{ margin: 40tv 22tv 12tv 22tv; }}
{w} label.cn-tv-h6 {{ font-size: 22tv; font-weight: 600; color: {INK3}; }}
{w} box.cn-tv-cols {{ margin-right: 124tv; border-spacing: 14tv; color: {INK3}; }}
{w} box.cn-tv-cols > * {{ min-width: 22tv; }}
{w} box.cn-tv-cols image {{ -gtk-icon-size: 20tv; }}

/* device cards and shortcuts (tv.html .dev, .tile) */
{w} button.cn-tv-dev, {w} button.cn-tv-tile {{ min-height: 0; min-width: 0; padding: 22tv; border-radius: 26tv; border: none; outline: none;
  background-color: {BAR}; background-image: none; color: white; box-shadow: {BAR_EDGE}; }}
{w} button.cn-tv-dev > box, {w} button.cn-tv-tile > box {{ border-spacing: 3tv; }}
{w} button.cn-tv-dev:focus-visible, {w} button.cn-tv-tile:focus-visible {{ background-image: {KEY}; color: {KEY_INK}; box-shadow: {KEY_EDGE}; }}
{w} overlay.cn-tv-diwrap {{ margin-bottom: 9tv; }}
{w} box.cn-tv-di {{ min-width: 56tv; min-height: 56tv; margin: 0 3tv 3tv 0; border-radius: 16tv; background-color: rgba(255, 255, 255, 0.08); }}
{w} box.cn-tv-di image {{ -gtk-icon-size: 28tv; }}
{w} box.cn-tv-on {{ min-width: 14tv; min-height: 14tv; border-radius: 7tv; background-color: {INK3}; }}
{w} box.cn-tv-on.on {{ background-color: {OK}; }}
{w} button.cn-tv-tile image {{ -gtk-icon-size: 32tv; margin-bottom: 14tv; }}
{w} label.cn-tv-name {{ font-size: 24tv; font-weight: 650; color: inherit; }}
{w} label.cn-tv-meta {{ font-size: 19tv; font-weight: 400; color: {INK3}; }}
{w} label.cn-tv-meta.mid {{ color: {INK2}; }}
{w} button:focus-visible label.cn-tv-meta {{ color: alpha({KEY_INK}, 0.7); }}

/* cards of rows (tv.html .card, lumaui-tv.css .tv-row): a hairline over each row after the first, inset past the lead */
{w} box.cn-tv-card {{ padding: 6tv; border-radius: 28tv; background-color: {BAR}; box-shadow: {BAR_EDGE}; }}
{w} box.cn-tv-row {{ min-height: 60tv; padding: 12tv 22tv; border-radius: 22tv; border-spacing: 20tv; outline: none; }}
{w} box.cn-tv-row + box.cn-tv-row {{ background-image: linear-gradient(to right, transparent 68tv, rgba(255, 255, 255, 0.08) 68tv);
  background-origin: content-box; background-clip: border-box; background-repeat: no-repeat; background-size: 100% 1.5tv;
  background-position: 0 -12tv; }}
{w} box.cn-tv-row:focus-visible, {w} box.cn-tv-row + box.cn-tv-row:focus-visible {{ background-image: {KEY}; background-size: auto; background-position: 0 0; background-origin: border-box;
  color: {KEY_INK}; box-shadow: {KEY_EDGE}; }}
{w} box.cn-tv-row:focus-visible + box.cn-tv-row {{ background-image: none; }}
{w} box.cn-tv-row:focus-visible label.cn-tv-sub, {w} box.cn-tv-row:focus-visible label.cn-tv-val {{ color: alpha({KEY_INK}, 0.62); }}
{w} box.cn-tv-row:focus-visible box.cn-tv-lead {{ background-color: rgba(0, 0, 0, 0.08); color: {KEY_INK}; }}
{w} box.cn-tv-row:focus-visible box.cn-tv-switch:not(.on) {{ background-color: rgba(0, 0, 0, 0.14); }}
{w} box.cn-tv-lead {{ min-width: 48tv; min-height: 48tv; border-radius: 14tv; background-color: rgba(255, 255, 255, 0.08); color: {INK2}; }}
{w} box.cn-tv-lead image {{ -gtk-icon-size: 26tv; }}
{w} image.cn-tv-app {{ -gtk-icon-size: 48tv; }}
{w} box.cn-tv-lead.bad {{ color: {BAD}; }}
{w} box.cn-tv-lead.warn, {w} box.cn-tv-lead.wait {{ color: {WARN}; }}
{w} box.cn-tv-txt {{ border-spacing: 3tv; }}
{w} label.cn-tv-title {{ font-size: 25tv; font-weight: 600; color: inherit; }}
{w} label.cn-tv-sub {{ font-size: 19tv; font-weight: 500; color: {INK3}; }}
{w} label.cn-tv-sub.wait {{ color: {WARN}; }}
{w} label.cn-tv-sub.bad {{ color: {BAD}; }}
{w} label.cn-tv-val {{ font-size: 23tv; font-weight: 600; color: {INK2}; }}
{w} box.cn-tv-row.soon label.cn-tv-title, {w} box.cn-tv-row.soon .cn-tv-app, {w} box.cn-tv-row.soon box.cn-tv-lead {{ opacity: 0.55; }}
{w} box.cn-tv-row.soon box.cn-tv-switch {{ opacity: 0.4; }}

/* one mark per device (tv.html .c) */
{w} box.cn-tv-dots {{ border-spacing: 14tv; }}
{w} box.cn-tv-c {{ min-width: 22tv; min-height: 22tv; }}
{w} box.cn-tv-c > box {{ min-width: 12tv; min-height: 12tv; margin: 5tv; border-radius: 6tv; }}
{w} box.cn-tv-c.k-ok > box {{ background-color: {OK}; }}
{w} box.cn-tv-c.k-wait > box {{ background-color: {WARN}; }}
{w} box.cn-tv-c.k-bad > box {{ background-color: {BAD}; }}
{w} box.cn-tv-c.k-own > box {{ box-shadow: inset 0 0 0 2tv {OK}; }}
{w} box.cn-tv-c.k-off > box, {w} box.cn-tv-c.k-paused > box, {w} box.cn-tv-c.k-new > box {{ box-shadow: inset 0 0 0 2tv {INK3}; }}
{w} box.cn-tv-c.k-soon > box {{ min-height: 2tv; margin: 10tv 5tv; border-radius: 1tv; background-color: {INK3}; }}

/* this TV's switch (lumaui-tv.css .tv-switch): a 72 x 42 well, a 34 knob, the accent when on */
{w} box.cn-tv-switch {{ min-width: 64tv; min-height: 34tv; padding: 4tv; border-radius: 21tv; background-color: {WELL}; box-shadow: {WELL_EDGE}; }}
{w} box.cn-tv-switch > box {{ min-width: 34tv; min-height: 34tv; margin-left: 0; border-radius: 17tv;
  background-image: linear-gradient(white, #e6e7ea); box-shadow: 0 2tv 5tv rgba(0, 0, 0, 0.35); }}
{w} box.cn-tv-switch.on {{ background-color: {ON}; box-shadow: inset 0 1.5tv 3tv rgba(0, 0, 0, 0.25); }}
{w} box.cn-tv-switch.on > box {{ margin-left: 30tv; }}
{w} box.cn-tv-gap {{ min-width: 72tv; }}

/* App data: a reason's glyph before its words, what can be done with a version under it */
{w} box.cn-tv-said {{ border-spacing: 8tv; }}
{w} box.cn-tv-said image {{ -gtk-icon-size: 20tv; margin-top: 2tv; color: {INK3}; }}
{w} box.cn-tv-dhd box.cn-tv-said image {{ -gtk-icon-size: 24tv; margin-top: 8tv; }}
{w} box.cn-tv-said.bad image, {w} label.cn-tv-dline.bad {{ color: {BAD}; }}
{w} box.cn-tv-row:focus-visible box.cn-tv-said image {{ color: alpha({KEY_INK}, 0.62); }}
{w} label.lumaui-dialog-title {{ font-size: 32tv; font-weight: 700; }}
{w} label.lumaui-dialog-body {{ font-size: 24tv; color: {INK2}; }}
{w} box.cn-tv-page image.cn-tv-appbig {{ -gtk-icon-size: 110tv; }}
{w} box.cn-tv-row.act {{ min-height: 48tv; margin-left: 68tv; }}
{w} box.cn-tv-row.danger, {w} box.cn-tv-row.danger box.cn-tv-lead {{ color: {BAD}; }}
{w} box.cn-tv-row.danger:focus-visible, {w} box.cn-tv-row.danger:focus-visible box.cn-tv-lead {{ color: {BAD_KEY}; }}

/* a device's page (tv.html .dhd) */
{w} box.cn-tv-dhd {{ border-spacing: 28tv; }}
{w} box.cn-tv-dbig {{ min-width: 110tv; min-height: 110tv; border-radius: 32tv; background-color: {BAR}; box-shadow: {BAR_EDGE}; }}
{w} box.cn-tv-dbig image {{ -gtk-icon-size: 54tv; }}
{w} label.cn-tv-h1 {{ font-size: 48tv; font-weight: 700; letter-spacing: -0.96tv; color: white; }}
{w} label.cn-tv-dline {{ margin-top: 6tv; font-size: 23tv; font-weight: 400; color: {INK3}; }}
"""


def _label(text: str, *classes: str, xalign: float = 0, wrap: bool = False, ellipsize: bool = False) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    for name in classes:
        widget.add_css_class(name)
    return widget


def _tile(css: str, name: str) -> Gtk.Widget:
    """A glyph centred on a tile the sheet sizes."""
    tile = Gtk.CenterBox(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
    tile.add_css_class(css)
    tile.set_center_widget(Gtk.Image(icon_name=ic(name)))
    return tile


def _mark(kind: str | None, name: str = "") -> Gtk.Widget:
    box = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
    box.add_css_class("cn-tv-c")
    box.add_css_class(f"k-{kind or 'none'}")
    box.append(Gtk.Box())
    words = V.MARK.get(kind, V.MARK[None])
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}: {words}" if name else words])
    return box


class _Style:
    """Connect's TV sheet at the screen's TV unit, above the frame's own (USER + 10)."""

    def __init__(self, display: Gdk.Display) -> None:
        self.provider = Gtk.CssProvider()
        self.unit = 0.0
        Gtk.StyleContext.add_provider_for_display(display, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 20)

    def set_unit(self, unit: float) -> None:
        if unit > 0 and abs(unit - self.unit) >= 0.001:
            from luma_appkit import tv_css
            self.unit = unit
            self.provider.load_from_string(tv_css(sheet(), unit))


_styles: dict = {}


def screen_unit(window: Gtk.Window) -> float:
    """The TV unit of the screen the window is on (as the frame's): min(width / 1920, height / 1080)."""
    from luma_appkit import tv_unit
    display = window.get_display()
    surface = window.get_surface()
    monitor = display.get_monitor_at_surface(surface) if surface is not None else None
    if monitor is None:
        monitors = display.get_monitors()
        monitor = monitors.get_item(0) if monitors.get_n_items() else None
    if monitor is not None:
        geometry = monitor.get_geometry()
        if geometry.width > 0 and geometry.height > 0:
            return tv_unit(geometry.width, geometry.height)
    return tv_unit(window.get_width() or 1920, window.get_height() or 1080) or 1.0


class TvLiveRow(Gtk.Box):
    """_tv_row with words that can change, as connect_app_pages.LiveRow: OK does `activate`."""

    def __init__(self, lead: Gtk.Widget | None, trail: list[Gtk.Widget], activate=None, *css: str) -> None:
        super().__init__(focusable=True)
        for name in ("cn-tv-row", *css):
            self.add_css_class(name)
        if lead is not None:
            lead.set_valign(Gtk.Align.CENTER)
            self.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.add_css_class("cn-tv-txt")
        self.title, self.line = _label("", "cn-tv-title", wrap=True), _label("", "cn-tv-sub", wrap=True)
        self.said = _said(self.line)
        words.append(self.title)
        words.append(self.said)
        self.append(words)
        for widget in trail:
            widget.set_valign(Gtk.Align.CENTER)
            self.append(widget)
        if activate is not None:
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", lambda _c, key, *_a: key in OK_KEYS and (activate() or True))
            self.add_controller(keys)
            click = Gtk.GestureClick()
            click.connect("released", lambda *_a: activate())
            self.add_controller(click)

    def place(self, first: bool) -> None:
        """The hairlines are the sheet's."""

    def say(self, title: str, line: str = "", tone: str = "") -> None:
        self.title.set_label(title)
        _say_line(self.said, self.line, line, tone)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, {line}" if line else title])


OK_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter, Gdk.KEY_Select, Gdk.KEY_space)


def _said(line: Gtk.Label) -> Gtk.Box:
    box = Gtk.Box()
    box.add_css_class("cn-tv-said")
    box.mark = Gtk.Image(valign=Gtk.Align.START, visible=False)
    box.append(box.mark)
    line.set_hexpand(True)
    box.append(line)
    return box


def _say_line(box: Gtk.Box, line: Gtk.Label, words: str, tone: str = "") -> None:
    line.set_label(words)
    box.set_visible(bool(words))
    box.mark.set_visible(tone in SAYS)
    if tone in SAYS:
        box.mark.set_from_icon_name(ic(SAYS[tone]))
    for widget in (box, line):
        (widget.add_css_class if tone == "bad" else widget.remove_css_class)("bad")


class TvPagesMixin:
    """Mixed into ConnectWindow beside OverviewMixin: the TV pages, shown while the window is in TV posture."""

    tv_unit = 1.0
    tv_first_focus = False

    def ov_tv(self) -> bool:
        """TV posture: the window's own (once realized) or the session's (LUMA_POSTURE=tv forces it)."""
        if getattr(self, "tv_posture", False):
            return True
        try:
            from luma_appkit import tv_posture
            return bool(tv_posture())
        except ImportError:
            return False

    def tv_style(self) -> None:
        display = self.get_display()
        if display not in _styles:
            _styles[display] = _Style(display)
        self.tv_unit = screen_unit(self)
        _styles[display].set_unit(self.tv_unit)
        (self.add_css_class if self.ov_tv() else self.remove_css_class)("cn-tv")

    def _tv_px(self, value: float) -> int:
        return round(value * self.tv_unit)

    # ── parts ──────────────────────────────────────────────────────────────
    def _tv_page_box(self) -> tuple[Gtk.Widget, Gtk.Box]:
        scroller, box = self._ov_page_box()
        box.remove_css_class("cn-pagebox")
        box.add_css_class("cn-tv-page")
        return scroller, box

    def _tv_heading(self, box: Gtk.Box, title: str, *, cols: bool = False) -> None:
        head = Gtk.Box()
        head.add_css_class("cn-tv-h6")
        words = _label(title, "cn-tv-h6", ellipsize=True)
        words.set_valign(Gtk.Align.CENTER)
        words.set_hexpand(True)
        head.append(words)
        if cols:
            strip = Gtk.Box(valign=Gtk.Align.CENTER)
            strip.add_css_class("cn-tv-cols")
            for device in self.ov["devices"]:
                holder = Gtk.CenterBox()
                holder.set_center_widget(Gtk.Image(icon_name=ic(V.icon(device))))
                holder.update_property([Gtk.AccessibleProperty.LABEL], [device["name"]])
                strip.append(holder)
            head.append(strip)
        box.append(head)

    def _tv_card(self, box: Gtk.Box) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("cn-tv-card")
        box.append(card)
        return card

    def _tv_row(self, card: Gtk.Box, lead: Gtk.Widget, title: str, sub: str = "", *, tone: str = "",
                trail: list[Gtk.Widget] | None = None, soon: bool = False, activate=None) -> Gtk.Box:
        """One row (lumaui-tv.css .tv-row): the lead, the title over its line, what trails; focusable, OK does
        `activate`."""
        row = Gtk.Box(focusable=True)
        row.add_css_class("cn-tv-row")
        if soon:
            row.add_css_class("soon")
        lead.set_valign(Gtk.Align.CENTER)
        row.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.add_css_class("cn-tv-txt")
        row.cn_title = _label(title, "cn-tv-title", wrap=True)
        words.append(row.cn_title)
        if sub:
            line = _label(sub, "cn-tv-sub", wrap=True)
            if tone:
                line.add_css_class(tone)
            words.append(line)
        row.append(words)
        for widget in trail or []:
            widget.set_valign(Gtk.Align.CENTER)
            row.append(widget)
        row.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, {sub}" if sub else title])
        if activate is not None:
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", lambda _c, key, *_a: key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter,
                                                                     Gdk.KEY_Select, Gdk.KEY_space) and (activate() or True))
            row.add_controller(keys)
            click = Gtk.GestureClick()
            click.connect("released", lambda *_a: activate())
            row.add_controller(click)
        card.append(row)
        return row

    def _tv_lead(self, row: dict) -> Gtk.Widget:
        """The owning app's icon (owning-app parity), or the category's glyph on a lead tile."""
        if row.get("owner_app") and row["engine"] == "prairie":
            icon = self._app_icon(row["owner_app"], ic(V.CATEGORY_ICON.get(row["id"], "cloud")), self._tv_px(48))
            icon.add_css_class("cn-tv-app")
            return icon
        return _tile("cn-tv-lead", V.CATEGORY_ICON.get(row["id"], "cloud"))

    def _tv_switch(self, row: dict, active: bool) -> Gtk.Widget:
        """This TV's switch: drawn as LumaUI's TV switch, named by its row for assistive technology."""
        switch = Gtk.Box(accessible_role=Gtk.AccessibleRole.SWITCH)
        switch.add_css_class("cn-tv-switch")
        if active:
            switch.add_css_class("on")
        knob = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        switch.append(knob)
        switch.update_state([Gtk.AccessibleState.CHECKED],
                            [int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
        return switch

    def _tv_button(self, words: str, icon: str | None, callback, *, sensitive: bool = True) -> Gtk.Button:
        button = Gtk.Button(sensitive=sensitive, valign=Gtk.Align.CENTER)
        button.add_css_class("cn-tv-btn")
        inner = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        if icon:
            inner.append(Gtk.Image(icon_name=ic(icon)))
        inner.append(_label(words, "cn-tv-btn-label"))
        button.set_child(inner)
        button.update_property([Gtk.AccessibleProperty.LABEL], [words])
        button.connect("clicked", lambda *_a: callback())
        return button

    def _tv_grid(self, widgets: list[Gtk.Widget], per_line: int, name: str) -> Gtk.Widget:
        grid = Gtk.Grid(column_spacing=self._tv_px(18), row_spacing=self._tv_px(18), column_homogeneous=True)
        grid.set_name(name)
        for index, widget in enumerate(widgets):
            widget.set_hexpand(True)
            grid.attach(widget, index % per_line, index // per_line, 1, 1)
        for index in range(len(widgets), per_line):
            grid.attach(Gtk.Box(hexpand=True), index, 0, 1, 1)      # cards keep their width with fewer than a line
        return grid

    def _tv_here(self, *, capital: bool = True) -> str:
        """"This TV" (LumaUI's device noun for the posture)."""
        try:
            from luma_appkit import device_noun
            return device_noun(capital=capital, postures=("tv",))
        except ImportError:
            return "This TV" if capital else "this TV"

    # ── the hero ───────────────────────────────────────────────────────────
    def _tv_hero(self, box: Gtk.Box) -> None:
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        progress = self.ov["progress"] if not self.syncing_now else {**self.ov["progress"], "items": [1]}
        hero = V.hero(state, progress, len(self._ov_issues()))
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("cn-tv-hero")
        card.set_name("cn-tv-hero")
        line = Gtk.Box()
        line.add_css_class("cn-tv-hero-line")
        badge = _tile("cn-tv-big", hero["icon"])
        badge.add_css_class(hero["tone"] or ("ok" if hero["icon"] == "cloud" else "dim"))
        line.append(badge)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.START)
        words.append(_label(hero["title"], "cn-tv-hero-title", ellipsize=True))
        if hero["line"]:
            words.append(_label(hero["line"], "cn-tv-hero-sub", wrap=True))
        line.append(words)
        self.tv_sync_button = self._tv_button("Sync now", "refresh-cw", self._ov_sync_now, sensitive=not self.syncing_now)
        line.append(self.tv_sync_button)
        card.append(line)
        if storage["quota"] != "0 MB":
            from .connect_pages import Share
            quota = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            quota.add_css_class("cn-tv-quota")
            quota.append(Share(storage["fraction"], "cn-tv-trough"))
            text = Gtk.Box()
            text.add_css_class("cn-tv-quota-line")
            text.append(_label(f"{storage['used']} of {storage['quota']}", "cn-tv-small"))
            count = len(self.ov["devices"])
            right = _label(f"{count} {'device' if count == 1 else 'devices'} · only they can read what syncs", "cn-tv-small",
                           xalign=1, ellipsize=True)
            right.set_hexpand(True)
            text.append(right)
            quota.append(text)
            card.append(quota)
        box.append(card)

    def _tv_device_card(self, device: dict) -> Gtk.Widget:
        card = V.card(device)
        button = Gtk.Button()
        button.add_css_class("cn-tv-dev")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # The online dot sits over the tile's corner, 3 out (right -3, bottom -3): the overlay is the tile plus
        # those 3 (the tile's own right and bottom margins), the tile in its top left corner.
        wrap = Gtk.Overlay(halign=Gtk.Align.START)
        wrap.add_css_class("cn-tv-diwrap")
        tile = _tile("cn-tv-di", card["icon"])
        tile.set_valign(Gtk.Align.START)
        wrap.set_child(tile)
        dot = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.END)
        dot.add_css_class("cn-tv-on")
        if card["online"]:
            dot.add_css_class("on")
        wrap.add_overlay(dot)
        inner.append(wrap)
        inner.append(_label(card["name"], "cn-tv-name", ellipsize=True))
        what = " · ".join(x for x in (V.kind(device), card["cpu"]) if x)
        inner.append(_label(what, "cn-tv-meta", ellipsize=True))
        seen = self._tv_here() if card["me"] else card["seen"]
        if seen:
            inner.append(_label(seen, "cn-tv-meta", "mid", ellipsize=True))
        button.set_child(inner)
        button.update_property([Gtk.AccessibleProperty.LABEL], [card["name"]])
        button.connect("clicked", lambda *_: self.ov_go(f"dev:{card['device']}"))
        return button

    def _tv_category_row(self, card: Gtk.Box, row: dict) -> None:
        devices = self.ov["devices"]
        me = self._ov_me()
        here = row["devices"].get(me.get("device"))
        if here == "na":
            words, tone = "Not on a TV" if self.ov_tv() else "Doesn’t apply here", ""
        else:
            words, tone = (row["line"], "") if "line" in row else V.category_line(row, devices)
        dots = Gtk.Box()
        dots.add_css_class("cn-tv-dots")
        for device, kind in zip(devices, V.marks(row, devices)):
            dots.append(_mark(kind, device["name"]))
        trail: list[Gtk.Widget] = [dots]
        activate = None
        if here == "na":
            gap = Gtk.Box()
            gap.add_css_class("cn-tv-gap")
            trail.append(gap)
        else:
            on = row["enabled"] and row["state"] not in {"own", "soon"}
            switch = self._tv_switch(row, on)
            trail.append(switch)
            if V.switchable(row) and not self.ov_busy:
                activate = lambda r=row, value=not on: self._ov_set(r, value)
        built = self._tv_row(card, self._tv_lead(row), row["name"], words, tone=tone, trail=trail,
                             soon=row["state"] == "soon", activate=activate)
        if trail[-1].has_css_class("cn-tv-switch"):
            try:    # the switch is named by its row's title (GTK 4.14's reference lists)
                trail[-1].update_relation([Gtk.AccessibleRelation.LABELLED_BY], [Gtk.AccessibleList.new_from_list([built.cn_title])])
            except (AttributeError, TypeError):
                pass

    # ── pages ──────────────────────────────────────────────────────────────
    def tv_home_page(self) -> Gtk.Widget:
        scroller, box = self._tv_page_box()
        self._tv_hero(box)
        self._tv_heading(box, "Devices")
        box.append(self._tv_grid([self._tv_device_card(d) for d in self.ov["devices"]], 4, "cn-tv-devices"))
        found = self._ov_issues()
        if found:
            self._tv_heading(box, "Needs a look")
            card = self._tv_card(box)
            for issue in found:
                lead = _tile("cn-tv-lead", issue["icon"])
                lead.add_css_class(issue["k"])
                value = _label(issue["action"], "cn-tv-val")
                self._tv_row(card, lead, issue["title"], issue["detail"], trail=[value],
                             activate=lambda i=issue: self._ov_do(i["do"]))
        for title, rows in V.groups(self._ov_categories()):
            self._tv_heading(box, title, cols=True)
            card = self._tv_card(box)
            for row in rows:
                self._tv_category_row(card, row)
        tiles = []
        for key, title, name in TOGETHER:
            if key == "camera":
                continue        # a TV has no use for a phone's camera as a webcam here (tv.html)
            tile = Gtk.Button()
            tile.add_css_class("cn-tv-tile")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            inner.append(Gtk.Image(icon_name=ic(name), halign=Gtk.Align.START))
            inner.append(_label(title, "cn-tv-name", ellipsize=True))
            inner.append(_label(self._ov_tile_line(key), "cn-tv-meta", ellipsize=True))
            tile.set_child(inner)
            tile.update_property([Gtk.AccessibleProperty.LABEL], [title])
            tile.connect("clicked", lambda *_k, k=key: self._ov_together(k))
            tiles.append(tile)
        self._tv_heading(box, "Use them together")
        box.append(self._tv_grid(tiles, 5, "cn-tv-together"))
        if not self.tv_first_focus:
            self.tv_first_focus = True
            self._tv_hold_first_focus()
        return scroller

    def _tv_hold_first_focus(self) -> None:
        """Opening on Overview, the remote starts on Sync now (tv.html). Until the first key (or for a few seconds),
        the focus GTK hands on by itself, as the frame moves the page under the room, comes back to it."""
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda *_a: setattr(self, "tv_keyed", True) or False)
        self.add_controller(keys)
        since = GLib.get_monotonic_time()

        def changed(*_a):
            if getattr(self, "tv_keyed", False) or GLib.get_monotonic_time() - since > 5 * 1000000:
                self.disconnect(handler)
                return
            button = getattr(self, "tv_sync_button", None)
            focus = self.get_focus()
            if button is not None and focus is not button and focus is not None and focus.is_ancestor(self.content_bin):
                GLib.idle_add(lambda: (self._tv_focus_sync(), False)[1])
        handler = self.connect("notify::focus-widget", changed)
        GLib.timeout_add(400, lambda: (self._tv_focus_sync(), False)[1])

    def _tv_focus_sync(self) -> None:
        button = getattr(self, "tv_sync_button", None)
        if getattr(self, "tv_keyed", False) or button is None or not button.get_mapped() or not button.get_sensitive():
            return
        if self.get_focus() is not button:
            self.set_focus_visible(True)
            button.grab_focus()

    def tv_device_page(self, device_id: str) -> Gtk.Widget:
        device = next((d for d in self.ov["devices"] if d["device"] == device_id), None)
        if device is None:
            return self.tv_home_page()
        scroller, box = self._tv_page_box()
        header = Gtk.Box()
        header.add_css_class("cn-tv-dhd")
        header.append(_tile("cn-tv-dbig", V.icon(device)))
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        words.append(_label(device["name"], "cn-tv-h1", ellipsize=True))
        words.append(_label(V.tv_device_line(device, self._tv_here(capital=False)), "cn-tv-dline", wrap=True))
        header.append(words)
        box.append(header)
        for group_name, rows in V.groups(self._ov_categories()):
            shown = [row for row in rows if row["devices"].get(device["device"]) != "na"]
            if not shown:
                continue
            self._tv_heading(box, group_name)
            card = self._tv_card(box)
            for row in shown:
                kind = row["devices"].get(device["device"])
                self._tv_row(card, self._tv_lead(row), row["name"], STATUS.get(kind, STATUS[None]),
                             tone=kind if kind in {"wait", "bad"} else "", trail=[_mark(kind, device["name"])],
                             soon=row["state"] == "soon")
        return scroller

    def tv_account_page(self) -> Gtk.Widget:
        """The account on a TV: the desktop account page's parts at TV size (storage, the recovery key, Sync here)."""
        scroller, box = self._tv_page_box()
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        count = len(self.ov["devices"])
        header = Gtk.Box()
        header.add_css_class("cn-tv-dhd")
        header.append(_tile("cn-tv-dbig", "user"))
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        words.append(_label(self._account_name(), "cn-tv-h1", ellipsize=True))
        words.append(_label(f"Luma account · {count} {'device' if count == 1 else 'devices'}", "cn-tv-dline"))
        header.append(words)
        box.append(header)
        self._tv_heading(box, "Storage")
        card = self._tv_card(box)
        kinds = " · ".join(f"{k} {v}" for k, v, _f in storage["kinds"])
        self._tv_row(card, _tile("cn-tv-lead", "cloud"), f"{storage['used']} of {storage['quota']}", kinds)
        self._tv_heading(box, "Recovery key")
        card = self._tv_card(box)
        saved = (state.get("recovery") or {}).get("saved_at")
        self._tv_row(card, _tile("cn-tv-lead", "key-round"), "Recovery key",
                     f"Saved {V.ago(saved)}" if saved else "Not saved yet · the only way back if you lose every device",
                     tone="" if saved else "wait", trail=[_label("Show…" if saved else "Save key…", "cn-tv-val")],
                     activate=lambda: self._ov_settings("recovery"))
        self._tv_heading(box, "This TV" if self.ov_tv() else "This device")
        card = self._tv_card(box)
        chevron = Gtk.Image(icon_name=ic("chevron-right"))
        self._tv_row(card, _tile("cn-tv-lead", "sliders-horizontal"), f"Sync on {self._ov_me()['name']}",
                     "Turn it off in Settings › Luma account", trail=[chevron], activate=lambda: self._ov_settings("sync"))
        return scroller

    # ── App data ───────────────────────────────────────────────────────────
    def _tv_app_icon(self, app: str, size: int, css: str) -> Gtk.Widget:
        icon = self._app_icon(app, ic("app-window"), self._tv_px(size))
        if getattr(icon, "app_id", None) is None and not isinstance(icon, Gtk.Image):     # no icon of its own
            return _tile(css, "app-window")
        icon.add_css_class("cn-tv-app" if css == "cn-tv-lead" else "cn-tv-appbig")
        return icon

    def _tv_live(self, box: Gtk.Box, title: str | None, *, top: bool = False) -> LiveCard:
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if title:
            self._tv_heading(section, title)
        card = self._tv_card(section)
        if not title and not top:
            section.set_margin_top(self._tv_px(40))
        box.append(section)
        return LiveCard(section, card)

    def _tv_app_header(self, box: Gtk.Box, lead: Gtk.Widget, title: str) -> tuple:
        header = Gtk.Box()
        header.add_css_class("cn-tv-dhd")
        lead.set_valign(Gtk.Align.CENTER)
        header.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        name, line, under = _label(title, "cn-tv-h1", ellipsize=True), _label("", "cn-tv-dline", wrap=True), _label("", "cn-tv-dline", wrap=True)
        said = _said(line)
        for widget in (name, said, under):
            words.append(widget)
        header.append(words)
        box.append(header)
        return name, said, line, under

    def _tv_start(self, scroller: Gtk.Widget, card: LiveCard, key: str | None, on: bool = True) -> None:
        """A page opened with OK starts on its row ``key`` (its first, when that is gone); from the island the remote
        stays there."""
        def start() -> bool:
            row = card.rows.get(key) or next((r for r in card.rows.values() if r.get_focusable()), None)
            if row is not None and row.get_mapped():
                self.set_focus_visible(True)
                row.grab_focus()
            return False
        if on:
            GLib.timeout_add(60, start)

    def tv_apps_page(self) -> Gtk.Widget:
        scroller, box = self._ap_page(None)
        _name, said, line, _under = self._tv_app_header(box, _tile("cn-tv-dbig", "app-window"), "App data")
        _under.set_visible(False)
        cards, only, quiet = self._tv_live(box, None), self._tv_live(box, None), self._ap_quiet(box)

        def make(row: dict) -> TvLiveRow:
            return TvLiveRow(self._tv_app_icon(row["app"], 48, "cn-tv-lead"), [_label("", "cn-tv-val"), Gtk.Image(icon_name=ic("chevron-right"))],
                             lambda app=row["app"]: self.ov_go(f"app:{app}"))

        def say(made: TvLiveRow, row: dict) -> None:
            made.say(row["name"], *W.line(row, here="this TV"))
            count, value = row.get("versions") or 0, made.get_last_child().get_prev_sibling()
            value.set_label(f"{count} other {'version' if count == 1 else 'versions'}")
            value.set_visible(bool(count))

        def refresh() -> None:
            apps, devices = W.ordered(self._ap_rows()), (self.apps or {}).get("devices") or []
            _say_line(said, line, f"{len(apps)} {'app' if len(apps) == 1 else 'apps'} on this TV" if apps else "")
            cards.show([(r["app"], r) for r in apps], make, say)
            only.show([(d["device"], d) for d in devices],
                      lambda d: TvLiveRow(_tile("cn-tv-lead", self._ap_device_icon(d)), [_label("Remove from List", "cn-tv-val")],
                                          lambda: self._ap_remove_device(d)),
                      lambda made, d: made.say(W.only_on(d), W.names(d)))
            self._ap_say_quiet(quiet, self._ap_list_quiet(apps))
        scroller.cn_refresh = refresh
        refresh()
        came, self.tv_app = getattr(self, "tv_app", None), None
        self._tv_start(scroller, cards, came, bool(came))
        return scroller

    def tv_app_page(self, app: str) -> Gtk.Widget:
        """OK on a version opens what can be done with it under it; Back returns to the list, on this app's row."""
        scroller, box = self._ap_page(None)
        self.tv_app = app
        first = self._ap_row(app) or {"app": app, "name": ""}
        name, said, line, under = self._tv_app_header(box, self._tv_app_icon(app, 110, "cn-tv-dbig"), first["name"])
        told, here, kept = self._tv_live(box, None), self._tv_live(box, None), self._tv_live(box, "Other Versions")
        quiet = self._ap_quiet(box)

        def make_told(item: tuple) -> TvLiveRow:
            what, found = item
            if what == "said":
                return TvLiveRow(_tile("cn-tv-lead", "refresh-cw" if found["kind"] == "replaced" else "app-window"), [])
            if what == "use":
                return TvLiveRow(_tile("cn-tv-lead", "history"), [], lambda: self._ap_use(app, found["id"]), "act")
            return TvLiveRow(_tile("cn-tv-lead", "check"), [], lambda: self._ap_seen(app, found["id"]), "act")

        def say_told(made: TvLiveRow, item: tuple) -> None:
            what, found = item
            made.say(*((found["title"], found["body"]) if what == "said" else ("Switch Back",) if what == "use" else ("OK",)))
            made.set_focusable(what != "said")

        def make_here(key: str) -> TvLiveRow:
            if key == "room":
                return TvLiveRow(_tile("cn-tv-lead", "cloud"), [Gtk.Image(icon_name=ic("chevron-right"))], lambda: self.ov_go("account"))
            return TvLiveRow(_tile("cn-tv-lead", "refresh-cw"), [self._tv_switch({}, self._ap_on(app))],
                             lambda: self._ap_category_on() and not self.app_setting and self._ap_set(app, not self._ap_on(app)))

        def say_here(made: TvLiveRow, key: str) -> None:
            if key == "room":
                made.say("Storage", "See what uses your account")
                return
            made.say("Sync on this TV", "" if self._ap_category_on() else "App data is off on this TV")
            switch, on = made.get_last_child(), self._ap_on(app)
            (switch.add_css_class if on else switch.remove_css_class)("on")
            switch.update_state([Gtk.AccessibleState.CHECKED], [int(Gtk.AccessibleTristate.TRUE if on else Gtk.AccessibleTristate.FALSE)])

        def make_version(item: tuple) -> TvLiveRow:
            what, row = item
            key = row["id"]
            if what == "version":
                return TvLiveRow(_tile("cn-tv-lead", "history"), [Gtk.Image(icon_name=ic("chevron-down"))] if key else [],
                                 (lambda: self._ap_select(key)) if key else None)
            do = {"use": ("check", lambda: self._ap_use(app, key)), "files": ("folder-open", lambda: self._ap_files_of(app, key)),
                  "delete": ("trash-2", lambda: self._ap_delete(app, key))}[what]
            return TvLiveRow(_tile("cn-tv-lead", do[0]), [], do[1], "act", *(("danger",) if what == "delete" else ()))

        def say_version(made: TvLiveRow, item: tuple) -> None:
            what, row = item
            if what != "version":
                made.say({"use": "Use This Version", "files": "Show Files", "delete": "Delete…"}[what])
                return
            if not row["id"]:
                made.say("No other versions")
                return
            words = W.version(row, self._ap_my_name(), hours24=_hours24())
            made.say(words["title"] + (" (this TV)" if words["me"] else ""), "One moment…" if self.app_busy == (app, row["id"]) else words["line"])
            made.get_last_child().set_from_icon_name(ic("chevron-up" if self.ov_version == row["id"] else "chevron-down"))

        def refresh() -> None:
            row, versions = self._ap_row(app), self.app_versions.get(app)
            known = row is not None
            name.set_label((row or first)["name"])
            _say_line(said, line, *(W.line(row, here="this TV") if known else ("", "")))
            under.set_label(W.under(row) if known else "")
            under.set_visible(bool(under.get_label()))
            found = W.notice(row) if known else None
            told.show([(f"{what}:{found['id']}", (what, found)) for what in ("said", *(("use",) if found["kind"] == "replaced" else ()), "ok")]
                      if found else [], make_told, say_told)
            here.show(([("sync", "sync")] if known else []) + ([("room", "room")] if known and row.get("reason") == "no-room" else []),
                      make_here, say_here)
            rows = versions or ([{"id": ""}] if known and versions == [] else [])
            if self.ov_version and not any(v["id"] == self.ov_version for v in rows):
                self.ov_version = None
            items = []
            for version in rows:
                items.append((f"version:{version['id']}", ("version", version)))
                if version["id"] and version["id"] == self.ov_version and not self.app_busy:
                    items += [(f"{what}:{version['id']}", (what, version)) for what in ("use", *(("files",) if self._ap_files() else ()), "delete")]
            kept.show(items, make_version, say_version)
            self._ap_say_quiet(quiet, self._ap_app_quiet(known, versions))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, key, *_a: key in BACK_KEYS and (self.ov_go("apps") or True))
        scroller.add_controller(keys)
        scroller.cn_refresh = refresh
        refresh()
        if self.app_versions.get(app) is None:
            self._ap_read_versions(app)
        # On the notice's OK: a second press too many changes nothing.
        self._tv_start(scroller, told if told.rows else here, next((key for key in told.rows if key.startswith("ok:")), None))
        return scroller

    def tv_page(self, place: str) -> Gtk.Widget:
        self.tv_style()
        if place == "apps":
            return self.tv_apps_page()
        if place.startswith("app:"):
            return self.tv_app_page(place[4:])
        if place == "account":
            return self.tv_account_page()
        if place.startswith("dev:"):
            return self.tv_device_page(place[4:])
        return self.tv_home_page()
