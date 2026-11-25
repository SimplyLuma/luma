# SPDX-License-Identifier: Apache-2.0
"""Valet's sheet for a package file without a launcher, drawn (design S4; words: valet_kind).

The desktop body sits in the ticket's middle column, built from #537's parts: the option
cards and section heading of valet_access, its Never line. The phone draws the same sheet
in Valet's phone column with #537's radio rows. The Full control tag and its consequence
box are the Full access mark's amber, with `cpu`: never red, never a triangle.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk, Pango

from luma_appkit import icons
from luma_appkit.content_controls import Button, IconOnlyButton
from luma_appkit.lumaui import oklch_rgba
from luma_appkit.widgets import add_style_builder

from .valet_access import NEVER, install_access_style
from .valet_kind import UNCHANGED, Sheet

_AMBER = oklch_rgba(0.75, 0.13, 75)
# v73 --fill-1 (luma-73.css); @luma_fill is lighter (.038 dark, .04 light)
_FILL1_LIGHT = oklch_rgba(0.2, 0.01, 265, .05)
_FILL1_DARK = "rgba(255, 255, 255, 0.06)"
_STYLE = f"""
/* ak.css boxes on --fill-1 */
.valet-kind-plain, .valet-kind-no, .valet-kind-svc, .valet-kind-cmd {{ background: {_FILL1_LIGHT}; }}
.luma-treatment-dark .valet-kind-plain, .luma-treatment-dark .valet-kind-no, .luma-treatment-dark .valet-kind-svc,
.luma-treatment-dark .valet-kind-cmd {{ background: {_FILL1_DARK}; }}
/* ak.css .ak-ctl: the Full control tag, the Full access mark's amber with cpu */
.valet-kind-ctl {{ padding: 1px 7px 1px 5px; border-radius: 6px; border-spacing: 4px; margin-right: 3px;
  color: {oklch_rgba(0.5, 0.12, 65)}; background: {oklch_rgba(0.75, 0.13, 75, .2)}; }}
.luma-treatment-dark .valet-kind-ctl {{ color: {oklch_rgba(0.82, 0.12, 75)}; background: {oklch_rgba(0.75, 0.13, 75, .14)}; }}
.valet-kind-ctl > label {{ font-size: 10.5px; font-weight: 650; line-height: 15px; color: inherit; }}
.valet-kind-ctl > image {{ -gtk-icon-size: 11px; color: inherit; }}
.valet-kind-line > label {{ font-size: 12.5px; line-height: 17px; color: @luma_muted; }}
.valet-kind-file {{ margin-top: 3px; font-size: 12px; line-height: 16px; color: @luma_muted; }}
/* .vlic.ak-plain: a package that won't be installed, no colour */
.valet-kind-plain {{ box-shadow: inset 0 0 0 1px @luma_border; }}
.valet-kind-plain > image {{ color: @luma_muted; }}
/* .ak-no: one neutral card */
.valet-kind-no {{ margin-top: 22px; padding: 14px 16px 13px; border-radius: 14px; }}
.valet-kind-no-head {{ border-spacing: 8px; }}
.valet-kind-no-head > image {{ -gtk-icon-size: 16px; color: @luma_muted; }}
.valet-kind-no-head > label {{ font-size: 14px; line-height: 20px; font-weight: 650; color: @luma_ink; }}
.valet-kind-no > label {{ margin-top: 6px; font-size: 13px; line-height: 19px; color: @luma_ink_secondary; }}
.valet-kind-no > label.alt {{ color: @luma_ink; }}
.valet-kind-no > label.quiet {{ margin-top: 8px; font-size: 12.5px; line-height: 18px; color: @luma_muted; }}
/* .ak-note: the classifier's notice, an info line */
.valet-kind-note {{ margin-top: 26px; border-spacing: 8px; }}
.valet-kind-note > image {{ -gtk-icon-size: 15px; color: @luma_muted; margin-top: 1px; }}
.valet-kind-note > label {{ font-size: 12.5px; line-height: 18px; color: @luma_ink_secondary; }}
/* .ap-opt.ak-f: a full-control card's glyphs in amber */
.valet-level.full image {{ color: {oklch_rgba(0.55, 0.12, 65)}; }}
.luma-treatment-dark .valet-level.full image {{ color: {oklch_rgba(0.82, 0.12, 75)}; }}
/* .ak-conseq: the Full access box, with cpu */
.valet-kind-conseq {{ margin-top: 28px; padding: 13px 15px 12px; border-radius: 14px;
  background: {oklch_rgba(0.75, 0.13, 75, .1)}; box-shadow: inset 0 0 0 1px {oklch_rgba(0.75, 0.13, 75, .25)}; }}
.valet-kind-conseq-head {{ border-spacing: 7px; }}
.valet-kind-conseq-head > image {{ -gtk-icon-size: 15px; color: {oklch_rgba(0.55, 0.12, 65)}; }}
.luma-treatment-dark .valet-kind-conseq-head > image {{ color: {oklch_rgba(0.82, 0.12, 75)}; }}
.valet-kind-conseq-head > label {{ font-size: 13px; line-height: 19px; font-weight: 650; color: @luma_ink; }}
.valet-kind-conseq label.item {{ font-size: 12.5px; line-height: 18px; color: @luma_ink_secondary; }}
/* li::marker: Chromium's 4 px disc, centred 7 px into the 20 px gutter and 9.3 px below the line top; a • glyph sat 3 px right and drew 2.6 px */
.valet-kind-conseq .disc {{ margin: 7px 0 0 5px; min-width: 4px; min-height: 4px; border-radius: 999px; background: @luma_ink_secondary; }}
.valet-kind-conseq .items {{ margin-top: 6px; border-spacing: 2px; }}
.valet-kind-conseq label.after {{ margin-top: 8px; font-size: 12.5px; line-height: 18px; color: @luma_muted; }}
/* .ak-done: the command is the result */
.valet-kind-done {{ margin-top: 22px; }}
.valet-kind-ok {{ border-spacing: 8px; }}
.valet-kind-ok > image {{ -gtk-icon-size: 17px; color: {oklch_rgba(0.74, 0.14, 150)}; }}
/* .ak-ok.ak-wait: added, waiting for a restart (rotate-ccw in the Full control amber) */
.valet-kind-ok.wait > image {{ color: {oklch_rgba(0.55, 0.12, 65)}; }}
.luma-treatment-dark .valet-kind-ok.wait > image {{ color: {oklch_rgba(0.82, 0.12, 75)}; }}
/* .ak-svc: the service row after a full-control install */
.valet-kind-svc {{ margin-top: 12px; padding: 11px 16px; border-radius: 12px; border-spacing: 12px; }}
.valet-kind-svc > image {{ -gtk-icon-size: 17px; color: @luma_muted; }}
.valet-kind-svc label.name {{ font-family: "IBM Plex Mono", monospace; font-size: 14px; line-height: 20px; font-weight: 500; color: @luma_ink; }}
.valet-kind-svc label.state {{ font-size: 12.5px; line-height: 18px; color: @luma_muted; }}
/* .ak-route: one sandboxed route, said in a line: a hairline frame, no tick, no hover */
.valet-kind-route {{ padding: 12px 14px; border-radius: 13px; border-spacing: 11px; box-shadow: inset 0 0 0 1px @luma_border; }}
.valet-kind-route > image {{ -gtk-icon-size: 17px; color: @luma_muted; margin-top: 1px; }}
.valet-kind-route label.title {{ font-size: 13px; line-height: 19px; font-weight: 600; color: @luma_ink; }}
.valet-kind-route label.detail {{ font-size: 12px; line-height: 17px; color: @luma_muted; }}
.valet-phone .valet-kind-one {{ margin: 4px 0 0; }}
.valet-phone .valet-kind-one .valet-access-heading {{ margin: 0 4px 9px; }}
.valet-phone .valet-kind-route {{ margin: 0 4px; }}
.valet-kind-ok > label {{ font-size: 14px; line-height: 20px; font-weight: 650; color: @luma_ink; }}
.valet-kind-cmd {{ margin-top: 12px; padding: 10px 10px 10px 16px; border-radius: 12px; border-spacing: 10px; }}
.valet-kind-cmd > label.cmd {{ font-family: "IBM Plex Mono", monospace; font-size: 17px; line-height: 22px; font-weight: 500; color: @luma_ink; }}
.valet-kind-cmd > label.more {{ font-size: 12.5px; color: @luma_muted; }}
.valet-kind-done > label.quiet {{ margin-top: 8px; font-size: 12.5px; line-height: 18px; color: @luma_muted; }}
/* the primary while no route is chosen: dimmed (.ak-bar .bt.key.off), never hidden */
.valet-kind-off {{ opacity: .45; }}
/* phone (.ap-ph): the em on its own line, the boxes on the 4 px inset */
/* .ak-phem sits 4 px under an 18.2 px .vlp-h; Valet's heading line is 19 */
.valet-kind-phem {{ margin: 3px 4px 0; font-size: 12px; line-height: 17px; color: @luma_muted; }}
.valet-phone .valet-kind-note {{ margin: 14px 4px 0; }}
.valet-phone .valet-kind-conseq {{ margin: 16px 4px 0; }}
.valet-phone .valet-kind-done {{ margin: 18px 4px 0; }}
/* kind.html .vlp-hd: the h1's 36.4 px line, then the kind words at 12.5 px in ink-3, 4 px under it */
.valet-phone-head.kind label.lumaui-t-page-title {{ min-height: 36px; }}
.valet-phone .valet-kind-line {{ border-spacing: 5px; margin-top: 4px; }}
.valet-phone .valet-kind-line > label {{ font-size: 12.5px; line-height: 18px; color: @luma_muted; }}
"""
_style_loaded: set[int] = set()


def install_kind_style() -> None:
    install_access_style()
    display = Gdk.Display.get_default()
    if display is None or id(display) in _style_loaded:
        return
    add_style_builder(lambda _appearance: _STYLE)
    _style_loaded.add(id(display))


def _label(text: str, css: str = "", *, wrap: bool = False, xalign: float = 0) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=xalign, wrap=wrap)
    if wrap:
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    for name in css.split():
        label.add_css_class(name)
    return label


def control_tag() -> Gtk.Box:
    """The Full control tag (.ak-ctl): cpu and "Full control", in amber."""
    install_kind_style()
    tag = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER)
    tag.set_name("vl-kind-ctl")
    tag.add_css_class("valet-kind-ctl")
    tag.append(icons.image("cpu", pixel_size=11))
    tag.append(_label("Full control"))
    return tag


def kind_line(sheet: Sheet, *, phone: bool = False) -> Gtk.Box:
    """The header's kind line: the tag once a full-control route is chosen, then the words."""
    install_kind_style()
    line = Gtk.Box(spacing=0, halign=Gtk.Align.CENTER if phone else Gtk.Align.START)
    line.set_name("vl-kind-line")
    line.add_css_class("valet-kind-line")
    if sheet.full_control:
        line.append(control_tag())
    words = _label(sheet.kind_line(phone))
    words.set_ellipsize(Pango.EllipsizeMode.END)
    line.append(words)
    return line


def plain_tile(size: int, radius: int) -> Gtk.Widget:
    """.vlic.ak-plain: fill, hairline, `package` in ink-3 at 44 %."""
    install_kind_style()
    tile = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    tile.set_name("vl-kind-plain")
    tile.add_css_class("valet-kind-plain")
    tile.set_size_request(size, size)
    tile.set_overflow(Gtk.Overflow.HIDDEN)
    provider = Gtk.CssProvider()
    provider.load_from_string(f"box {{ border-radius: {radius}px; }}")
    tile.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
    glyph = icons.image("package", pixel_size=round(size * .44))
    glyph.set_hexpand(True)
    glyph.set_halign(Gtk.Align.CENTER)
    glyph.set_valign(Gtk.Align.CENTER)
    tile.append(glyph)
    return tile


def _no_card(sheet: Sheet, phone: bool) -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    card.set_name("vl-kind-no")
    card.add_css_class("valet-kind-no")
    head = Gtk.Box(spacing=0)
    head.add_css_class("valet-kind-no-head")
    head.append(icons.image(sheet.icon, pixel_size=16))
    head.append(_label(sheet.headline, wrap=True))
    card.append(head)
    card.append(_label(sheet.reason_phone if phone else sheet.reason, "reason", wrap=True))
    alternative = sheet.alternative_phone if phone else sheet.alternative
    if alternative:
        card.append(_label(alternative, "alt", wrap=True))
    card.append(_label(UNCHANGED, "quiet", wrap=True))
    return card


def _note(text: str) -> Gtk.Box:
    note = Gtk.Box(spacing=0)
    note.set_name("vl-kind-note")
    note.add_css_class("valet-kind-note")
    glyph = icons.image("info", pixel_size=15)
    glyph.set_valign(Gtk.Align.START)
    note.append(glyph)
    words = _label(text, wrap=True)
    words.set_hexpand(True)
    note.append(words)
    return note


def _conseq(sheet: Sheet, phone: bool) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.set_name("vl-kind-conseq")
    box.add_css_class("valet-kind-conseq")
    head = Gtk.Box(spacing=0)
    head.add_css_class("valet-kind-conseq-head")
    head.append(icons.image("cpu", pixel_size=15))
    head.append(_label(sheet.consequences[0], wrap=True))
    box.append(head)
    items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    items.add_css_class("items")
    for text in sheet.consequences[1:]:
        # ul { padding-left: 20px }: the disc in the 20 px gutter, the words after it.
        item = Gtk.Box(spacing=0)
        gutter = Gtk.Box()
        gutter.set_size_request(20, -1)
        disc = Gtk.Box()
        disc.add_css_class("disc")
        disc.set_halign(Gtk.Align.START)
        disc.set_valign(Gtk.Align.START)
        gutter.append(disc)
        item.append(gutter)
        words = _label(text, "item", wrap=True)
        words.set_hexpand(True)
        item.append(words)
        items.append(item)
    box.append(items)
    box.append(_label(sheet.after_phone if phone else sheet.after, "after", wrap=True))
    return box


def _never(phone: bool) -> Gtk.Box:
    never = Gtk.Box(spacing=0)
    never.set_name("vl-phone-never" if phone else "vl-never")
    never.add_css_class("valet-phone-never" if phone else "valet-never")
    lock = icons.image("lock", pixel_size=14)
    lock.set_valign(Gtk.Align.START)
    never.append(lock)
    line = _label(NEVER, "never", wrap=True)
    line.set_hexpand(True)
    if phone:
        line.set_max_width_chars(1)
    never.append(line)
    return never


def _done(sheet: Sheet, phone: bool, on_copy: Callable[[], None]) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.set_name("vl-kind-done")
    box.add_css_class("valet-kind-done")
    ok = Gtk.Box(spacing=0)
    ok.add_css_class("valet-kind-ok")
    if sheet.waits:
        ok.add_css_class("wait")
    ok.append(icons.image("rotate-ccw" if sheet.waits else "circle-check", pixel_size=17))
    ok.append(_label(sheet.status, wrap=True))
    box.append(ok)
    if sheet.service:
        box.append(_service(sheet, phone))
    else:
        box.append(_well(sheet, phone, on_copy))
    if sheet.after_phone if phone else sheet.after:
        box.append(_label(sheet.after_phone if phone else sheet.after, "quiet", wrap=True))
    return box


def _service(sheet: Sheet, phone: bool) -> Gtk.Box:
    row = Gtk.Box(spacing=0)
    row.set_name("vl-kind-svc")
    row.add_css_class("valet-kind-svc")
    row.append(icons.image("activity", pixel_size=17))
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, valign=Gtk.Align.CENTER)
    words.append(_label(sheet.service, "name"))
    words.append(_label(sheet.service_state_phone if phone else sheet.service_state, "state", wrap=True))
    row.append(words)
    return row


def _well(sheet: Sheet, phone: bool, on_copy: Callable[[], None]) -> Gtk.Box:
    well = Gtk.Box(spacing=0)
    well.set_name("vl-kind-cmd")
    well.add_css_class("valet-kind-cmd")
    command = _label(sheet.command, "cmd")
    command.set_selectable(True)
    command.set_ellipsize(Pango.EllipsizeMode.END)
    well.append(command)
    more = _label(f"and {sheet.more} more" if sheet.more else "", "more")
    more.set_visible(bool(sheet.more))
    more.set_hexpand(True)
    command.set_hexpand(not sheet.more)
    well.append(more)
    copy = (IconOnlyButton("copy", "Copy", size="row", on_click=on_copy) if phone
            else Button("Copy", variant="plain", size="sm", icon="copy", on_click=on_copy))
    copy.set_name("vl-kind-copy")
    copy.set_valign(Gtk.Align.CENTER)
    well.append(copy)
    return well


def _one_route(sheet: Sheet, phone: bool) -> Gtk.Box:
    """S4.5: one sandboxed route is no choice. "How it runs", then the route in one plain line."""
    choice = sheet.choices[0]
    section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    section.set_name("vl-kind-one")
    section.add_css_class("valet-access-section")
    section.add_css_class("first")
    section.add_css_class("valet-kind-one")
    heading = Gtk.Box(spacing=0)
    heading.add_css_class("valet-access-heading")
    heading.append(_label(sheet.title, "title"))
    section.append(heading)
    route = Gtk.Box(spacing=0)
    route.set_name("vl-kind-route")
    route.add_css_class("valet-kind-route")
    glyph = icons.image(choice.icon, pixel_size=17)
    glyph.set_valign(Gtk.Align.START)
    route.append(glyph)
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, hexpand=True)
    words.append(_label(choice.title, "title", wrap=True))
    words.append(_label(choice.detail_phone if phone else choice.detail, "detail", wrap=True))
    route.append(words)
    route.update_property([Gtk.AccessibleProperty.LABEL], [choice.title])
    section.append(route)
    return section


class KindBody(Gtk.Box):
    """The desktop body in the ticket's middle column: the card, or the ask, or done."""

    MAX_WIDTH = 600

    def __init__(self) -> None:
        install_kind_style()
        super().__init__(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.START)
        self.set_name("vl-kind")
        self.sheet: Sheet | None = None
        self.cards: dict[str, Gtk.ToggleButton] = {}

    def set_sheet(self, sheet: Sheet | None, on_choose: Callable[[str], None] | None = None,
                  on_copy: Callable[[], None] | None = None) -> None:
        while (child := self.get_first_child()) is not None:
            self.remove(child)
        self.cards = {}
        self.sheet = sheet
        self.set_visible(sheet is not None)
        if sheet is None:
            return
        if sheet.state == "no":
            self.append(_no_card(sheet, False))
        elif sheet.state == "done":
            self.append(_done(sheet, False, on_copy or (lambda: None)))
        elif sheet.single:
            self.append(_one_route(sheet, False))
            if sheet.notice:
                self.append(_note(sheet.notice))
            if sheet.never:
                self.append(_never(False))
        else:
            self._draw_ask(sheet, on_choose or (lambda _kind: None))

    def _draw_ask(self, sheet: Sheet, on_choose: Callable[[str], None]) -> None:
        from .valet_access import _Strut  # the #537 block width
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        section.set_name("vl-kind-ask")
        section.add_css_class("valet-access-section")
        section.add_css_class("first")
        heading = Gtk.Box(spacing=0)
        heading.add_css_class("valet-access-heading")
        heading.append(_label(sheet.title, "title"))
        heading.append(_label(sheet.em, "note"))
        section.append(heading)
        row = Gtk.Box(spacing=0, homogeneous=True, halign=Gtk.Align.START)
        row.set_name("vl-kind-options")
        row.add_css_class("valet-levels")
        # ak.css: one card is at most 360 wide; two share the column.
        row.set_size_request(360 if len(sheet.choices) == 1 else -1, -1)
        if len(sheet.choices) > 1:
            row.set_halign(Gtk.Align.FILL)
            section.prepend(_Strut(569))
        group = None
        for choice in sheet.choices:
            on = choice.kind == sheet.chosen
            button = Gtk.ToggleButton(active=on)
            button.add_css_class("valet-level")
            if choice.full_control:
                button.add_css_class("full")
            button.set_name("vl-kind-opt-" + choice.kind)
            if group is None:
                group = button
            else:
                button.set_group(group)
            overlay = Gtk.Overlay()
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, valign=Gtk.Align.START)
            body.add_css_class("valet-level-body")
            glyph = icons.image(choice.icon, pixel_size=17)
            glyph.set_halign(Gtk.Align.START)
            body.append(glyph)
            body.append(_label(choice.title, "valet-level-title", wrap=True))
            body.append(_label(choice.detail, "valet-level-detail", wrap=True))
            overlay.set_child(body)
            tick = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.START)
            tick.add_css_class("valet-level-tick")
            mark = icons.image("check", pixel_size=11)
            mark.set_hexpand(True)
            mark.set_halign(Gtk.Align.CENTER)
            tick.append(mark)
            tick.set_visible(on)
            tick.set_can_target(False)
            overlay.add_overlay(tick)
            button.set_child(overlay)
            button.update_property([Gtk.AccessibleProperty.LABEL], [choice.title])
            # A lone card (only full control) starts unselected; a tap selects it.
            button.connect("toggled", lambda b, kind=choice.kind: b.get_active() and kind != sheet.chosen
                           and on_choose(kind))
            self.cards[choice.kind] = button
            row.append(button)
        section.append(row)
        self.append(section)
        if sheet.notice:
            self.append(_note(sheet.notice))
        if sheet.consequences:
            self.append(_conseq(sheet, False))
        if sheet.never:
            self.append(_never(False))


def draw_phone(page, sheet: Sheet, on_choose: Callable[[str], None], on_copy: Callable[[], None]) -> None:
    """The sheet in Valet's phone column (.ap-ph), after its header."""
    install_kind_style()
    column = page.column
    if sheet.state == "no":
        column.append(_no_card(sheet, True))
        return
    if sheet.state == "done":
        column.append(_done(sheet, True, on_copy))
        return
    if sheet.single:
        column.append(_one_route(sheet, True))
        if sheet.notice:
            column.append(_note(sheet.notice))
        if sheet.never:
            column.append(_never(True))
        return
    page._access_heading(sheet.title)
    column.append(_label(sheet.em, "valet-kind-phem", wrap=True))
    rows = page._list("vl-phone-kind")
    for choice in sheet.choices:
        on = choice.kind == sheet.chosen
        row = page._choice_row(choice.icon, choice.title, choice.detail_phone, page._radio(on),
                               role=Gtk.AccessibleRole.RADIO, checked=on,
                               on_click=lambda kind=choice.kind: kind != sheet.chosen and on_choose(kind))
        row.set_name("vl-phone-kind-" + choice.kind)
        if choice.full_control:
            row.add_css_class("full")
        rows.append(row)
    if sheet.notice:
        column.append(_note(sheet.notice))
    if sheet.consequences:
        column.append(_conseq(sheet, True))
    if sheet.never:
        column.append(_never(True))
