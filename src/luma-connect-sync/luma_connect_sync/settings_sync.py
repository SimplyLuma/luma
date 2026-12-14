# SPDX-License-Identifier: Apache-2.0
"""System settings, appearance, wallpaper and keyboard (ADR-054 §2.3, §3).

Only keys in the image's allow-list (``/usr/share/luma/sync/settings.d/*.toml``)
ever sync. Each key is one record, named ``<schema>/<key>``, holding its value as
typed GVariant text and a hybrid logical clock; the newest clock wins. Keys that
travel between device classes live in a shared zone per category, the others in
a zone per category and class, so a TV never even reads a computer's shortcuts.
A value is checked against this device's own schema (type and range) before it
is written; a schema or key this device lacks is left alone.

The dock (its apps and order, and the Dash's position, layout and look) follows a *dock group* rather than a class:
computers share one, phones one, tablets one and TVs one (``dock_group``). An app another device keeps in the dock but
this one doesn't have stays in the list here, hidden by the Shell, and appears once it's installed: a change made here
never drops it (``keep_missing_apps``). Islands placed on a particular monitor stay with that device.

Wallpapers are files: an image under the person's home travels as an encrypted
blob and lands in ``~/.local/share/backgrounds/luma-sync/``; an image the OS
ships travels as its path and is used only if this device has the same file.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import clock, device_data, store_mark
from .hub import HubError
from .keystore import put_in_place

log = logging.getLogger("luma-connect-sync")

CATEGORIES = ("settings", "appearance", "wallpaper", "keyboard", "dock")
CLASSES = ("computer", "handheld", "tv")
# The dock is shared between devices of the same kind; a handheld is a phone or a tablet here.
DOCK_GROUPS = ("computer", "phone", "tablet", "tv")
GROUP_WORDS = {"computer": ("computer", "computers"), "phone": ("phone", "phones"), "tablet": ("tablet", "tablets"),
               "tv": ("TV", "TVs")}
# Lists of app ids: a change made here keeps the apps this device doesn't have (the Shell writes only the ones it has).
APP_LISTS = {("org.gnome.shell", "favorite-apps")}
# The Dash's islands, by monitor: a group placed on a particular monitor ('display' names it) stays on that device.
ARRANGEMENT = ("org.project_luma.shell-state", "shelf-arrangement")
DMI_CHASSIS = Path("/sys/class/dmi/id/chassis_type")
DEVICE_TREE_CHASSIS = Path("/sys/firmware/devicetree/base/chassis-type")
MACHINE_INFO = Path("/etc/machine-info")
SYSTEM_DIR = Path("/usr/share/luma/sync/settings.d")
PACKAGE_DIR = Path(__file__).resolve().parent.parent / "data" / "sync" / "settings.d"
MAX_WALLPAPER = 32 * 1024 * 1024
SHARED_IMAGES = ("/usr/share/", "/usr/local/share/")
WALLPAPER_KEYS = {("org.gnome.desktop.background", "picture-uri"), ("org.gnome.desktop.background", "picture-uri-dark"),
                  ("org.gnome.desktop.screensaver", "picture-uri")}
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".jxl", ".avif", ".svg", ".heic", ".xml"}
# Keys a presentation rewrites while it owns them (luma-shell-state: Tablet and Mobile set button-layout to ":"). The
# person's own value is kept in another key meanwhile ("" = the schema default, nothing = not owned). Sync reads and
# writes that kept value, so a presentation's value never leaves the device and luma-shell-state stays in charge.
PRESENTATION_KEPT = {("org.gnome.desktop.wm.preferences", "button-layout"): ("org.project_luma.shell-state", "presentation-button-layout")}


@dataclass(frozen=True)
class Entry:
    schema: str
    key: str
    category: str
    across: bool
    classes: tuple[str, ...]

    @property
    def name(self) -> str:
        return f"{self.schema}/{self.key}"

    def zone(self, device_class: str, group: str = "") -> str:
        if self.category == "dock":
            return f"settings-dock-{group or device_class}"
        return f"settings-{self.category}-" + ("shared" if self.across else device_class)


def dock_group(device_class: str) -> str:
    """computer, phone, tablet or tv: whose dock this device shares. LUMA_DOCK_GROUP, else from the class; a handheld
    is a tablet when its machine-info CHASSIS, DMI chassis (30) or device tree says so, otherwise a phone."""
    configured = os.environ.get("LUMA_DOCK_GROUP", "")
    if configured in DOCK_GROUPS:
        return configured
    if device_class != "handheld":
        return device_class if device_class in DOCK_GROUPS else "computer"
    chassis = ""
    try:
        for line in MACHINE_INFO.read_text().splitlines():
            if line.startswith("CHASSIS="):
                chassis = line.partition("=")[2].strip().strip("\"'").lower()
    except OSError:
        pass
    if not chassis:
        try:
            chassis = "tablet" if DMI_CHASSIS.read_text().strip() == "30" else ""
        except OSError:
            chassis = ""
    if not chassis:
        try:
            chassis = DEVICE_TREE_CHASSIS.read_bytes().split(b"\0", 1)[0].decode("ascii", "replace").strip().lower()
        except OSError:
            chassis = ""
    return "tablet" if chassis == "tablet" else "phone"


def keep_missing_apps(new: list[str], old: list[str], installed) -> list[str]:
    """``new`` (this device's list after a change here) with every app of ``old`` that this device doesn't have put
    back where it was, after the nearest app before it that is still listed. An app this device has and that ``new``
    leaves out was removed here."""
    out = list(new)
    for index, app in enumerate(old):
        if app in out or installed(app):
            continue
        at = 0
        for before in reversed(old[:index]):
            if before in out:
                at = out.index(before) + 1
                break
        out.insert(at, app)
    return out


def shared_groups(groups: list) -> list:
    """The groups of a shelf arrangement that follow the primary monitor (display ''): those are shared."""
    return [g for g in groups if isinstance(g, dict) and not g.get("display")]


def merge_arrangement(remote: list, local: list) -> list:
    """Another device's shared groups, with this device's groups placed on its own monitors first (an island listed
    twice keeps its first place: one this device put on a monitor of its own stays there)."""
    return [g for g in local if isinstance(g, dict) and g.get("display")] + shared_groups(remote)


def allow_list(folders: list[Path] | None = None) -> list[dict]:
    """The [[keys]] tables of every allow-list file, the image's first; later files can only add."""
    if folders is None:
        override = os.environ.get("LUMA_SYNC_SETTINGS_DIR")
        # A source tree's own list first (a preview read the image's older one: no "tv" in the wallpaper tables);
        # an installed package has no data/ beside the module and reads the image's.
        folders = [Path(override)] if override else [PACKAGE_DIR if PACKAGE_DIR.is_dir() else SYSTEM_DIR]
    tables: list[dict] = []
    for folder in folders:
        for path in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            if path.name.startswith("."):
                continue
            try:
                tables += [t for t in tomllib.loads(path.read_text()).get("keys", []) if isinstance(t, dict)]
            except (OSError, ValueError) as error:          # TOMLDecodeError and bad UTF-8 are ValueErrors
                log.warning("Settings allow-list %s skipped: %s", path.name, error)
    return tables


# The mark (store_mark.py), in dconf itself, so that it goes wherever its file goes. No schema lists it.
MARK_PATH = "/org/projectluma/connect-sync/mark"


class Unreadable(Exception):
    """The settings store can't say whether it is the one synced last: nothing is compared or sent."""


class Backend:
    """GSettings, through GIO: what the person's session uses. Tests swap in a keyfile backend and their own schemas."""

    def __init__(self, schema_dir: Path | None = None, keyfile: Path | None = None) -> None:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.source = Gio.SettingsSchemaSource.new_from_directory(str(schema_dir), None, True) if schema_dir \
            else Gio.SettingsSchemaSource.get_default()
        self.store = Gio.keyfile_settings_backend_new(str(keyfile), "/", None) if keyfile else None
        self._mark_file = keyfile.with_name(f"{keyfile.name}.mark") if keyfile else None
        self._memory = keyfile is None and os.environ.get("GSETTINGS_BACKEND") == "memory"     # then no setting is in dconf
        self._said: dict | None = None
        self._settings: dict[str, object] = {}

    def mark(self) -> dict | None:
        """What the store says about itself (store_mark.py)."""
        if self._memory:
            return self._said
        try:
            if self._mark_file is not None:
                text = self._mark_file.read_text() if self._mark_file.exists() else ""
            else:
                text = self._dconf("read", MARK_PATH)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unreadable(f"dconf can't be read ({type(error).__name__})") from None
        try:
            return json.loads(self.unpack("s", text.strip()) or "null")
        except ValueError:
            return None

    def put_mark(self, said: dict) -> None:
        if self._memory:
            self._said = said
            return
        text = self.GLib.Variant("s", json.dumps(said)).print_(False)
        if self._mark_file is not None:
            self._mark_file.write_text(text)
        else:
            self._dconf("write", MARK_PATH, text)

    @staticmethod
    def _dconf(*args: str) -> str:
        return subprocess.run(["dconf", *args], capture_output=True, text=True, timeout=20, check=True).stdout

    def schema(self, schema: str):
        return self.source.lookup(schema, True) if self.source else None

    def keys(self, schema: str) -> list[str]:
        found = self.schema(schema)
        return list(found.list_keys()) if found else []

    def settings(self, schema: str):
        if schema not in self._settings:
            self._settings[schema] = self.Gio.Settings.new_full(self.schema(schema), self.store, None)
        return self._settings[schema]

    def _kept(self, schema: str, key: str):
        """(settings, key) holding the person's value while a presentation owns schema/key; None when it doesn't."""
        holder = PRESENTATION_KEPT.get((schema, key))
        found = self.schema(holder[0]) if holder else None
        if not found or not found.has_key(holder[1]) or found.get_key(holder[1]).get_value_type().dup_string() != "ms":
            return None
        settings = self.settings(holder[0])
        return (settings, holder[1]) if settings.get_value(holder[1]).get_maybe() is not None else None

    def read(self, schema: str, key: str) -> tuple[str, str] | None:
        """(type, value as GVariant text), or None if this device has no such key."""
        found = self.schema(schema)
        if not found or not found.has_key(key):
            return None
        kept = self._kept(schema, key)
        if kept is not None and found.get_key(key).get_value_type().dup_string() == "s":
            text = kept[0].get_value(kept[1]).get_maybe().get_string()
            # "" is the default as this session sees it: the image's system defaults included, not the bare schema's.
            value = self.settings(schema).get_default_value(key) if text == "" else self.GLib.Variant("s", text)
        else:
            value = self.settings(schema).get_value(key)
        return value.get_type_string(), value.print_(False)

    def chosen(self, schema: str, key: str) -> bool:
        """The key has a value of its own here, not its default."""
        return self._kept(schema, key) is not None or self.settings(schema).get_user_value(key) is not None

    def unpack(self, kind: str, text: str):
        """A GVariant text as Python values (None if it doesn't parse as ``kind``)."""
        try:
            return self.GLib.Variant.parse(self.GLib.VariantType.new(kind), text, None, None).unpack()
        except Exception:  # noqa: BLE001 - GLib.Error or a bad string
            return None

    def pack(self, kind: str, value) -> str:
        if kind == "aa{sv}":
            # Every value in an arrangement group is a string, a number or a string list.
            def variant(item):
                if isinstance(item, bool):
                    return self.GLib.Variant("b", item)
                if isinstance(item, (int, float)):
                    return self.GLib.Variant("d", float(item))
                if isinstance(item, (list, tuple)):
                    return self.GLib.Variant("as", [str(i) for i in item])
                return self.GLib.Variant("s", str(item))
            return self.GLib.Variant(kind, [{k: variant(v) for k, v in g.items()} for g in value]).print_(False)
        return self.GLib.Variant(kind, value).print_(False)

    def has_app(self, app_id: str) -> bool:
        """This device has the app (its desktop file is installed), as the Shell's app system would find it."""
        Gio = self.Gio
        try:
            from gi.repository import GioUnix  # noqa: PLC0415 - GLib 2.86 moved DesktopAppInfo there
            info_type = GioUnix.DesktopAppInfo
        except (ImportError, AttributeError):
            info_type = Gio.DesktopAppInfo
        try:
            if info_type.new(app_id) is not None:
                return True
        except (TypeError, ValueError):
            pass
        # A service started before the session exported XDG_DATA_DIRS still finds Flatpaks and Luma's own exports.
        home = Path.home()
        folders = (home / ".local/share/applications", home / ".local/share/flatpak/exports/share/applications",
                   Path("/var/lib/flatpak/exports/share/applications"), Path("/run/luma/live-exports/share/applications"),
                   Path("/usr/local/share/applications"), Path("/usr/share/applications"))
        return "/" not in app_id and any((folder / app_id).is_file() for folder in folders)

    def write(self, schema: str, key: str, kind: str, text: str) -> bool:
        found = self.schema(schema)
        if not found or not found.has_key(key):
            return False
        expected = found.get_key(key)
        if expected.get_value_type().dup_string() != kind:
            return False                       # the schema differs on this device: leave the key alone
        try:
            value = self.GLib.Variant.parse(self.GLib.VariantType.new(kind), text, None, None)
        except Exception:  # noqa: BLE001 - GLib.Error or a bad string: never written
            return False
        if not expected.range_check(value):
            return False
        settings = self.settings(schema)
        if not settings.is_writable(key):
            return False                       # locked down by the administrator
        kept = self._kept(schema, key) if kind == "s" else None
        if kept is not None:
            # A presentation owns the key here: the value becomes the one it restores, never the one it shows.
            if not kept[0].is_writable(kept[1]):
                return False
            kept[0].set_value(kept[1], self.GLib.Variant("ms", value.get_string()))
            self.Gio.Settings.sync()
            return True
        settings.set_value(key, value)
        self.Gio.Settings.sync()
        return True


class SystemSettings:
    def __init__(self, engine, local, device: str, device_class: str, backend: Backend | None = None,
                 home: Path | None = None, tables: list[dict] | None = None) -> None:
        self.engine, self.local, self.device, self.device_class = engine, local, device, device_class
        self.group = dock_group(device_class)
        self._backend = backend
        self.home = home or Path.home()
        self._tables = tables
        self.expect = None                  # (schema, key, text) before a write here: the watcher drops its echo
        self.by_person = None               # "schema/key" -> True/False: the last change here came with the person's input
        self.started = time.monotonic()     # this process's start: a session (re)start writes defaults (STARTUP_SECONDS)
        self._kept_at_start: set[str] = set()
        from .settings_choice import Choices
        self.choices = Choices(local)
        self.changes: list[dict] = []          # what the last pass applied here, with what it replaced (for Undo)
        self._had: store_mark.Had | None = None         # the values each setting had here, from the first pass on
        self.replaced = False                  # the store was put back while the last pass ran

    @property
    def backend(self) -> Backend:
        if self._backend is None:
            self._backend = Backend()
        return self._backend

    # -- what syncs on this device
    def entries(self, categories: set[str] | None = None, watch: bool = False, every: bool = False) -> list[Entry]:
        """The keys that sync. ``watch``: also those that stay here only until the person changes them (_apart).
        ``every``: also those the person keeps on this device only."""
        out: dict[str, Entry] = {}
        kept_here = self.choices.device_only() if not every else set()
        if watch:
            kept_here -= set(self.local.get("foreign:settings", {}))
        for table in self._tables if self._tables is not None else allow_list():
            category, schema = table.get("category"), table.get("schema")
            classes = tuple(c for c in table.get("classes", CLASSES) if c in CLASSES)
            if category not in CATEGORIES or not isinstance(schema, str) or self.device_class not in classes:
                continue
            if categories is not None and category not in categories:
                continue
            keys = table.get("keys", [])
            if keys == ["*"]:
                keys = self.backend.keys(schema)
            for key in keys:
                if isinstance(key, str) and key and f"{schema}/{key}" not in kept_here:
                    entry = Entry(schema, key, category, bool(table.get("across", False)), classes)
                    out.setdefault(entry.name, entry)          # a key is listed once; the first listing decides
        return list(out.values())

    def zone_of(self, entry: Entry) -> str:
        return entry.zone(self.device_class, self.group)

    def schemas(self) -> set[str]:
        return {entry.schema for entry in self.entries()}

    def watched(self) -> dict[str, set[str]]:
        """Every key that may sync here, by schema, whichever categories are on."""
        out: dict[str, set[str]] = {}
        for entry in self.entries(watch=True):
            out.setdefault(entry.schema, set()).add(entry.key)
        return out

    def categories_of(self, names: set[str]) -> set[str]:
        """The categories these "schema/key" names belong to."""
        return {entry.category for entry in self.entries(watch=True) if entry.name in names}

    def fingerprint(self, categories: set[str]) -> str:
        """Cheap, no Hub request: every synced key's current value here, and whether the store is the one synced last."""
        mark = self.mark()
        parts = [f"{mark.compare()} {mark.known()}"]
        for entry in sorted(self.entries(categories, watch=True), key=lambda e: e.name):
            parts.append(f"{entry.name}={self.backend.read(entry.schema, entry.key)}")
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    # -- the clock
    def _tick(self, seen: list | None = None) -> list:
        """A hybrid logical clock [wall ms, counter, device]: ahead of this device's last tick and of ``seen``."""
        return clock.tick(self.local, "settings_clock", self.device, seen)

    @staticmethod
    def _valid(record) -> bool:
        return (isinstance(record, dict) and isinstance(record.get("t"), str) and isinstance(record.get("c"), list)
                and len(record["c"]) == 3 and isinstance(record["c"][0], int) and isinstance(record["c"][1], int)
                and isinstance(record["c"][2], str) and (isinstance(record.get("v"), str) or isinstance(record.get("file"), dict)))

    # -- wallpapers
    def _wallpaper_out(self, zone: str, text: str) -> dict | None:
        """A picture-uri value as it travels: a blob for the person's own image, the path for one the OS ships."""
        uri = text.strip("'")
        if not uri.startswith("file://"):
            return {"v": text}
        path = Path(unquote(urlparse(uri).path))
        if any(str(path).startswith(prefix) for prefix in SHARED_IMAGES):
            return {"v": text}
        try:
            if path.suffix.lower() not in IMAGE_TYPES or not path.is_file() or path.stat().st_size > MAX_WALLPAPER:
                return None
            data = path.read_bytes()
        except OSError:
            return None
        digest = hashlib.sha256(data).hexdigest()
        sent = self.local.get(f"wallpaper_blob:{zone}:{digest}")
        if not sent:
            blob, _generation = self.engine.put_blob(self.engine.zone(zone)["zone"], data)
            sent = {"blob": blob, "size": len(data)}
            self.local.put(f"wallpaper_blob:{zone}:{digest}", sent)
        return {"file": {"blob": sent["blob"], "sha256": digest, "size": sent["size"], "ext": path.suffix.lower()}}

    def _wallpaper_in(self, zone: str, record: dict) -> str | None:
        """The local GVariant text for a received picture-uri, fetching the image first if needed."""
        if "v" in record:
            uri = record["v"].strip("'")
            if uri.startswith("file://"):
                path = unquote(urlparse(uri).path)
                if not any(path.startswith(prefix) for prefix in SHARED_IMAGES) or not Path(path).is_file():
                    return None                # someone else's path, or an image this device doesn't ship
            return record["v"]
        file = record["file"]
        digest, ext = str(file.get("sha256", "")), str(file.get("ext", ""))
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest) or ext not in IMAGE_TYPES:
            return None
        folder = self.home / ".local/share/backgrounds/luma-sync"
        target = folder / f"{digest[:24]}{ext}"
        if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            data = self.engine.get_blob(self.engine.zone(zone, create=False)["zone"], str(file["blob"]))
            if len(data) > MAX_WALLPAPER or hashlib.sha256(data).hexdigest() != digest:
                return None
            folder.mkdir(parents=True, exist_ok=True)
            temporary = folder / f".{digest[:24]}.part"
            temporary.write_bytes(data)
            put_in_place(temporary, target)
        return "'" + target.as_uri() + "'"

    def count(self, categories: set[str]) -> int:
        """How many keys that sync have a value of their own here."""
        return sum(self.backend.read(entry.schema, entry.key) is not None and self.backend.chosen(entry.schema, entry.key)
                   for entry in self.entries(categories))

    # -- whether the store is the one synced last (store_mark.py)
    def mark(self, had: store_mark.Had | None = None) -> store_mark.Mark:
        return store_mark.Mark(self.engine, self.local, self.device, "settings", lambda: self.backend.mark(),
                               lambda said: self.backend.put_mark(said), had)

    def _put(self, state_key: str, state: dict) -> None:
        if (self.local.get(state_key) or {}).get("v") != state["v"]:
            self.mark().due()
            if self._had is not None:
                self._had.saw(state_key.split(":", 2)[2], state["v"])
        self.local.put(state_key, state)

    def _list(self, mark: store_mark.Mark) -> bool:
        """Every value here is one this device had, those that don't sync too: before the store is marked, and before
        anything waits for the Hub. False: the store was put back meanwhile."""
        here = {entry.name: self.backend.read(entry.schema, entry.key) for entry in self.entries(every=True)}
        if not mark.still():
            return False
        for name, now in here.items():
            if now is not None:
                mark.had.saw(name, now[1])
        return True

    def _look(self, mark: store_mark.Mark) -> bool:
        """A store that isn't the one synced last: before anything else every state follows it, those of the categories
        that are off too. That needs no Hub, so it is marked at once and all that changes from here on is an edit.
        False: it was put back while it was read."""
        found, back = mark.compare(), device_data.returning(self.local, "settings")
        if found == store_mark.OTHER and not (back and mark.known()):
            kept = set(self.local.get("foreign:settings", {}))
            self.engine.owners.put_back("settings", again=True)
            self.choices.set_device_only(kept, False)           # compared again, like everything
        elif found == store_mark.OLDER:
            log.info("Settings: these aren't the ones synced last; the account's count")
            if not self._older(mark, back):
                return False
        else:
            return device_data.returning(self.local, "settings") or self._list(mark)
        self.local.delete("dock_seed")                          # the answer was about another dock
        whole = found == store_mark.OLDER
        return mark.renew(True, whole=whole) and (not whole or self._list(mark))

    def _states(self, start: str) -> list[tuple[str, dict]]:
        rows = self.local.db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=?", (len(start), start)).fetchall()
        return [(key, json.loads(value) or {}) for key, value in rows]

    def _older(self, mark: store_mark.Mark, back: bool) -> bool:
        """The state of every setting in a store from before: an old value is no edit and older than the account's, one
        made here since is the person's edit (``new``), and one that nobody can tell stays here, unsent."""
        foreign, kept = dict(self.local.get("foreign:settings", {})), self.choices.device_only()
        said = (self.local.get("unsure:settings") or {}).get("names", {})
        states = {key.removeprefix("base:"): state for start in (("base:setting:", "setting:") if back else ("setting:",))
                  for key, state in self._states(start)}
        rows, unsure = {}, {}
        for state_key, state in states.items():
            category, name = state_key.split(":", 2)[1:]
            now = self.backend.read(*name.split("/", 1))
            if now is None:
                rows[state_key] = None
                continue
            text = now[1]
            if name in foreign and (name not in said or foreign[name] == text):
                continue                            # below
            if state.get("v") != text or self._image_gone(name, text):
                kept_by_choice = name in kept and name not in foreign
                whose = store_mark.OLD if kept_by_choice or self._image_gone(name, text) or \
                    not self.backend.chosen(*name.split("/", 1)) else \
                    store_mark.NEW if state.get("new") == text else mark.had.whose(name, text, [mark])
                foreign.pop(name, None)
                if whose == store_mark.NEW:
                    rows[state_key] = {**state, "new": text}
                    continue
                if whose == store_mark.UNSURE:
                    foreign[name], unsure[name] = text, category
                rows[state_key] = {"v": text, "c": [0, 0, ""]}
            elif back:
                rows[state_key] = state
        for name in foreign.keys() - unsure.keys():     # only this device's, as before, unless it was changed here since
            now = self.backend.read(*name.split("/", 1))
            if now is not None and now[1] != foreign[name] and mark.had.whose(name, now[1], [mark]) != store_mark.NEW:
                foreign[name] = now[1]
        if not mark.still():
            return False
        for state_key, state in rows.items():
            if state is None:
                self.local.delete(state_key)
            else:
                self.local.put(state_key, state)
        marked = set(self.local.get("foreign:settings", {}))
        if marked - set(foreign):
            self.choices.set_device_only(marked - set(foreign), False)
        if unsure:
            log.info("Settings: %d of these may be older or newer than the account's; they stay here", len(unsure))
            self.choices.set_device_only(set(unsure), True)
            self.local.put("unsure:settings", {"at": time.time(), "names": {**{n: c for n, c in said.items() if n in foreign}, **unsure}})
        if foreign != self.local.get("foreign:settings", {}):
            self.local.put("foreign:settings", foreign)
        if back:                                # only this account used this one: there is nothing to keep apart in it
            self.local.put("compared:settings", sorted(entry.name for entry in self.entries(watch=True)))
            device_data.returned(self.local, "settings")
        return True

    @staticmethod
    def _image_gone(name: str, text: str) -> bool:
        uri = text.strip("'")
        return tuple(name.split("/", 1)) in WALLPAPER_KEYS and uri.startswith("file://") and \
            not uri.startswith(tuple(f"file://{folder}" for folder in SHARED_IMAGES)) and not Path(unquote(urlparse(uri).path)).is_file()

    # -- one pass
    def _apart(self) -> None:
        """The marks of what stays here since another account was signed in, or an older store was put back
        (``foreign:settings``: name -> value). What the person changed since is theirs now: it syncs again, as a change of
        what was marked."""
        marks = dict(self.local.get("foreign:settings", {}))
        kept, edited = self.choices.device_only(), {}
        for name, was in list(marks.items()):
            schema, _, key = name.partition("/")
            now = self.backend.read(schema, key)
            if name not in kept:
                marks.pop(name)                 # "this device only" turned off in Settings
            elif now is not None and now[1] != was:
                if self._starting({}, {}, name):
                    marks[name] = now[1]        # a program's default at login, not the person
                else:
                    edited[name] = marks.pop(name)
        if edited:
            for entry in self.entries(watch=True):
                if entry.name in edited:
                    self._put(f"setting:{entry.category}:{entry.name}", {"v": edited[entry.name], "c": [0, 0, ""]})
            self.choices.set_device_only(set(edited), False)
        if marks != self.local.get("foreign:settings", {}):
            self.local.put("foreign:settings", marks)

    def _as_the_account(self, categories: set[str], remote: dict[str, dict]) -> None:
        """What stayed here because nobody could tell syncs again once the account has the same."""
        marks, names = dict(self.local.get("foreign:settings", {})), (self.local.get("unsure:settings") or {}).get("names", {})
        for entry in self.entries(categories, watch=True) if names.keys() & marks.keys() else ():
            record = remote.get(f"{self.zone_of(entry)}\0{entry.name}")
            if entry.name in names and entry.name in marks and self._valid(record) and record.get("v") == marks[entry.name]:
                self._put(f"setting:{entry.category}:{entry.name}", {"v": marks.pop(entry.name), "c": record["c"]})
                self.choices.set_device_only({entry.name}, False)
        if marks != self.local.get("foreign:settings", {}):
            self.local.put("foreign:settings", marks)

    def run(self, categories: set[str], listed: bool = False) -> dict[str, int]:
        """Send what changed here, take what is newer elsewhere. Returns counts: sent, applied, skipped.
        ``listed``: the zones were just listed for the Hub's current sequence (Sync.list_zones); no second listing."""
        counts = {"sent": 0, "applied": 0, "skipped": 0}
        known, self._had = self.local.get("had:settings"), store_mark.Had(self.engine, self.local, "settings")
        for state_key, state in self._states("setting:") if (known or {}).get("list") != self._had.list else ():
            for value in (state.get("was"), state.get("v")):        # the list begins with what the states know
                if value is not None:
                    self._had.saw(state_key.split(":", 2)[2], value)
        self.changes, mark = [], self.mark(self._had)
        self.replaced = not self._look(mark)
        if self.replaced:
            return counts
        # The keys compared since another account was signed in here (device_data.py), None where nobody was. A key not
        # among them (its app wasn't installed, this version is the first to sync it) is compared when it is first seen.
        compared = self.local.get("compared:settings", [] if device_data.returning(self.local, "settings") else None)
        self._compared = compared = set(compared) if compared is not None else None
        self._apart()
        zones = sorted({self.zone_of(entry) for entry in self.entries(categories, watch=True)})
        remote: dict[str, dict] = {}
        known = getattr(self.engine, "known", None)
        if known is not None and not listed:
            self.engine.refresh_zones()          # one request: every zone with its newest sequence number
        for zone in zones:
            info = known(zone) if known is not None else self.engine.zone(zone, create=False)
            if info is not None:
                if known is not None and isinstance(info.get("seq"), int) and self.engine.local.token(info["zone"]) >= info["seq"]:
                    pass                         # nothing new in this zone since the last look: no request
                else:
                    self.engine.fetch(zone)
                for name, (_version, value, _writer) in self.engine.all(zone).items():
                    remote[f"{zone}\0{name}"] = value
        self._as_the_account(categories, remote)
        entries = self.entries(categories)
        self._migrate_dock(entries)
        outgoing: dict[str, dict[str, tuple]] = {}               # zone -> name -> (entry, value, text, state key)
        # The person turned "Use the same dock" back on and kept this device's: it goes to the group as a change.
        seed_dock = self.local.get("dock_seed") == "device" and any(entry.category == "dock" for entry in entries)
        for entry in entries:
            zone = self.zone_of(entry)
            try:
                if seed_dock and entry.category == "dock":
                    result = self._seed(entry, zone, remote.get(f"{zone}\0{entry.name}"))
                else:
                    result = self._one(entry, zone, remote.get(f"{zone}\0{entry.name}"))
            except HubError as error:
                if error.status != 404:
                    raise
                log.info("%s: what it names isn't in the account", entry.name)
                result = "skipped"
            except Exception as error:  # noqa: BLE001 - a record that makes no sense: the others go on
                log.info("%s: not used: %s", entry.name, type(error).__name__)
                result = "skipped"
            if isinstance(result, tuple):
                outgoing.setdefault(zone, {})[entry.name] = result
            elif result:
                counts[result] += 1
                if result == "applied":
                    self._note_change(entry)
        if outgoing and not mark.still():
            self.replaced = True                # put back since it was compared: nobody knows whose values these are
            return counts
        # What changed here goes in one request per zone (a first turn-on sends every key).
        for zone, items in outgoing.items():
            answers = self.engine.save_many(zone, {name: item[1] for name, item in items.items()})
            for name, (entry, value, text, state_key) in items.items():
                saved, now = answers.get(name, (False, None))
                if not saved and self._valid(now) and clock.newer(now["c"], value["c"]):
                    result = self._apply(entry, zone, now, value["t"], text, state_key)   # a newer one meanwhile
                    if result:
                        counts[result] += 1
                        if result == "applied":
                            self._note_change(entry)
                    continue
                if not saved:
                    saved, _now = self.engine.save(zone, name, value)
                if saved:
                    self._put(state_key, {"v": text, "c": value["c"]})
                counts["sent" if saved else "skipped"] += 1     # not saved: tried again at the next cycle
        if seed_dock:
            self.local.delete("dock_seed")
        if compared is not None and self._compared != set(self.local.get("compared:settings", [])):
            self.local.put("compared:settings", sorted(self._compared))
        back = device_data.returning(self.local, "settings")
        ended = back and set(CATEGORIES) <= set(categories)
        self.replaced = ended and not self._list(mark) or not mark.renew(ended, whole=ended or not back)
        if ended and not self.replaced:
            device_data.returned(self.local, "settings")
        return counts

    def _seed(self, entry: Entry, zone: str, record) -> tuple | str | None:
        """This device's value goes out over the group's, whatever the clocks say."""
        current = self.backend.read(entry.schema, entry.key)
        if current is None:
            return None
        state_key = f"setting:{entry.category}:{entry.name}"
        return self._send(entry, zone, current[0], current[1], record if self._valid(record) else None,
                          self.local.get(state_key), state_key)

    # A value written back within this long of applying another device's, exactly the value that was replaced, is a
    # program putting its old value back (seen: the wallpaper reverted 36 s after an apply), not the person.
    REASSERT_SECONDS = 120

    def _reassert(self, state: dict | None, record, text: str, name: str = "") -> bool:
        """The local value is the one an apply just replaced, while the account still holds what was applied, and
        the person wasn't using this device when it came back (they may pick their old wallpaper again at once)."""
        if self.by_person is not None and name and self.by_person(name):
            return False
        return bool(state and record is not None and "was" in state and not state.get("reasserted")
                    and state["was"] == text and record["c"] == state.get("c")
                    and 0 <= time.time() - float(state.get("at", 0)) < self.REASSERT_SECONDS)

    # A session restart (GDM, a log-out) restarts this service with it; programs that set defaults at login do it in the
    # first seconds (seen: a TV session wrote its old wallpaper back ~11-25 s after each start and it reached every device).
    STARTUP_SECONDS = 90

    def _starting(self, state: dict | None, record, name: str) -> bool:
        """The local value differs from the one last synced, the account holds one that isn't newer than it, this process
        started under STARTUP_SECONDS ago with a watcher, and the person's input didn't come with the change."""
        if self.by_person is None:
            return False                    # no watcher (the CLI, a one-off run): nothing to tell a login apart by
        if state is None or record is None or time.monotonic() - self.started >= self.STARTUP_SECONDS:
            return False
        return not self.by_person(name)

    def _one(self, entry: Entry, zone: str, record) -> str | tuple | None:
        """One key: "applied", "skipped" or None, or what to send as (entry, value, text, state key)."""
        current = self.backend.read(entry.schema, entry.key)
        if current is None:
            return None
        kind, text = current
        state_key = f"setting:{entry.category}:{entry.name}"
        state = self.local.get(state_key)
        record = record if self._valid(record) else None
        if self._compared is not None and entry.name not in self._compared:
            # First look after another account was signed in here: a value this account didn't leave here stays, on
            # this device only (Settings lists it), and isn't sent. One that isn't set here isn't anybody's: the account's comes back.
            base = self.local.get(f"base:{state_key}") or {}
            if state is None and base.get("v") != text and not (record is not None and record.get("v") == text) and \
                    self.backend.chosen(entry.schema, entry.key):
                self.local.put("foreign:settings", {**self.local.get("foreign:settings", {}), entry.name: text})
                self.choices.set_device_only({entry.name}, True)
                self._compared.add(entry.name)
                return None
            self._compared.add(entry.name)
        local_changed = state is None or state.get("v") != text
        remote_newer = record is not None and (state is None or clock.newer(record["c"], state.get("c", [0, 0, ""])))

        if record is not None and remote_newer and state is None and self.choices.seed() == "device":
            # The person chose to keep this device's look when it joined: the account's clock is noted, nothing is
            # applied or sent, until the person changes the key here (or another device changes it later).
            self._put(state_key, {"v": text, "c": record["c"]})
            return None
        if record is not None and remote_newer and (state is None or not local_changed):
            # A device that just joined takes the account's settings; otherwise the newer clock wins.
            return self._apply(entry, zone, record, kind, text, state_key)
        if not local_changed and record is not None:
            return None
        made = state is not None and state.get("new") == text       # changed here in an older store that was put back
        if not made and self._starting(state, record, entry.name):
            # A session that just started (or this service, restarted with it) found a value that differs from what it
            # last synced, without the person's input: a login default or a program, not a choice. The account's
            # value stays and is put back here; only what the person changes after the start goes out.
            if entry.name not in self._kept_at_start:
                self._kept_at_start.add(entry.name)
                log.info("%s: changed without the person while this session started; the account's value is kept",
                         entry.name)
            return self._apply(entry, zone, record, kind, text, state_key)
        if not made and self._reassert(state, record, text, entry.name):
            # Once: should the old value come back again, it is the person's and goes out like any change.
            log.info("%s: the value from before %s's change came back %.0f s after it was applied; applied again",
                     entry.name, record["c"][2], time.time() - float(state["at"]))
            result = self._apply(entry, zone, record, kind, text, state_key)
            self._put(state_key, {**(self.local.get(state_key) or {}), "reasserted": True})
            return result
        return self._send(entry, zone, kind, text, record, state, state_key)

    def _send(self, entry: Entry, zone: str, kind: str, text: str, record, state: dict | None, state_key: str):
        """Changed here (or never sent): what to send, with a clock newer than anything seen for the key."""
        if (entry.schema, entry.key) in APP_LISTS:
            text = self._keep_missing(entry, kind, text, record, state)
        body = self._wallpaper_out(zone, text) if (entry.schema, entry.key) in WALLPAPER_KEYS else {"v": text}
        if body is None and record is None and (state or {}).get("v") == text:
            return "skipped"                # as at the last pass: nothing to write down
        clock = self._tick(record["c"] if record else None)
        if (entry.schema, entry.key) == ARRANGEMENT:
            groups = self.backend.unpack(kind, text)
            if isinstance(groups, list):
                body = {"v": self.backend.pack(kind, shared_groups(groups))}
        if body is None:
            self._put(state_key, {"v": text, "c": clock})
            return "skipped"
        return (entry, {"t": kind, "c": clock, **body}, text, state_key)

    def _note_change(self, entry: Entry) -> None:
        state = self.local.get(f"setting:{entry.category}:{entry.name}") or {}
        if "was" in state:
            self.changes.append({"category": entry.category, "name": entry.name, "was": state["was"], "now": state.get("v"),
                                 "from": state.get("c", [0, 0, ""])[2]})

    def undo(self, changes: list[dict], keep_here: bool = False) -> int:
        """Put back what a pass replaced, sending nothing: each key's state takes the restored value at the applied
        clock, so neither side is newer. ``keep_here`` also keeps those keys on this device only from now on."""
        restored = 0
        for change in changes:
            schema, _, key = str(change["name"]).partition("/")
            category = str(change["category"])
            state_key = f"setting:{category}:{change['name']}"
            state = self.local.get(state_key) or {}
            current = self.backend.read(schema, key)
            if current is None or not state:
                continue
            if current[1] == change["was"] or self.backend.write(schema, key, current[0], str(change["was"])):
                now = self.backend.read(schema, key)
                self._put(state_key, {"v": now[1] if now else change["was"], "c": state.get("c")})
                restored += 1
        if keep_here:
            self.choices.set_device_only({str(change["name"]) for change in changes}, True)
        return restored

    def _keep_missing(self, entry: Entry, kind: str, text: str, record, state: dict | None) -> str:
        """A list of apps changed here: the Shell writes only the apps this device has, so the ones the account's list
        holds that aren't installed here go back in (written here too, so they show up once installed)."""
        before = record.get("v") if record is not None and isinstance(record.get("v"), str) else (state or {}).get("v")
        old = self.backend.unpack(kind, before) if isinstance(before, str) else None
        new = self.backend.unpack(kind, text)
        if not isinstance(old, list) or not isinstance(new, list):
            return text
        merged = keep_missing_apps(new, old, self.backend.has_app)
        if merged == new:
            return text
        value = self.backend.pack(kind, merged)
        if self.expect is not None:
            self.expect(entry.schema, entry.key, value)
        if not self.backend.write(entry.schema, entry.key, kind, value):
            return value                     # not writable here: the account's list still keeps them
        log.info("%s: kept %d app(s) this device doesn't have", entry.name, len(merged) - len(new))
        now = self.backend.read(entry.schema, entry.key)
        return now[1] if now else value

    def _migrate_dock(self, entries: list[Entry]) -> None:
        """The dock's keys were "settings" keys between computers before they had a group of their own: what was last
        synced for each carries over once, so the first pass in the dock group sends or takes only real changes."""
        dock = [entry for entry in entries if entry.category == "dock"]
        if not dock or self.local.get("dock_migrated"):
            return
        for entry in dock:
            old = self.local.get(f"setting:settings:{entry.name}")
            if old is not None and self.local.get(f"setting:dock:{entry.name}") is None:
                self.local.put(f"setting:dock:{entry.name}", {key: old[key] for key in ("v", "c") if key in old})
        self.local.put("dock_migrated", True)

    def _apply(self, entry: Entry, zone: str, record: dict, kind: str, text: str, state_key: str) -> str | None:
        if record["t"] != kind:
            self._put(state_key, {"v": text, "c": record["c"]})
            return "skipped"                                   # this device's schema has another type
        value = self._wallpaper_in(zone, record) if (entry.schema, entry.key) in WALLPAPER_KEYS else record.get("v")
        if (entry.schema, entry.key) == ARRANGEMENT and value is not None:
            remote, local = self.backend.unpack(kind, value), self.backend.unpack(kind, text)
            if isinstance(remote, list) and isinstance(local, list):
                value = self.backend.pack(kind, merge_arrangement(remote, local))
        if value is not None and value == text:
            self._put(state_key, {"v": text, "c": record["c"]})
            return None
        if value is not None and self.expect is not None:
            self.expect(entry.schema, entry.key, value)
        if value is None or not self.backend.write(entry.schema, entry.key, kind, value):
            self._put(state_key, {"v": text, "c": record["c"]})
            return "skipped"
        now = self.backend.read(entry.schema, entry.key)
        self._put(state_key, {"v": now[1] if now else value, "c": record["c"], "was": text, "at": time.time()})
        return "applied"
