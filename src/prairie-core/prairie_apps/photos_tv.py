# SPDX-License-Identifier: Apache-2.0
"""Photos on a television: the same app, browsed from the sofa with a remote.

Design: Design Center mockups/luma-tv-photos.html (9 Nov 2026), on the shared TV
system (mockups/tv/): the top strip, the key material for focus, covers, the
transport bar. What each desktop part became:

* The sidebar is the strip's tabs: Library, Favourites, People, Places, Albums,
  Where they live. Moving along the strip opens the page; Up from the first row
  returns to it.
* No search: the destinations are the search, and the Library's picker
  (Everywhere, On <a source>, Only on <a source out of reach>) says where to
  look. [ and ] (a remote's channel keys) step it from anywhere on the page.
* Days are rows, photographs are columns. The day you stand in shows its full
  header (date, place, count, out of reach); the others are quiet. The room
  takes its colour from the focused photograph.
* Reachability is the subject. A photograph whose copies are all out of reach
  stays, dimmed and badged with where it lives; every count says how many. One
  availability index decides it; nothing is written down twice.
* The viewer is full bleed and contain, never cover. Its bar is the shared
  transport (where you are over what you can do): any press shows it for 4 s;
  Up, M or a held OK puts the remote in it (Favourite, Where it lives |
  Slideshow). Where it lives grows the bar and the photograph takes the room
  above it. A short OK on the picture is Favourite, the one write.
* No edit, share or delete: Photos browses, Darkroom develops.
* The slideshow says what it will skip before it starts, shows only what it can
  open, and pauses; its drift stays inside the contained frame.
* Left alone on a page, the screen becomes the day's photographs, one at a time,
  whole, with only where and when and the clock.
"""
from __future__ import annotations

import threading
from collections import Counter
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from luma_appkit import icons  # noqa: E402
from luma_appkit import lumaui_tokens  # noqa: E402
from luma_appkit.media_transport import MediaGlyph  # noqa: E402
from luma_appkit.tv_focus import TvFocus  # noqa: E402
from luma_appkit.tv_idle import TvIdle  # noqa: E402
from luma_appkit.tv_media import TvCover, TvRoom, TvSlide, grade_matrix  # noqa: E402
from luma_appkit.tv_parts import TvButton, TvDrop, TvPick, TvTab, TvTopBar, TvTransportBar  # noqa: E402
from luma_appkit.tv_stage import TvStage, add_tv_style, tv_fade, tv_material  # noqa: E402
from luma_appkit.tv_toast import TvToast  # noqa: E402

from .photos_state import source_from_environment  # noqa: E402

TV = lumaui_tokens.TV
SAFE_X = TV["layout"]["safe_x"]

# Photos' own measures (TV units on the 1920x1080 stage), the mockup's: the head of
# the page, the day rows and the grid, the source cards, the viewer's Where it
# lives, the slideshow's panel and captions, the idle view.
TOOLS_TOP, TOOLS_HEIGHT = 166, 66
SCROLL_TOP, SCROLL_PAD = 236, 40
DAY_GAP, HEAD_HEIGHT, HEAD_GAP, STRIP_GAP = 46, 44, 18, 36
GRID_COLUMNS, GRID_ROW_GAP = 4, 48
SOURCES_TOP, SOURCES_GAP, SOURCE_NOTE_TOP = 276, 28, 744
WHERE_HEIGHT = 228
WHERE_BAR = 514          # the bar grown by Where it lives, from the screen's foot: the photograph stops there
PEEK = 207               # a strip slides only as far as the focused photograph needs, with this much of the next
SLIDE_SECONDS, CHROME_SECONDS, IDLE_SECONDS, CALM_SECONDS = 6.0, 4, 60, 9.0
SHEET_WIDTH = 1080
GONE_GRADE = (0.28, 0.42)        # grayscale(.72) brightness(.42): out of reach, never hidden
GONE_VIEW_GRADE = (0.28, 0.46)   # the viewer's thumbnail of one out of reach

OK_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter, Gdk.KEY_Select)
BACK_KEYS = (Gdk.KEY_Escape, Gdk.KEY_Back, Gdk.KEY_BackSpace)
PLAY_KEYS = (Gdk.KEY_AudioPlay, Gdk.KEY_AudioPause, Gdk.KEY_p, Gdk.KEY_P, Gdk.KEY_space)
MENU_KEYS = (Gdk.KEY_Menu, Gdk.KEY_MenuKB, Gdk.KEY_m, Gdk.KEY_M)
INFO_KEYS = (Gdk.KEY_i,)
ARROWS = {Gdk.KEY_Left: "left", Gdk.KEY_Right: "right", Gdk.KEY_Up: "up", Gdk.KEY_Down: "down"}

TABS = (("lib", "Library"), ("fav", "Favourites"), ("people", "People"), ("places", "Places"),
        ("albums", "Albums"), ("src", "Where they live"))


def _sheet(opaque: bool) -> str:
    m = lambda name: tv_material(name, opaque=opaque)  # noqa: E731
    return f"""
.phtv-tools {{ border-spacing: 16tv; }}
.phtv-tools .tv-h1 {{ margin-right: 6tv; }}
.phtv-pick image.tv-pick-icon {{ -gtk-icon-size: 26tv; color: {m('ink_2')}; }}
.phtv-pick image.tv-pick-chevron {{ -gtk-icon-size: 22tv; color: {m('ink_3')}; }}
.phtv-pick.tv-key image.tv-pick-icon, .phtv-pick.tv-key image.tv-pick-chevron {{ color: alpha({m('key_ink')}, .6); }}
.phtv-oor {{ min-height: 44tv; padding: 0 16tv; border-radius: 14tv; border-spacing: 10tv; background-color: alpha(white, 0.08);
  font-size: 20tv; font-weight: 650; color: {m('ink_2')}; }}
.phtv-oor.sm {{ min-height: 36tv; padding: 0 13tv; border-radius: 12tv; font-size: 19tv; }}
.phtv-oor.bar {{ min-height: 40tv; }}
.phtv-dot {{ min-width: 11tv; min-height: 11tv; border-radius: 6tv; background-color: rgb(126, 135, 146); }}
.phtv-dot.ok {{ background-color: rgb(103, 210, 131); }}
.phtv-dot.sync {{ background-color: rgb(233, 180, 82); }}
.phtv-dot.off {{ background-color: rgb(120, 129, 140); }}
.phtv-day-head {{ min-height: {HEAD_HEIGHT}tv; margin-bottom: {HEAD_GAP}tv; border-spacing: 18tv; color: {m('ink_3')}; }}
.phtv label.phtv-day-date {{ font-size: 24tv; line-height: 29tv; font-weight: 650; color: {m('ink_3')}; }}
.phtv label.phtv-day-place {{ font-size: 22tv; line-height: 27tv; font-weight: 500; color: {m('ink_3')}; }}
.phtv-day.on label.phtv-day-date {{ font-size: 30tv; line-height: 37tv; font-weight: 700; color: {m('ink')}; letter-spacing: -0.3tv; }}
.phtv-day.on label.phtv-day-place {{ font-size: 26tv; line-height: 32tv; color: {m('ink_2')}; }}
.phtv label.phtv-day-count {{ font-size: 21tv; line-height: 25tv; font-weight: 600; color: {m('ink_3')}; }}
.phtv-badge {{ min-height: 38tv; margin: 14tv; padding: 0 14tv 0 11tv; border-radius: 12tv; border-spacing: 8tv;
  background-color: rgba(8, 9, 12, 0.86); font-size: 18tv; font-weight: 650; color: {m('ink')}; }}
.phtv-badge image {{ -gtk-icon-size: 20tv; color: {m('ink_2')}; }}
.phtv-star {{ margin: 14tv; -gtk-icon-size: 30tv; color: white; -gtk-icon-shadow: 0 2tv 5tv rgba(0, 0, 0, 0.7); }}
.phtv label.phtv-dur {{ min-height: 34tv; margin: 14tv; padding: 0 12tv; border-radius: 11tv; background-color: rgba(8, 9, 12, 0.8);
  font-size: 18tv; font-weight: 650; font-feature-settings: "tnum"; color: {m('ink')}; }}
.phtv-scrim {{ background-image: linear-gradient(180deg, transparent 40%, rgba(3, 3, 5, 0.8)); }}
.phtv-empty {{ margin-top: 30tv; }}
.phtv-src {{ min-height: 370tv; padding: 30tv; border-radius: 30tv; border-spacing: 8tv; color: {m('ink')}; }}
.phtv-src-lead {{ min-width: 64tv; min-height: 64tv; margin-bottom: 14tv; border-radius: 18tv; background-color: alpha(white, 0.08);
  color: {m('ink_2')}; }}
.phtv-src-lead image {{ -gtk-icon-size: 32tv; }}
.phtv label.phtv-src-name {{ font-size: 30tv; line-height: 37tv; font-weight: 700; letter-spacing: -0.3tv; }}
.phtv label.phtv-src-where {{ font-size: 19tv; line-height: 23tv; font-weight: 600; color: {m('ink_3')}; }}
.phtv-src-state {{ margin-top: 6tv; border-spacing: 10tv; font-size: 21tv; font-weight: 650; color: {m('ink_2')}; }}
.phtv label.phtv-src-big {{ font-size: 64tv; line-height: 57tv; font-weight: 750; letter-spacing: -1.92tv; font-feature-settings: "tnum"; }}
.phtv label.phtv-src-unit {{ margin-top: 8tv; font-size: 19tv; line-height: 23tv; font-weight: 650; letter-spacing: 0.95tv; color: {m('ink_3')}; }}
.phtv label.phtv-src-only {{ margin-top: 10tv; font-size: 21tv; line-height: 25tv; font-weight: 600; color: {m('ink_2')}; }}
.phtv-src.tv-key .phtv-src-where, .phtv-src.tv-key .phtv-src-state, .phtv-src.tv-key .phtv-src-unit,
.phtv-src.tv-key label.phtv-src-only {{ color: alpha({m('key_ink')}, .62); }}
.phtv-src.tv-key .phtv-src-lead {{ background-color: alpha(black, 0.08); color: {m('key_ink')}; }}
.phtv-black {{ background-color: #050506; }}
.phtv-where {{ min-height: {WHERE_HEIGHT - 24}tv; padding: 8tv 18tv 16tv; border-spacing: 14tv; }}
.phtv label.phtv-where-title {{ font-size: 20tv; line-height: 24tv; font-weight: 650; letter-spacing: 1tv; color: {m('ink_3')}; }}
.phtv-copies {{ border-spacing: 14tv; }}
.phtv-copy {{ min-height: 96tv; padding: 0 20tv; border-radius: 22tv; border-spacing: 16tv; background-color: alpha(white, 0.06); }}
.phtv-copy.off {{ background-color: alpha(white, 0.03); }}
.phtv-copy-lead {{ min-width: 52tv; min-height: 52tv; border-radius: 15tv; background-color: alpha(white, 0.08); color: {m('ink_2')}; }}
.phtv-copy-lead image {{ -gtk-icon-size: 28tv; }}
.phtv label.phtv-copy-name {{ font-size: 24tv; line-height: 29tv; font-weight: 650; color: {m('ink')}; }}
.phtv-copy.off label.phtv-copy-name, .phtv-copy.off .phtv-copy-lead {{ color: {m('ink_3')}; }}
.phtv-copy-state {{ border-spacing: 8tv; font-size: 19tv; font-weight: 600; color: {m('ink_3')}; }}
.phtv label.phtv-where-words {{ font-size: 22tv; line-height: 27tv; font-weight: 500; color: {m('ink_2')}; }}
.phtv-sheet-scrim {{ background-color: rgba(0, 0, 0, 0.6); }}
.phtv-ssp {{ padding: 52tv 60tv 48tv; border-radius: 44tv; background-color: rgba(32, 34, 38, 0.9);
  box-shadow: inset 0 1.5tv 0 {m('bar_glint')}, 0 0 0 1.5tv {m('bar_rim')}, 0 18tv 44tv -10tv {m('bar_drop')}; }}
.phtv-thumbs {{ border-spacing: 14tv; margin-bottom: 34tv; }}
.phtv label.phtv-kick {{ font-size: 20tv; line-height: 24tv; font-weight: 650; letter-spacing: 1.2tv; color: {m('ink_3')}; }}
.phtv-ssp .tv-h1 {{ margin-top: 12tv; }}
.phtv-ssp .tv-body {{ margin-top: 16tv; }}
.phtv-acts {{ border-spacing: 14tv; margin-top: 36tv; }}
.phtv-ssp .tv-btn.tv-accent.tv-key {{ background-image: linear-gradient(180deg, rgb(109, 182, 255), rgb(54, 144, 227)); color: white; }}
.phtv label.phtv-scap-title {{ font-size: 40tv; line-height: 48tv; font-weight: 750; letter-spacing: -0.8tv; color: {m('ink')};
  text-shadow: 0 2tv 16tv rgba(0, 0, 0, 0.6); }}
.phtv label.phtv-scap-meta {{ font-size: 24tv; line-height: 29tv; font-weight: 600; color: {m('ink_2')}; text-shadow: 0 2tv 16tv rgba(0, 0, 0, 0.6); }}
.phtv-scap {{ border-spacing: 6tv; }}
.phtv label.phtv-scount {{ font-size: 24tv; line-height: 29tv; font-weight: 650; color: {m('ink_2')}; font-feature-settings: "tnum";
  text-shadow: 0 2tv 16tv rgba(0, 0, 0, 0.6); }}
.phtv-ccap {{ border-spacing: 6tv; }}
.phtv label.phtv-ccap-title {{ font-size: 52tv; line-height: 62tv; font-weight: 750; letter-spacing: -1.56tv; color: {m('ink')};
  text-shadow: 0 2tv 18tv rgba(0, 0, 0, 0.7); }}
.phtv label.phtv-ccap-meta {{ font-size: 26tv; line-height: 32tv; font-weight: 600; color: {m('ink_2')}; text-shadow: 0 2tv 18tv rgba(0, 0, 0, 0.7); }}
.phtv-calm .tv-clock {{ text-shadow: 0 2tv 14tv rgba(0, 0, 0, 0.6); }}
.phtv-drop {{ min-width: {560 - 24}tv; }}
.phtv label.tv-meta {{ color: {m('ink_3')}; line-height: 24tv; }}
.phtv label.tv-body {{ color: {m('ink_2')}; line-height: 36tv; }}
.phtv label.tv-h1 {{ line-height: 55tv; }}
.phtv label.tv-caption {{ line-height: 27tv; }}
.phtv label.tv-caption-meta {{ color: {m('ink_3')}; font-weight: 400; line-height: 23tv; }}
.phtv .tv-transport-title, .phtv .tv-transport-note, .phtv .tv-transport-time {{ line-height: 27tv; }}
.phtv .phtv-oor label {{ line-height: 24tv; }}
.phtv .phtv-oor.sm label {{ line-height: 23tv; }}
.phtv .phtv-src-state label {{ line-height: 25tv; }}
.phtv .phtv-copy-state label {{ line-height: 23tv; }}
"""


# ── words ─────────────────────────────────────────────────────────────────

def local_moment(photo) -> datetime:
    """When a photograph was taken, on this TV's clock: days are the room's days, not UTC's."""
    moment = photo.captured or photo.modified
    return moment.astimezone() if moment.tzinfo is not None else moment


def day_title(moment: datetime) -> str:
    return f"{moment:%A} {moment.day} {moment:%B}"


def short_day(moment: datetime) -> str:
    return f"{moment.day} {moment:%B}"


def photographs(n: int) -> str:
    return f"{n} photograph{'' if n == 1 else 's'}"


def _clock_24h() -> bool:
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup("org.gnome.desktop.interface", True) if source else None
    if schema is None or not schema.has_key("clock-format"):
        return True
    return Gio.Settings.new("org.gnome.desktop.interface").get_string("clock-format") != "12h"


def clock_time(moment: datetime) -> str:
    """A time of day as the desktop's clock writes it (its 12/24-hour choice)."""
    if _clock_24h():
        return f"{moment.hour}:{moment.minute:02d}"
    return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def duration(ms: int | None) -> str:
    seconds = round((ms or 0) / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def _label(text: str = "", *classes: str, **props) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=props.pop("xalign", 0), **props)
    for name in classes:
        label.add_css_class(name)
    return label


def _box(*classes: str, vertical: bool = False, **props) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, **props)
    for name in classes:
        box.add_css_class(name)
    return box


def _set(widget: Gtk.Widget, name: str, on: bool) -> None:
    (widget.add_css_class if on else widget.remove_css_class)(name)


# ── the model: one availability index ─────────────────────────────────────

class Source:
    """A place photographs live, as the TV says it: name, glyph, where, its state and the words for it."""

    def __init__(self, record, *, pictures: Path | None) -> None:
        self.record = record
        self.id = record.id
        local = record.kind == "local"
        here = local and pictures is not None and Path(record.root) == pictures
        self.name = getattr(record, "label", None) or ("This TV" if here else record.name)
        self.glyph = getattr(record, "glyph", None) or {"local": "tv", "removable": "sd-card"}.get(record.kind, "server")
        self.reachable = bool(record.reachable)
        seen = record.last_seen.astimezone() if getattr(record, "last_seen", None) else None
        self.seen = getattr(record, "seen", None) or (f"Last seen {seen:%A}" if seen and not self.reachable else "")
        self.state = getattr(record, "state", None) or ("ok" if self.reachable else "off")
        self.word = getattr(record, "word", None) or (
            "Out of reach" if not self.reachable else "Always here" if local else "Reachable")
        root = Path(str(record.root))
        self.where = getattr(record, "where", None) or (
            f"{root.name or root}, on this TV" if local else
            (f"Last in this TV on {seen:%A}" if seen else "Not in this TV") if not self.reachable else str(root))


class Library:
    """The photographs and every count the TV shows, derived from their copies (never stored)."""

    def __init__(self, source, photos, albums, sources) -> None:
        self.source = source
        try:
            from .photos_backend import pictures_directory
            pictures = pictures_directory().resolve(strict=False)
        except Exception:  # noqa: BLE001 - only names This TV
            pictures = None
        self.sources = {record.id: Source(record, pictures=pictures) for record in sources}
        when = local_moment
        newest = sorted(photos, key=when, reverse=True)
        days: dict = {}
        for photo in newest:
            days.setdefault(when(photo).date(), []).append(photo)
        # Newest day first; within a day, the newest first (a row starts with its newest photograph).
        self.days = [(when(items[0]), items) for items in days.values()]
        self.photos = [p for _moment, items in self.days for p in items]
        self.albums = albums
        self.people = list(getattr(source, "people", lambda: [])())

    def reachable(self, photo) -> bool:
        if not photo.copies:
            return photo.available
        return any(self.sources[c.source_id].reachable if c.source_id in self.sources else c.reachable
                   for c in photo.copies)

    def gone(self, items) -> int:
        return sum(not self.reachable(p) for p in items)

    def held_by(self, source_id: str) -> list:
        return [p for p in self.photos if any(c.source_id == source_id for c in p.copies)]

    def only_on(self, source_id: str) -> list:
        return [p for p in self.photos if p.copies and all(c.source_id == source_id for c in p.copies)]

    def home(self, photo) -> Source | None:
        """Where an out of reach photograph lives (its first copy's source)."""
        for copy in photo.copies:
            if copy.source_id in self.sources:
                return self.sources[copy.source_id]
        return None

    def copy_sources(self, photo) -> list[Source]:
        return list(dict.fromkeys(self.sources[c.source_id] for c in photo.copies if c.source_id in self.sources))

    def place(self, items) -> str:
        places = Counter(p.place for p in items if p.place)
        return places.most_common(1)[0][0] if places else ""

    def day_of(self, photo):
        day = local_moment(photo).date()
        return next(((moment, items) for moment, items in self.days if moment.date() == day), (local_moment(photo), [photo]))

    def path(self, photo) -> str:
        """The picture to show: a reachable copy, else the thumbnail Photos kept, else the record's own path."""
        for copy in photo.copies:
            if self.reachable_copy(copy):
                return str(copy.path)
        try:
            from .photos_backend import ThumbnailCache
            cache = ThumbnailCache(size="large")
            for copy in photo.copies:
                found = cache.lookup(copy)
                if found:
                    return str(found)
        except Exception:  # noqa: BLE001 - no cache: the record's path
            pass
        return str(photo.copies[0].path if photo.copies else photo.path)

    def reachable_copy(self, copy) -> bool:
        source = self.sources.get(copy.source_id)
        return source.reachable if source is not None else copy.reachable

    def title(self, photo) -> str:
        return photo.caption or photo.display_name or Path(str(photo.path)).stem

    def labels(self, photo) -> dict:
        labels = getattr(self.source, "labels", None)
        try:
            return dict(labels(photo.id)) if labels else {}
        except Exception:  # noqa: BLE001 - labels are optional
            return {}

    # the sets: Favourites, albums, smart albums, people, places
    def sets(self) -> list[tuple[str, str, str, list]]:
        """(key, name, kind, photographs) for every set the pages list."""
        out = []
        by_id = {p.id: p for p in self.photos}
        for album, members in self.albums:   # an album keeps its own order
            out.append(("a:" + album.id, album.name, "Album", [by_id[m.id] for m in members if m.id in by_id]))
        videos = [p for p in self.photos if p.is_video]
        if videos:
            out.append(("a:videos", "Videos", "Smart album", videos))
        out.append(("a:recent", "Recents", "Smart album", self.photos[:14]))
        for person in self.people:
            out.append(("p:" + person["id"], person["name"], "Person",
                        [by_id[i] for i in person["photos"] if i in by_id]))
        for place in dict.fromkeys(p.place for p in self.photos if p.place):
            out.append(("l:" + place, place, "Place", [p for p in self.photos if p.place == place]))
        out.append(("fav", "Favourites", "Favourites", [p for p in self.photos if p.favorite]))
        return out

    def set(self, key: str):
        return next((s for s in self.sets() if s[0] == key), None)

    def filters(self) -> list:
        """The Library picker: where to look. None separates groups."""
        out = [("all", "Everywhere", "images", lambda: self.photos), None]
        for source in self.sources.values():
            name = "this TV" if source.name == "This TV" else source.name
            out.append(("on:" + source.id, f"On {name}", source.glyph, lambda s=source.id: self.held_by(s)))
        only = [s for s in self.sources.values() if not s.reachable and self.only_on(s.id)]
        if only:
            out.append(None)
            out += [("only:" + s.id, f"Only on {s.name}", s.glyph, lambda s=s.id: self.only_on(s)) for s in only]
        return out


# ── parts ─────────────────────────────────────────────────────────────────

def _dot(state: str = "") -> Gtk.Box:
    dot = _box("phtv-dot", valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
    if state:
        dot.add_css_class(state)
    return dot


def _oor(count: int, *extra: str) -> Gtk.Widget | None:
    """'N out of reach': a statement, not an alarm, with the slate dot every unreachable thing carries."""
    if not count:
        return None
    chip = _box("phtv-oor", *extra, valign=Gtk.Align.CENTER)
    chip.append(_dot("off"))
    chip.append(_label(f"{count} out of reach", valign=Gtk.Align.CENTER))
    return chip


class PhotoTile(TvCover):
    """A photograph: the shared landscape cover, its favourite star, a video's length and, out of
    reach, dimmed and badged with where it lives."""

    def __init__(self, library: Library, photo, *, title: str | None = None, subtitle: str | None = None,
                 artwork: str | None = None) -> None:
        super().__init__(shape="landscape", artwork=artwork or library.path(photo), title=title, subtitle=subtitle,
                         accessible=title or library.title(photo))
        self.photo = photo if title is None else None   # a set's cover is not a photograph to open
        if title is not None:   # a set's cover: its picture, its name and count under it
            return
        if not library.reachable(photo):
            self.set_grade(*GONE_GRADE)
            self.add_overlay(_box("phtv-scrim", halign=Gtk.Align.FILL, valign=Gtk.Align.FILL))
            home = library.home(photo)
            badge = _box("phtv-badge", halign=Gtk.Align.START, valign=Gtk.Align.END)
            badge.append(icons.image(home.glyph if home else "cloud-off"))
            badge.append(_label(home.name if home else "Out of reach", valign=Gtk.Align.CENTER))
            self.add_overlay(badge)
        if photo.favorite:
            star = icons.image("star-filled")
            star.add_css_class("phtv-star")
            star.set_halign(Gtk.Align.END)
            star.set_valign(Gtk.Align.START)
            self.add_overlay(star)
        if photo.is_video:
            length = _label(duration(photo.duration_ms), "phtv-dur", halign=Gtk.Align.END, valign=Gtk.Align.END)
            self.add_overlay(length)


STILL_SIDE = 2560
_DECODED: dict[tuple[str, int], Gdk.Texture] = {}


def _decode(path: str, side: int, callback) -> None:
    """A photograph decoded whole (up to `side` on its long edge) off the main loop; the last few kept."""
    key = (path, side)
    if key in _DECODED:
        callback(path, _DECODED[key])
        return

    def work() -> None:
        try:
            from .photos_content import decode_photo
            pixbuf = decode_photo(path, side)
        except Exception:  # noqa: BLE001 - unreadable or gone: nothing to show
            pixbuf = None
        GLib.idle_add(done, pixbuf)

    def done(pixbuf) -> bool:
        texture = Gdk.Texture.new_for_pixbuf(pixbuf) if pixbuf is not None else None
        if texture is not None:
            _DECODED[key] = texture
            while len(_DECODED) > 6:
                _DECODED.pop(next(iter(_DECODED)))
        callback(path, texture)
        return GLib.SOURCE_REMOVE
    threading.Thread(target=work, daemon=True).start()


class Still(Gtk.Widget):
    """A photograph shown whole (contain, never cover), optionally graded and drifting inside its frame."""

    __gtype_name__ = "PhotosTVStill"

    def __init__(self, role: Gtk.AccessibleRole = Gtk.AccessibleRole.PRESENTATION) -> None:
        super().__init__(can_target=False, hexpand=True, vexpand=True, accessible_role=role)
        self.texture: Gdk.Texture | None = None
        self.path: str | None = None
        self.grade: tuple[float, float] | None = None
        self.scale = 1.0

    def show_path(self, path: str | None, *, grade: tuple[float, float] | None = None) -> None:
        self.grade = grade
        if path == self.path:
            self.queue_draw()
            return
        self.path, self.texture = path, None
        if path:
            _decode(path, STILL_SIDE, self._arrived)
        self.queue_draw()

    def _arrived(self, path: str, texture: Gdk.Texture | None) -> None:
        if texture is not None and path == self.path:
            self.texture = texture
            self.queue_draw()

    def set_scale(self, scale: float) -> None:
        self.scale = scale
        self.queue_draw()

    def do_measure(self, _orientation, _for_size):
        return 0, 0, -1, -1

    def do_snapshot(self, snapshot) -> None:
        texture = self.texture
        if texture is None:
            return
        w, h = self.get_width(), self.get_height()
        tw, th = texture.get_width(), texture.get_height()
        fit = min(w / tw, h / th) * self.scale
        dw, dh = tw * fit, th * fit
        rect = Graphene.Rect().init((w - dw) / 2, (h - dh) / 2, dw, dh)
        if self.grade is not None:
            snapshot.push_color_matrix(*grade_matrix(*self.grade))
        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.TRILINEAR, rect)
        if self.grade is not None:
            snapshot.pop()


# ── the presentation ──────────────────────────────────────────────────────

class PhotosTV:
    def __init__(self, window, library=None) -> None:
        self.window = window
        add_tv_style(_sheet)
        self.stage = TvStage()
        self.stage.add_css_class("phtv")
        self.room = TvRoom()
        self.room.add_css_class("phtv-room")
        self.stage.place(self.room, fill=True)
        self.dim = _box("phtv-room", can_target=False)   # (the kit's room carries its own shade)
        self.bar = TvTopBar()
        self.tabs = [TvTab(title) for _key, title in TABS]
        self.bar.set_tabs(self.tabs)
        self.stage.place(self.bar, **TvTopBar.PIN)
        self.focus = TvFocus(self.stage, on_back=self.back, on_change=self._focus_changed)
        for index, (key, _title) in enumerate(TABS):
            self.tabs[index].tv_key = "tab:" + key
            self.focus.add(self.tabs[index], group="tabs", on_focus=lambda k=key: self.open_tab(k))
        self.focus.set_group_entry("tabs", lambda: self.tabs[self._tab_index()])
        self.focus.add_filter(self._key)
        key_up = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        key_up.connect("key-released", self._released)
        self.stage.connect("realize", lambda *_a: self.stage.get_root().add_controller(key_up))
        self.lib: Library | None = None
        self.source = library
        self.tab, self.set_key, self.filter = "lib", None, "all"
        self.day_index = 0
        self.page_widgets: list[Gtk.Widget] = []
        self.registered: list[Gtk.Widget] = []
        self.days: list[dict] = []
        self.drop: dict | None = None
        self.view: dict | None = None
        self.slides: dict | None = None
        self.sheet: dict | None = None
        self.calm: dict | None = None
        self.bar_on = False
        self.bar_index = 0
        self.peek = False
        self.where = False
        self._peek_source = 0
        self._hold_source = 0
        self._held: str | None = None
        self._idle_hold = None
        self._build_layers()
        self.idle = TvIdle(self.focus, seconds=IDLE_SECONDS, on_idle=self.go_idle, on_wake=self.end_calm)
        self._loading = _label("Opening your library…", "tv-body")
        self.stage.place(self._loading, left=SAFE_X, top=TOOLS_TOP)
        self.page_widgets.append(self._loading)
        self.focus.focus(self.tabs[0])
        threading.Thread(target=self._load, daemon=True).start()

    # ── loading ─────────────────────────────────────────────────────────

    def _load(self) -> None:
        source = self.source or source_from_environment()
        photos, offset = [], 0
        while True:
            page, total = source.page(collection="all", offset=offset, limit=500)
            photos.extend(page)
            offset += len(page)
            if not page or offset >= total:
                break
        albums = []
        for album in source.albums():
            members, offset = [], 0
            while True:
                page, total = source.page(album_id=album.id, offset=offset, limit=500)
                members.extend(page)
                offset += len(page)
                if not page or offset >= total:
                    break
            albums.append((album, members))
        sources = tuple(source.sources())
        GLib.idle_add(self._loaded, source, photos, albums, sources)

    def _loaded(self, source, photos, albums, sources) -> bool:
        self.source = source
        self.lib = Library(source, photos, albums, sources)
        if self.lib.photos:
            self.room.set_artwork(self.lib.path(self.lib.photos[0]))
        self.render()
        return GLib.SOURCE_REMOVE

    # ── layers over the pages ────────────────────────────────────────────

    def _build_layers(self) -> None:
        stage = self.stage
        self.drop_widget: TvDrop | None = None
        # the viewer: the photograph whole, the blurred copy behind it filling the pillarbox
        self.viewer = Gtk.Overlay(visible=False)
        self.viewer.add_css_class("phtv-black")
        self.viewer_room = TvRoom()
        self.viewer_room.add_css_class("phtv-room")
        self.viewer.set_child(self.viewer_room)
        self.viewer_still = Still(Gtk.AccessibleRole.IMG)
        self.viewer.add_overlay(self.viewer_still)
        stage.place(self.viewer, fill=True)
        # the slideshow
        self.slides_layer = Gtk.Overlay(visible=False)
        self.slides_layer.add_css_class("phtv-black")
        self.slides_room = TvRoom()
        self.slides_room.add_css_class("phtv-room")
        self.slides_layer.set_child(self.slides_room)
        self.slides_still = Still()
        self.slides_layer.add_overlay(self.slides_still)
        stage.place(self.slides_layer, fill=True)
        self.scap = _box("phtv-scap", vertical=True)
        self.scap_title = _label("", "phtv-scap-title", ellipsize=Pango.EllipsizeMode.END)
        self.scap_meta = _label("", "phtv-scap-meta")
        self.scap.append(self.scap_title)
        self.scap.append(self.scap_meta)
        self.scap.set_visible(False)
        stage.place(self.scap, left=SAFE_X, bottom=50, right=480)
        self.scount = _label("", "phtv-scount", xalign=1)
        self.scount.set_visible(False)
        stage.place(self.scount, right=SAFE_X, bottom=56)
        # the bar over a photograph
        self.vab = TvTransportBar("Photograph")
        stage.place(self.vab, **TvTransportBar.PIN)
        # the floating panel before a slideshow
        self.sheet_layer = Gtk.CenterBox(visible=False)
        self.sheet_layer.add_css_class("phtv-sheet-scrim")
        stage.place(self.sheet_layer, fill=True)
        # calm: the day's photographs, one at a time, whole
        self.calm_layer = Gtk.Overlay(visible=False)
        self.calm_layer.add_css_class("phtv-black")
        self.calm_layer.add_css_class("phtv-calm")
        self.calm_room = TvRoom()
        self.calm_room.add_css_class("phtv-room")
        self.calm_layer.set_child(self.calm_room)
        self.calm_stills = [Still(), Still()]
        for still in self.calm_stills:
            self.calm_layer.add_overlay(still)
        self.calm_ccap = _box("phtv-ccap", vertical=True, halign=Gtk.Align.START, valign=Gtk.Align.END)
        self.calm_ccap.set_margin_start(SAFE_X)
        self.calm_ccap.set_margin_bottom(50)
        self.calm_title = _label("", "phtv-ccap-title")
        self.calm_meta = _label("", "phtv-ccap-meta")
        self.calm_ccap.append(self.calm_title)
        self.calm_ccap.append(self.calm_meta)
        self.calm_layer.add_overlay(self.calm_ccap)
        stage.place(self.calm_layer, fill=True)
        self.calm_bar = TvTopBar()
        self.calm_bar.track.set_visible(False)
        self.calm_bar.set_visible(False)
        self.calm_bar.add_css_class("phtv-calm")
        stage.place(self.calm_bar, **TvTopBar.PIN)
        self.stage.connect("notify::unit", lambda *_a: self._unit_changed())

    def _unit_changed(self) -> None:
        """Sizes made in pixels follow the stage's unit (a 4K TV is two pixels to a unit)."""
        u = self.stage.unit or 1.0
        self.calm_ccap.set_margin_start(round(SAFE_X * u))
        self.calm_ccap.set_margin_bottom(round(50 * u))
        if self.lib is not None:
            self.render()
            if self.view is not None or self.slides is not None:
                self._draw_bar()
            if self.sheet is not None:
                self._draw_sheet()

    # ── pages ───────────────────────────────────────────────────────────

    def _tab_index(self) -> int:
        return next(i for i, (key, _t) in enumerate(TABS) if key == self.tab)

    def open_tab(self, key: str) -> None:
        if key == self.tab and self.set_key is None:
            return
        self.tab, self.set_key = key, None
        self.render()

    def _clear_page(self) -> None:
        self.focus.clear("page")
        self.focus.clear("tools")
        self.registered = []
        for widget in self.page_widgets:
            self.stage.remove(widget)
        self.page_widgets = []
        self.days = []

    def _place(self, widget: Gtk.Widget, **pin) -> Gtk.Widget:
        self.stage.place(widget, **pin)
        self.page_widgets.append(widget)
        return widget

    def _add(self, widget: Gtk.Widget, key: str, *, group: str = "page", on_activate=None, on_key=None) -> Gtk.Widget:
        widget.tv_key = key
        self.focus.add(widget, group=group, on_activate=on_activate, on_key=on_key)
        self.registered.append(widget)
        return widget

    def find(self, key: str) -> Gtk.Widget | None:
        if not key:
            return None
        return next((w for w in self.registered + self.tabs if getattr(w, "tv_key", "") == key), None)

    def first(self) -> Gtk.Widget | None:
        return next((w for w in self.registered if w.tv_key.startswith(("p:", "c:", "src:"))), None)

    def render(self, focus_key: str | None = None) -> None:
        lib = self.lib
        if lib is None:
            return
        focused = self.focus.focused
        key = focus_key or (getattr(focused, "tv_key", "") if focused is not None else "")
        self._clear_page()
        self.bar.set_open(self._tab_index())
        if not lib.photos:
            self._place(_label("No photographs yet. Add some to Photos on a computer.", "tv-body",
                               wrap=True, max_width_chars=40), left=SAFE_X, top=TOOLS_TOP)
        elif self.set_key:
            s = lib.set(self.set_key)
            if s is None:
                self.set_key = None
                return self.render(focus_key)
            self._draw_set(s, sub=True)
        elif self.tab == "lib":
            self._draw_library()
        elif self.tab == "fav":
            self._draw_set(lib.set("fav"), sub=False)
        elif self.tab in ("people", "places", "albums"):
            kinds = {"people": ("People", ("Person",), "people"), "places": ("Places", ("Place",), "places"),
                     "albums": ("Albums", ("Album", "Smart album"), "albums")}[self.tab]
            self._draw_covers(kinds[0], [s for s in lib.sets() if s[2] in kinds[1]], kinds[2])
        else:
            self._draw_sources()
        self.stage.raise_child(self.bar)
        for layer in (self.viewer, self.slides_layer, self.scap, self.scount, self.vab, self.sheet_layer,
                      self.calm_layer, self.calm_bar):
            self.stage.raise_child(layer)
        if self.view is not None or self.slides is not None:
            self._page_visible(False)
        target = self.find(key) if key else None
        if target is not None and not key.startswith("tab:"):
            self.focus.focus(target)
        elif key.startswith("tab:") or focused is None:
            self.focus.focus(self.tabs[self._tab_index()])
        elif target is None:
            self.focus.focus(self.first() or self.tabs[self._tab_index()])
        self.paint()

    def _tools(self) -> Gtk.Box:
        tools = _box("phtv-tools", valign=Gtk.Align.CENTER)
        self._place(tools, left=SAFE_X, right=SAFE_X, top=TOOLS_TOP, height=TOOLS_HEIGHT)
        return tools

    def _slideshow_button(self, tools: Gtk.Box) -> None:
        button = TvButton("Slideshow", icon="play-filled")
        button.set_valign(Gtk.Align.CENTER)
        tools.append(self._add(button, "slide", group="tools", on_activate=self._slide_from_tools))

    def _scroll(self, inner: Gtk.Widget) -> TvSlide:
        slide = TvSlide(inner, orientation=Gtk.Orientation.VERTICAL, lead=0, fade_top=False)
        slide.set_margin_top(0)
        self._place(slide, left=0, right=0, top=SCROLL_TOP, bottom=0)
        self.scroll = slide
        return slide

    def library_list(self) -> list:
        lib = self.lib
        f = next((f for f in lib.filters() if f and f[0] == self.filter), None)
        if f is None:
            self.filter = "all"
            return lib.photos
        return f[3]()

    def _draw_library(self) -> None:
        lib = self.lib
        listed = self.library_list()
        f = next(f for f in lib.filters() if f and f[0] == self.filter)
        tools = self._tools()
        pick = TvPick(f[1], icon=f[2])
        pick.add_css_class("phtv-pick")
        tools.append(self._add(pick, "pick", group="tools", on_activate=self.open_drop))
        self._slideshow_button(tools)
        tools.append(Gtk.Box(hexpand=True))
        if self.filter == "all":
            oldest, newest = lib.days[-1][0], lib.days[0][0]
            meta = f"{photographs(len(listed))} · {short_day(oldest)} – {short_day(newest)}"
        else:
            meta = f"{len(listed)} of {photographs(len(lib.photos))}"
        tools.append(_label(meta, "tv-meta", valign=Gtk.Align.CENTER, ellipsize=Pango.EllipsizeMode.END))
        chip = _oor(lib.gone(listed))
        if chip:
            tools.append(chip)
        inner = _box(vertical=True, margin_top=SCROLL_PAD, margin_start=SAFE_X, margin_end=SAFE_X)
        self.inner = inner
        ids = {p.id for p in listed}
        for moment, items in lib.days:
            own = [p for p in items if p.id in ids]
            if own:
                inner.append(self._day(moment, own))
        if not self.days:
            inner.append(_label("Nothing here.", "tv-body", "phtv-empty"))
        self._scroll(inner)
        self._apply_unit_margins()

    def _apply_unit_margins(self) -> None:
        u = self.stage.unit or 1.0
        inner = getattr(self, "inner", None)
        if inner is not None and inner.get_parent() is not None:
            inner.set_margin_top(round(SCROLL_PAD * u))
            inner.set_margin_start(round(SAFE_X * u))
            inner.set_margin_end(round(SAFE_X * u))

    def _day(self, moment: datetime, own: list) -> Gtk.Widget:
        lib = self.lib
        u = self.stage.unit or 1.0
        day = _box("phtv-day", vertical=True)
        day.set_margin_bottom(round(DAY_GAP * u))
        head = _box("phtv-day-head")
        long_date = _label(day_title(moment), "phtv-day-date", valign=Gtk.Align.CENTER)
        short_date = _label(short_day(moment), "phtv-day-date", valign=Gtk.Align.CENTER)
        place = _label(lib.place(own), "phtv-day-place", valign=Gtk.Align.CENTER, ellipsize=Pango.EllipsizeMode.END)
        count = _label(photographs(len(own)), "phtv-day-count", valign=Gtk.Align.CENTER)
        for widget in (long_date, short_date, place, count):
            head.append(widget)
        chip = _oor(lib.gone(own), "sm")
        if chip:
            head.append(chip)
        day.append(head)
        strip = _box(spacing=round(STRIP_GAP * u))
        slide = TvSlide(strip, orientation=Gtk.Orientation.HORIZONTAL, clip=False, peek=PEEK)
        day.append(slide)
        tiles = []
        for photo in own:
            tile = PhotoTile(lib, photo)
            tiles.append(self._add(tile, "p:" + photo.id, on_key=lambda d, t=tile: self._row_key(t, d)))
            strip.append(tile)
        record = {"widget": day, "head": head, "long": long_date, "short": short_date, "count": count, "chip": chip,
                  "slide": slide, "tiles": tiles, "key": moment.date().isoformat()}
        for tile in tiles:
            tile.day = record
        self.days.append(record)
        return day

    def _row_key(self, tile: Gtk.Widget, direction: str) -> bool:
        """Left and Right stay on their row (a day's strip, a grid row)."""
        row = getattr(tile, "row", None) or (tile.day["tiles"] if getattr(tile, "day", None) else None)
        if row is None or direction not in ("left", "right"):
            return False
        index = row.index(tile) + (1 if direction == "right" else -1)
        if 0 <= index < len(row):
            self.focus.focus(row[index])
        return True

    def _grid(self, items: list, make) -> Gtk.Widget:
        u = self.stage.unit or 1.0
        width = 1920 - 2 * SAFE_X
        cover = TV["cover"]["landscape"]
        gap = (width - GRID_COLUMNS * cover) / (GRID_COLUMNS - 1)
        grid = Gtk.Grid(column_spacing=round(gap * u), row_spacing=round(GRID_ROW_GAP * u))
        rows: list[list] = []
        for index, item in enumerate(items):
            widget = make(item)
            if index % GRID_COLUMNS == 0:
                rows.append([])
            rows[-1].append(widget)
            widget.row = rows[-1]
            grid.attach(widget, index % GRID_COLUMNS, index // GRID_COLUMNS, 1, 1)
        return grid

    def _draw_set(self, s, *, sub: bool) -> None:
        lib = self.lib
        key, name, kind, items = s
        tools = self._tools()
        tools.append(_label(name, "tv-h1", valign=Gtk.Align.CENTER))
        tools.append(_label((f"{kind} · " if sub else "") + photographs(len(items)), "tv-meta", valign=Gtk.Align.CENTER))
        tools.append(Gtk.Box(hexpand=True))
        chip = _oor(lib.gone(items))
        if chip:
            tools.append(chip)
        if items:
            self._slideshow_button(tools)
        inner = _box(vertical=True)
        self.inner = inner
        if items:
            def make(photo):
                tile = PhotoTile(lib, photo)
                return self._add(tile, "p:" + photo.id, on_key=lambda d, t=tile: self._row_key(t, d))
            inner.append(self._grid(items, make))
        else:
            inner.append(_label("No favourites yet. Press OK on a photograph while you look at it, and it is one.",
                                "tv-body", "phtv-empty", wrap=True, max_width_chars=50))
        self._scroll(inner)
        self._apply_unit_margins()

    def _draw_covers(self, title: str, sets: list, noun: str) -> None:
        lib = self.lib
        tools = self._tools()
        tools.append(_label(title, "tv-h1", valign=Gtk.Align.CENTER))
        tools.append(_label(f"{len(sets)} {noun}", "tv-meta", valign=Gtk.Align.CENTER))
        inner = _box(vertical=True)
        self.inner = inner

        def make(s):
            key, name, _kind, items = s
            cover_photo = next((p for p in items if lib.reachable(p)), items[0] if items else None)
            gone = lib.gone(items)
            tile = PhotoTile(lib, cover_photo, title=name,
                             subtitle=photographs(len(items)) + (f" · {gone} out of reach" if gone else ""),
                             artwork=lib.path(cover_photo) if cover_photo else None) if cover_photo else \
                TvCover(shape="landscape", title=name, subtitle=photographs(0))
            tile.cover_photo = cover_photo
            return self._add(tile, "c:" + key, on_activate=lambda k=key: self.open_set(k),
                             on_key=lambda d, t=tile: self._row_key(t, d))
        inner.append(self._grid(sets, make))
        self._scroll(inner)
        self._apply_unit_margins()

    def _draw_sources(self) -> None:
        lib = self.lib
        tools = self._tools()
        tools.append(_label("Where they live", "tv-h1", valign=Gtk.Align.CENTER))
        gone = lib.gone(lib.photos)
        tools.append(_label(f"{photographs(len(lib.photos))} in {len(lib.sources)} places · {gone} can’t be reached "
                            "right now", "tv-meta", valign=Gtk.Align.CENTER))
        row = Gtk.Box(homogeneous=True, spacing=round(SOURCES_GAP * (self.stage.unit or 1.0)))
        cards = []
        for source in lib.sources.values():
            card = _box("phtv-src", "tv-bar", vertical=True, valign=Gtk.Align.START,
                        accessible_role=Gtk.AccessibleRole.BUTTON)
            lead = _box("phtv-src-lead", halign=Gtk.Align.START, hexpand=False)
            glyph = icons.image(source.glyph)
            glyph.set_hexpand(True)
            glyph.set_halign(Gtk.Align.CENTER)
            lead.append(glyph)
            card.append(lead)
            card.append(_label(source.name, "phtv-src-name"))
            card.append(_label(source.where, "phtv-src-where", ellipsize=Pango.EllipsizeMode.END))
            state = _box("phtv-src-state")
            state.append(_dot(source.state))
            state.append(_label(f"{source.word} · {source.seen}" if source.seen else source.word, valign=Gtk.Align.CENTER))
            card.append(state)
            big = _box(vertical=True, vexpand=True, valign=Gtk.Align.END)   # the count sits at the card's foot
            big.append(_label(str(len(lib.held_by(source.id))), "phtv-src-big"))
            big.append(_label("PHOTOGRAPHS", "phtv-src-unit"))
            card.append(big)
            own = len(lib.only_on(source.id))
            card.append(_label(f"{own} live only here" if own else "Every one has a copy elsewhere", "phtv-src-only",
                               ellipsize=Pango.EllipsizeMode.END))
            card.set_tv_focus = lambda on, c=card: (_set(c, "tv-key", on), _set(c, "tv-bar", not on))
            card.row = cards
            cards.append(self._add(card, "src:" + source.id, on_activate=lambda s=source.id: self.show_source(s),
                                   on_key=lambda d, c=card: self._row_key(c, d)))
            row.append(card)
        self.source_row = row
        self._place(row, left=SAFE_X, right=SAFE_X, top=SOURCES_TOP)
        out = [s for s in lib.sources.values() if not s.reachable and lib.only_on(s.id)]
        if out:
            s = out[0]
            n = len(lib.only_on(s.id))
            note = _label(f"Plug {s.name} in and the {n} that live only on it open like the rest. Until then they "
                          "stay in the library, dimmed, with their thumbnails.", "tv-body", wrap=True)
            self._place(note, left=SAFE_X, right=SAFE_X, top=SOURCE_NOTE_TOP)

    def show_source(self, source_id: str) -> None:
        """A source's card opens the Library on what it holds."""
        self.tab, self.set_key, self.filter = "lib", None, "on:" + source_id
        self.render()
        self.focus.focus(self.first() or self.tabs[0])
        self.paint()

    def open_set(self, key: str) -> None:
        self.set_key = key
        self.render()
        self.focus.focus(self.first() or self.tabs[self._tab_index()])
        self.paint()

    # ── one bright thing; the day you stand in ───────────────────────────

    def _focus_changed(self, widget) -> None:
        if widget is None:
            return
        if self.focus.group_of(widget) == "tabs":
            self.bar.set_open(self._tab_index())
        node = widget.get_parent()
        while node is not None and node is not self.stage:
            if isinstance(node, TvSlide):
                node.reveal(widget)
            node = node.get_parent()
        photo = getattr(widget, "photo", None) or getattr(widget, "cover_photo", None)
        if photo is not None and self.lib is not None:
            self.room.set_artwork(self.lib.path(photo), muted=not self.lib.reachable(photo))
        if getattr(widget, "day", None):
            self.day_index = self.days.index(widget.day) if widget.day in self.days else 0
        self.paint()

    def paint(self) -> None:
        if not self.days:
            return
        focused = self.focus.focused
        on = focused.day if getattr(focused, "day", None) in self.days else self.days[min(self.day_index, len(self.days) - 1)]
        for day in self.days:
            current = day is on
            _set(day["widget"], "on", current)
            day["long"].set_visible(current)
            day["short"].set_visible(not current)
            day["count"].set_visible(current)
            if day["chip"] is not None:
                day["chip"].set_visible(current)
            if not current:
                day["slide"].slide_to(0, animate=False)

    # ── the Library picker ──────────────────────────────────────────────

    def open_drop(self) -> None:
        lib = self.lib
        options = [f for f in lib.filters()]
        keys = [f[0] for f in options if f]
        self.drop = {"keys": keys, "index": max(0, keys.index(self.filter)) if self.filter in keys else 0}
        drop = TvDrop()
        drop.add_css_class("phtv-drop")
        rows = []
        for f in options:
            if f is None:
                drop.add_separator()
                continue
            rows.append(drop.add_option(f[1], icon=f[2], count=str(len(f[3]())), selected=f[0] == self.filter))
        self.drop["rows"] = rows
        pick = self.find("pick")
        x, y = SAFE_X, TOOLS_TOP + TOOLS_HEIGHT - 2
        if pick is not None:
            ok, point = pick.compute_point(self.stage, Graphene.Point().init(0, pick.get_height()))
            if ok:
                u = self.stage.unit or 1.0
                x, y = point.x / u, point.y / u + 12
        self.drop_widget = drop
        self.stage.place(drop, left=x, top=y)
        self.stage.raise_child(drop)
        self._idle_hold = self.idle.hold()
        if pick is not None:
            pick.set_tv_focus(False)
        self._paint_drop()

    def _paint_drop(self) -> None:
        for index, row in enumerate(self.drop["rows"]):
            row.set_tv_focus(index == self.drop["index"])

    def close_drop(self, choose: bool) -> None:
        drop = self.drop
        self.drop = None
        if self.drop_widget is not None:
            self.stage.remove(self.drop_widget)
            self.drop_widget = None
        self._release_idle()
        if choose:
            self.filter = drop["keys"][drop["index"]]
            self.render("pick")
        else:
            focused = self.focus.focused
            if focused is not None and hasattr(focused, "set_tv_focus"):
                focused.set_tv_focus(True)

    def step_filter(self, delta: int) -> None:
        keys = [f[0] for f in self.lib.filters() if f]
        index = keys.index(self.filter) if self.filter in keys else 0
        self.filter = keys[(index + delta) % len(keys)]
        focused = self.focus.focused
        key = getattr(focused, "tv_key", "") if focused is not None else ""
        self.render(None if key.startswith("p:") else key)

    def _release_idle(self) -> None:
        if self._idle_hold is not None:
            hold, self._idle_hold = self._idle_hold, None
            hold()

    # ── the viewer ──────────────────────────────────────────────────────

    def list_for(self, photo) -> tuple[list, int]:
        if self.set_key or self.tab == "fav":
            s = self.lib.set(self.set_key or "fav")
            items = s[3] if s else []
        else:
            items = self.library_list()
        ids = [p.id for p in items]
        return items, ids.index(photo.id) if photo.id in ids else 0

    def open_viewer(self, items: list, index: int, with_bar: bool = False) -> None:
        focused = self.focus.focused
        self.view = {"items": items, "index": index, "back": getattr(focused, "tv_key", "")}
        self.where = False
        self.bar_on = with_bar
        self.bar_index = 0
        if self._idle_hold is None:
            self._idle_hold = self.idle.hold()
        self.viewer.set_visible(True)
        self._page_visible(False)
        self._draw_viewer()
        self.wake()

    def _page_visible(self, shown: bool) -> None:
        for widget in [self.bar, self.room, self.dim, *self.page_widgets]:
            widget.set_visible(shown)
        if self.drop_widget is not None:
            self.drop_widget.set_visible(shown)

    def _draw_viewer(self) -> None:
        v = self.view
        photo = v["items"][v["index"]]
        lib = self.lib
        gone = not lib.reachable(photo)
        path = lib.path(photo)
        self.viewer_room.set_artwork(path)
        self.viewer_still.show_path(path, grade=GONE_VIEW_GRADE if gone else None)
        moment, _items = lib.day_of(photo)
        self.viewer_still.update_property([Gtk.AccessibleProperty.LABEL], [f"{lib.title(photo)}, {day_title(moment)}"])
        self._draw_bar()

    def _avail(self, photo) -> Gtk.Widget:
        lib = self.lib
        chip = _box("phtv-oor", "bar", valign=Gtk.Align.CENTER)
        if not lib.reachable(photo):
            home = lib.home(photo)
            chip.append(_dot("off"))
            chip.append(_label(f"Only on {home.name if home else 'a source'} · out of reach", valign=Gtk.Align.CENTER))
        else:
            source = next((lib.sources[c.source_id] for c in photo.copies
                           if c.source_id in lib.sources and lib.sources[c.source_id].reachable), None)
            chip.append(_dot("ok"))
            chip.append(_label("On this TV" if source is None or source.name == "This TV" else f"On {source.name}",
                               valign=Gtk.Align.CENTER))
        return chip

    def _where_section(self, photo) -> Gtk.Widget:
        lib = self.lib
        moment, _items = lib.day_of(photo)
        sources = lib.copy_sources(photo)
        n = len(sources)
        section = _box("phtv-where", vertical=True)
        section.append(_label(f"WHERE IT LIVES · {n} COP{'Y' if n == 1 else 'IES'}", "phtv-where-title"))
        copies = _box("phtv-copies")
        u = self.stage.unit or 1.0
        for source in sources:
            card = _box("phtv-copy", hexpand=True)
            if not source.reachable:
                card.add_css_class("off")
            card.set_size_request(-1, -1)
            lead = _box("phtv-copy-lead", valign=Gtk.Align.CENTER, hexpand=False)
            glyph = icons.image(source.glyph)
            glyph.set_hexpand(True)
            glyph.set_halign(Gtk.Align.CENTER)
            lead.append(glyph)
            card.append(lead)
            words = _box(vertical=True, valign=Gtk.Align.CENTER)
            words.append(_label(source.name, "phtv-copy-name", ellipsize=Pango.EllipsizeMode.END))
            state = _box("phtv-copy-state")
            state.append(_dot(source.state))
            seen = source.seen[:1].lower() + source.seen[1:] if source.seen else ""
            state.append(_label(source.word if source.reachable else f"Out of reach · {seen}".rstrip(" ·"),
                                valign=Gtk.Align.CENTER))
            words.append(state)
            card.append(words)
            copies.append(card)
        self._cap_copies(copies, u)
        section.append(copies)
        if not lib.reachable(photo):
            home = lib.home(photo)
            name = home.name if home else "Its source"
            words = (f"No copy can be reached right now, so this is the thumbnail Photos kept; {name} has the only "
                     "one. Plug it in and it opens.")
        else:
            labels = lib.labels(photo)
            words = f"Taken {day_title(moment)}, {clock_time(local_moment(photo))}"
            if labels.get("camera"):
                words += f" · {labels['camera']}"
            if photo.is_video:
                words += f" · Video, {duration(photo.duration_ms)}, shown as a still on this TV"
            if photo.edited:
                words += " · Edited in Darkroom, original kept"
        section.append(_label(words, "phtv-where-words", wrap=True))
        return section

    @staticmethod
    def _cap_copies(copies: Gtk.Box, u: float) -> None:
        """A copy is at most 540 wide (the row stops growing past three)."""
        cards = []
        child = copies.get_first_child()
        while child is not None:
            cards.append(child)
            child = child.get_next_sibling()
        if len(cards) <= 2:
            for card in cards:
                card.set_hexpand(False)
                card.set_size_request(round(540 * u), -1)

    def _draw_bar(self) -> None:
        vab = self.vab
        lib = self.lib
        vab.clear_items()
        ss = self.slides
        if ss is not None:
            photo = ss["list"][ss["i"]]
            moment, items = lib.day_of(photo)
            vab.set_section(None)
            vab.set_title(lib.title(photo))
            vab.set_note(f"{day_title(moment)} · {lib.place(items) or photo.place}")
            vab.set_status(None)
            vab.set_track((ss["i"] + 1) / len(ss["list"]))
            vab.set_time(f"{ss['i'] + 1} of {len(ss['list'])}")
            items_ = [vab.add_item(icon=MediaGlyph("skip-back", TV["action_bar"]["icon"], filled=True),
                                   label_for="Previous", round=True),
                      vab.add_item(icon=MediaGlyph("pause" if ss["playing"] else "play", TV["action_bar"]["icon"],
                                                   filled=True), label_for="Pause" if ss["playing"] else "Play",
                                   main=True),
                      vab.add_item(icon=MediaGlyph("skip-forward", TV["action_bar"]["icon"], filled=True),
                                   label_for="Next", round=True)]
        elif self.view is not None:
            v = self.view
            photo = v["items"][v["index"]]
            moment, items = lib.day_of(photo)
            vab.set_section(self._where_section(photo) if self.where else None)
            vab.set_title(lib.title(photo))
            vab.set_note(f"{day_title(moment)} · {clock_time(local_moment(photo))} · {lib.place(items) or photo.place}")
            vab.set_status(self._avail(photo))
            vab.set_track(None)
            vab.set_time(f"{v['index'] + 1} of {len(v['items'])}")
            fav = vab.add_item("Favourite", icon="star-filled" if photo.favorite else "star")
            fav.set_on(photo.favorite)
            where = vab.add_item("Where it lives", icon="map-pin")
            where.set_on(self.where)
            vab.add_divider()
            slide = vab.add_item("Slideshow", icon=MediaGlyph("play", TV["button"]["icon"] + 6, filled=True))
            items_ = [fav, where, slide]
        else:
            vab.set_shown(False)
            return
        for index, item in enumerate(items_):
            item.set_tv_focus(self.bar_on and index == self.bar_index and self.sheet is None)
        up = self.bar_on or self.peek or self.where or (ss is not None and not ss["playing"])
        vab.set_shown(bool(up))
        u = self.stage.unit or 1.0
        if self.where and ss is None:
            self.viewer_still.set_margin_top(round(56 * u))
            self.viewer_still.set_margin_bottom(round(WHERE_BAR * u))
        else:
            self.viewer_still.set_margin_top(0)
            self.viewer_still.set_margin_bottom(0)
        caption = ss is not None and not up
        self.scap.set_visible(caption)
        self.scount.set_visible(caption)

    def wake(self) -> None:
        """A press shows the bar for 4 s, never while the remote is in it, Where it lives is open or a
        slideshow is paused."""
        self.peek = True
        self._draw_bar()
        if self._peek_source:
            GLib.source_remove(self._peek_source)

        def leave() -> bool:
            self._peek_source = 0
            self.peek = False
            if not self.bar_on and not self.where:
                self._draw_bar()
            return GLib.SOURCE_REMOVE
        self._peek_source = GLib.timeout_add_seconds(CHROME_SECONDS, leave)

    def hide_bar(self) -> None:
        self.bar_on = self.where = self.peek = False
        if self._peek_source:
            GLib.source_remove(self._peek_source)
            self._peek_source = 0
        self._draw_bar()

    def enter_bar(self, index: int) -> None:
        self.bar_on = True
        self.bar_index = index
        self._draw_bar()

    def favourite(self, photo) -> None:
        """The one write."""
        try:
            self.source.set_favorite(photo.id, not photo.favorite)
            fresh = self.source.asset(photo.id)
        except Exception:  # noqa: BLE001 - a read-only library: nothing changes
            TvToast.show(self.stage, "Favourites can’t be changed here", lead="star")
            return
        lib = self.lib
        lib.photos = [fresh if p.id == photo.id else p for p in lib.photos]
        lib.days = [(m, [fresh if p.id == photo.id else p for p in items]) for m, items in lib.days]
        for listing in (self.view["items"] if self.view else [],):
            for i, p in enumerate(listing):
                if p.id == photo.id:
                    listing[i] = fresh

    def step_view(self, delta: int) -> None:
        v = self.view
        to = max(0, min(len(v["items"]) - 1, v["index"] + delta))
        if to != v["index"]:
            v["index"] = to
            self._draw_viewer()

    def close_viewer(self) -> None:
        v = self.view
        photo = v["items"][v["index"]]
        self.view = None
        self.hide_bar()
        self.viewer.set_visible(False)
        self._page_visible(True)
        self._release_idle()
        self.render("p:" + photo.id)
        if getattr(self.focus.focused, "tv_key", "") != "p:" + photo.id:
            self.render(v["back"])   # (one un-favourited in Favourites has left the set)

    def bar_act(self) -> None:
        v = self.view
        photo = v["items"][v["index"]]
        if self.bar_index == 0:
            self.favourite(photo)
        elif self.bar_index == 1:
            self.where = not self.where
        else:
            return self.open_before(v["items"], v["index"])
        self._draw_bar()

    # ── the slideshow: only what it can open, and it says what it leaves out first ──

    def open_before(self, items: list, start: int) -> None:
        lib = self.lib
        live = [p for p in items if lib.reachable(p)]
        skipped = [p for p in items if not lib.reachable(p)]
        if not live:
            home = lib.home(skipped[0]) if skipped else None
            TvToast.show(self.stage, f"Nothing here can be opened until {home.name if home else 'it'} is plugged in",
                         lead="sd-card")
            return
        begin = live.index(items[start]) if 0 <= start < len(items) and items[start] in live else 0
        self.sheet = {"items": items, "live": live, "skipped": skipped, "from": begin, "i": 0}
        if self._idle_hold is None:
            self._idle_hold = self.idle.hold()
        self._draw_sheet()

    def _draw_sheet(self) -> None:
        sh = self.sheet
        self._draw_bar()
        if sh is None:
            self.sheet_layer.set_visible(False)
            self.sheet_layer.set_center_widget(None)
            focused = self.focus.focused
            if self.view is None and self.slides is None and focused is not None and hasattr(focused, "set_tv_focus"):
                focused.set_tv_focus(True)
            return
        focused = self.focus.focused   # one bright thing: the page's focus steps back (a tab keeps its key)
        if focused is not None and hasattr(focused, "set_tv_focus") and self.focus.group_of(focused) != "tabs":
            focused.set_tv_focus(False)
        lib = self.lib
        u = self.stage.unit or 1.0
        panel = _box("phtv-ssp", vertical=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        panel.set_size_request(round(SHEET_WIDTH * u), -1)
        thumbs = _box("phtv-thumbs", halign=Gtk.Align.CENTER)
        shown = sh["live"][sh["from"]:sh["from"] + 4] + sh["skipped"][:1]
        for photo in shown[:5]:
            thumb = TvCover(shape="landscape", width=150, artwork=lib.path(photo), radius=14, lift=False)
            if not lib.reachable(photo):
                thumb.set_grade(*GONE_GRADE)
            thumbs.append(thumb)
        panel.append(thumbs)
        panel.append(_label("SLIDESHOW", "phtv-kick", xalign=0.5))
        skipped = len(sh["skipped"])
        panel.append(_label(photographs(len(sh["live"])) + (f" · {skipped} will be skipped" if skipped else ""),
                            "tv-h1", xalign=0.5))
        if skipped:
            homes = " and ".join(dict.fromkeys((lib.home(p).name if lib.home(p) else "a source") for p in sh["skipped"]))
            body = (f"Their only copies are on {homes}, which is out of reach. Photos has their thumbnails, not "
                    "the photographs.")
        else:
            body = "Every one can be opened, so none will be skipped."
        words = _label(body, "tv-body", xalign=0.5, justify=Gtk.Justification.CENTER, wrap=True, max_width_chars=1)
        words.set_size_request(round(860 * u), -1)
        words.set_halign(Gtk.Align.CENTER)
        panel.append(words)
        acts = _box("phtv-acts", halign=Gtk.Align.CENTER)
        start = TvButton("Start", icon="play-filled", accent=True)
        cancel = TvButton("Cancel")
        start.set_tv_focus(sh["i"] == 0)
        cancel.set_tv_focus(sh["i"] == 1)
        acts.append(start)
        acts.append(cancel)
        panel.append(acts)
        self.sheet_layer.set_center_widget(panel)
        self.sheet_layer.set_visible(True)
        self.stage.raise_child(self.sheet_layer)

    def begin_slides(self) -> None:
        sh = self.sheet
        self.sheet = None
        self._draw_sheet()
        self.slides = {"list": sh["live"], "source": sh["items"], "i": sh["from"], "playing": True, "at": 0.0,
                       "since": GLib.get_monotonic_time(), "tick": 0}
        self.bar_on = self.peek = self.where = False
        self.bar_index = 1
        self.slides_layer.set_visible(True)
        self._page_visible(False)
        self.viewer.set_visible(False)
        self._draw_slide()
        self.slides["tick"] = GLib.timeout_add(33, self._slide_tick)

    def _elapsed(self) -> float:
        s = self.slides
        return s["at"] + ((GLib.get_monotonic_time() - s["since"]) / 1e6 if s["playing"] else 0.0)

    def _draw_slide(self) -> None:
        s = self.slides
        lib = self.lib
        photo = s["list"][s["i"]]
        moment, items = lib.day_of(photo)
        path = lib.path(photo)
        self.slides_room.set_artwork(path)
        self.slides_still.show_path(path)
        self.slides_still.set_scale(0.955)
        self.scap_title.set_label(lib.title(photo))
        self.scap_meta.set_label(f"{lib.place(items) or photo.place} · {day_title(moment)}")
        self.scount.set_label(f"{s['i'] + 1} of {len(s['list'])}")
        self._draw_bar()

    def _slide_tick(self) -> bool:
        s = self.slides
        if s is None:
            return GLib.SOURCE_REMOVE
        t = self._elapsed()
        if s["playing"] and t >= SLIDE_SECONDS:
            self.slide_by(1)
            return GLib.SOURCE_CONTINUE
        self.slides_still.set_scale(0.955 + 0.045 * min(1.0, t / SLIDE_SECONDS))
        # the caption introduces the photograph and gets out of the way
        p = t / SLIDE_SECONDS
        fade = p / 0.08 if p < 0.08 else 1.0 if p <= 0.45 else max(0.0, 1 - (p - 0.45) / 0.15)
        self.scap.set_opacity(fade)
        return GLib.SOURCE_CONTINUE

    def slide_by(self, delta: int) -> None:
        s = self.slides
        s["i"] = (s["i"] + delta) % len(s["list"])
        s["at"], s["since"] = 0.0, GLib.get_monotonic_time()
        self._draw_slide()

    def toggle_play(self) -> None:
        s = self.slides
        if s["playing"]:
            s["at"], s["playing"] = self._elapsed(), False
        else:
            s["since"], s["playing"] = GLib.get_monotonic_time(), True
        self._draw_bar()

    def stop_slides(self) -> None:
        s = self.slides
        if s["tick"]:
            GLib.source_remove(s["tick"])
        self.slides = None
        self.bar_on = False
        self.slides_layer.set_visible(False)
        self.scap.set_visible(False)
        self.scount.set_visible(False)
        at = s["source"].index(s["list"][s["i"]])
        if self.view is not None:
            self.view["items"], self.view["index"] = s["source"], at
            self.viewer.set_visible(True)
            self._draw_viewer()
            self.wake()
        else:
            self.open_viewer(s["source"], at)

    def slide_act(self) -> None:
        if self.bar_index == 0:
            self.slide_by(-1)
        elif self.bar_index == 2:
            self.slide_by(1)
        else:
            self.toggle_play()

    # ── calm ────────────────────────────────────────────────────────────

    def go_idle(self) -> None:
        if self.view or self.slides or self.sheet or self.drop or self.calm or self.lib is None:
            return
        focused = self.focus.focused
        photo = getattr(focused, "photo", None)
        lib = self.lib
        if photo is not None:
            day = [p for p in lib.day_of(photo)[1] if lib.reachable(p)]
            listing = day[day.index(photo):] + day[:day.index(photo)] if photo in day else day
        else:
            listing = [p for p in lib.photos if lib.reachable(p)]
        if not listing:
            return
        self.calm = {"list": listing, "i": 0, "flip": 0, "source": 0, "since": 0, "still": None,
                     "tick": GLib.timeout_add(33, self._calm_tick)}
        self._calm_show()
        self.calm_layer.set_opacity(0.0)
        self.calm_layer.set_visible(True)
        self.calm_bar.set_visible(True)
        self.calm_bar.set_opacity(0.0)
        tv_fade(self.calm_layer, 1.0, TV["motion"]["idle_in_ms"],
                done=lambda: self.calm is not None and self._page_visible(False))
        tv_fade(self.calm_bar, 1.0, TV["motion"]["idle_in_ms"])
        self.calm["source"] = GLib.timeout_add(int(CALM_SECONDS * 1000), self._calm_next)

    def _calm_show(self) -> None:
        c = self.calm
        lib = self.lib
        photo = c["list"][c["i"]]
        moment, items = lib.day_of(photo)
        on, off = self.calm_stills[c["flip"]], self.calm_stills[1 - c["flip"]]
        c["flip"] = 1 - c["flip"]
        path = lib.path(photo)
        self.calm_room.set_artwork(path)
        on.show_path(path)
        on.set_scale(0.955)
        c["still"], c["since"] = on, GLib.get_monotonic_time()
        tv_fade(on, 1.0, 1600)
        tv_fade(off, 0.0, 1600)
        self.calm_title.set_label(lib.place(items) or photo.place)
        self.calm_meta.set_label(day_title(moment))

    def _calm_tick(self) -> bool:
        """The photograph drifts inside its frame (scale .955 to 1 over its time): never a crop."""
        c = self.calm
        if c is None:
            return GLib.SOURCE_REMOVE
        if c["still"] is not None:
            t = min(1.0, (GLib.get_monotonic_time() - c["since"]) / 1e6 / CALM_SECONDS)
            c["still"].set_scale(0.955 + 0.045 * t)
        return GLib.SOURCE_CONTINUE

    def _calm_next(self) -> bool:
        c = self.calm
        if c is None:
            return GLib.SOURCE_REMOVE
        c["i"] = (c["i"] + 1) % len(c["list"])
        self._calm_show()
        return GLib.SOURCE_CONTINUE

    def end_calm(self) -> None:
        c = self.calm
        if c is None:
            return
        self.calm = None
        self._page_visible(True)
        for source in (c["source"], c["tick"]):
            if source:
                GLib.source_remove(source)
        tv_fade(self.calm_layer, 0.0, TV["motion"]["idle_fade_ms"], done=lambda: self.calm_layer.set_visible(False))
        tv_fade(self.calm_bar, 0.0, TV["motion"]["idle_fade_ms"], done=lambda: self.calm_bar.set_visible(False))

    # ── keys: what each press means here; tv_focus reads the remote ─────

    def _slide_from_tools(self) -> None:
        s = self.lib.set(self.set_key or "fav") if (self.set_key or self.tab == "fav") else None
        items = s[3] if s else self.library_list()
        if items:
            self.open_before(items, 0)

    def slide_from_here(self) -> None:
        focused = self.focus.focused
        key = getattr(focused, "tv_key", "") if focused is not None else ""
        if key.startswith("c:"):
            s = self.lib.set(key[2:])
            items = s[3] if s else []
        elif self.set_key or self.tab == "fav":
            s = self.lib.set(self.set_key or "fav")
            items = s[3] if s else []
        elif self.tab == "lib":
            items = self.library_list()
        else:
            return
        if not items:
            return
        photo = getattr(focused, "photo", None)
        ids = [p.id for p in items]
        self.open_before(items, ids.index(photo.id) if photo is not None and photo.id in ids else 0)

    def _ok(self, held: bool) -> None:
        """OK, short or held: a hold means something on a photograph and in the full-screen views (it puts
        the remote in the bar); anywhere else a held OK is an OK."""
        if self.sheet is not None:
            if self.sheet["i"] == 0:
                return self.begin_slides()
            self.sheet = None
            return self._draw_sheet()
        if self.slides is not None:
            if self.bar_on:
                return self.slide_act()
            if held:
                return self.enter_bar(1)
            self.toggle_play()
            return self.wake()
        if self.view is not None:
            if self.bar_on:
                return self.bar_act()
            if held:
                return self.enter_bar(0)
            v = self.view
            self.favourite(v["items"][v["index"]])
            return self.wake()
        if self.drop is not None:
            return self.close_drop(True)
        focused = self.focus.focused
        photo = getattr(focused, "photo", None)
        if photo is not None:
            items, index = self.list_for(photo)
            return self.open_viewer(items, index, held)

    def _taking_ok(self) -> bool:
        focused = self.focus.focused
        return bool(self.sheet or self.slides or self.view or self.drop or getattr(focused, "photo", None))

    def _key(self, keyval: int, state) -> bool:
        if self.lib is None or self.calm is not None:
            return False
        if keyval in OK_KEYS and self._taking_ok():
            if not self._hold_source and self._held is None:
                self._held = "down"

                def held() -> bool:
                    self._hold_source = 0
                    self._held = "fired"
                    self._ok(True)
                    return GLib.SOURCE_REMOVE
                self._hold_source = GLib.timeout_add(TV["focus"]["hold_ms"], held)
            return True
        direction = ARROWS.get(keyval)
        if self.sheet is not None:
            if direction in ("left", "right"):
                self.sheet["i"] = 1 if direction == "right" else 0
                self._draw_sheet()
            elif keyval in BACK_KEYS:
                self.sheet = None
                self._draw_sheet()
            return True
        if self.slides is not None:
            if self.bar_on:
                if direction in ("left", "right"):
                    self.bar_index = max(0, min(2, self.bar_index + (1 if direction == "right" else -1)))
                    self._draw_bar()
                elif keyval in PLAY_KEYS:
                    self.toggle_play()
                elif direction == "down" or keyval in BACK_KEYS:
                    self.hide_bar()
                return True
            if direction in ("left", "right"):
                self.slide_by(1 if direction == "right" else -1)
            elif direction == "up" or keyval in MENU_KEYS:
                self.enter_bar(1)
            elif keyval in PLAY_KEYS:
                self.toggle_play()
                self.wake()
            elif keyval in BACK_KEYS:
                self.stop_slides()
            return True
        if self.view is not None:
            v = self.view
            if self.bar_on:
                if direction in ("left", "right"):
                    self.bar_index = max(0, min(2, self.bar_index + (1 if direction == "right" else -1)))
                    self._draw_bar()
                elif keyval in INFO_KEYS:
                    self.where = not self.where
                    self.bar_index = 1
                    self._draw_bar()
                elif keyval in PLAY_KEYS:
                    self.open_before(v["items"], v["index"])
                elif direction == "down":
                    self.hide_bar()
                elif keyval in BACK_KEYS:
                    if self.where:
                        self.where = False
                        self._draw_bar()
                    else:
                        self.hide_bar()
                return True
            if direction in ("left", "right"):
                self.step_view(1 if direction == "right" else -1)
                self.wake()
            elif direction == "up" or keyval in MENU_KEYS:
                self.enter_bar(0)
            elif keyval in INFO_KEYS:
                self.where = True
                self.enter_bar(1)
            elif keyval in PLAY_KEYS:
                self.open_before(v["items"], v["index"])
            elif keyval in BACK_KEYS:
                self.close_viewer()
            return True
        if self.drop is not None:
            if direction in ("up", "down"):
                d = self.drop
                d["index"] = max(0, min(len(d["keys"]) - 1, d["index"] + (1 if direction == "down" else -1)))
                self._paint_drop()
            elif keyval in BACK_KEYS:
                self.close_drop(False)
            return True
        # the pages: tv_focus moves; these are Photos' own
        if keyval in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down, Gdk.KEY_bracketleft, Gdk.KEY_bracketright):
            if self.tab == "lib" and not self.set_key:
                self.step_filter(1 if keyval in (Gdk.KEY_Page_Down, Gdk.KEY_bracketright) else -1)
            return True
        focused = self.focus.focused
        photo = getattr(focused, "photo", None)
        if keyval in MENU_KEYS and photo is not None:
            items, index = self.list_for(photo)
            self.open_viewer(items, index, True)
            return True
        if keyval in PLAY_KEYS:
            self.slide_from_here()
            return True
        return False

    def _released(self, _controller, keyval: int, _code: int, _state) -> None:
        if keyval not in OK_KEYS or self._held is None:
            return
        fired = self._held == "fired"
        self._held = None
        if self._hold_source:
            GLib.source_remove(self._hold_source)
            self._hold_source = 0
        if not fired:
            self._ok(False)

    def back(self) -> bool:
        if self.set_key:
            key = self.set_key
            self.set_key = None
            self.render("c:" + key)
            return True
        focused = self.focus.focused
        if focused is not None and self.focus.group_of(focused) != "tabs":
            self.focus.focus(self.tabs[self._tab_index()])
            return True
        return False   # the window minimises: back to the TV home
