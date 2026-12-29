# SPDX-License-Identifier: Apache-2.0
"""Luma Connect's places (Design Center a416803, mockups/apps/connect): the account, Overview and every device.

Read from org.projectluma.ConnectSync1 (GetState) and its read-only Overview interface; the words come from
connect_overview.py. Switches: Prairie rows through luma-connect-sync (cloud_sync.set_service), the rest through
ConnectSync1.SetCategory. The action bar (LumaUI ActionCenter) holds Sync now and Add a device, and grows into a
selected category's actions: "Keep this computer's own" (a quiet stop, nothing deleted), Open <app>, Done.

The pages are the mockup's Settings page parts (.cfpage .cfgrp .cfcard .cfrow .cfri) with Connect Sync's hero,
quota and lock line, built from plain boxes and styled by style() at the mockup's computed values (1180x740).
"""
from __future__ import annotations

import json
import time

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .i18n import _
from . import connect_overview as V
from .connect_view import answerable, held_rows, held_types

# A category here → the services behind it, where the names differ.
SERVICES = {"messages": ("messages", "calls"), "clocks": ("world-clocks",), "weather": ("weather-places",),
            "books": ("leaf-books",), "music": ("tide-sources",)}

HELD_TYPES = {"apps", "app_data", "passwords", "wifi", "continue"}      # categories named like their data type; the rest are settings
SYNC_BUS = "org.projectluma.ConnectSync1"
SYNC_PATH = "/org/projectluma/ConnectSync1"
OVERVIEW = "org.projectluma.ConnectSync1.Overview"
APP_ICONS = {"cast": "luma-connect-cast-symbolic", "cloud-upload": "luma-connect-cloud-upload-symbolic",
             "external-link": "luma-connect-external-symbolic", "bell-ring": "luma-connect-ring-symbolic"}
TOGETHER = (("continue", "Continue", "square-stack"), ("clipboard", "Clipboard", "clipboard"),
            ("camera", "Phone camera", "camera"), ("nearby", "Nearby", "radar"), ("cast", "Cast", "cast"))


def style(appearance: dict) -> str:
    """Connect's own composition. Colours the kit has are its tokens; the sync marks are Connect Sync's
    (cs.css: one value in both appearances)."""
    dark = appearance.get("light_ink", False) or appearance.get("name") in ("dark", "glass", "high-contrast")
    tones = ('@define-color cn_fill alpha(white, 0.07); @define-color cn_hair alpha(white, 0.075);'
             '@define-color cn_prog #79b6f4; @define-color cn_kind #a98ae0;' if dark else
             '@define-color cn_fill alpha(#15171c, 0.05); @define-color cn_hair alpha(#15171c, 0.09);'
             '@define-color cn_prog #3284d0; @define-color cn_kind #8d6fcf;')
    extra = '' if dark else ('window.cn box.cn-seen > label { font-weight: 600; }'
                             'window.cn button.cn-float image { color: @luma_ink; }')
    return tones + '''
@define-color cn_ok #69c27e; @define-color cn_warn #f2af48; @define-color cn_bad #f66d67;
window.cn box.cn-pagebox { padding: 26px 32px 120px; color: @luma_ink; }
window.cn.cn-phone box.cn-pagebox { padding: 102px 16px 140px; }
window.cn label.cn-dim { color: @luma_muted; }
window.cn label.cn-mid { color: @luma_ink_secondary; }
window.cn .cn-welcome-row, .cn-welcome-row { padding: 12px 14px; border-radius: 14px; background: alpha(@luma_ink, .06); }

/* the hero: Connect Sync's state, quota and lock line (cs.css) */
window.cn box.cn-hero { padding: 20px; border-radius: 18px; background: @luma_well;
  box-shadow: inset 0 0 0 1px @luma_well_ring, inset 0 1px 2px @luma_well_shade, 0 1px 0 @luma_well_lip; }
window.cn box.cn-hero > box.cn-hero-line { border-spacing: 14px; }
window.cn box.cn-st { min-width: 44px; min-height: 44px; border-radius: 12px; background: @cn_fill; }
window.cn box.cn-st image { color: @cn_ok; }
window.cn box.cn-st.warn image { color: @cn_warn; }
window.cn box.cn-st.spin image, window.cn box.cn-st.spin { color: @cn_prog; }
window.cn box.cn-st.dim image { color: @luma_muted; }
window.cn label.cn-hero-title { font-size: 16px; font-weight: 650; letter-spacing: -0.16px; line-height: 23px; }
window.cn label.cn-hero-line { font-size: 12.5px; line-height: 18px; }
window.cn box.cn-quota { margin-top: 20px; } /* the hero grid's 4 row gap and the quota's 16 */
window.cn .cn-trough { min-height: 6px; border-radius: 3px; background: @luma_well;
  box-shadow: inset 0 0 0 1px @luma_well_shade, inset 0 1px 1px alpha(black, 0.3); }
window.cn .cn-trough > box { min-height: 6px; border-radius: 3px; background: @cn_prog; }
window.cn box.cn-quota-line { margin-top: 7px; }
window.cn label.cn-12 { font-size: 12px; font-weight: 400; line-height: 17px; }
window.cn label.cn-12s { font-size: 12px; line-height: 17px; letter-spacing: 0.12px; }
window.cn box.cn-lock { margin: 12px 4px 0; border-spacing: 7px; }
window.cn box.cn-lock image { color: @cn_ok; }
window.cn label.cn-open { margin: 2px 4px 0 25px; }

/* groups, cards, rows (v70 .cfgrp h6, .cfcard, .cfrow, .cft, .cfri) */
window.cn box.cn-grp { margin-top: 26px; }
window.cn box.cn-grp.first { margin-top: 0; }
window.cn box.cn-h6 { min-height: 24px; margin: 0 4px 8px; }
window.cn label.cn-h6-label { font-size: 12px; font-weight: 600; letter-spacing: 0.12px; line-height: 17px; color: @luma_muted; }
window.cn box.cn-cols { margin-right: 72px; border-spacing: 8px; }
window.cn.cn-phone box.cn-cols { margin-right: 68px; border-spacing: 4px; }
window.cn box.cn-cols image { color: @luma_muted; }
window.cn box.cn-card { border-radius: 16px; box-shadow: inset 0 0 0 1px @cn_hair; }
window.cn box.cn-row { min-height: 34px; padding: 9px 16px; border-spacing: 12px; border-radius: 0; }
window.cn box.cn-row.after { padding-top: 8px; }
window.cn box.cn-rule { min-height: 1px; margin: 0 16px; background: @cn_hair; }
window.cn box.cn-row.cat { border-radius: 12px; }
window.cn box.cn-row.cat:hover { background: alpha(@cn_fill, 0.6); }
window.cn box.cn-row.cat.sel { background: @cn_fill; box-shadow: inset 0 0 0 1.5px @cn_prog; }
window.cn label.cn-row-title { font-size: 13px; font-weight: 500; line-height: 18px; }
window.cn label.cn-row-sub { margin-top: 2px; font-size: 12px; letter-spacing: 0.12px; line-height: 16px; color: @luma_muted; }
window.cn label.cn-row-sub.wait { color: @cn_warn; }
window.cn label.cn-row-sub.bad { color: @cn_bad; }
window.cn box.cn-row.soon label.cn-row-title, window.cn box.cn-row.soon .cn-lead { opacity: 0.55; }
window.cn box.cn-ri { min-width: 30px; min-height: 30px; border-radius: 9px; background: @cn_fill; }
window.cn box.cn-ri image { color: @luma_ink_secondary; }
window.cn box.cn-ri.bad image { color: @cn_bad; }
window.cn box.cn-ri.warn image, window.cn box.cn-ri.wait image { color: @cn_warn; }
window.cn .cn-app { min-width: 30px; min-height: 30px; border-radius: 8px; }
window.cn box.cn-trail { border-spacing: 8px; }
window.cn switch.cn-dis { opacity: 0.4; }
/* the bar's word-alone key is v73 .bt.pri (0 14), the kit's word button 12 a side */
window.cn .lumaui-action-center button.primary.text-button { padding-left: 14px; padding-right: 14px; }
window.cn button.cn-key-sm { font-size: 12px; letter-spacing: -0.12px; }
window.cn image.cn-dim { color: @luma_muted; }
window.cn label.cn-red { color: @cn_bad; }

/* one mark per device, in the devices' order */
window.cn box.cn-dots { margin-right: 14px; border-spacing: 8px; }
window.cn.cn-phone box.cn-dots { margin-right: 10px; border-spacing: 4px; }
window.cn box.cn-c { min-width: 14px; min-height: 14px; }
window.cn box.cn-c > box { min-width: 8px; min-height: 8px; margin: 3px; border-radius: 4px; }
window.cn box.cn-c.k-ok > box { background: @cn_ok; }
window.cn box.cn-c.k-wait > box { background: @cn_warn; }
window.cn box.cn-c.k-bad > box { background: @cn_bad; }
window.cn box.cn-c.k-own > box { box-shadow: inset 0 0 0 1.5px @cn_ok; }
window.cn box.cn-c.k-paused > box, window.cn box.cn-c.k-new > box { box-shadow: inset 0 0 0 1.5px @luma_muted; }
window.cn box.cn-c.k-soon > box { min-height: 2px; margin: 6px 3px; border-radius: 1px; background: @luma_muted; opacity: 0.6; }
window.cn flowbox.cn-legend { margin: 12px 6px 0; }
window.cn flowbox.cn-legend box, window.cn flowbox.cn-kinds > flowboxchild > box { border-spacing: 4px; }
window.cn flowbox.cn-legend > flowboxchild, window.cn flowbox.cn-kinds > flowboxchild { padding: 0; min-width: 0; min-height: 0; background: none; }

/* devices and shortcuts */
window.cn button.cn-dev, window.cn button.cn-tile { padding: 14px; border-radius: 16px; border: none; min-height: 0; }
window.cn button.cn-dev { background: @luma_well;
  box-shadow: inset 0 0 0 1px @luma_well_ring, inset 0 1px 2px @luma_well_shade, 0 1px 0 @luma_well_lip; }
window.cn button.cn-dev:hover { background: alpha(@cn_fill, 1); }
window.cn button.cn-dev.me { box-shadow: inset 0 0 0 1px @luma_well_ring, inset 0 1px 2px @luma_well_shade, 0 1px 0 @luma_well_lip,
  inset 0 0 0 1.5px @cn_prog; }
window.cn button.cn-tile { background: @luma_chip;
  box-shadow: inset 0 1px 0 @luma_chip_highlight, 0 0 0 1px @luma_chip_ring, 0 1px 2px @luma_chip_shadow, 0 3px 8px -3px @luma_chip_drop; }
window.cn button.cn-dev > box, window.cn button.cn-tile > box { border-spacing: 2px; }
window.cn box.cn-dic { min-width: 38px; min-height: 38px; border-radius: 11px; background: @cn_fill; }
window.cn overlay.cn-dicwrap { margin-bottom: 6px; }
window.cn box.cn-dic image, window.cn button.cn-tile image { color: @luma_ink_secondary; }
window.cn button.cn-tile image { margin-bottom: 10px; }
window.cn box.cn-on { min-width: 10px; min-height: 10px; border-radius: 5px; background: @luma_muted; }
window.cn box.cn-on.on { background: @cn_ok; }
window.cn label.cn-card-name { font-size: 13px; font-weight: 600; line-height: 19px; color: @luma_ink; }
window.cn label.cn-card-line { font-size: 11.5px; font-weight: 400; line-height: 17px; color: @luma_muted; }
window.cn label.cn-card-line.mid { color: @luma_ink_secondary; }

/* a device's page and the account's (cn-dhd, cn-big, cn-store) */
window.cn box.cn-dhd { border-spacing: 18px; } /* its 6 below collapses into the next group's 26 */
window.cn label.cn-dhd-title { font-size: 26px; font-weight: 700; letter-spacing: -0.52px; line-height: 38px; color: @luma_ink; }
window.cn.cn-phone label.cn-dhd-title { font-size: 22px; letter-spacing: -0.44px; line-height: 31px; }
window.cn label.cn-dhd-line { margin-top: 3px; font-size: 13px; line-height: 19px; color: @luma_muted; }
window.cn label.cn-me-chip { margin-left: 6px; padding: 1px 6px; border-radius: 5px; font-size: 10.5px; font-weight: 650;
  background: @cn_fill; color: @luma_ink_secondary; }
window.cn box.cn-big { min-width: 64px; min-height: 64px; border-radius: 18px; background: @luma_well;
  box-shadow: inset 0 0 0 1px @luma_well_ring, inset 0 1px 2px @luma_well_shade, 0 1px 0 @luma_well_lip; }
window.cn.cn-phone box.cn-big { min-width: 52px; min-height: 52px; border-radius: 15px; }
window.cn box.cn-big image { color: @luma_ink_secondary; }
window.cn .cn-av { min-width: 56px; min-height: 56px; border-radius: 28px; }
window.cn .cn-av label { font-size: 20px; font-weight: 600; }
window.cn label.cn-note { margin: 10px 6px 0; font-size: 12px; line-height: 17px; color: @luma_muted; }
window.cn label.cn-store-total { font-size: 22px; font-weight: 700; letter-spacing: -0.44px; line-height: 31px; }
window.cn label.cn-store-of { font-size: 14px; font-weight: 500; letter-spacing: -0.44px; color: @luma_muted; } /* the total's tracking, inherited */
window.cn box.cn-stack { min-height: 8px; margin: 12px 0 10px; border-radius: 4px; background: @luma_control_fill; border-spacing: 2px; }
window.cn box.cn-stack > box { min-height: 8px; }
window.cn .s0 { background: @cn_prog; } window.cn .s1 { background: @cn_kind; } window.cn .s2 { background: @luma_muted; }
window.cn .s3 { background: #4bb4a8; } window.cn .s4 { background: #d8a24a; }
window.cn flowbox.cn-kinds > flowboxchild > box { border-spacing: 6px; }
window.cn flowbox.cn-kinds > flowboxchild > box > box { min-width: 8px; min-height: 8px; border-radius: 2px; }

/* the sidebar: the account, Overview, every device (v73 .dpside, .caside) */
window.cn button.cn-me { margin: 0 10px 14px; padding: 10px; border-radius: 14px; border: none; min-height: 0;
  background: @cn_fill; box-shadow: inset 0 0 0 1px @cn_hair; color: @luma_ink; }
window.cn button.cn-me:hover { background: @luma_control_fill; }
window.cn button.cn-me.on { background: @luma_chip;
  box-shadow: inset 0 1px 0 @luma_chip_highlight, 0 0 0 1px @luma_chip_ring, 0 1px 2px @luma_chip_shadow, 0 3px 8px -3px @luma_chip_drop; }
window.cn button.cn-me > box { border-spacing: 10px; }
window.cn button.cn-me .luma-avatar, window.cn .cn-av { background: #488acb; color: white; } /* the account's own face (mockup av('me')) */
window.cn button.cn-me .luma-avatar { min-width: 34px; min-height: 34px; border-radius: 17px; }
window.cn button.cn-me .luma-avatar label { font-size: 12px; font-weight: 600; }
window.cn label.cn-me-name { font-weight: 600; font-size: 13.5px; font-weight: 600; letter-spacing: -0.135px; line-height: 20px; }
window.cn label.cn-me-line { font-size: 12px; font-weight: 400; line-height: 17px; color: @luma_frame_muted; }  /* on the frame: the frame's ink */
window.cn .cn-mini { min-height: 3px; margin-top: 5px; border-radius: 2px; background: @luma_control_fill; }
window.cn .cn-mini > box { min-height: 3px; border-radius: 2px; background: @cn_prog; }
window.cn label.cn-n { min-width: 8px; min-height: 18px; padding: 0 5px; border-radius: 9px; font-size: 11px; font-weight: 650;
  background: @cn_warn; color: #1b1404; }
window.cn box.cn-seen { border-spacing: 5px; }
window.cn box.cn-seen > box { min-width: 6px; min-height: 6px; border-radius: 3px; background: @cn_ok; }
window.cn box.cn-seen > label { font-size: 11.5px; font-weight: 500; color: @luma_frame_muted; }
window.cn button.cn-add { margin: 8px 0 0; min-height: 36px; }
window.cn .luma-navigation-sidebar.cn-side .luma-navigation-list > row.luma-navigation-section { margin-top: 14px; }

/* phone: the places button and Back float where the phone frame puts the title row's pills */
window.cn button.cn-float { margin: 48px 0 0 16px; min-width: 44px; min-height: 44px; padding: 0; border: none; border-radius: 16px;
  background: @luma_bar_surface; color: @luma_ink;
  box-shadow: inset 0 1px 0 @luma_bar_highlight, 0 0 0 1px @luma_bar_ring, 0 12px 32px -8px @luma_bar_shadow, 0 2px 6px @luma_bar_shadow_near; }
window.cn button.cn-float image { -gtk-icon-size: 18px; color: @luma_ink_secondary; }
window.cn button.cn-float.places { background-image: -gtk-icontheme("lumaui-menu-symbolic"); background-size: 20px 20px;
  background-position: center; background-repeat: no-repeat; } /* the ☰ is the pill's own drawing, as the phone's .lsidebtn */
/* the phone bar's words are v73's 13 (the kit's phone bar draws v71's 15) */
window.cn .lumaui-action-center.phone button.lumaui-bar-button.bar label { font-size: 13px; }
''' + extra


def ic(name: str) -> str:
    return APP_ICONS.get(name, f"lumaui-{name}-symbolic")


def label(text: str, *classes: str, xalign: float = 0, wrap: bool = False, ellipsize: bool = False,
          lines: int = 0) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    if lines:
        widget.set_lines(lines)
    for name in classes:
        widget.add_css_class(name)
    return widget


def glyph(name: str, size: int) -> Gtk.Image:
    return Gtk.Image(icon_name=ic(name), pixel_size=size)


def face(css: str, name: str, size: int, *, halign: Gtk.Align = Gtk.Align.START) -> Gtk.Widget:
    """A glyph centred on a tile the sheet sizes (no expand flag climbs out of it)."""
    tile = Gtk.CenterBox(halign=halign, valign=Gtk.Align.CENTER)
    tile.add_css_class(css)
    tile.set_center_widget(glyph(name, size))
    return tile


def mark(kind: str | None, name: str = "") -> Gtk.Widget:
    box = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
    box.add_css_class("cn-c")
    box.add_css_class(f"k-{kind or 'none'}")
    box.append(Gtk.Box())
    words = V.MARK.get(kind, V.MARK[None])
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}: {words}" if name else words])
    return box


class Share(Gtk.Widget):
    """A trough and its filled share (the quota, the sidebar's mini bar), the share laid out from the width
    the trough is given."""

    __gtype_name__ = "LumaConnectShare"

    def __init__(self, fraction: float, css: str) -> None:
        super().__init__(hexpand=True, valign=Gtk.Align.CENTER)
        self.fraction = max(0.0, min(1.0, fraction))
        self.add_css_class(css)
        self.part = Gtk.Box()
        self.part.set_parent(self)

    def do_measure(self, orientation, for_size):
        low, natural, _b, _c = self.part.measure(orientation, -1)
        return (0, 0, -1, -1) if orientation == Gtk.Orientation.HORIZONTAL else (low, natural, -1, -1)

    def do_size_allocate(self, width, height, baseline):
        allocation = Gdk.Rectangle()
        allocation.x, allocation.y, allocation.width, allocation.height = 0, 0, round(width * self.fraction), height
        self.part.size_allocate(allocation, -1)

    def do_dispose(self):
        if self.part is not None:
            self.part.unparent()
            self.part = None


def flow(css: str, rows: int, columns: int) -> Gtk.FlowBox:
    """A line of items that wraps (flex-wrap with gap rows × columns)."""
    box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=False, row_spacing=rows, column_spacing=columns,
                      max_children_per_line=12, min_children_per_line=1, valign=Gtk.Align.START, halign=Gtk.Align.START)
    box.add_css_class(css)
    return box


class OverviewMixin:
    """Mixed into ConnectWindow. self.ov is None until ConnectSync1 answers (then the old places stay)."""

    ov: dict | None = None
    ov_place = "home"
    ov_selected: str | None = None
    ov_busy = False
    ov_dock_ask: dict | None = None     # GetDock while turning "Use the same dock" back on asks which dock to keep

    # ── data ───────────────────────────────────────────────────────────────
    ov_absent = False           # no Connect Sync on this system

    def _ov_start(self) -> None:
        self.ov_serial = 0
        self.ov_timer = 0
        try:
            self.ov_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self.ov_bus = None
            return
        for signal in ("StateChanged", "AppsChanged", "RestoreChanged"):
            self.ov_bus.signal_subscribe(SYNC_BUS, SYNC_BUS, signal, SYNC_PATH, None, Gio.DBusSignalFlags.NONE,
                                         lambda *_: self._ov_soon())
        self._ov_refresh()

    def _ov_soon(self) -> None:
        if not self.ov_timer:
            self.ov_timer = GLib.timeout_add(400, self._ov_tick)

    def _ov_tick(self) -> bool:
        self.ov_timer = 0
        self._ov_refresh()
        return GLib.SOURCE_REMOVE

    def _ov_refresh(self) -> None:
        if self.ov_bus is None or self.closed or (self.ov and self._unseen()):
            return
        self.ov_serial += 1
        serial, answers, out = self.ov_serial, {}, []
        calls = (("state", SYNC_BUS, "GetState"), ("devices", OVERVIEW, "GetDevices"), ("categories", OVERVIEW, "GetCategories"),
                 ("storage", OVERVIEW, "GetStorage"), ("progress", OVERVIEW, "GetProgress"))

        def got(connection, result, key):
            try:
                answers[key] = json.loads(connection.call_finish(result).unpack()[0])
            except (GLib.Error, ValueError) as error:
                answers[key] = None
                if key == "state" and str(Gio.DBusError.get_remote_error(error) if isinstance(error, GLib.Error) else "").endswith(".SignedOut"):
                    out.append(True)
            if len(answers) == len(calls) and serial == self.ov_serial and not self.closed:
                if out and self.ov:         # signed out here: nothing of that account stays on screen
                    self.ov = None
                    self._update()
                    return
                if answers["state"] is None or answers["devices"] is None or answers["categories"] is None:
                    self.ov_absent = answers["state"] is None and not out     # an older system: the question still stands
                    if self.ov_absent and self.cloud is not None:
                        self._offer_start()
                    return      # no Connect Sync here (or not signed in): the places Connect had stay
                self.ov_absent = False
                answers["storage"] = answers["storage"] or {"used": 0, "quota": 0, "kinds": []}
                answers["progress"] = answers["progress"] or {"items": []}
                if self.ov is None and self.ov_tv():
                    self.panel = "home"     # a TV opens on Overview (tv.html)
                self.ov = answers
                self._update()
                if self.cloud is not None and not self._offer_start():      # else with its answer: one question about everything
                    self._offer_paused()
        for key, interface, method in calls:
            self.ov_bus.call(SYNC_BUS, SYNC_PATH, interface, method, None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                             25000, None, got, key)

    def _ov_call(self, method: str, signature: str | None, values: tuple | None, done=None) -> None:
        def finished(connection, result):
            try:
                connection.call_finish(result)
                problem = None
            except GLib.Error as error:
                problem = error.message.split(":")[-1].strip() or "That didn’t finish."
            if done:
                done(problem)
            elif problem:
                self._say(problem)
            self._ov_refresh()
        if self.ov_bus is None:
            if done:
                done(None)
            return
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, SYNC_BUS, method, GLib.Variant(signature, values) if signature else None, None,
                         Gio.DBusCallFlags.NONE, 25000, None, finished)

    # ── what is shown ──────────────────────────────────────────────────────
    def _ov_me(self) -> dict:
        return next((d for d in self.ov["devices"] if d.get("this_device")), {"device": "", "name": "This device"})

    def _ov_categories(self) -> list[dict]:
        """The service's list, with Connect1's clipboard (Between devices) before Continue when this device has it."""
        rows = list(self.ov["categories"])
        if not V.sync_on(self.ov["state"]):         # what waits for Sync is said once, at the top
            rows = [r for r in rows if r.get("engine") in {"prairie", "connect1"}]
        item = next((i for i in ((self.state or {}).get("sync") or {}).get("items") or [] if i.get("id") == "clipboard"), None)
        if item is not None and item.get("available", True) and not any(r["id"] == "clipboard" for r in rows):
            me = self._ov_me()["device"]
            on = bool(item.get("enabled"))
            forms = {"phone", "laptop", "desktop", "tablet"}      # Connect1 passes copied text between these, never a TV
            peers = {d["device"]: "ok" if on else None for d in self.ov["devices"] if d.get("form") in forms}
            here = ("ok" if on else "own") if self._ov_me().get("form", "laptop") in forms else "na"
            clip = {"id": "clipboard", "group": "between", "group_name": "Between devices", "name": "Clipboard", "owner_app": None,
                    "engine": "connect1", "enabled": on, "state": "ok" if on else "own", "last_success_at": None,
                    "item_count": None, "waiting_count": None, "problem": None,
                    "devices": {**{d["device"]: "na" for d in self.ov["devices"]}, **peers, me: here},
                    "line": "On" if on else "Off"}
            at = next((n for n, r in enumerate(rows) if r["id"] == "continue"), len(rows))
            rows.insert(at, clip)
        held = {i["id"] for i in self._ov_held() if i.get("held_reason")}
        paused = {r["id"] for r in rows if held & self._ov_kinds(r)}
        me = self._ov_me()["device"]
        return [{**r, "state": "paused", "devices": {**r["devices"], me: "held"}} if r["id"] in paused else r for r in rows]

    @staticmethod
    def _ov_kinds(row: dict) -> set[str]:
        """The names under which a category's data is held: its services, or a data type of luma-connect-syncd."""
        if row.get("state") == "held" and row["id"] not in HELD_TYPES:
            return {"settings"}
        return set(SERVICES.get(row["id"], (row["id"],)))

    def _ov_answer(self, answer: str, kinds: list[str], device: str, done) -> None:
        self._ov_call("AnswerDeviceData", "(sass)", (answer, kinds, device), done)

    def _ov_held(self) -> list[dict]:
        """The services, and what luma-connect-syncd holds back itself."""
        return [*((self.cloud or {}).get("services") or []), *held_types((self.ov or {}).get("state"))]

    def _held_rows(self) -> list[dict]:
        """What isn't syncing because of whose it is: first under Needs a look here, and on the plain Syncing page."""
        from luma_appkit import device_noun
        return held_rows(self._ov_held(), device_noun(), ((self.cloud or {}).get("account") or {}).get("name"))

    def _ov_issues(self) -> list[dict]:
        return [*self._held_rows(), *V.issues(self.ov["state"], self.ov["categories"], self.ov["devices"])]

    @staticmethod
    def _ov_word() -> str:
        from luma_appkit import device_noun
        return device_noun()

    def _ov_mode(self) -> str:
        if self.compact:
            return "phone"
        width = self.get_width() or 1180
        return "phone" if width < 640 else "mid" if width < 980 else "wide"

    def ov_rows(self) -> list[tuple]:
        """(key, title, icon, trailing) for the sidebar's places under the account: Overview, then every device."""
        out = [("home", "Overview", "cloud", ("count", len(self._ov_issues())))]
        if self.ov_tv():
            # On a TV the account card is the island's row after Overview (tv.html), the devices after a hairline.
            out.append(("account", self._account_name(), "user", (None, None)))
        for device in self.ov["devices"]:
            out.append((f"dev:{device['device']}", device["name"], V.icon(device),
                        ("me", None) if device.get("this_device") else ("online", None) if V.online(device) else (None, None)))
        return out

    # ── page parts ─────────────────────────────────────────────────────────
    def _ov_page_box(self) -> tuple[Gtk.Widget, Gtk.Box]:
        from luma_appkit import ScrollView
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("cn-pagebox")
        clamp = Adw.Clamp(maximum_size=760, tightening_threshold=760, child=box)
        scroller = ScrollView(clamp, fade_top=False)
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        scroller.add_css_class("luma-connect-page")
        scroller.cn_box = box
        return scroller, box

    def _ov_group(self, box: Gtk.Box, title: str | None, *, cols: bool = False) -> Gtk.Box:
        """A titled group (v70 .cfgrp h6); returns the section, which holds the head and what follows it."""
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        section.add_css_class("cn-grp")
        if box.get_first_child() is None:
            section.add_css_class("first")
        if title:
            head = Gtk.Box(valign=Gtk.Align.START)
            head.add_css_class("cn-h6")
            head.append(label(title, "cn-h6-label", ellipsize=True))
            head.get_first_child().set_valign(Gtk.Align.CENTER)
            if cols:
                head.append(Gtk.Box(hexpand=True))
                strip = Gtk.Box(valign=Gtk.Align.CENTER)
                strip.add_css_class("cn-cols")
                for device in self.ov["devices"]:
                    holder = Gtk.CenterBox(width_request=14, tooltip_text=device["name"])
                    holder.set_center_widget(glyph(V.icon(device), 13))
                    strip.append(holder)
                head.append(strip)
            section.append(head)
        box.append(section)
        return section

    def _ov_card(self, section: Gtk.Box) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, overflow=Gtk.Overflow.HIDDEN)
        card.add_css_class("cn-card")
        section.append(card)
        return card

    def _ov_row(self, card: Gtk.Box, lead: Gtk.Widget | None, title: str, sub: str = "", *, tone: str = "",
                trail: list[Gtk.Widget] | None = None, css: tuple[str, ...] = ()) -> Gtk.Box:
        """One row of a card (v70 .cfrow): lead, title over its line, the trailing controls; a hairline before
        every row but the first (16 in from each side)."""
        if card.get_first_child() is not None:
            rule = Gtk.Box()
            rule.add_css_class("cn-rule")
            card.append(rule)
        row = Gtk.Box()
        row.add_css_class("cn-row")
        if card.get_first_child() is not None:
            row.add_css_class("after")
        for name in css:
            row.add_css_class(name)
        if lead is not None:
            lead.add_css_class("cn-lead")
            lead.set_valign(Gtk.Align.CENTER)
            row.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(label(title, "cn-row-title", wrap=True))
        if sub:
            line = label(sub, "cn-row-sub", wrap=True)
            if tone:
                line.add_css_class(tone)
            words.append(line)
        row.append(words)
        if trail:
            end = Gtk.Box(valign=Gtk.Align.CENTER)
            end.add_css_class("cn-trail")
            for widget in trail:
                end.append(widget)
            row.append(end)
        row.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, {sub}" if sub else title])
        card.append(row)
        return row

    def _ov_lead(self, row: dict) -> Gtk.Widget:
        """The owning app's icon (owning-app parity), or the category's glyph on a tile (v70 .cfri)."""
        if row.get("owner_app") and row["engine"] == "prairie":
            icon = self._app_icon(row["owner_app"], ic(V.CATEGORY_ICON.get(row["id"], "cloud")), 30)
            icon.add_css_class("cn-app")
            return icon
        return face("cn-ri", V.CATEGORY_ICON.get(row["id"], "cloud"), 16)

    def _ov_button(self, words: str, callback, *, primary: bool = False) -> Gtk.Widget:
        from luma_appkit import TextButton
        button = TextButton(words, style="key" if primary else "fill", small=not primary, on_click=callback)
        button.set_valign(Gtk.Align.CENTER)
        if primary:
            button.add_css_class("cn-key-sm")  # v73 .bt.pri.sm in a window: the key's 36 and 12, words at 12
        return button

    def _ov_switch(self, row: dict, active: bool, *, sensitive: bool) -> Gtk.Widget:
        from luma_appkit import Switch
        switch = Switch(active=active, label=row["name"])
        switch.set_sensitive(sensitive and not self.ov_busy)
        if row["state"] == "soon":
            switch.add_css_class("cn-dis")
        switch.connect("notify::active", lambda widget, _p, r=row: self._ov_set(r, widget.get_active()))
        return switch

    def _ov_hero(self, box: Gtk.Box) -> None:
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        hero = V.hero(state, self.ov["progress"] if not self.syncing_now else {**self.ov["progress"], "items": [1]},
                      len(self._ov_issues()), here=self._ov_word(), services=(self.cloud or {}).get("services"))
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("cn-hero")
        card.set_name("cn-hero")
        line = Gtk.Box()
        line.add_css_class("cn-hero-line")
        badge = face("cn-st", hero["icon"], 22)
        if hero["tone"]:
            badge.add_css_class(hero["tone"])
        line.append(badge)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
        words.append(label(hero["title"], "cn-hero-title"))
        if hero["line"]:
            words.append(label(hero["line"], "cn-hero-line", "cn-dim", wrap=True))
        line.append(words)
        if hero.get("action"):
            title, page = hero["action"]
            line.append(self._ov_button(title, self.show_welcome if page == "welcome" else lambda: self._ov_settings(page), primary=True))
        card.append(line)
        if storage["quota"] != "0 MB":
            quota = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            quota.add_css_class("cn-quota")
            quota.append(Share(storage["fraction"], "cn-trough"))
            text = Gtk.Box()
            text.add_css_class("cn-quota-line")
            text.append(label(f"{storage['used']} of {storage['quota']}", "cn-12", "cn-dim"))
            if storage["kinds"] and self._ov_mode() != "phone":
                kinds = label(" · ".join(f"{k} {v}" for k, v, _ in storage["kinds"]), "cn-12", "cn-dim", xalign=1, ellipsize=True)
                kinds.set_hexpand(True)
                text.append(kinds)
            quota.append(text)
            if storage["apart"]:
                quota.append(label(storage["apart"], "cn-12", "cn-dim"))
            card.append(quota)
        box.append(card)
        if not self.ov["devices"]:
            return
        lock = Gtk.Box()
        lock.add_css_class("cn-lock")
        lock.append(glyph("lock", 14))
        lock.append(label(V.lock_line(len(self.ov["devices"]), self._photos_locked()), "cn-12", "cn-dim", wrap=True))
        box.append(lock)
        box.append(label(V.open_line(self._photos_locked()), "cn-12", "cn-dim", "cn-open", wrap=True))

    def _ov_device_card(self, device: dict) -> Gtk.Widget:
        card = V.card(device)
        button = Gtk.Button()
        button.add_css_class("cn-dev")
        if card["me"]:
            button.add_css_class("me")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # The online dot sits over the tile's corner, 2 px out (right -2, bottom -2): the overlay is the tile
        # plus those 2 px, the tile in its top left corner.
        icon = Gtk.Overlay(halign=Gtk.Align.START, width_request=40, height_request=40)
        icon.add_css_class("cn-dicwrap")
        tile = face("cn-dic", card["icon"], 20)
        tile.set_valign(Gtk.Align.START)
        icon.set_child(tile)
        dot = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.END)
        dot.add_css_class("cn-on")
        if card["online"]:
            dot.add_css_class("on")
        icon.add_overlay(dot)
        inner.append(icon)
        inner.append(label(card["name"], "cn-card-name", ellipsize=True))
        for text in (card["kind"], card["cpu"]):
            if text:
                inner.append(label(text, "cn-card-line", ellipsize=True))
        if card["seen"]:
            inner.append(label(card["seen"], "cn-card-line", "mid", ellipsize=True))
        button.set_child(inner)
        button.update_property([Gtk.AccessibleProperty.LABEL], [card["name"]])
        button.connect("clicked", lambda *_: self.ov_go(f"dev:{card['device']}"))
        return button

    def _ov_grid(self, widgets: list[Gtk.Widget], per_line: int, name: str) -> Gtk.Widget:
        if self._ov_mode() == "phone" and name == "cn-devices":
            # A phone: the cards scroll sideways, edge to edge (margin -14 on the page's 16).
            from luma_appkit import ScrollView
            strip = Gtk.Box(spacing=10, margin_top=2, margin_bottom=2)      # the strip's 2 px padding
            for widget in widgets:
                widget.set_size_request(148, -1)
                strip.append(widget)
            scroller = ScrollView(strip, horizontal=True, fade_top=False)
            scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            scroller.set_propagate_natural_height(True)
            scroller.set_margin_start(-14)
            scroller.set_margin_end(-14)
            scroller.set_name(name)
            return scroller
        grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        grid.set_name(name)
        grid.add_css_class(name)
        for index, widget in enumerate(widgets):
            widget.set_hexpand(True)
            grid.attach(widget, index % per_line, index // per_line, 1, 1)
        for index in range(len(widgets), per_line):
            grid.attach(Gtk.Box(hexpand=True), index, 0, 1, 1)      # cards keep their width with fewer than a line
        return grid

    def _ov_category_row(self, card: Gtk.Box, row: dict) -> None:
        devices = self.ov["devices"]
        words, tone = (row["line"], "") if "line" in row else V.category_line(row, devices)
        dots = Gtk.Box(valign=Gtk.Align.CENTER)
        dots.add_css_class("cn-dots")
        for device, kind in zip(devices, V.marks(row, devices)):
            dots.append(mark(kind, device["name"]))
        switch = self._ov_switch(row, row["enabled"] and row["state"] not in {"own", "soon"}, sensitive=V.switchable(row))
        css = ["cat"] + (["soon"] if row["state"] == "soon" else []) + (["sel"] if self.ov_selected == row["id"] else [])
        box = self._ov_row(card, self._ov_lead(row), row["name"], words, tone=tone, trail=[dots, switch], css=tuple(css))
        box.set_focusable(True)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_a, r=row: self.ov_select(None if self.ov_selected == r["id"] else r["id"]))
        box.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, key, *_a, r=row: key in (0xff0d, 0x020) and
                     (self.ov_select(None if self.ov_selected == r["id"] else r["id"]) or True))
        box.add_controller(keys)

    # ── pages ──────────────────────────────────────────────────────────────
    def ov_home_page(self) -> Gtk.Widget:
        scroller, box = self._ov_page_box()
        self._ov_hero(box)
        mode = self._ov_mode()
        if self.ov["devices"]:
            section = self._ov_group(box, "Devices")
            section.append(self._ov_grid([self._ov_device_card(d) for d in self.ov["devices"]],
                                         4 if mode == "wide" else 2, "cn-devices"))
        found = self._ov_issues()
        if found:
            card = self._ov_card(self._ov_group(box, "Needs a look"))
            for issue in found:
                lead = face("cn-ri", issue["icon"], 16)
                lead.add_css_class(issue["k"])
                self._ov_row(card, lead, issue["title"], issue["detail"],
                             trail=[self._ov_button(issue["action"], lambda i=issue: self._ov_do(i["do"]))] if issue["action"] else [])
        groups = V.groups(self._ov_categories())
        for index, (title, rows) in enumerate(groups):
            section = self._ov_group(box, title, cols=True)
            card = self._ov_card(section)
            for row in rows:
                self._ov_category_row(card, row)
            if index == len(groups) - 1:
                legend = flow("cn-legend", 6, 16)
                for kind, words in V.LEGEND:
                    item = Gtk.Box()
                    item.append(mark(kind))
                    item.append(label(words, "cn-12", "cn-dim"))
                    legend.append(item)
                section.append(legend)
        tiles = []
        for key, title, name in TOGETHER:
            tile = Gtk.Button()
            tile.add_css_class("cn-tile")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            inner.append(Gtk.Image(icon_name=ic(name), pixel_size=20, halign=Gtk.Align.START))
            inner.append(label(title, "cn-card-name", wrap=True))
            inner.append(label(self._ov_tile_line(key), "cn-card-line", ellipsize=True))
            tile.set_child(inner)
            tile.update_property([Gtk.AccessibleProperty.LABEL], [title])
            tile.connect("clicked", lambda *_k, k=key: self._ov_together(k))
            tiles.append(tile)
        section = self._ov_group(box, "Use them together")
        section.append(self._ov_grid(tiles, 5 if mode == "wide" else 3, "cn-together"))
        return scroller

    def _ov_header(self, box: Gtk.Box, lead: Gtk.Widget, title: str, lines: list[str], *, me: bool = False) -> None:
        header = Gtk.Box()
        header.add_css_class("cn-dhd")
        lead.set_valign(Gtk.Align.CENTER)
        header.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        top = Gtk.Box()
        top.append(label(title, "cn-dhd-title", ellipsize=True))
        if me:
            chip = label("This device", "cn-me-chip")
            chip.set_valign(Gtk.Align.CENTER)
            top.append(chip)
        words.append(top)
        for line in lines:
            if line:
                words.append(label(line, "cn-dhd-line", wrap=True))
        header.append(words)
        box.append(header)

    def ov_device_page(self, device_id: str) -> Gtk.Widget:
        device = next((d for d in self.ov["devices"] if d["device"] == device_id), None)
        if device is None:
            return self.ov_home_page()
        scroller, box = self._ov_page_box()
        head = V.device_header(device)
        big = face("cn-big", head["icon"], 32)
        self._ov_header(box, big, head["name"], head["lines"], me=head["me"])
        for group_name, rows in V.groups(self._ov_categories()):
            shown = [(row, V.device_rows(row, device)) for row in rows]
            shown = [(row, said) for row, said in shown if said is not None]
            if not shown:
                continue
            card = self._ov_card(self._ov_group(box, group_name))
            for row, (kind, said) in shown:
                title = row["name"]
                if device.get("this_device"):
                    trail = self._ov_switch(row, kind not in {"own", "soon", None}, sensitive=V.switchable(row))
                    if row["id"] == "dock":
                        title, said = V.dock_switch(row, self.ov["devices"])
                else:
                    trail = mark(kind, device["name"])
                self._ov_row(card, self._ov_lead(row), title, said, tone=kind if kind in {"wait", "bad"} else "",
                             trail=[trail], css=("cat",) + (("soon",) if row["state"] == "soon" else ()))
        if not device.get("this_device"):
            short = device["name"]
            box.append(label(f"Switches for {short} are on {short}.", "cn-note", wrap=True))
        card = self._ov_card(self._ov_group(box, None))
        if device.get("this_device"):
            self._ov_row(card, None, "Name", device["name"],
                         trail=[self._ov_button("Rename…", lambda: self._ov_settings("system"))])
            leave = self._ov_row(card, None, "Leave this account…", "Nothing here is deleted")
            action = self._confirm_sign_out_here
        else:
            leave = self._ov_row(card, None, "Remove from account…", "It stops syncing. Nothing on it is deleted.")
            from .connect_welcome import key_owed
            remove = lambda: self._ov_settings("sync")
            action = lambda: self._key_first(remove) if key_owed(self.sync_state()) else remove()      # Settings asks what goes with it (the recovery key)
        leave.get_last_child().get_first_child().add_css_class("cn-red")
        click = Gtk.GestureClick()
        click.connect("released", lambda *_a: action())
        leave.add_controller(click)
        return scroller

    def ov_account_page(self) -> Gtk.Widget:
        scroller, box = self._ov_page_box()
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        from luma_appkit import Avatar
        portrait = Avatar(self._account_name())
        portrait.add_css_class("cn-av")
        count = len(self.ov["devices"])
        self._ov_header(box, portrait, self._account_name(), ["Luma account" + (f" · {count} {'device' if count == 1 else 'devices'}" if count else "")])
        if storage["quota"] != "0 MB":
            self._ov_storage(box, storage)
        me = self._ov_me()
        if V.sync_on(state):
            self._ov_recovery(box, state)
        card = self._ov_card(self._ov_group(box, None))
        chevron = glyph("chevron-right", 15)
        chevron.add_css_class("cn-dim")
        on = V.sync_on(state)
        row = self._ov_row(card, face("cn-ri", "sliders-horizontal", 16), f"Sync on {me['name']}" if on else "Sync",
                           "Turn it off in Settings › Luma account" if on else "Off",
                           trail=[chevron])
        click = Gtk.GestureClick()
        click.connect("released", lambda *_a: self._ov_settings("sync") if on else self.show_welcome())
        row.add_controller(click)
        return scroller

    def _ov_storage(self, box: Gtk.Box, storage: dict) -> None:
        section = self._ov_group(box, "Storage")
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("cn-hero")
        card.add_css_class("cn-store")
        card.set_name("cn-hero")
        total = Gtk.Box()
        total.append(label(storage["used"] + " ", "cn-store-total"))      # the space before "of" is the total's
        of = label(f"of {storage['quota']}", "cn-store-of")
        of.set_valign(Gtk.Align.BASELINE)
        total.get_first_child().set_valign(Gtk.Align.BASELINE)
        total.append(of)
        card.append(total)
        stack = Gtk.Box()
        stack.add_css_class("cn-stack")
        width = 656 if self._ov_mode() != "phone" else 318
        kinds = storage["kinds"] or [("", "", storage["fraction"])]
        for index, (_kind, _amount, fraction) in enumerate(kinds):
            part = Gtk.Box(width_request=max(2, round(fraction * width)))
            part.add_css_class(f"s{index % 5}")
            stack.append(part)
        card.append(stack)
        if storage["kinds"]:
            legend = flow("cn-kinds", 6, 18)
            for index, (kind, amount, _fraction) in enumerate(storage["kinds"]):
                item = Gtk.Box()
                swatch = Gtk.Box(valign=Gtk.Align.CENTER)
                swatch.add_css_class(f"s{index % 5}")
                item.append(swatch)
                item.append(label(f"{kind} {amount}", "cn-12", "cn-dim"))
                legend.append(item)
            card.append(legend)
        if storage["apart"]:
            card.append(label(storage["apart"], "cn-12", "cn-dim"))
        section.append(card)

    def _ov_recovery(self, box: Gtk.Box, state: dict) -> None:
        card = self._ov_card(self._ov_group(box, "Recovery key"))
        saved = (state.get("recovery") or {}).get("saved_at")
        if (state.get("recovery") or {}).get("owed"):
            self._ov_row(card, face("cn-ri", "key-round", 16), _("Recovery key"), _("Not kept yet · the only way back if you lose every device"), tone="wait",
                         trail=[self._ov_button(_("Show Key…"), lambda: self.show_welcome("key"), primary=True)])
            return
        self._ov_row(card, face("cn-ri", "key-round", 16), "Recovery key",
                     f"Saved {V.ago(saved)}" if saved      # turning Sync on asks for it, on the first device only
                     else "The words you saved when you first turned on Sync · the only way back if you lose every device",
                     trail=[self._ov_button("Show…", lambda: self._ov_settings("recovery"))])
        self._ov_row(card, face("cn-ri", "refresh-cw", 16), "Replace recovery key",
                     "Every device keeps syncing; the old words stop working",
                     trail=[self._ov_button("Replace…", lambda: self._ov_settings("recovery"))])

    # ── the action bar ─────────────────────────────────────────────────────
    def ov_bar(self) -> None:
        center = getattr(self, "ov_center", None)
        if center is None:
            return
        from luma_appkit import BarAction, BarContext
        phone = self._ov_mode() == "phone"
        items = []
        if self.ov_dock_ask:
            ask = self.ov_dock_ask
            center.show_bar([BarAction("", "Keep this one", lambda: self._ov_dock("device"), keep_label=True),
                             BarAction("", "Use theirs", lambda: self._ov_dock("group"), primary=True, keep_label=True)],
                            context=BarContext("dock", V.dock_question(ask), on_dismiss=lambda: self._ov_dock(None)))
            center.set_visible(True)
            return
        if self.ov_selected:
            row = next((r for r in self._ov_categories() if r["id"] == self.ov_selected), None)
            if row:
                items = [BarAction("house", V.keep_own_label(self._ov_me()), lambda r=row: self._ov_keep(r), filled=not phone,
                                   sensitive=V.switchable(row) and row["state"] != "own"),
                         BarAction("external-link", None if phone else f"Open {row['name'] if row['engine'] == 'prairie' else 'Settings'}",
                                   lambda r=row: self._ov_open(r), tooltip=f"Open {row['name']}", filled=not phone),
                         BarAction("", "Done", lambda: self.ov_select(None), primary=True)]
        elif self.ov_place == "home":
            items = [BarAction("plus", None if phone else "Add a device", self._invite_dialog, tooltip="Add a device", filled=not phone)]
            if V.sync_on(self.ov["state"]):             # off here: nothing to sync now, and the hero has Turn On
                items.append(BarAction("loader-circle" if self.syncing_now else "refresh-cw", None if phone else
                               ("Syncing…" if self.syncing_now else "Sync now"), self._ov_sync_now,
                               tooltip="Sync now", primary=True))
        elif self.ov_place.startswith("dev:"):
            device = next((d for d in self.ov["devices"] if d["device"] == self.ov_place[4:]), {})
            if device and not device.get("this_device") and V.sync_on(self.ov["state"]):
                items = [BarAction("refresh-cw", "Sync now", self._ov_sync_now, primary=True, sensitive=not self.syncing_now)]
        if items:
            center.show_bar(items)
            center.set_visible(True)
        else:
            center.set_visible(False)

    # ── actions ────────────────────────────────────────────────────────────
    def ov_go(self, place: str) -> None:
        self.ov_place, self.ov_selected = place, None
        self.select_panel(place)

    def ov_select(self, category: str | None) -> None:
        row = next((r for r in (self.ov or {}).get("categories", []) if r["id"] == category), {"id": category})
        kinds = self._ov_kinds(row) if category else set()
        if category == "app_data" and row.get("state") != "held" and row.get("problem"):
            kinds = {"sign_ins"}    # said there, they have no category of their own
        for secrets in (False, True):
            if {i["id"] for i in answerable(self._ov_held(), secrets=secrets)} & kinds:
                self._ask_paused(secrets)       # paused until that is answered, or answered with Keep and asked about again
                return
        self.ov_selected = category
        self.page_key = None
        self._render_page()

    def _ov_set(self, row: dict, on: bool) -> None:
        if row["engine"] == "connect1":
            self._invoke("SetSyncEnabled", "(sb)", ("clipboard", on))
            return
        if row["engine"] == "prairie":
            services = SERVICES.get(row["id"], (row["id"],))
            pending = list(services)

            def next_one(problem=None):
                if problem:
                    self._say(f"{row['name']} wasn’t changed: {problem}")
                if not pending or problem:
                    self.ov_busy = False
                    self._refresh_cloud()
                    self._ov_refresh()
                    return
                self.cloud_sync.set_service(pending.pop(0), on, next_one)
            self.ov_busy = True
            next_one()
        elif row["id"] == "dock":
            self._ov_set_dock(on, "")
        else:
            self._ov_call("SetCategory", "(sb)", (row["id"], on))

    def _ov_set_dock(self, on: bool, keep: str) -> None:
        """Use the same dock as the other devices of this kind. Turning it back on when the docks differ asks, once,
        in the bar: keep this one (it goes to the others) or use theirs."""
        def finished(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error as error:
                if Gio.DBusError.get_remote_error(error) == f"{SYNC_BUS}.Error.DockChoice":
                    self._ov_ask_dock()
                    return
                self._say(error.message.split(":")[-1].strip() or "That didn’t finish.")
            self.ov_dock_ask = None
            self.page_key = None
            self._ov_refresh()
        if self.ov_bus is None:
            return
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, SYNC_BUS, "SetDock", GLib.Variant("(bs)", (on, keep)), None,
                         Gio.DBusCallFlags.NONE, 25000, None, finished)

    def _ov_ask_dock(self) -> None:
        def got(connection, result):
            try:
                self.ov_dock_ask = json.loads(connection.call_finish(result).unpack()[0])
            except (GLib.Error, ValueError):
                self.ov_dock_ask = {"group": "computer", "device_word": "computer"}
            self.page_key = None
            self._render_page()
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, SYNC_BUS, "GetDock", None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                         25000, None, got)

    def _ov_dock(self, keep: str | None) -> None:
        """The answer in the bar: "device", "group", or None (dismissed: the dock stays this device's own)."""
        if keep is None:
            self.ov_dock_ask = None
            self.page_key = None
            self._render_page()
            return
        self._ov_set_dock(True, keep)

    def _ov_keep(self, row: dict) -> None:
        self.ov_selected = None
        self._ov_set(row, False)
        self._say(f"{row['name']} stays as it is on {self._ov_me()['name']}")

    def _ov_sync_now(self) -> None:
        if self.syncing_now:
            return
        self.syncing_now = True
        self.page_key = None
        self._render_page()
        left = [2]

        def done(problem=None):
            left[0] -= 1
            if problem:
                self._say(f"Sync didn’t finish: {problem}")
            if left[0] == 0:
                self.syncing_now = False
                self.page_key = None
                self._refresh_cloud()
                self._ov_refresh()
                self._render_page()
        self._ov_call("SyncNow", None, None, done)
        if self.cloud_sync.available:
            self.cloud_sync.sync_now(done)
        else:
            done()

    def _ov_open(self, row: dict) -> None:
        if row["engine"] == "prairie" and row.get("owner_app"):
            app = Gio.DesktopAppInfo.new(f"{row['owner_app']}.desktop")
            if app is not None:
                app.launch([], None)
                return
        self._ov_settings("sync")

    def _ov_settings(self, page: str) -> None:
        """Settings › System, or its Sync page: "sync" ("recovery" is its last group) or "join" (with the sheet that joins).
        This app is a sandbox and can't start Settings: the service opens it."""
        page = page if page in {"system", "join"} else "sync"
        context = self.get_display().get_app_launch_context()
        token = context.get_startup_notify_id(None, []) or ""

        def opened(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error:
                self._ov_settings_here(page)
        if self.ov_bus is None:
            self._ov_settings_here(page)
            return
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, SYNC_BUS, "OpenSettings", GLib.Variant("(ss)", (page, token)), None,
                         Gio.DBusCallFlags.NONE, 25000, None, opened)

    def _ov_settings_here(self, page: str) -> None:
        """Without a service that opens Settings (an older system): started from here, or said in words."""
        route = {"system": ["system"], "join": ["users", "sync", "join"]}.get(page, ["users", "sync"])
        try:
            Gio.Subprocess.new(["gnome-control-center", *route], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self._say("Open Settings and choose System." if page == "system" else "Open Settings, choose your name, then Sync.")

    def _photos_locked(self) -> bool:
        return any(row.get("id") == "photos" and row.get("locked") for row in (self.cloud or {}).get("services") or [])

    def _ov_do(self, action: tuple) -> None:
        kind, value = action
        if kind == "go":
            self.ov_go(value)
        elif kind == "sync":
            self._ov_sync_now()
        elif kind == "photos":
            self._ask_photos()
        elif kind == "paused":
            self._ask_paused(value == "secrets")
        elif kind == "key":
            self.show_welcome("key")
        else:
            self._ov_settings("recovery" if kind == "recovery" else "sync")

    def _ov_tile_line(self, key: str) -> str:
        if key == "clipboard":
            item = next((i for i in ((self.state or {}).get("sync") or {}).get("items") or [] if i.get("id") == "clipboard"), None)
            return "On" if item and item.get("enabled") else "Off"
        if key == "camera":
            phones = (self.state or {}).get("companion_devices") or []
            return phones[0].get("name", "Your phone") if phones else "No phone yet"
        return "Your devices"

    def _ov_together(self, key: str) -> None:
        if key in {"clipboard", "camera"}:
            self.ov_go("phones")
        else:
            self._ov_settings("sync")

    def ov_page(self, place: str) -> Gtk.Widget:
        if self.ov_tv():
            return self.tv_page(place)
        page = (self.ov_account_page() if place == "account" else self.ov_device_page(place[4:]) if place.startswith("dev:")
                else self.ov_home_page())
        GLib.idle_add(lambda: (self.ov_bar(), False)[1])
        return page

    def ov_key(self) -> str:
        return json.dumps([self.ov_place, self.ov_selected, self.ov_busy, self.syncing_now, self._ov_mode(), self.ov_tv(), self.ov, self.ov_dock_ask,
                           int(time.time() // 60)], sort_keys=True, default=str)
