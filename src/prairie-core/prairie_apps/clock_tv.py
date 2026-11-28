# SPDX-License-Identifier: Apache-2.0
"""Clock on a TV: the same app, its four places as the bar's tabs.

The window shows this presentation while the shell is in TV posture
(`AppWindow.tv_posture`); the desktop and phone pages are untouched. It reads
and writes the window's own store, stopwatch and countdown, so a timer started
on the TV is the same timer the desktop shows. Built from LumaUI's TV parts
(TvStage, TvTopBar, TvFocus, TvActionBar, TvMenu, TvToast, TvIdle) after the
Design Center's mockups/luma-tv-clock.html.

    World       the time here, the other cities as cards along the foot, Add a
                city last (a sheet that types at once). OK on a city asks to
                remove it.
    Alarms      the next alarm, New alarm under it, the alarms in a card. OK on
                a row opens its editor; Right reaches its switch (OK flips it).
                The editor: three wheels (OK takes one, Up/Down turn it), the
                days, Label, Snooze, Cancel and Save; Delete is hold to confirm.
    Stopwatch   the time, the last laps, its bar (Lap or Reset, Start/Stop).
    Timer       the ring and the time in it, the quick timers while nothing
                runs (OK on one starts it), its bar (Cancel, Start/Pause).

Left alone for tv.clock.idle_seconds it settles into the clock across the
room (or the running timer); any key comes back.
"""
from __future__ import annotations

import math
import re
import threading
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from luma_appkit import PlaceResult, icons, lumaui_tokens  # noqa: E402
from luma_appkit.tv_focus import DOWN, LEFT, RIGHT, UP, TvFocus  # noqa: E402
from luma_appkit.tv_idle import TvIdle  # noqa: E402
from luma_appkit.tv_menu import TvMenu  # noqa: E402
from luma_appkit.tv_parts import TvActionBar, TvButton, TvField, TvTab, TvTopBar  # noqa: E402
from luma_appkit.tv_stage import TvStage, add_tv_style, tv_fade, tv_material  # noqa: E402
from luma_appkit.tv_toast import TvToast  # noqa: E402

from .clock_backend import Alarm, format_clock, format_countdown, format_stopwatch, next_occurrence  # noqa: E402

TV = lumaui_tokens.TV
CK = TV["clock"]
PAGES = (("world", "World"), ("alarm", "Alarms"), ("stopwatch", "Stopwatch"), ("timer", "Timer"))
PRESETS = ((60, "1 min"), (180, "3 min"), (300, "5 min"), (600, "10 min"), (1500, "Focus 25"), (3600, "1 hour"))
DAY_LETTERS = ("M", "T", "W", "T", "F", "S", "S")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _w(pair) -> str:
    return f"font-size: {pair[0]}tv; font-weight: {pair[1]};"


STYLE = """
label.ck-tv-big {{ {big} letter-spacing: -8.8tv; margin-right: -8.8tv; }}
label.ck-tv-sub {{ {sub} color: {ink3}; margin-left: 6tv; }}
label.ck-tv-ap {{ {ap} color: {ink2}; margin-left: 18tv; }}
label.ck-tv-line {{ {line} color: {ink2}; }}
.ck-tv-hero > label.ck-tv-line.ck-tv-under {{ margin-top: 6tv; }}
.ck-tv-hero .tv-btn {{ margin-top: 44tv; }}

.ck-tv-cities {{ border-spacing: {city_gap}tv; }}
.ck-tv-city {{ border-radius: {city_radius}tv; padding: {cp0}tv {cp1}tv {cp2}tv; }}
.ck-tv-city-head {{ min-height: 36tv; border-spacing: 12tv; }}
label.ck-tv-city-name {{ {city_name} }}
.ck-tv-city image {{ -gtk-icon-size: {city_icon}tv; }}
.ck-tv-city image.sun {{ color: {sun}; }}
.ck-tv-city image.moon {{ color: {moon}; }}
label.ck-tv-city-time {{ {city_time} letter-spacing: -1.28tv; }}
label.ck-tv-city-ap {{ {city_ap} color: {ink2}; margin-left: 10tv; }}
label.ck-tv-city-meta {{ {city_meta} color: {ink3}; margin-top: 4tv; }}
.ck-tv-city.tv-focus {{ background-color: transparent; background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
.ck-tv-city.tv-focus label.ck-tv-city-ap, .ck-tv-city.tv-focus label.ck-tv-city-meta {{ color: alpha({keyink}, .6); }}
.ck-tv-city.tv-focus image.sun, .ck-tv-city.tv-focus image.moon {{ color: {keyink}; }}
.ck-tv-add {{ color: {ink2}; }}
.ck-tv-add image {{ -gtk-icon-size: 40tv; }}
.ck-tv-add label {{ font-size: 24tv; font-weight: 650; margin-top: 14tv; }}
.ck-tv-add.tv-focus {{ background-color: transparent; background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}

.ck-tv-card {{ border-radius: 30tv; padding: 8tv; border-spacing: 2tv; }}
.ck-tv-row {{ min-height: 60tv; padding: 12tv 22tv; border-radius: 22tv; border-spacing: 20tv; }}
.ck-tv-row.ck-tv-alarm {{ min-height: 84tv; padding: 12tv 28tv 12tv 26tv; }}
label.ck-tv-row-title {{ font-size: 25tv; font-weight: 600; }}
label.ck-tv-row-sub {{ font-size: 19tv; font-weight: 500; color: {ink3}; margin-top: 3tv; }}
label.ck-tv-row-value {{ font-size: 23tv; font-weight: 600; color: {ink2}; }}
.ck-tv-alarm label.ck-tv-row-title {{ {alarm_title} }}
.ck-tv-alarm label.ck-tv-row-sub {{ font-size: {alarm_days}tv; }}
label.ck-tv-alarm-time {{ {alarm_time} letter-spacing: -0.88tv; }}
label.ck-tv-alarm-ap {{ {alarm_ap} color: {ink2}; margin-left: 8tv; }}
.ck-tv-alarm .tv-switch {{ margin-left: 12tv; }}
.tv-switch.on {{ background-color: rgba(47, 138, 220, 1); }}
.ck-tv-alarm.off label.ck-tv-row-title, .ck-tv-alarm.off label.ck-tv-alarm-time {{ color: {ink3}; }}
.ck-tv-alarm.off label.ck-tv-row-sub, .ck-tv-alarm.off label.ck-tv-alarm-ap {{ color: rgba(255, 255, 255, 0.3); }}
.ck-tv-row.tv-focus {{ background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
.ck-tv-row.tv-focus label.ck-tv-row-sub, .ck-tv-row.tv-focus label.ck-tv-row-value, .ck-tv-row.tv-focus label.ck-tv-alarm-ap {{ color: alpha({keyink}, .62); }}
.ck-tv-row.tv-focus .tv-switch:not(.on) {{ background-color: rgba(0, 0, 0, 0.14); }}
.tv-switch.tv-focus {{ box-shadow: inset 0 0 0 1.5tv {wellrim}, inset 0 2tv 4tv {wellshade}, 0 1.5tv 0 {wellglint}, 0 0 0 4tv {keytop}; }}
.tv-switch.on.tv-focus {{ box-shadow: inset 0 1.5tv 3tv rgba(0, 0, 0, 0.25), 0 0 0 4tv {keytop}; }}

.ck-tv-empty {{ padding: 64tv 40tv 56tv; border-radius: 30tv; }}
.ck-tv-empty-icon {{ min-width: 112tv; min-height: 112tv; border-radius: 32tv; background-color: rgba(255, 255, 255, 0.08); color: {ink2}; }}
.ck-tv-empty-icon image {{ -gtk-icon-size: 54tv; }}
label.ck-tv-empty-title {{ font-size: 34tv; font-weight: 700; letter-spacing: -0.68tv; margin-top: 28tv; }}
label.ck-tv-empty-body {{ font-size: 24tv; color: {ink2}; margin-top: 10tv; }}
.ck-tv-empty .tv-btn {{ margin-top: 32tv; }}

.ck-tv-panel {{ border-spacing: 22tv; }}
.ck-tv-panel.tv-sheet {{ background-color: rgba(36, 38, 42, 0.97); }}
.ck-tv-panel label.tv-sheet-title {{ line-height: 53tv; }}
.ck-tv-list {{ border-spacing: 6tv; padding: 4tv; }}
.ck-tv-place {{ min-height: 84tv; padding: 0 22tv; border-radius: 24tv; font-size: 30tv; border-spacing: 18tv; }}
.ck-tv-place image {{ -gtk-icon-size: 30tv; color: {ink2}; }}
.ck-tv-place-lead {{ min-width: 40tv; }}
label.ck-tv-place-time {{ min-width: 150tv; }}
label.ck-tv-place-name {{ font-weight: 650; }}
label.ck-tv-place-region {{ font-size: 24tv; color: {ink3}; }}
label.ck-tv-place-time {{ font-weight: 600; font-feature-settings: "tnum"; }}
.ck-tv-place.tv-focus {{ background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
.ck-tv-place.tv-focus label.ck-tv-place-region, .ck-tv-place.tv-focus image {{ color: alpha({keyink}, .6); }}
label.ck-tv-none {{ font-size: 28tv; color: {ink3}; margin: 10tv 22tv; }}

.ck-tv-wheels, .ck-tv-days {{ border-spacing: 14tv; }}
.ck-tv-wheel {{ min-width: {wheel_w}tv; min-height: {wheel_h}tv; border-radius: {wheel_r}tv; }}
.ck-tv-wheel.ap {{ min-width: {wheel_ap}tv; }}
label.ck-tv-wheel-value {{ {wheel_size} }}
.ck-tv-wheel.ap label.ck-tv-wheel-value {{ {wheel_ap_size} letter-spacing: 0; }}
.ck-tv-wheel image {{ -gtk-icon-size: 28tv; color: {ink3}; opacity: 0; margin: 6tv 0; }}
.ck-tv-wheel.tv-focus {{ box-shadow: inset 0 0 0 1.5tv {wellrim}, inset 0 2tv 4tv {wellshade}, 0 1.5tv 0 {wellglint}, 0 0 0 4tv {keytop}; }}
.ck-tv-wheel.grab {{ background-color: transparent; background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
.ck-tv-wheel.grab image {{ opacity: 1; color: alpha({keyink}, .55); }}
label.ck-tv-colon {{ font-size: 80tv; font-weight: 300; color: {ink3}; margin-top: -10tv; }}
.ck-tv-day {{ min-width: {day}tv; min-height: {day}tv; border-radius: {day_r}tv; font-size: 26tv; font-weight: 650; color: {ink3}; }}
.ck-tv-day.on {{ color: {day_on}; }}
.ck-tv-day.tv-focus {{ background-color: transparent; background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
.ck-tv-sheetcard {{ border-radius: 30tv; padding: 8tv; border-spacing: 2tv; background-color: rgba(255, 255, 255, 0.05); }}
.ck-tv-acts {{ border-spacing: 14tv; }}

.ck-tv-laps-head {{ min-height: 40tv; padding: 0 26tv; font-size: 20tv; font-weight: 650; letter-spacing: 1tv; color: {ink3}; text-transform: uppercase; }}
.ck-tv-lap {{ min-height: {lap_row}tv; padding: 0 26tv; font-size: 28tv; font-weight: 500; font-feature-settings: "tnum"; }}
.ck-tv-lap-col {{ min-width: {lap_col}tv; }}
label.ck-tv-lap-n {{ font-weight: 650; }}
label.ck-tv-lap-tag {{ font-size: 21tv; font-weight: 650; margin-left: 16tv; }}
label.ck-tv-lap-tag.fast {{ color: {fast}; }}
label.ck-tv-lap-tag.slow {{ color: {slow}; }}

label.ck-tv-what {{ font-size: 30tv; font-weight: 650; color: {ink2}; }}
label.ck-tv-timer {{ {timer_size} letter-spacing: -6tv; margin: 6tv -6tv 10tv 0; }}
label.ck-tv-note {{ font-size: 28tv; font-weight: 500; color: {ink2}; }}
.ck-tv-presets {{ border-spacing: 12tv; }}
.ck-tv-preset {{ min-height: {preset_h}tv; padding: 0 26tv; border-radius: {preset_r}tv; font-size: 24tv; font-weight: 650; color: {ink2}; }}
.ck-tv-preset.on {{ color: {ink}; }}
.ck-tv-preset.tv-focus {{ background-color: transparent; background-image: linear-gradient(180deg, {keytop}, {keybottom}); color: {keyink};
  box-shadow: inset 0 1.5tv 0 {keyglint}, 0 0 0 1.5tv {keyrim}, 0 3tv 10tv {keydrop}; }}
label.ck-tv-tab-time {{ font-feature-settings: "tnum"; color: {running}; margin-left: 8tv; }}
.tv-tab.tv-key label.ck-tv-tab-time {{ color: {running_key}; }}
.tv-ab-item.off {{ opacity: .35; }}

.ck-tv-calm label.ck-tv-big {{ {calm_big} letter-spacing: -12.8tv; margin-left: -12tv; margin-right: -12.8tv; }}
.ck-tv-calm label.ck-tv-ap {{ {calm_ap} margin-left: 24tv; }}
label.ck-tv-calm-line {{ {calm_line} letter-spacing: -0.4tv; color: {ink2}; margin-top: 14tv; }}
label.ck-tv-calm-line.first {{ margin-top: 0; }}
.ck-tv-wall {{ margin-top: 18tv; }}
.ck-tv-wall > box {{ min-width: 300tv; }}
label.ck-tv-wall-city {{ {calm_wall} color: {ink3}; }}
label.ck-tv-wall-time {{ {calm_wall} font-weight: 650; color: {ink}; margin-left: 12tv; font-feature-settings: "tnum"; }}
.ck-tv-calm-track {{ margin-top: 26tv; min-height: 6tv; border-radius: 3tv; }}
.ck-tv-calm-fill {{ min-height: 6tv; border-radius: 3tv; background-color: {ring}; }}
"""


def _line(size: float) -> int:
    """Figtree's own line box at `size` (ascent .95, descent .25, each to a whole pixel), as the mockup's
    normal line height; Pango's natural line is taller (TODO(kit): one helper with luma_depot.tv_views)."""
    return int(math.floor(0.95 * size + 0.5) + math.floor(0.25 * size + 0.5))


def _lines(css: str) -> str:
    """Every rule that sets a font size gets Figtree's line box, on its labels too."""
    def fix(match: re.Match) -> str:
        body = match.group(0)
        size = re.search(r"font-size: ([0-9.]+)tv;", body)
        if size is None or "line-height" in body:
            return body
        return body[:-1].rstrip() + f" line-height: {_line(float(size.group(1)))}tv; }}"

    def labels(match: re.Match) -> str:
        selectors, body = match.group(1), match.group(2)
        size = re.search(r"font-size: ([0-9.]+)tv;", body)
        if size is None or "line-height" in body or re.search(r"(^|[ ,])label", selectors):
            return match.group(0)
        inner = ", ".join(f"{part.strip()} label" for part in selectors.split(","))
        return match.group(0) + f"\n{inner} {{ line-height: {_line(float(size.group(1)))}tv; }}"
    css = re.sub(r"([^{}\n][^{}]*?)\s*(\{[^{}]*\})", labels, css)
    return re.sub(r"\{[^{}]*\}", fix, css)


def _scoped(css: str) -> str:
    """Each rule inside the stage, so it outranks the kit's `.lumaui-tv-stage label` colour."""
    return re.sub(r"([^{}]+)\{([^{}]*)\}", lambda m: ", ".join(
        ".lumaui-tv-stage " + part.strip() for part in m.group(1).split(",")) + " {" + m.group(2) + "}\n", css)


def _style(opaque: bool) -> str:
    m = lambda name: tv_material(name, opaque=opaque)  # noqa: E731
    return _lines(_scoped(STYLE.format(
        big=_w(CK["big"]), sub=_w(CK["big_sub"]), ap=_w(CK["big_ap"]), line=_w(CK["line"]),
        city_radius=CK["city_radius"], city_gap=CK["city_gap"], lap_col=CK["lap_column"], cp0=CK["city_padding"][0], cp1=CK["city_padding"][1], cp2=CK["city_padding"][2],
        city_name=_w(CK["city_name"]), city_icon=CK["city_icon"], city_time=_w(CK["city_time"]), city_ap=_w(CK["city_ap"]),
        city_meta=_w(CK["city_meta"]), alarm_title=_w(CK["alarm_title"]), alarm_days=CK["alarm_days"],
        alarm_time=_w(CK["alarm_time"]), alarm_ap=_w(CK["alarm_ap"]),
        wheel_w=CK["wheel"][0], wheel_h=CK["wheel"][1], wheel_r=CK["wheel_radius"], wheel_ap=CK["wheel_ap_width"],
        wheel_size=_w(CK["wheel_size"]), wheel_ap_size=_w(CK["wheel_ap_size"]), day=CK["day_key"], day_r=CK["day_key"] / 2,
        lap_row=CK["lap_row"], timer_size=_w(CK["timer_size"]), preset_h=CK["preset_height"], preset_r=CK["preset_radius"],
        calm_big=_w(CK["calm_big"]), calm_ap=_w(CK["calm_ap"]), calm_line=_w(CK["calm_line"]), calm_wall=_w(CK["calm_wall"]),
        fast=CK["fast"], slow=CK["slow"], day_on=CK["day_on"], running=CK["running"], running_key=CK["running_on_key"],
        ring=CK["ring"], ink=m("ink"), ink2=m("ink_2"), ink3=m("ink_3"), sun=m("sun"), moon=m("moon"), keyink=m("key_ink"),
        keytop=m("key_top"), keybottom=m("key_bottom"), keyglint=m("key_glint"), keyrim=m("key_rim"), keydrop=m("key_drop"),
        wellrim=m("well_rim"), wellshade=m("well_shade"), wellglint=m("well_glint"))))


def _label(text: str = "", css: str = "", *, xalign: float = 0.0) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=xalign)
    for name in css.split():
        label.add_css_class(name)
    return label


def _box(css: str = "", *, vertical: bool = False, **props) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, **props)
    for name in css.split():
        box.add_css_class(name)
    return box


def _clear(box: Gtk.Box) -> None:
    while child := box.get_first_child():
        box.remove(child)


def _set(widget: Gtk.Widget, name: str, on: bool) -> None:
    (widget.add_css_class if on else widget.remove_css_class)(name)


class BigTime(Gtk.Box):
    """A figure, then its seconds or hundredths, then AM/PM, on one baseline."""

    __gtype_name__ = "ClockTVBigTime"

    def __init__(self) -> None:
        super().__init__(valign=Gtk.Align.START)
        self.figure = _label("", "ck-tv-big tv-num")
        self.sub = _label("", "ck-tv-sub tv-num")
        self.ap = _label("", "ck-tv-ap")
        for part in (self.figure, self.sub, self.ap):
            part.set_valign(Gtk.Align.BASELINE_FILL)
            self.append(part)

    def show(self, figure: str, sub: str = "", ap: str = "") -> None:
        self.figure.set_label(figure)
        self.sub.set_label(sub)
        self.sub.set_visible(bool(sub))
        self.ap.set_label(ap)
        self.ap.set_visible(bool(ap))


class WallpaperRoom(Gtk.Widget):
    """The room for a screen with no art of its own: the wallpaper, heavily blurred and dimmed.

    The look of the C kit's TV frame room and the mockups' `.room` (120 past every edge, blur 90,
    saturate 1.2, brightness .45), made once at an eighth of the size with GSK's blur and drawn
    as one texture, so nothing is blurred live.
    TODO(kit): this belongs in luma_appkit.tv_media.TvRoom.set_wallpaper, which grades the
    wallpaper as album art today.
    """

    __gtype_name__ = "ClockTVWallpaperRoom"
    BLEED, BLUR, SCALE = 120, 90, 8

    def __init__(self) -> None:
        super().__init__(can_target=False, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        from luma_appkit.tv_media import desktop_wallpaper
        self.path = desktop_wallpaper()
        self._texture: Gdk.Texture | None = None
        self._size = (0, 0)

    def _bake(self, width: int, height: int) -> None:
        self._size = (width, height)
        self._texture = None
        native = self.get_native()
        if not self.path or native is None or native.get_renderer() is None:
            return
        try:
            source = Gdk.Texture.new_from_filename(self.path)
        except GLib.Error:
            return
        unit = min(width / 1920, height / 1080) or 1.0
        bleed = self.BLEED * unit
        bw, bh = (width + 2 * bleed) / self.SCALE, (height + 2 * bleed) / self.SCALE
        scale = max(bw / source.get_width(), bh / source.get_height())
        cw, ch = source.get_width() * scale, source.get_height() * scale
        box = Graphene.Rect().init(0, 0, bw, bh)
        snapshot = Gtk.Snapshot()
        snapshot.push_blur(self.BLUR * unit / self.SCALE)
        snapshot.push_clip(box)
        snapshot.append_texture(source, Graphene.Rect().init((bw - cw) / 2, (bh - ch) / 2, cw, ch))
        snapshot.pop()
        snapshot.pop()
        node = snapshot.to_node()
        if node is None:
            return
        small = native.get_renderer().render_texture(node, box)
        # saturate(1.2) then brightness(.45), the CSS filter matrices, on the blurred picture
        downloader = Gdk.TextureDownloader.new(small)
        downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = downloader.download_bytes()
        pixels = bytearray(data.get_data())
        k = 1.2
        m = ((0.213 + 0.787 * k, 0.715 - 0.715 * k, 0.072 - 0.072 * k),
             (0.213 - 0.213 * k, 0.715 + 0.285 * k, 0.072 - 0.072 * k),
             (0.213 - 0.213 * k, 0.715 - 0.715 * k, 0.072 + 0.928 * k))
        for i in range(0, len(pixels), 4):
            r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
            for c in range(3):
                v = m[c][0] * r + m[c][1] * g + m[c][2] * b
                pixels[i + c] = int(min(255.0, max(0.0, v)) * 0.45 + 0.5)
        self._texture = Gdk.MemoryTexture.new(small.get_width(), small.get_height(), Gdk.MemoryFormat.R8G8B8A8,
                                              GLib.Bytes.new(bytes(pixels)), stride)

    def do_snapshot(self, snapshot) -> None:
        w, h = self.get_width(), self.get_height()
        snapshot.append_color(_rgba("#000000"), Graphene.Rect().init(0, 0, w, h))
        if (w, h) != self._size:
            self._bake(w, h)
        if self._texture is None:
            return
        bleed = self.BLEED * (min(w / 1920, h / 1080) or 1.0)
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, h))
        snapshot.append_scaled_texture(self._texture, Gsk.ScalingFilter.LINEAR,
                                       Graphene.Rect().init(-bleed, -bleed, w + 2 * bleed, h + 2 * bleed))
        snapshot.pop()


def _rgba(value: str) -> Gdk.RGBA:
    colour = Gdk.RGBA()
    colour.parse(value)
    return colour


class TimerRing(Gtk.Widget):
    """The timer's ring: a recessed track, the time left as an arc, a soft glow behind."""

    __gtype_name__ = "ClockTVTimerRing"

    def __init__(self) -> None:
        super().__init__(can_target=False, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.add_css_class("ck-tv-ring")
        self.fraction = 1.0

    def set_fraction(self, fraction: float) -> None:
        fraction = max(0.0, min(1.0, fraction))
        if abs(fraction - self.fraction) > 1e-4:
            self.fraction = fraction
            self.queue_draw()

    def do_snapshot(self, snapshot) -> None:
        w, h = self.get_width(), self.get_height()
        size = min(w, h)
        if size <= 0:
            return
        u = size / CK["ring_size"]
        cx, cy = w / 2, h / 2
        glow = Gdk.RGBA()
        glow.parse(CK["glow"])
        clear = Gdk.RGBA()
        clear.parse("rgba(0,0,0,0)")
        stops = []
        for offset, colour in ((0.0, glow), (1.0, clear)):
            stop = Gsk.ColorStop()
            stop.offset, stop.color = offset, colour
            stops.append(stop)
        reach = size / 2 + 40 * u
        bounds = Graphene.Rect().init(cx - reach, cy - reach, 2 * reach, 2 * reach)
        snapshot.append_radial_gradient(bounds, Graphene.Point().init(cx, cy), reach, reach, 0.0, 1.0, stops)
        stroke = CK["ring_stroke"] * u
        radius = size / 2 - stroke / 2 - 1 * u
        track, arc = Gdk.RGBA(), Gdk.RGBA()
        track.parse(CK["ring_track"])
        arc.parse(CK["ring"])
        style = Gsk.Stroke.new(stroke)
        builder = Gsk.PathBuilder.new()
        builder.add_circle(Graphene.Point().init(cx, cy), radius)
        snapshot.append_stroke(builder.to_path(), style, track)
        if self.fraction > 0:
            style.set_line_cap(Gsk.LineCap.ROUND)
            builder = Gsk.PathBuilder.new()
            start = -math.pi / 2
            end = start + 2 * math.pi * min(self.fraction, 0.9999)
            builder.move_to(cx + radius * math.cos(start), cy + radius * math.sin(start))
            builder.svg_arc_to(radius, radius, 0, self.fraction > 0.5, True,
                               cx + radius * math.cos(end), cy + radius * math.sin(end))
            snapshot.append_stroke(builder.to_path(), style, arc)


class ClockTV(TvStage):
    """Clock's TV presentation over the window's store, stopwatch and countdown."""

    __gtype_name__ = "PrairieClockTV"

    def __init__(self, window) -> None:
        super().__init__()
        add_tv_style(_style)
        self.window = window
        self.page = "world"
        self._sheet = None
        self._release_idle = None
        self._wheel_grab: str | None = None
        self._draft: dict | None = None
        self._search_serial = 0
        self._tick_source = 0
        self._lap_count = -1

        self.room = WallpaperRoom()
        self.room.add_css_class("ck-tv-room")
        self.place(self.room, fill=True)
        self.bar = TvTopBar()
        self.place(self.bar, **TvTopBar.PIN)
        self.focus = TvFocus(self, on_back=self._back)
        self.tabs = []
        for index, (key, name) in enumerate(PAGES):
            tab = TvTab(name)
            tab.time = _label("", "ck-tv-tab-time")
            tab.time.set_visible(False)
            tab.label.get_parent().append(tab.time)
            self.focus.add(tab, group="tabs", on_focus=lambda k=key: self.open_page(k),
                           on_activate=lambda k=key: self._enter_page(k))
            self.tabs.append(tab)
        self.bar.set_tabs(self.tabs)

        self.parts: dict[str, list[Gtk.Widget]] = {key: [] for key, _name in PAGES}
        self._build_world()
        self._build_alarms()
        self._build_stopwatch()
        self._build_timer()
        self.ab = TvActionBar()
        self.ab_secondary = self.ab.add_item("Reset", icon="rotate-ccw")
        self.ab_primary = self.ab.add_item("Start", icon="play")
        self.focus.add(self.ab_secondary, group="ab", on_activate=self._secondary)
        self.focus.add(self.ab_primary, group="ab", on_activate=self._primary)
        self.focus.set_group_entry("ab", lambda: self.ab_primary)
        self.place(self.ab, **TvActionBar.PIN)
        self.calm = _box("ck-tv-calm", vertical=True, opacity=0, can_target=False, valign=Gtk.Align.END)
        self.place(self.calm, left=96, right=96, bottom=49)
        self.idle = TvIdle(self.focus, seconds=CK["idle_seconds"], on_idle=self._go_idle, on_wake=self._wake)
        self.focus.add_filter(self._play_key)
        self.connect("map", lambda *_a: self._retick())
        self.connect("unmap", lambda *_a: self._stop_tick())
        self.open_page("world")
        self.focus.focus(self.tabs[0])

    # ── time ──────────────────────────────────────────────────────────

    def _now(self) -> datetime:
        return self.window._now()

    def _here(self) -> datetime:
        return self._now().astimezone(ZoneInfo(self.window.home))

    def _clock(self, moment: datetime) -> tuple[str, str]:
        return format_clock(moment, hour24=self.window.hour24)

    # ── pages ─────────────────────────────────────────────────────────

    def _part(self, page: str, widget: Gtk.Widget, **pin) -> Gtk.Widget:
        self.place(widget, **pin)
        self.parts[page].append(widget)
        return widget

    def open_page(self, key: str) -> None:
        """Show a page (moving along the tabs opens each)."""
        self.page = key
        index = [k for k, _n in PAGES].index(key)
        self.bar.set_open(index)
        for page, widgets in self.parts.items():
            for widget in widgets:
                widget.set_visible(page == key and getattr(widget, "ck_shown", True))
        self.ab.set_visible(key in ("stopwatch", "timer"))
        self.refresh()
        self._retick()

    def _enter_page(self, key: str) -> None:
        """OK on a tab steps into its page, as Down does."""
        self.focus.move(DOWN)

    def refresh(self) -> None:
        {"world": self._draw_world, "alarm": self._draw_alarms, "stopwatch": self._draw_stopwatch,
         "timer": self._draw_timer}[self.page]()
        self._draw_ab()
        self._draw_tabs()
        if self.idle.idle:
            self._draw_calm()

    def _back(self) -> bool:
        """Back from a page returns to its tab; from the bar it leaves (the TV home)."""
        if self.focus.group_of(self.focus.focused) not in ("tabs", ""):
            self.focus.focus(self.tabs[[k for k, _n in PAGES].index(self.page)])
            return True
        return False

    def _play_key(self, keyval: int, _state) -> bool:
        """Space or the remote's play key starts and stops the stopwatch and the timer."""
        if keyval not in (Gdk.KEY_space, Gdk.KEY_AudioPlay, Gdk.KEY_AudioPause) or self._sheet is not None:
            return False
        if self.page in ("stopwatch", "timer") and not self.idle.idle:
            self._primary()
            return True
        return False

    # ── ticking ───────────────────────────────────────────────────────

    def interval(self) -> int:
        if self.page == "stopwatch" and self.window.stopwatch.running:
            return 31
        if self.window.countdown.running:
            return 200
        return 1000

    def _retick(self) -> None:
        self._stop_tick()
        if self.get_mapped():
            self._tick_source = GLib.timeout_add(self.interval(), self._tick)

    def _stop_tick(self) -> None:
        if self._tick_source:
            GLib.source_remove(self._tick_source)
            self._tick_source = 0

    def _tick(self) -> bool:
        window = self.window
        if window.countdown.running and window.countdown.finished():
            window.countdown.pause()
            window.timer_done = True
            window._release_timer()
            self.toast(f"{window.timer_label} is done", lead="bell", ms=TV["motion"]["toast_long_ms"])
            if self.page == "timer":
                self.focus.focus(self.ab_primary)
        if self.page == "world" and self._sheet is None:
            self._draw_world_times()
        elif self.page == "alarm":
            self._draw_alarm_hero()
        elif self.page == "stopwatch":
            self._draw_stopwatch()
        elif self.page == "timer":
            self._draw_timer()
            self._draw_ab()
        self._draw_tabs()
        if self.idle.idle:
            self._draw_calm()
        wanted = self.interval()
        if getattr(self, "_ticking_at", None) != wanted:
            self._ticking_at = wanted
            self._retick()
            return False
        return True

    def toast(self, title: str, *, lead: str | None = None, ms: int | None = None) -> None:
        TvToast.show(self, title, lead=lead, ms=ms)

    # ── World ─────────────────────────────────────────────────────────

    def _build_world(self) -> None:
        self.world_hero = _box("ck-tv-hero", vertical=True)
        self.world_time = BigTime()
        self.world_date = _label("", "ck-tv-line ck-tv-under")
        self.world_hero.append(self.world_time)
        self.world_hero.append(self.world_date)
        self._part("world", self.world_hero, left=96, top=CK["hero_top"])
        self.cities = _box("ck-tv-cities", homogeneous=True)
        self._part("world", self.cities, left=96, right=96, bottom=56, height=CK["city_height"])
        self._city_views: list[tuple[object, Gtk.Widget, Gtk.Label, Gtk.Label, Gtk.Label, Gtk.Image]] = []
        self.focus.set_group_entry("cities", lambda: self._city_cards[0] if self._city_cards else self.add_card)
        self._city_cards: list[Gtk.Widget] = []
        self._load_cities()

    def _load_cities(self) -> None:
        held = self.focus.focused in getattr(self, "_city_cards", []) or self.focus.focused is getattr(self, "add_card", None)
        self.focus.clear("cities")
        _clear(self.cities)
        self._city_views, self._city_cards = [], []
        for record in self.window.store.world_clocks():
            card = _box("ck-tv-city tv-bar", vertical=True, accessible_role=Gtk.AccessibleRole.BUTTON)
            head = _box("ck-tv-city-head")
            name = _label(record.label, "ck-tv-city-name")
            name.set_hexpand(True)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            glyph = icons.image("sun")
            glyph.set_valign(Gtk.Align.CENTER)
            head.append(name)
            head.append(glyph)
            card.append(head)
            card.append(Gtk.Box(vexpand=True))
            at = Gtk.Box()
            figure = _label("", "ck-tv-city-time tv-num")
            ap = _label("", "ck-tv-city-ap")
            for part in (figure, ap):
                part.set_valign(Gtk.Align.BASELINE_FILL)
                at.append(part)
            card.append(at)
            meta = _label("", "ck-tv-city-meta")
            card.append(meta)
            self.focus.add(card, group="cities", on_activate=lambda r=record, c=card: self._ask_remove(r, c))
            self.cities.append(card)
            self._city_cards.append(card)
            self._city_views.append((record, card, figure, ap, meta, glyph))
        self.add_card = _box("ck-tv-add tv-well ck-tv-city", vertical=True, accessible_role=Gtk.AccessibleRole.BUTTON,
                             valign=Gtk.Align.FILL)
        inner = _box(vertical=True, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, vexpand=True)
        plus = icons.image("plus")
        inner.append(plus)
        inner.append(_label("Add a city", xalign=0.5))
        self.add_card.append(inner)
        self.add_card.remove_css_class("tv-bar")
        self.focus.add(self.add_card, group="cities", on_activate=self._open_add)
        self.cities.append(self.add_card)
        self._draw_world_times()
        if held:
            self.focus.focus(self._city_cards[0] if self._city_cards else self.add_card)

    def _draw_world(self) -> None:
        self._draw_world_times()

    def _draw_world_times(self) -> None:
        now, here = self._now(), self._here()
        value, period = self._clock(here)
        self.world_time.show(value, f":{here.second:02d}", period)
        self.world_date.set_label(f"{here.strftime('%A, %B')} {here.day} · {self.window.home_label}")
        for record, _card, figure, ap, meta, glyph in self._city_views:
            there = now.astimezone(ZoneInfo(record.zone))
            value, period = self._clock(there)
            figure.set_label(value)
            ap.set_label(period)
            ap.set_visible(bool(period))
            meta.set_label(self._city_meta(record.zone))
            night = there.hour < 7 or there.hour >= 19
            glyph.set_from_icon_name(icons.icon_name("moon" if night else "sun"))
            _set(glyph, "moon", night)
            _set(glyph, "sun", not night)

    def _city_meta(self, zone: str) -> str:
        from .clock import city_meta
        return city_meta(zone, self._now(), self.window.home)

    def _ask_remove(self, record, card) -> None:
        TvMenu.confirm(self.focus, card, f"Remove {record.label}?", "", "Remove", lambda: self._remove_city(record))

    def _remove_city(self, record) -> None:
        records = self.window.store.world_clocks()
        index = next((i for i, item in enumerate(records) if item.uid == record.uid), 0)
        try:
            self.window.store.remove_world_clock(record.uid)
        except OSError as error:
            self.toast(f"City wasn’t removed: {error}", lead="circle-alert")
            return
        self.window._load_cities()
        self._load_cities()
        cards = self._city_cards
        self.focus.focus(cards[min(index, len(cards) - 1)] if cards else self.add_card)
        self.toast(f"Removed {record.label}", lead="trash-2")

    # Add a city: Weather's Add a place sheet, typing at once

    def _offers(self) -> list[PlaceResult]:
        from .clock import SUGGESTED_PLACES
        have = {record.label.casefold() for record in self.window.store.world_clocks()}
        fixture = self.window.fixture
        offers = ([PlaceResult(item["name"], item.get("region", ""), item["zone"]) for item in fixture.places()]
                  if fixture is not None else [PlaceResult(*place) for place in SUGGESTED_PLACES])
        return [place for place in offers if place.name.casefold() not in have][:5]

    def _open_add(self) -> None:
        panel = self._panel("Add a city")
        self._field = TvField(placeholder="City or ZIP", action="Search")
        panel.append(self._field)
        self._list = _box("ck-tv-list", vertical=True)
        panel.append(self._list)
        self.focus.add(self._field.text, group="sheet", editable=True, on_activate=self._field_ok)
        self._field.text.connect("changed", lambda *_a: self._search_later())
        self._show_sheet(panel, [self._field.text], first=self._field.text)
        self._fill_places(self._offers(), "")

    def _field_ok(self) -> None:
        if self._place_rows:
            self.focus.focus(self._place_rows[0])

    def _search_later(self) -> None:
        self._search_serial += 1
        serial, query = self._search_serial, self._field.get_value()
        if not query.strip():
            self._fill_places(self._offers(), "")
            return
        GLib.timeout_add(180, self._search_now, serial, query)

    def _search_now(self, serial: int, query: str) -> bool:
        if serial != self._search_serial:
            return False
        provider = self.window._place_provider

        def run() -> None:
            try:
                provider.load()
                found = provider.search(query)
            except (OSError, ValueError, RuntimeError):
                found = []
            GLib.idle_add(self._searched, serial, query, found)
        threading.Thread(target=run, daemon=True, name="clock-tv-search").start()
        return False

    def _searched(self, serial: int, query: str, found) -> bool:
        if serial == self._search_serial and self._sheet is not None:
            have = {(record.label.casefold(), record.zone) for record in self.window.store.world_clocks()}
            self._fill_places([p for p in found if (p.name.casefold(), p.value) not in have][:5], query)
        return False

    def _fill_places(self, places, query: str) -> None:
        rows = getattr(self, "_place_rows", [])
        held = rows.index(self.focus.focused) if self.focus.focused in rows else -1
        for row in rows:
            self.focus.remove(row)
        _clear(self._list)
        self._place_rows = []
        places = places[:3 if self.docked == "keyboard" else 5]
        now = self._now()
        for place in places:
            row = _box("ck-tv-place", accessible_role=Gtk.AccessibleRole.BUTTON)
            lead = _box("ck-tv-place-lead", valign=Gtk.Align.CENTER)
            pin = icons.image("map-pin")
            lead.append(pin)
            row.append(lead)
            name = _label(place.name, "ck-tv-place-name")
            name.set_hexpand(True)
            name.set_valign(Gtk.Align.CENTER)
            row.append(name)
            region = _label(place.subtitle, "ck-tv-place-region")
            region.set_valign(Gtk.Align.CENTER)
            row.append(region)
            try:
                value, period = self._clock(now.astimezone(ZoneInfo(place.value)))
                when = f"{value} {period}".strip()
            except (ValueError, KeyError):
                when = ""
            time = _label(when, "ck-tv-place-time", xalign=1.0)
            time.set_valign(Gtk.Align.CENTER)
            row.append(time)
            self.focus.add(row, group="sheet", on_activate=lambda p=place: self._add_city(p))
            self._list.append(row)
            self._place_rows.append(row)
        if query and not places:
            self._list.append(_label("No places found", "ck-tv-none"))
        self.focus.set_scope_items([self._field.text, *self._place_rows])
        if held >= 0:
            self.focus.focus(self._place_rows[min(held, len(self._place_rows) - 1)] if self._place_rows else self._field.text)

    def _add_city(self, place: PlaceResult) -> None:
        try:
            if not place.value:
                raise ValueError("That place has no time zone")
            self.window.store.add_world_clock(place.name, place.value)
        except (OSError, ValueError) as error:
            self.toast(f"City wasn’t added: {error}", lead="circle-alert")
            return
        self._close_sheet()
        self.window._load_cities()
        self._load_cities()
        if len(self._city_cards):
            self.focus.focus(self._city_cards[-1])
        self.toast(f"Added {place.name}", lead="map-pin")

    # ── sheets ────────────────────────────────────────────────────────

    def _panel(self, title: str) -> Gtk.Box:
        panel = _box("tv-sheet ck-tv-panel", vertical=True)
        panel.set_size_request(round(TV["sheet"]["width"] * (self.unit or 1)), -1)
        panel.append(_label(title, "tv-sheet-title"))
        return panel

    def _show_sheet(self, panel: Gtk.Widget, items, *, first=None) -> None:
        self._close_sheet(restore=False)
        scrim = _box("tv-scrim")
        self.place(scrim, fill=True)
        self.place(panel, center_x=True, center_y=True)
        self._sheet = (scrim, panel)
        self._release_idle = self.idle.hold()
        self._sheet_items = list(items)
        self.focus.push_scope(items, on_back=self._sheet_back, first=first)

    def _sheet_back(self) -> bool:
        if self._wheel_grab is not None:
            self._grab_wheel(None)
            return False
        self._close_sheet(restore=False)
        return True

    def _close_sheet(self, *, restore: bool = True) -> None:
        if self._sheet is None:
            return
        for widget in self._sheet:
            self.remove(widget)
        self._sheet = None
        self._wheel_grab = None
        self._draft = None
        if self._release_idle:
            self._release_idle()
            self._release_idle = None
        if restore and self.focus.in_scope:
            self.focus.pop_scope()

    # ── Alarms ────────────────────────────────────────────────────────

    def _build_alarms(self) -> None:
        self.alarm_hero = _box("ck-tv-hero", vertical=True)
        self.alarm_eyebrow = _label("", "ck-tv-line")
        self.alarm_time = BigTime()
        self.alarm_note = _label("", "ck-tv-line ck-tv-under")
        for part in (self.alarm_eyebrow, self.alarm_time, self.alarm_note):
            self.alarm_hero.append(part)
        self.new_button = TvButton("New alarm", icon="plus")
        self.new_button.set_halign(Gtk.Align.START)
        self.alarm_hero.append(self.new_button)
        self.focus.add(self.new_button, group="alarm-hero", on_activate=lambda: self._edit_alarm(None))
        self._part("alarm", self.alarm_hero, left=96, top=CK["hero_top"])
        self.alarm_card = _box("ck-tv-card tv-bar", vertical=True)
        self._part("alarm", self.alarm_card, left=CK["alarms_left"], right=96, top=CK["hero_top"])
        self.empty = _box("ck-tv-empty tv-bar", vertical=True)
        icon = _box("ck-tv-empty-icon", halign=Gtk.Align.CENTER)
        glyph = icons.image("alarm-clock")
        glyph.set_hexpand(True)
        glyph.set_halign(Gtk.Align.CENTER)
        icon.append(glyph)
        self.empty.append(icon)
        self.empty.append(_label("No alarms yet", "ck-tv-empty-title", xalign=0.5))
        self.empty.append(_label("Add an alarm for when you need it.", "ck-tv-empty-body", xalign=0.5))
        self.empty_button = TvButton("New alarm", icon="plus")
        self.empty_button.set_halign(Gtk.Align.CENTER)
        self.empty.append(self.empty_button)
        self.focus.add(self.empty_button, group="alarm-hero", on_activate=lambda: self._edit_alarm(None))
        self._part("alarm", self.empty, center_x=True, top=300, width=900)
        self._alarm_rows: list[tuple[Alarm, Gtk.Widget, Gtk.Widget]] = []
        self._load_alarms()

    def _load_alarms(self, *, keep: str | None = None) -> None:
        focused = self.focus.focused
        keep = keep or next((("row:" if row is focused else "sw:") + alarm.uid
                             for alarm, row, switch in self._alarm_rows if focused in (row, switch)), None)
        self.focus.clear("alarms")
        _clear(self.alarm_card)
        self._alarm_rows = []
        alarms = self.window.store.alarms()
        empty = not alarms
        for widget, shown in ((self.alarm_hero, not empty), (self.alarm_card, not empty), (self.empty, empty)):
            widget.ck_shown = shown
            widget.set_visible(shown and self.page == "alarm")
        now = self._now()
        for alarm in alarms:
            row = _box("ck-tv-row ck-tv-alarm", accessible_role=Gtk.AccessibleRole.BUTTON)
            _set(row, "off", not alarm.enabled)
            text = _box("ck-tv-alarm-text", vertical=True, valign=Gtk.Align.CENTER, hexpand=True)
            text.append(_label(alarm.label or "Alarm", "ck-tv-row-title"))
            text.append(_label(self._repeat(alarm, now), "ck-tv-row-sub"))
            row.append(text)
            at = _box("ck-tv-alarm-at", valign=Gtk.Align.CENTER)
            value, period = self._clock(now.replace(hour=alarm.hour, minute=alarm.minute))
            for part in (_label(value, "ck-tv-alarm-time tv-num"), _label(period, "ck-tv-alarm-ap")):
                part.set_valign(Gtk.Align.BASELINE_FILL)
                part.set_visible(bool(part.get_label()))
                at.append(part)
            row.append(at)
            switch = _box("tv-switch", valign=Gtk.Align.CENTER, halign=Gtk.Align.END,
                          accessible_role=Gtk.AccessibleRole.SWITCH)
            _set(switch, "on", alarm.enabled)
            knob = _box("tv-switch-knob", valign=Gtk.Align.CENTER)
            switch.append(knob)
            switch.update_property([Gtk.AccessibleProperty.LABEL], [f"{alarm.label or 'Alarm'} on"])
            row.append(switch)
            self.focus.add(row, group="alarms", on_activate=lambda a=alarm: self._edit_alarm(a),
                           on_key=lambda d, s=switch: self._row_key(d, s))
            self.focus.add(switch, group="alarms", on_activate=lambda a=alarm: self._flip(a),
                           on_key=lambda d, r=row: self._switch_key(d, r))
            self.alarm_card.append(row)
            self._alarm_rows.append((alarm, row, switch))
        self._draw_alarm_hero()
        if keep:
            kind, uid = keep.split(":", 1)
            hit = next(((row if kind == "row" else switch) for alarm, row, switch in self._alarm_rows if alarm.uid == uid), None)
            self.focus.focus(hit or (self.empty_button if empty else self.new_button))

    def _row_key(self, direction: str, switch: Gtk.Widget) -> bool:
        if direction == RIGHT:
            self.focus.focus(switch)
            return True
        return False

    def _switch_key(self, direction: str, row: Gtk.Widget) -> bool:
        if direction == LEFT:
            self.focus.focus(row)
            return True
        if direction in (UP, DOWN):
            switches = [switch for _a, _r, switch in self._alarm_rows]
            index = switches.index(self.focus.focused) + (1 if direction == DOWN else -1)
            if 0 <= index < len(switches):
                self.focus.focus(switches[index])
                return True
            if direction == UP:
                return False
            return True
        return False

    def _repeat(self, alarm: Alarm, now: datetime) -> str:
        fixture = self.window.fixture
        days = fixture.alarm_days.get(alarm.uid) if fixture is not None else None
        if days is None:
            days = alarm.repeat_text() if alarm.days else (
                "Today" if next_occurrence(alarm, now).date() == now.date() else "Tomorrow")
        return days

    def _next(self, now: datetime):
        enabled = [alarm for alarm in self.window.store.alarms() if alarm.enabled]
        if not enabled:
            return None
        if self.window.fixture is not None:
            minute = now.hour * 60 + now.minute
            alarm, gap = min(((a, (a.hour * 60 + a.minute - minute) % 1440 or 1440) for a in enabled), key=lambda p: p[1])
            return alarm, now + timedelta(minutes=gap), gap
        alarm, moment = min(((a, next_occurrence(a, now)) for a in enabled), key=lambda p: p[1])
        return alarm, moment, int((moment - now).total_seconds() // 60)

    def _draw_alarms(self) -> None:
        self._draw_alarm_hero()

    def _draw_alarm_hero(self) -> None:
        upcoming = self._next(self._now())
        self.alarm_eyebrow.set_label("Next alarm" if upcoming else "No alarms on")
        self.alarm_time.set_visible(upcoming is not None)
        self.alarm_note.set_visible(upcoming is not None)
        if upcoming:
            alarm, moment, minutes = upcoming
            value, period = self._clock(moment)
            self.alarm_time.show(value, "", period)
            self.alarm_note.set_label(f"{alarm.label or 'Alarm'} · in {minutes // 60} h {minutes % 60} min")

    def _flip(self, alarm: Alarm) -> None:
        try:
            if not self.window.store.update_alarm_enabled(alarm.uid, not alarm.enabled):
                raise ValueError("Alarm no longer exists")
        except (OSError, ValueError) as error:
            self.toast(f"Alarm wasn’t changed: {error}", lead="circle-alert")
            return
        self.window._reschedule()
        self.window._load_alarms()
        self.window._show_actions()
        self._load_alarms(keep="sw:" + alarm.uid)

    # the editor

    def _edit_alarm(self, alarm: Alarm | None) -> None:
        base = alarm or Alarm(uuid.uuid4().hex, "Alarm", 7, 0, (), True)
        self._draft = {"alarm": alarm, "uid": base.uid, "label": base.label or "Alarm", "hour": base.hour,
                       "minute": base.minute, "days": set(base.days), "snooze": base.snooze_minutes > 0,
                       "enabled": base.enabled if alarm is not None else True, "base": base}
        draft = self._draft
        panel = self._panel("Edit alarm" if alarm is not None else "New alarm")
        wheels = _box("ck-tv-wheels", halign=Gtk.Align.CENTER)
        self._wheels = {}
        for key in ("hour", "minute", "period"):
            if key == "period" and self.window.hour24:
                continue
            if key == "minute":
                colon = _label(":", "ck-tv-colon")
                colon.set_valign(Gtk.Align.CENTER)
                wheels.append(colon)
            wheel = _box("ck-tv-wheel tv-well" + (" ap" if key == "period" else ""),
                         accessible_role=Gtk.AccessibleRole.SPIN_BUTTON)
            value = _label("", "ck-tv-wheel-value tv-num", xalign=0.5)
            value.set_hexpand(True)
            value.set_valign(Gtk.Align.CENTER)
            layer = Gtk.Overlay(child=value, hexpand=True)
            for name, align in (("chevron-up", Gtk.Align.START), ("chevron-down", Gtk.Align.END)):
                chevron = icons.image(name)
                chevron.set_halign(Gtk.Align.CENTER)
                chevron.set_valign(align)
                layer.add_overlay(chevron)
            wheel.append(layer)
            wheel.value = value
            wheel.update_property([Gtk.AccessibleProperty.LABEL], [key.capitalize()])
            self.focus.add(wheel, group="sheet", on_activate=lambda k=key: self._grab_wheel(k),
                           on_key=lambda d, k=key: self._wheel_key(k, d))
            wheels.append(wheel)
            self._wheels[key] = wheel
        panel.append(wheels)
        days = _box("ck-tv-days", halign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.GROUP)
        self._day_keys = []
        for index, letter in enumerate(DAY_LETTERS):
            key = _box("ck-tv-day tv-well", accessible_role=Gtk.AccessibleRole.TOGGLE_BUTTON)
            key.append(_label(letter, xalign=0.5, ))
            key.get_first_child().set_hexpand(True)
            key.update_property([Gtk.AccessibleProperty.LABEL], [DAY_NAMES[index]])
            self.focus.add(key, group="sheet", on_activate=lambda i=index: self._toggle_day(i))
            days.append(key)
            self._day_keys.append(key)
        panel.append(days)
        card = _box("ck-tv-sheetcard", vertical=True)
        self._label_row = _box("ck-tv-row", accessible_role=Gtk.AccessibleRole.BUTTON)
        title = _box(vertical=True, valign=Gtk.Align.CENTER, hexpand=True)
        title.append(_label("Label", "ck-tv-row-title"))
        self._label_row.append(title)
        self._label_value = _label("", "ck-tv-row-value")
        self._label_value.set_valign(Gtk.Align.CENTER)
        self._label_row.append(self._label_value)
        card.append(self._label_row)
        self._snooze_row = _box("ck-tv-row", accessible_role=Gtk.AccessibleRole.SWITCH)
        title = _box(vertical=True, valign=Gtk.Align.CENTER, hexpand=True)
        title.append(_label("Snooze", "ck-tv-row-title"))
        title.append(_label("9 minutes", "ck-tv-row-sub"))
        self._snooze_row.append(title)
        self._snooze_switch = _box("tv-switch", valign=Gtk.Align.CENTER)
        self._snooze_switch.append(_box("tv-switch-knob", valign=Gtk.Align.CENTER))
        self._snooze_row.append(self._snooze_switch)
        card.append(self._snooze_row)
        panel.append(card)
        self.focus.add(self._label_row, group="sheet", on_activate=self._edit_label)
        self.focus.add(self._snooze_row, group="sheet", on_activate=self._toggle_snooze)
        acts = _box("ck-tv-acts")
        items = [*self._wheels.values(), *self._day_keys, self._label_row, self._snooze_row]
        if alarm is not None:
            delete = TvButton("Hold to Delete", icon="trash-2", danger=True, hold=True)
            self.focus.add(delete, group="sheet", confirm=lambda: self._delete_alarm(alarm))
            acts.append(delete)
            items.append(delete)
        acts.append(Gtk.Box(hexpand=True))
        cancel, save = TvButton("Cancel"), TvButton("Save", accent=True)
        self.focus.add(cancel, group="sheet", on_activate=self._close_sheet)
        self.focus.add(save, group="sheet", on_activate=self._save_alarm)
        acts.append(cancel)
        acts.append(save)
        items += [cancel, save]
        panel.append(acts)
        self._draw_draft()
        self._show_sheet(panel, items, first=self._wheels["hour"])

    def _draw_draft(self) -> None:
        draft = self._draft
        if draft is None:
            return
        hour, minute = draft["hour"], draft["minute"]
        self._wheels["hour"].value.set_label(f"{hour:02d}" if self.window.hour24 else str(hour % 12 or 12))
        self._wheels["minute"].value.set_label(f"{minute:02d}")
        if "period" in self._wheels:
            self._wheels["period"].value.set_label("AM" if hour < 12 else "PM")
        for key, wheel in self._wheels.items():
            _set(wheel, "grab", self._wheel_grab == key)
        for index, key in enumerate(self._day_keys):
            _set(key, "on", index in draft["days"])
            _set(key, "tv-chip", index in draft["days"])
            _set(key, "tv-well", index not in draft["days"])
        self._label_value.set_label(draft["label"] or "Alarm")
        _set(self._snooze_switch, "on", draft["snooze"])

    def _grab_wheel(self, key: str | None) -> None:
        """OK takes a wheel (Up and Down turn it), OK again puts it down."""
        self._wheel_grab = None if key is None or self._wheel_grab == key else key
        self._draw_draft()

    def _wheel_key(self, key: str, direction: str) -> bool:
        if self._wheel_grab != key:
            return False
        draft = self._draft
        if direction in (UP, DOWN):
            step = 1 if direction == UP else -1
            if key == "hour":
                draft["hour"] = (draft["hour"] + step) % 24
            elif key == "minute":
                draft["minute"] = (5 * round(draft["minute"] / 5) + 5 * step) % 60
            else:
                draft["hour"] = (draft["hour"] + 12) % 24
        else:
            order = list(self._wheels)
            index = order.index(key) + (1 if direction == RIGHT else -1)
            if 0 <= index < len(order):
                self._wheel_grab = order[index]
                self.focus.focus(self._wheels[order[index]])
        self._draw_draft()
        return True

    def _toggle_day(self, index: int) -> None:
        days = self._draft["days"]
        days.symmetric_difference_update({index})
        self._draw_draft()

    def _toggle_snooze(self) -> None:
        self._draft["snooze"] = not self._draft["snooze"]
        self._draw_draft()

    def _edit_label(self) -> None:
        """The label types in a sheet of its own field (the system keyboard docks for it)."""
        draft = self._draft
        field = TvField(placeholder="Alarm", icon=None, action="Done")
        field.set_value(draft["label"])
        self._label_value.set_visible(False)
        self._label_row.append(field)
        self.focus.add(field.text, group="sheet", editable=True,
                       on_activate=lambda: self._label_done(field))
        field.text.connect("changed", lambda *_a: draft.__setitem__("label", field.get_value()))
        self.focus.set_scope_items([*self._sheet_items, field.text])
        self.focus.focus(field.text)

    def _label_done(self, field: TvField) -> None:
        self.focus.remove(field.text)
        self.focus.set_scope_items(self._sheet_items)
        self._label_row.remove(field)
        self._label_value.set_visible(True)
        self._draw_draft()
        self.focus.focus(self._label_row)

    def _save_alarm(self) -> None:
        draft = self._draft
        if draft is None:
            return
        base: Alarm = draft["base"]
        from dataclasses import replace
        record = replace(base, label=draft["label"] or "Alarm", hour=draft["hour"], minute=draft["minute"],
                         days=tuple(sorted(draft["days"])), enabled=draft["enabled"],
                         snooze_minutes=base.snooze_minutes or 9 if draft["snooze"] else 0)
        store = self.window.store
        index = next((i for i, item in enumerate(store.alarms()) if item.uid == record.uid), None)
        try:
            store.save_alarm(record, index=index)
        except (OSError, ValueError) as error:
            self.toast(f"Alarm wasn’t saved: {error}", lead="circle-alert")
            return
        self.window._reschedule()
        self._close_sheet()
        self.window._load_alarms()
        self.window._show_actions()
        self._load_alarms(keep="row:" + record.uid)
        now = self._now()
        minutes = max(1, math.ceil((next_occurrence(record, now) - now).total_seconds() / 60))
        self.toast(f"Alarm set for {minutes // 60} h {minutes % 60} min from now", lead="alarm-clock")

    def _delete_alarm(self, alarm: Alarm) -> None:
        try:
            self.window.store.delete_alarm(alarm.uid)
        except OSError as error:
            self.toast(f"Alarm wasn’t deleted: {error}", lead="circle-alert")
            return
        self.window._reschedule()
        self._close_sheet()
        self.window._load_alarms()
        self.window._show_actions()
        self._load_alarms()
        self.focus.focus(self.new_button if self.window.store.alarms() else self.empty_button)
        self.toast("Alarm deleted", lead="trash-2")

    # ── Stopwatch ─────────────────────────────────────────────────────

    def _build_stopwatch(self) -> None:
        self.sw_time = BigTime()
        self.sw_time.set_halign(Gtk.Align.CENTER)
        self._part("stopwatch", self.sw_time, left=0, right=0, top=CK["stopwatch_top"])
        self.laps = _box("ck-tv-laps", vertical=True)
        self._part("stopwatch", self.laps, center_x=True, top=CK["laps_top"], width=CK["laps_width"])

    def _draw_stopwatch(self) -> None:
        stopwatch = self.window.stopwatch
        whole, hundredths = format_stopwatch(stopwatch.elapsed()).split(".", 1)
        self.sw_time.show(whole, f".{hundredths}")
        if len(stopwatch.laps) != self._lap_count:
            self._lap_count = len(stopwatch.laps)
            self._draw_laps()

    def _draw_laps(self) -> None:
        _clear(self.laps)
        laps = self.window.stopwatch.laps
        self.laps.set_visible(bool(laps) and self.page == "stopwatch")
        self.laps.ck_shown = bool(laps)
        if not laps:
            return
        def line(cells, css) -> Gtk.Box:
            row = _box(css)
            first = cells[0]
            first.set_hexpand(True)
            row.append(first)
            for cell in cells[1:]:
                cell.add_css_class("ck-tv-lap-col")
                row.append(cell)
            return row
        self.laps.append(line([_label("Lap"), _label("Time", xalign=1), _label("Total", xalign=1)], "ck-tv-laps-head"))
        lengths = [split for split, _total in laps]
        best, worst = min(lengths), max(lengths)
        for index in list(range(len(laps)))[::-1][:CK["laps_shown"]]:
            split, total = laps[index]
            number = _box(valign=Gtk.Align.CENTER)
            n = _label(str(index + 1), "ck-tv-lap-n")
            n.set_valign(Gtk.Align.BASELINE_FILL)
            number.append(n)
            tag = "Fastest" if len(laps) > 2 and split == best else "Slowest" if len(laps) > 2 and split == worst else ""
            if tag:
                t = _label(tag, "ck-tv-lap-tag " + ("fast" if tag == "Fastest" else "slow"))
                t.set_valign(Gtk.Align.BASELINE_FILL)
                number.append(t)
            cells = [number, _label(format_stopwatch(split), xalign=1), _label(format_stopwatch(total), xalign=1)]
            for cell in cells[1:]:
                cell.set_valign(Gtk.Align.CENTER)
            self.laps.append(line(cells, "ck-tv-lap"))

    # ── Timer ─────────────────────────────────────────────────────────

    def _build_timer(self) -> None:
        size = CK["ring_size"]
        self.ring = TimerRing()
        self._part("timer", self.ring, center_x=True, top=CK["ring_top"], width=size, height=size)
        self.timer_info = _box("ck-tv-timer-info", vertical=True, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.timer_what = _label("", "ck-tv-what", xalign=0.5)
        self.timer_value = _label("", "ck-tv-timer tv-num", xalign=0.5)
        self.timer_note = _label("", "ck-tv-note", xalign=0.5)
        for part in (self.timer_what, self.timer_value, self.timer_note):
            self.timer_info.append(part)
        self._part("timer", self.timer_info, left=0, right=0, top=CK["ring_top"], height=size)
        self.presets = _box("ck-tv-presets", halign=Gtk.Align.CENTER)
        self._preset_keys = {}
        for seconds, label in PRESETS:
            key = _box("ck-tv-preset tv-well", accessible_role=Gtk.AccessibleRole.BUTTON)
            text = _label(label)
            text.set_valign(Gtk.Align.CENTER)
            key.append(text)
            self.focus.add(key, group="presets", on_activate=lambda s=seconds: self._preset(s))
            self.presets.append(key)
            self._preset_keys[seconds] = key
        self.focus.set_group_entry("presets", lambda: self._preset_keys.get(int(self.window.countdown.total))
                                   or next(iter(self._preset_keys.values())))
        self._part("timer", self.presets, left=0, right=0, top=CK["presets_top"])

    def _draw_timer(self) -> None:
        window = self.window
        countdown = window.countdown
        remaining = countdown.remaining()
        self.ring.set_fraction(countdown.fraction())
        self.timer_what.set_label(window.timer_label)
        self.timer_value.set_label(format_countdown(remaining))
        if window.timer_done:
            note = f"{window.timer_label} is done"
        elif countdown.running:
            value, period = self._clock(self._now() + timedelta(seconds=remaining))
            note = f"Rings at {value}{' ' + period if period else ''}"
        else:
            note = "Paused" if remaining < countdown.total else "Ready"
        self.timer_note.set_label(note)
        self.presets.ck_shown = not countdown.running
        self.presets.set_visible(not countdown.running and self.page == "timer")
        for seconds, key in self._preset_keys.items():
            chosen = int(countdown.total) == seconds and not window.timer_done
            _set(key, "on", chosen)
            _set(key, "tv-chip", chosen)
            _set(key, "tv-well", not chosen)

    def _preset(self, seconds: int) -> None:
        """OK on a quick timer starts it."""
        self.window._choose_preset(seconds)
        self.window._toggle_timer()
        self.refresh()
        self.focus.focus(self.ab_primary)
        self._retick()

    # ── the bar of the full-screen activities ─────────────────────────

    def _draw_ab(self) -> None:
        window = self.window
        if self.page == "stopwatch":
            running, elapsed = window.stopwatch.running, window.stopwatch.elapsed()
            self._item(self.ab_secondary, "flag" if running else "rotate-ccw", "Lap" if running else "Reset", running or elapsed > 0)
            self._item(self.ab_primary, "pause" if running else "play",
                       "Stop" if running else "Resume" if elapsed else "Start", True)
        elif self.page == "timer":
            countdown, done = window.countdown, window.timer_done
            remaining = countdown.remaining()
            self._item(self.ab_secondary, "x", "Cancel", countdown.running or remaining < countdown.total or done)
            self._item(self.ab_primary, "pause" if countdown.running else "rotate-ccw" if done else "play",
                       "Pause" if countdown.running else "Again" if done else
                       "Resume" if remaining < countdown.total else "Start", True)

    def _item(self, item: Gtk.Widget, icon: str, label: str, sensitive: bool) -> None:
        image = item.get_first_child().get_first_child()
        if isinstance(image, Gtk.Image):
            image.set_from_icon_name(icons.icon_name(icon))
        if item.label.get_label() != label:
            item.label.set_label(label)
            item.update_property([Gtk.AccessibleProperty.LABEL], [label])
        if item.has_css_class("off") == sensitive:
            _set(item, "off", not sensitive)
            if sensitive:
                self.focus.add(item, group="ab", on_activate=self._secondary)
            else:
                if self.focus.focused is item:
                    self.focus.focus(self.ab_primary)
                self.focus.remove(item)

    def _primary(self) -> None:
        if self.page == "stopwatch":
            self.window._toggle_stopwatch()
        else:
            self.window._toggle_timer()
        self.refresh()
        self._retick()

    def _secondary(self) -> None:
        if self.page == "stopwatch":
            self.window._lap_or_reset()
        else:
            self.window._cancel_timer()
        self.refresh()
        self._retick()

    def _draw_tabs(self) -> None:
        countdown = self.window.countdown
        tab = self.tabs[3]
        running = countdown.running and self.page != "timer"
        tab.time.set_visible(running)
        if running:
            tab.time.set_label(format_countdown(countdown.remaining()))

    # ── calm ──────────────────────────────────────────────────────────

    def _draw_calm(self) -> None:
        _clear(self.calm)
        window = self.window
        countdown = window.countdown
        if countdown.running:
            remaining = countdown.remaining()
            value, period = self._clock(self._now() + timedelta(seconds=remaining))
            self.calm.append(_label(window.timer_label, "ck-tv-calm-line first"))
            big = BigTime()
            big.show(format_countdown(remaining))
            self.calm.append(big)
            self.calm.append(_label(f"Rings at {value}{' ' + period if period else ''}", "ck-tv-calm-line"))
            track = _box("ck-tv-calm-track tv-well")
            fill = _box("ck-tv-calm-fill")
            fill.set_size_request(max(1, round(self.get_width() - 192 * (self.unit or 1)) * countdown.fraction()), -1)
            fill.set_halign(Gtk.Align.START)
            track.append(fill)
            self.calm.append(track)
            return
        now, here = self._now(), self._here()
        value, period = self._clock(here)
        big = BigTime()
        big.show(value, "", period)
        self.calm.append(big)
        self.calm.append(_label(f"{here.strftime('%A, %B')} {here.day}", "ck-tv-calm-line"))
        wall = _box("ck-tv-wall")
        for record in window.store.world_clocks():
            there = now.astimezone(ZoneInfo(record.zone))
            v, p = self._clock(there)
            city = _box()
            for part in (_label(record.label, "ck-tv-wall-city"), _label(f"{v} {p}".strip(), "ck-tv-wall-time tv-num")):
                part.set_valign(Gtk.Align.BASELINE_FILL)
                city.append(part)
            wall.append(city)
        self.calm.append(wall)

    def _go_idle(self) -> None:
        self._close_sheet()
        self._draw_calm()
        fade = TV["motion"]["idle_fade_ms"]
        for part in self._layers():
            tv_fade(part, 0.0, fade, done=lambda p=part: p.set_visible(False) if self.idle.idle else None)
        tv_fade(self.calm, 1.0, TV["motion"]["idle_in_ms"])

    def _layers(self) -> list[Gtk.Widget]:
        return [self.bar, self.ab, *[w for widgets in self.parts.values() for w in widgets]]

    def _wake(self) -> None:
        fade = TV["motion"]["idle_fade_ms"]
        tv_fade(self.calm, 0.0, fade)
        self.bar.set_visible(True)
        self.open_page(self.page)
        for part in self._layers():
            tv_fade(part, 1.0, fade)
