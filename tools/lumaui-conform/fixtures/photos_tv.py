# SPDX-License-Identifier: Apache-2.0
"""lumaui-conform fixture: Photos (prairie_apps) in TV posture with the TV mockup's library, no services.

Run by the conform harness as `bin/run --module photos_tv` (scenario tv-photos) with
LUMA_POSTURE=tv; LUMA_CONFORM_PHOTOS_STATE picks what the Design Center's TV mockup
(mockups/luma-tv-photos.html, its ?s= states) shows, reached with the remote's keys:
lib, card, fav, people, places, albums, set, src, viewer, bar, where, gone, before,
slides, paused, idle.

The library is the mockup's model: four sources (This TV, Field Card out of reach,
Studio NAS syncing, Luma Connect), six days in 2025, forty-four photographs made
from the Design Center's sample pictures (social-luma/photos), nine held only on the
card, nine more with a second copy there; five favourites, three videos, four edited;
three albums and three people. The mockup grades each picture slightly (look()) so
the repeats read as different photographs; the fixture renders those graded copies
once, so the TV shows the same pictures. Nothing here reads this machine's library.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("LUMA_POSTURE", "tv")
os.environ["TZ"] = "UTC"
time.tzset()
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk  # noqa: E402

from prairie_apps.photos_fixture import FixtureSource  # noqa: E402

DESIGN = Path(os.environ.get("LUMAUI_CONFORM_DESIGN_CENTER") or Path.home() / "Luma/design-center")
PICTURES = DESIGN / "social-luma/photos"

# ── the mockup's model (mockups/luma-tv-photos.html) ─────────────────────
SOURCES = [
    {"id": "tv", "name": "This TV", "kind": "local", "reachable": True, "glyph": "tv", "state": "ok",
     "word": "Always here", "where": "Pictures, on this TV"},
    {"id": "card", "name": "Field Card", "kind": "removable", "reachable": False, "glyph": "sd-card", "state": "off",
     "word": "Out of reach", "where": "SD card, last in this TV on Tuesday", "seen": "Last seen Tuesday"},
    {"id": "nas", "name": "Studio NAS", "kind": "remote", "reachable": True, "glyph": "server", "state": "sync",
     "word": "Syncing", "where": "studio-nas.local, Photos"},
    {"id": "connect", "name": "Luma Connect", "kind": "remote", "reachable": True, "glyph": "cloud", "state": "ok",
     "word": "Reachable", "where": "Backed up to your Luma account"},
]
IMG = [("life-hero-writing", "Writing at home"), ("life-suite-bg-write", "Laptop on the boardwalk"),
       ("life-sync-terrace", "Terrace, morning"), ("life-work-suite", "At the desk"),
       ("life-ari-street", "On the way in"), ("life-suite-bg-canvas", "Posters on the floor"),
       ("life-suite-bg-sessions", "Band practice"), ("life-suite-bg-reel", "Skate shoot"),
       ("life-suite-bg-stage", "Showing the deck"), ("life-footer", "A desk in a field"), ("life-testimonial", "Picnic"),
       ("life-hero-home", "Kitchen table"), ("life-professionals-loft", "The loft"), ("life-ledge-blog-1", "Two at work"),
       ("life-suite-bg-grid", "Papers and a calculator"), ("life-suite-bg-darkroom", "Shooting the coast"),
       ("take-back", "Pink coat")]
DAYS = [("d1", "2025-08-22", "Ashfield Ridge", 8, 0), ("d2", "2025-08-19", "Studio North", 6, 2),
        ("d3", "2025-08-07", "Prairie Studio", 10, 0), ("d4", "2025-08-03", "Studio North", 6, 0),
        ("d5", "2025-07-29", "Cutbank Flats", 8, 4), ("d6", "2025-07-21", "Ashfield Ridge", 6, 3)]


def _photos() -> list[dict]:
    photos = []
    for day, date, place, n, gone_n in DAYS:
        for i in range(n):
            gone, k = i >= n - gone_n, len(photos)
            image, title = IMG[(k * 5) % len(IMG)]
            minutes = 18 * 60 + 20 - i * 41
            copies = ["card"] if gone else ["tv"] + (["connect"] if i % 2 == 0 else []) + (["nas"] if i % 4 == 2 else [])
            photos.append({"id": f"{day}-{i}", "day": day, "date": date, "place": place, "image": image, "title": title,
                           "minutes": minutes, "copies": copies, "fav": False, "video": "", "edited": False})
    reachable = [p for p in photos if any(c != "card" for c in p["copies"])]
    for p in reachable[-9:]:   # the card was in the TV for the last two trips
        p["copies"].append("card")
    by_id = {p["id"]: p for p in photos}
    for key in ("d1-0", "d2-2", "d3-1", "d4-0", "d6-1"):
        by_id[key]["fav"] = True
    for key, length in (("d1-2", "0:32"), ("d3-4", "1:04"), ("d4-2", "0:48")):
        by_id[key]["video"] = length
    for key in ("d1-1", "d3-0", "d3-6", "d4-3"):
        by_id[key]["edited"] = True
    return photos


PHOTOS = _photos()


def _of(day: str) -> list[str]:
    return [p["id"] for p in PHOTOS if p["day"] == day]


ALBUMS = [("al_prairie", "Prairie 0.1", _of("d3") + ["d1-0", "d1-1", "d1-2"]),
          ("al_field", "Field trips", _of("d5") + _of("d4") + _of("d3")[:9]),
          ("al_rehearse", "Rehearsals", _of("d4") + ["d2-0", "d2-1", "d2-2"])]
PEOPLE = [{"id": "june", "name": "June Park", "photos": _of("d1")[:6] + _of("d4") + _of("d6")[:5]},
          {"id": "ari", "name": "Ari Ito", "photos": _of("d3")[:7]},
          {"id": "ola", "name": "Ola Berg", "photos": _of("d5")[:4]}]


def look(identifier: str) -> tuple[float, float, float]:
    """The mockup's per-photograph grade (look()): hue-rotate degrees, saturate, brightness."""
    h = 0
    for c in identifier:
        h = ((h * 31 + ord(c)) + 2 ** 31) % 2 ** 32 - 2 ** 31
    h = abs(h)
    return (h % 13) * 3 - 18, (88 + (h >> 4) % 24) / 100, (92 + (h >> 9) % 16) / 100


def _look_matrix(degrees: float, saturate: float, brightness: float) -> tuple[Graphene.Matrix, Graphene.Vec4]:
    """CSS hue-rotate() then saturate() then brightness(), in sRGB as browsers apply them."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    hue = [[0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928],
           [0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283],
           [0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072]]
    q = saturate
    sat = [[0.213 + 0.787 * q, 0.715 - 0.715 * q, 0.072 - 0.072 * q],
           [0.213 - 0.213 * q, 0.715 + 0.285 * q, 0.072 - 0.072 * q],
           [0.213 - 0.213 * q, 0.715 - 0.715 * q, 0.072 + 0.928 * q]]
    full = [[brightness * sum(sat[r][k] * hue[k][col] for k in range(3)) for col in range(3)] for r in range(3)]
    values = []
    for col in range(3):
        values += [full[0][col], full[1][col], full[2][col], 0.0]
    values += [0.0, 0.0, 0.0, 1.0]
    return Graphene.Matrix().init_from_float(values), Graphene.Vec4().init(0, 0, 0, 0)


def graded_pictures(root: Path) -> None:
    """Each photograph's picture as the mockup shows it (its grade), rendered once into `root`."""
    renderer = Gsk.CairoRenderer()
    renderer.realize_for_display(Gdk.Display.get_default())
    sources: dict[str, Gdk.Texture] = {}
    for photo in PHOTOS:
        target = root / f"{photo['id']}.png"
        if target.exists():
            continue
        texture = sources.get(photo["image"])
        if texture is None:
            texture = sources[photo["image"]] = Gdk.Texture.new_from_filename(str(PICTURES / f"{photo['image']}.webp"))
        w, h = texture.get_width(), texture.get_height()
        scale = min(1.0, 640 / w)   # covers are 400 wide (432 lifted); the full-screen pictures are not measured
        w, h = round(w * scale), round(h * scale)
        snapshot = Gtk.Snapshot()
        snapshot.push_color_matrix(*_look_matrix(*look(photo["id"])))
        snapshot.append_texture(texture, Graphene.Rect().init(0, 0, w, h))
        snapshot.pop()
        out = renderer.render_texture(snapshot.to_node(), Graphene.Rect().init(0, 0, w, h))
        partial = target.with_suffix(".part")
        out.save_to_png(str(partial))
        partial.rename(target)
    renderer.unrealize()


def fixture_document(root: Path) -> Path:
    def hm(minutes: int) -> str:
        hour, minute = divmod(minutes, 60)
        return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"
    document = {
        "version": 1, "now": "2025-08-24T12:00:00+00:00", "view": "library",
        "sources": [{"id": s["id"], "name": s["name"], "kind": s["kind"], "reachable": s["reachable"]} for s in SOURCES],
        "photos": [{"id": p["id"], "image": f"{p['id']}.png", "title": p["title"], "place": p["place"], "date": p["date"],
                    "time": hm(p["minutes"]), "favourite": p["fav"], "wallpaper": False, "copies": p["copies"],
                    "camera": "Luma phone · 24 MP"} for p in PHOTOS],
        "albums": [{"id": key, "name": name, "photos": ids} for key, name, ids in ALBUMS],
    }
    path = root / "photos-tv.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


class MockupSource(FixtureSource):
    """The fixture source with what the mockup adds: videos and edits, people, and the words each source says."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        by_id = {p["id"]: p for p in PHOTOS}
        for identifier, record in list(self._records.items()):
            raw = by_id[identifier]
            minutes, seconds = (int(v) for v in raw["video"].split(":")) if raw["video"] else (0, 0)
            self._records[identifier] = replace(record, edited=raw["edited"],
                                                duration_ms=(minutes * 60 + seconds) * 1000 if raw["video"] else None,
                                                mime_type="video/mp4" if raw["video"] else record.mime_type)

    def sources(self):
        records = {s.id: s for s in super().sources()}
        out = []
        for extra in SOURCES:
            record = records[extra["id"]]
            fields = {name: getattr(record, name) for name in ("id", "name", "root", "kind", "reachable", "last_seen",
                                                               "asset_count")}
            out.append(SimpleNamespace(**fields, label=extra["name"], **{k: v for k, v in extra.items()
                                                                          if k in ("glyph", "state", "word", "where", "seen")}))
        return tuple(out)

    def page(self, *, query='', collection='all', source_id=None, album_id=None, offset=0, limit=200, cancelled=None):
        """An album's photographs in the album's own order (the mockup's), the rest as the fixture source has them."""
        if album_id is None:
            return super().page(query=query, collection=collection, source_id=source_id, offset=offset, limit=limit,
                                cancelled=cancelled)
        ids = next(ids for key, _name, ids in ALBUMS if key == album_id)
        rows = tuple(self._records[i] for i in ids)
        return rows[offset:offset + limit], len(rows)

    def people(self):
        return [dict(person) for person in PEOPLE]


# ── reaching each state with the remote ──────────────────────────────────
STATES = {
    "lib": [],
    "card": ["Down", "Return", *["Down"] * 5, "Return", "Down"],
    "fav": ["Right"], "people": ["Right"] * 2, "places": ["Right"] * 3, "albums": ["Right"] * 4, "src": ["Right"] * 5,
    "set": ["Right"] * 4 + ["Down", "Return"],   # Down from Albums lands on the cover under it, Field trips
    # the viewer's bar is up for 4 s after a press: a last press (Left on the first photograph) keeps it up for the capture
    "viewer": ["Down", "Down", "Return", "wait:2000", "Left"],
    "bar": ["Down", "Down", "m"],
    "where": ["Down", "Down", "Return", "Right", "i"],
    "gone": ["Down", "Down", "Return", *["Right"] * 12, "i"],
    "before": ["p"],
    "slides": ["p", "Return"],
    "paused": ["p", "Return", "Up", "p"],
    "idle": ["Down", "Down", "idle"],
}


def press(tv, name: str) -> None:
    """One remote key, as the window's key controllers take it: the app's own keys first, then the focus."""
    if name == "idle":
        tv.idle.go_idle()
        return
    if name.startswith("wait:"):
        return
    keyval = Gdk.keyval_from_name(name)
    if not tv._key(keyval, Gdk.ModifierType(0)):
        tv.focus.handle(keyval)
    tv._released(None, keyval, 0, Gdk.ModifierType(0))


def drive(window, keys: list[str]) -> bool:
    tv = getattr(window, "tv", None)
    if tv is None or tv.lib is None:
        return GLib.SOURCE_CONTINUE
    queue = list(keys)

    def step() -> bool:
        if not queue:
            return GLib.SOURCE_REMOVE
        name = queue.pop(0)
        if name.startswith("wait:"):
            GLib.timeout_add(int(name[5:]), lambda: (GLib.timeout_add(350, step), GLib.SOURCE_REMOVE)[1])
            return GLib.SOURCE_REMOVE
        press(tv, name)
        return GLib.SOURCE_CONTINUE
    # the page settles (its unit, its first layout) before the first press; a press every 350 ms, as the harness's
    GLib.timeout_add(1200, lambda: (GLib.timeout_add(350, step), GLib.SOURCE_REMOVE)[1])
    return GLib.SOURCE_REMOVE


def build(app: Adw.Application) -> None:
    from luma_appkit import add_style_sheet, install_appkit, install_lumaui
    from prairie_apps.photos import PhotosWindow
    install_appkit()
    install_lumaui()
    # the mockup's times are 24-hour ("18:20")
    Gio.Settings.new("org.gnome.desktop.interface").set_string("clock-format", "24h")
    if os.environ.get("LUMA_PHOTOS_STYLE_PATH"):
        add_style_sheet(os.environ["LUMA_PHOTOS_STYLE_PATH"])
    digest = hashlib.sha256(json.dumps(PHOTOS).encode() + str(PICTURES).encode()).hexdigest()[:12]
    root = Path(tempfile.gettempdir()) / f"photos-tv-conform-{digest}"
    root.mkdir(exist_ok=True)
    graded_pictures(root)
    window = PhotosWindow(app, library=MockupSource(fixture_document(root)))
    window.set_default_size(1920, 1080)
    window.present()
    which = os.environ.get("LUMA_CONFORM_PHOTOS_STATE", "lib")
    GLib.timeout_add(100, lambda: drive(window, STATES[which]))


def main() -> int:
    app = Adw.Application(application_id="org.projectluma.Photos", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", build)
    return app.run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
