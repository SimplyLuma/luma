# SPDX-License-Identifier: Apache-2.0
"""One permission store for every application format (ADR-052, Permissions).

Everything an application may reach is kept in the desktop's permission store
(``org.freedesktop.impl.portal.PermissionStore``, the one xdg-desktop-portal
and the Shell's layer-shell grants already use), keyed by the application's
ID: ``org.projectluma.Installed.ID`` for store trees, capsules and AppImages
(the ID ``app_identity`` and Mutter 0041 give their windows), the Flatpak ID
for Flatpaks. Portal tables keep their own meaning:

=========================  ================================================
table / id                 value per application
=========================  ================================================
luma / files               ["chooser"] | ["folders"] | ["all"]
luma / folders             folder names it may use ("Music", ...), and drives or folders
                           on one by path ("/run/media/sam/Films")
luma / folder-history      "+Music@T@install", "-Pictures@T@settings",
                           "?Documents@T@refused" (offered), "!Documents@T@notnow"
luma / network             ["on"] | ["off"]
luma / autostart           ["on"] | ["off"]
luma / devices             granted device kinds ("controller", "hid:1532:0084")
luma / device-requests     what its package's udev rules ask for
luma / uses                what the package asks for (shown on the sheet)
luma / used                "Music@T", "camera@T": last use of each
luma / suggested           ["folders", "Music"]: what Luma chose from its kind
luma / blocked-told        "camera@T": last told that an earlier "no" stops it (app_blocked)
luma / review              ["pending"] after a command-line install
luma / display-over-apps   the Shell's layer-shell rows (Shell 0380, #525)
background / background    ["yes"] | ["no"] (xdg-desktop-portal)
devices / camera, ...      ["yes"] | ["no"] (xdg-desktop-portal)
location / location        ["EXACT", "T"] | ["NONE", "T"]: accuracy, last use (xdg-desktop-portal)
=========================  ================================================

``org.projectluma.AppPermissions1`` (``AppPermissionsService``) is the one
interface the install sheet, Settings and the Shell's folder offer use. A
change reaches a running application at once: folders through
``permission_views``, Flatpak overrides through ``flatpak_permissions``.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterable

from . import app_identity, drives

TABLE = "luma"
LEVELS = ("chooser", "folders", "all")
XDG_FOLDERS = {"DESKTOP": "Desktop", "DOCUMENTS": "Documents", "DOWNLOAD": "Downloads", "MUSIC": "Music",
               "PICTURES": "Pictures", "PUBLICSHARE": "Public", "TEMPLATES": "Templates", "VIDEOS": "Videos"}
#: device kind -> (table, id) in the portal's own tables; the rest live in luma/devices.
PORTAL_DEVICES = {"camera": ("devices", "camera"), "microphone": ("devices", "microphone"),
                  "speakers": ("devices", "speakers"), "location": ("location", "location"),
                  "screen": ("screenshot", "screenshot"), "notifications": ("notifications", "notification")}
#: The location portal's row is [accuracy, last used] (xdg-desktop-portal location.c): any other
#: shape is ignored with a warning and the person is asked again.
LOCATION_GRANTED = ("EXACT", "0")
LOCATION_REFUSED = ("NONE", "0")
DEVICE_KINDS = ("camera", "microphone", "location", "screen", "usb", "controller", "serial", "hid", "lighting")
#: The person's usual folders, in the order the install sheet names them. A desktop
#: application Luma runs itself (store tree, capsule, AppImage) may use every visible
#: folder and every drive from the start (ADR-052, Amendment 3); these are the folders
#: it keeps when a person narrows it to named ones. Hidden folders are never there.
STANDARD_FOLDERS = ("Documents", "Downloads", "Desktop", "Pictures", "Music", "Videos", "Public", "Templates")
USES = ("network", "camera", "microphone", "location", "screen", "notifications", "background", "autostart")
RECENT = 5
#: suggest()'s reason -> the one folder it gave before Amendment 2.
_KIND_FOLDERS = {"music": "Music", "video": "Videos", "pictures": "Pictures", "office": "Documents",
                 "downloads": "Downloads", "browser": "Downloads"}


def portal_value(kind: str, allowed: bool) -> list[str]:
    """The row a portal reads for ``kind`` (a PORTAL_DEVICES key) allowed or refused."""
    if kind == "location":
        return list(LOCATION_GRANTED if allowed else LOCATION_REFUSED)
    return ["yes" if allowed else "no"]


def portal_allowed(kind: str, value: list[str]) -> bool:
    """Whether a portal row for ``kind`` allows it. A location row counts once its accuracy
    is not NONE; the portal keeps its own timestamp in the second field."""
    if kind == "location":
        return len(value) >= 2 and value[0] in ("COUNTRY", "CITY", "NEIGHBORHOOD", "STREET", "EXACT")
    return list(value[:1]) == ["yes"]


def portal_valid(kind: str, value: list[str]) -> bool:
    """A row the portal understands (a location row of one word, as Luma wrote before, is not)."""
    if kind == "location":
        return len(value) >= 2 and value[0] in ("NONE", "COUNTRY", "CITY", "NEIGHBORHOOD", "STREET", "EXACT")
    return bool(value)


def repair_location_rows(store) -> list[str]:
    """Rewrite location rows of the old one-word shape (["yes"] / ["no"]) as the portal's
    [accuracy, timestamp]. Returns the apps changed. Idempotent."""
    table, entry = PORTAL_DEVICES["location"]
    changed = []
    for app, value in store.lookup(table, entry).items():
        if portal_valid("location", value) or value[:1] not in (["yes"], ["no"]):
            continue
        store.set(table, entry, app, portal_value("location", value[:1] == ["yes"]))
        changed.append(app)
    return changed


# -- the store ---------------------------------------------------------------

class MemoryStore:
    """The permission store's interface, in memory (tests and no session bus)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.tables: dict[str, dict[str, dict[str, list[str]]]] = {}
        if path and path.is_file():
            self.tables = json.loads(path.read_text())
        self.listeners: list = []

    def lookup(self, table: str, entry: str) -> dict[str, list[str]]:
        return {app: list(values) for app, values in self.tables.get(table, {}).get(entry, {}).items()}

    rows = lookup

    def set(self, table: str, entry: str, app: str, values: list[str]) -> None:
        self.tables.setdefault(table, {}).setdefault(entry, {})[app] = list(values)
        self._save()

    def delete(self, table: str, entry: str, app: str) -> None:
        self.tables.get(table, {}).get(entry, {}).pop(app, None)
        self._save()

    def entries(self, table: str) -> list[str]:
        return list(self.tables.get(table, {}))

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.tables))


class StoreUnavailable(Exception):
    """The permission store did not answer: what it holds is not known."""


class PortalStore:
    """``org.freedesktop.impl.portal.PermissionStore`` on the session bus."""

    NAME = "org.freedesktop.impl.portal.PermissionStore"
    PATH = "/org/freedesktop/impl/portal/PermissionStore"
    NOT_FOUND = "org.freedesktop.portal.Error.NotFound"

    def __init__(self, bus=None) -> None:
        from gi.repository import Gio
        self.Gio = Gio
        self.bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def _call(self, method: str, arguments, reply: str | None):
        from gi.repository import GLib
        return self.bus.call_sync(self.NAME, self.PATH, self.NAME, method, arguments,
                                  GLib.VariantType.new(reply) if reply else None,
                                  self.Gio.DBusCallFlags.NONE, 10000, None)

    def lookup(self, table: str, entry: str) -> dict[str, list[str]]:
        try:
            return self.rows(table, entry)
        except StoreUnavailable:
            return {}

    def rows(self, table: str, entry: str) -> dict[str, list[str]]:
        """``lookup`` for a caller that writes what it finds missing: raises when the store did not answer.

        The store answers NotFound for an entry nobody wrote yet; that one is empty.
        """
        from gi.repository import GLib
        try:
            result = self._call("Lookup", GLib.Variant("(ss)", (table, entry)), "(a{sas}v)")
        except GLib.Error as error:
            if self.Gio.DBusError.get_remote_error(error) == self.NOT_FOUND:
                return {}
            raise StoreUnavailable(error.message) from error
        return {app: list(values) for app, values in result.unpack()[0].items()}

    def set(self, table: str, entry: str, app: str, values: list[str]) -> None:
        from gi.repository import GLib
        self._call("SetPermission", GLib.Variant("(sbssas)", (table, True, entry, app, list(values))), None)

    def delete(self, table: str, entry: str, app: str) -> None:
        from gi.repository import GLib
        try:
            self._call("DeletePermission", GLib.Variant("(sss)", (table, entry, app)), None)
        except GLib.Error:
            pass

    def entries(self, table: str) -> list[str]:
        from gi.repository import GLib
        try:
            return list(self._call("List", GLib.Variant("(s)", (table,)), "(as)").unpack()[0])
        except GLib.Error:
            return []


# -- what an application is ------------------------------------------------------

def _xdg_folder(name: str) -> str:
    """The folder name in the home folder for an XDG folder, as this person has it."""
    try:
        import gi
        gi.require_version("GLib", "2.0")
        from gi.repository import GLib
        key = {value: key for key, value in XDG_FOLDERS.items()}[name]
        found = GLib.get_user_special_dir(getattr(GLib.UserDirectory, "DIRECTORY_" + key))
        if found:
            path = Path(found).resolve()
            if path.parent == Path.home().resolve():
                return path.name
    except (ImportError, ValueError, AttributeError, KeyError):
        pass
    return name


def suggest(categories: Iterable[str] = (), *, declared: dict[str, object] | None = None,
            name: str = "", desktop_app: bool = False) -> dict[str, object]:
    """The file level Luma suggests for an application, from what it is.

    ``categories``: its desktop file's Categories. ``declared``: what its
    package declares (Flatpak ``filesystems``). File managers and sync or
    backup clients get all files. ``desktop_app``: a package Luma runs itself
    (deb, rpm, AppImage, store tree), written for a desktop where it can use
    the person's folders: it gets all files, which is every visible folder of
    the home folder and every drive, never a hidden one. ``folders`` are then
    the ones it keeps if the person narrows it.
    Otherwise (a Flatpak, built for portals) a music player gets Music, a
    photo editor Pictures, an office suite Documents, anything else the file
    picker.
    """
    categories = {category.strip() for category in categories if category.strip()}
    declared = declared or {}
    filesystems = [str(item) for item in declared.get("filesystems") or []]  # type: ignore[union-attr]
    reason = ""
    folders: list[str] = []
    if any(item.split(":")[0] in {"home", "host", "host-os", "~", "/"} or item.split(":")[0].startswith(("/home", "/var/home"))
           for item in filesystems):
        return {"level": "all", "folders": [], "reason": "declared", "suggested": True}
    for item in filesystems:
        base = item.split(":")[0].split("/")[0]
        if base.startswith("xdg-") and base[4:].upper().replace("-", "") in {"DOCUMENTS", "MUSIC", "PICTURES", "VIDEOS",
                                                                             "DOWNLOAD", "DESKTOP", "PUBLICSHARE", "TEMPLATES"}:
            folders.append(XDG_FOLDERS[base[4:].upper().replace("-", "")])
    words = name.lower()
    if "FileManager" in categories or "Backup" in categories or "FileTransfer" in categories and "P2P" not in categories \
            or "Archiving" in categories and "backup" in words:
        return {"level": "all", "folders": [], "reason": "file-manager" if "FileManager" in categories else "sync",
                "suggested": True}
    if "Audio" in categories and ("Player" in categories or "Music" in categories) or "Music" in categories:
        folders.append("Music"); reason = reason or "music"
    if "Video" in categories and ("Player" in categories or "TV" in categories) or "AudioVideoEditing" in categories and "Video" in categories:
        folders.append("Videos"); reason = reason or "video"
    if {"Photography", "RasterGraphics", "VectorGraphics", "2DGraphics", "3DGraphics", "Scanning"} & categories or (
            "Graphics" in categories and "Viewer" in categories):
        folders.append("Pictures"); reason = reason or "pictures"
    if {"Office", "WordProcessor", "Spreadsheet", "Presentation", "Publishing"} & categories:
        folders.append("Documents"); reason = reason or "office"
    if "P2P" in categories or "WebBrowser" in categories:
        folders.append("Downloads"); reason = reason or ("downloads" if "P2P" in categories else "browser")
    if desktop_app:
        folders = [*folders, *STANDARD_FOLDERS]
    folders = list(dict.fromkeys(_xdg_folder(folder) for folder in folders))
    if desktop_app:
        return {"level": "all", "folders": folders, "reason": "desktop-app", "suggested": True}
    if folders:
        return {"level": "folders", "folders": folders, "reason": reason or "declared", "suggested": True}
    return {"level": "chooser", "folders": [], "reason": "default", "suggested": True}


def plan(*, categories: Iterable[str] = (), declared: dict[str, object] | None = None, name: str = "",
         devices: dict[str, object] | None = None, uses: Iterable[str] = (),
         desktop_app: bool = False) -> dict[str, object]:
    """The install transaction's permission part: what the sheet shows before Install."""
    files = {**suggest(categories, declared=declared, name=name, desktop_app=desktop_app), "chosen": False}
    uses = list(uses)
    from .app_sound import suggests_microphone
    if "microphone" not in uses and suggests_microphone(categories):
        # Calls, chat, recording, browsers: they record by what they are.
        uses.append("microphone")
    return {"files": files, "uses": [use for use in uses if use in USES],
            "devices": devices or {"name": "", "icon": "", "kinds": [], "count": 0, "requests": [], "default": False},
            "never": True}


# -- the model ---------------------------------------------------------------------

def _now() -> int:
    return int(time.time())


def _token_time(token: str) -> int:
    parts = token.split("@")
    try:
        return int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return 0


def _without(named: list[str], folder: str, home: str) -> list[str]:
    """``named`` without one folder or drive. Where it was given with a whole place (``/run/media``),
    the place's other drives stay, by name."""
    kept = [name for name in named if not drives.within(name, folder)]
    wider = [name for name in kept if drives.within(folder, name)]
    if wider:
        table = drives.mounts()
        points = sorted({mount.point for mount in table if drives.drive_kind(mount.kind)
                         and any(drives.within(mount.point, name) for name in wider) and not drives.closed(mount, table, home)})
        if any(folder != point and drives.within(folder, point) for point in points) or \
                not any(drives.within(point, folder) for point in points):
            raise ValueError(f"{folder!r} is part of {wider[0]!r}, which the application may use")
        kept = [name for name in kept if name not in wider]
        kept += [point for point in points if not drives.within(point, folder) and drives.valid(point)
                 and not any(drives.within(point, name) for name in kept)]
    return kept


class Permissions:
    """Reads and changes grants. ``apply`` makes a change real for a running application."""

    def __init__(self, store=None, *, home: Path | None = None, apply=None) -> None:
        self.store = store if store is not None else MemoryStore()
        self.home = home or Path.home().resolve()
        self.apply = apply  # callable(app) -> None, after a folder or file-level change
        self.choose = None  # callable(app, folder, allowed) -> None, before that, for a Flatpak's own "no"
        self.lock = threading.RLock()

    # one value
    def _get(self, entry: str, app: str, table: str = TABLE) -> list[str]:
        return self.store.lookup(table, entry).get(app, [])

    def _set(self, entry: str, app: str, values: list[str], table: str = TABLE) -> None:
        self.store.set(table, entry, app, values)

    def _history(self, app: str, mark: str, folder: str, by: str) -> None:
        history = self._get("folder-history", app)
        history.append(f"{mark}{folder}@{_now()}@{by}")
        self._set("folder-history", app, history[-64:])

    # reading
    def known(self) -> list[str]:
        apps: set[str] = set()
        for entry in ("files", "folders", "network", "suggested", "devices", "device-requests", "used", "review"):
            apps |= set(self.store.lookup(TABLE, entry))
        return sorted(apps)

    def level(self, app: str) -> str:
        value = self._get("files", app)
        return value[0] if value and value[0] in LEVELS else "chooser"

    def named_folders(self, app: str) -> list[str]:
        """Folders of the home folder by name, and drives or folders on one by path."""
        luma = app.startswith(app_identity.PREFIX)
        # A Flatpak's rows follow its override (flatpak_permissions): any path a person wrote there stays.
        return [folder for folder in self._get("folders", app)
                if _plain(folder) or drives.valid(folder) or not luma and folder.startswith("/")]

    def visible_folders(self) -> list[str]:
        from .permission_views import folders
        return folders(self.home)

    def places(self) -> list[str]:
        return drives.places(str(self.home))

    def _wide_places(self, app: str) -> list[str]:
        """Where an application with all files finds drives. Flatpak's are links' real paths too:
        ``/mnt`` is a link here, and what it names is compared by where it lands."""
        if app.startswith(app_identity.PREFIX):
            return self.places()
        from . import flatpak_places
        return list(dict.fromkeys(os.path.realpath(path) for path in flatpak_places.REMOVABLE if os.path.isdir(path)))

    def granted_folders(self, app: str) -> set[str]:
        level = self.level(app)
        if level == "all":
            return {*self.visible_folders(), *self.places()}
        if level == "folders":
            return set(self.named_folders(app))
        return set()

    def network(self, app: str) -> bool:
        return self._get("network", app) != ["off"]

    def background(self, app: str) -> bool:
        return self._get("background", app, table="background") == ["yes"]

    def autostart(self, app: str) -> bool:
        return self._get("autostart", app) == ["on"]

    def devices(self, app: str) -> list[str]:
        return self._get("devices", app)

    def device_requests(self, app: str) -> list[str]:
        return self._get("device-requests", app)

    def review_pending(self, app: str) -> bool:
        return self._get("review", app) == ["pending"]

    def used(self, app: str) -> dict[str, int]:
        return {token.split("@")[0]: _token_time(token) for token in self._get("used", app)}

    def recent(self, app: str, limit: int = RECENT) -> list[dict[str, object]]:
        """Used recently, refusals included, newest first."""
        rows: list[dict[str, object]] = []
        for what, when in self.used(app).items():
            folder = what in self.visible_folders() or what in XDG_FOLDERS.values()
            rows.append({"what": what, "kind": "folder" if folder else "device", "note": "", "when": when})
        for token in self._get("folder-history", app):
            mark, rest = token[:1], token[1:]
            if mark not in "?!":
                continue
            folder = rest.split("@")[0]
            rows.append({"what": folder, "kind": "folder", "when": _token_time(rest),
                         "note": "refused, offered once" if mark == "?" else "refused, you said Not now"})
        for kind, (table, entry) in PORTAL_DEVICES.items():
            if self._get(entry, app, table=table)[:1] == ["no"]:
                rows.append({"what": kind, "kind": "device", "note": "refused, you said Not now",
                             "when": self.used(app).get(f"asked-{kind}", 0)})
        rows.sort(key=lambda row: int(row["when"]), reverse=True)
        seen: set[tuple[str, str]] = set()
        unique = []
        for row in rows:
            key = (str(row["what"]), str(row["note"]))
            if key not in seen:
                seen.add(key)
                unique.append(row)
        return unique[:limit]

    def device_states(self, app: str) -> list[dict[str, object]]:
        """Devices it asked for or used, with their state."""
        used = self.used(app)
        requested = {token.split(":")[0] for token in self.device_requests(app)}
        granted = {token.split(":")[0] for token in self.devices(app)}
        rows = []
        for kind in DEVICE_KINDS:
            if kind in PORTAL_DEVICES:
                table, entry = PORTAL_DEVICES[kind]
                value = self._get(entry, app, table=table)
                asked, allowed = bool(value) or f"asked-{kind}" in used, portal_allowed(kind, value)
            else:
                asked, allowed = kind in requested, kind in granted
            if not (asked or kind in used):
                continue
            state = "used" if kind in used else ("asked" if asked else "never")
            rows.append({"kind": kind, "granted": allowed, "state": state,
                         "when": used.get(kind) or used.get(f"asked-{kind}", 0)})
        return rows

    def other_devices(self, app: str) -> list[str]:
        shown = {row["kind"] for row in self.device_states(app)}
        return [kind for kind in DEVICE_KINDS if kind not in shown]

    def all_files_apps(self) -> list[str]:
        return sorted(app for app, value in self.store.lookup(TABLE, "files").items() if value[:1] == ["all"])

    def review_apps(self) -> list[str]:
        return sorted(app for app, value in self.store.lookup(TABLE, "review").items() if value == ["pending"])

    def reason(self, app: str) -> str:
        value = self._get("reason", app)
        return value[0] if value else ""

    def summary(self, app: str) -> dict[str, object]:
        suggested = self._get("suggested", app)
        return {"level": self.level(app), "folders": self.named_folders(app),
                "suggested_level": suggested[0] if suggested else "", "network": self.network(app),
                "background": self.background(app), "autostart": self.autostart(app),
                "review_pending": self.review_pending(app), "uses": self._get("uses", app),
                "reason": self.reason(app), "recorded": bool(self._get("files", app)),
                # It can run anything on the host (flatpak-spawn --host, the session bus, units):
                # the "full control" level Depot and Settings disclose (flatpak_guard.full_control).
                "full_control": self._get("full-control", app) == ["yes"]}

    def detail(self, app: str) -> dict[str, object]:
        suggested = self._get("suggested", app)
        return {**self.summary(app), "suggested_folders": suggested[1:],
                "devices": self.device_states(app), "other_devices": self.other_devices(app),
                "device_requests": self.device_requests(app), "granted_devices": self.devices(app),
                "recent": self.recent(app), "history": self._get("folder-history", app)}

    # changing
    def install(self, app: str, chosen: dict[str, object], *, by: str = "install", review: bool = False) -> None:
        """Record what an install chose (or the suggestion, for a command-line install)."""
        with self.lock:
            files = dict(chosen.get("files") or {})  # type: ignore[arg-type]
            level = str(files.get("level") or "chooser")
            folders = [str(folder) for folder in files.get("folders") or [] if _plain(str(folder))]  # type: ignore[union-attr]
            existing = self._get("files", app)
            self._set("suggested", app, [str(files.get("suggested_level") or level), *folders])
            if files.get("reason"):
                # Why it has the level it has, for Settings' "Apps that can use all your files".
                self._set("reason", app, [str(files.get("reason"))])
            if not existing:
                self._set("files", app, [level if level in LEVELS else "chooser"])
                self._set("folders", app, folders)
                for folder in folders:
                    self._history(app, "+", folder, by)
            uses = [use for use in chosen.get("uses") or [] if use in USES]  # type: ignore[union-attr]
            self._set("uses", app, uses)
            # The microphone it asks for is allowed unless the person said no
            # (application-sound.lua reads this row for every format).
            table, entry = PORTAL_DEVICES["microphone"]
            if "microphone" in uses and not self._get(entry, app, table=table):
                self._set(entry, app, ["yes"], table=table)
            devices = dict(chosen.get("devices") or {})  # type: ignore[arg-type]
            requests = list(dict.fromkeys(str(token) for token in devices.get("requests") or []))  # type: ignore[union-attr]
            if requests:
                self._set("device-requests", app, requests)
                if devices.get("granted", devices.get("default", True)):
                    self._set("devices", app, requests)
            if not self._get("network", app):
                self._set("network", app, ["on"])
            # Uses the person blocked on the sheet (valet_access.Access.chosen).
            blocked = {str(use) for use in chosen.get("blocked") or [] if use in USES}  # type: ignore[union-attr]
            if "network" in blocked:
                self._set("network", app, ["off"])
            if "autostart" in blocked:
                self._set("autostart", app, ["off"])
            if "background" in blocked:
                self._set("background", app, ["no"], table="background")
            for kind in sorted(blocked & set(PORTAL_DEVICES)):
                table, entry = PORTAL_DEVICES[kind]
                self._set(entry, app, portal_value(kind, False), table=table)
            if review:
                self._set("review", app, ["pending"])
        self._applied(app)

    def set_level(self, app: str, level: str, *, by: str = "settings") -> None:
        if level not in LEVELS:
            raise ValueError(f"unknown file level {level!r}")
        with self.lock:
            before = self.level(app)
            self._set("files", app, [level])
            if before != level:
                self._history(app, "=", level, by)
        self._applied(app)

    def set_folder(self, app: str, folder: str, allowed: bool, *, by: str = "settings") -> None:
        folder = self._drive(app, folder, allowed) if folder.startswith("/") else folder
        if not _plain(folder) and not drives.valid(folder):
            raise ValueError(f"{folder!r} cannot be given to an application")
        if self.choose is not None and not app.startswith(app_identity.PREFIX):
            self.choose(app, folder, allowed)
        with self.lock:
            level = self.level(app)
            named = self.named_folders(app)
            if allowed:
                if level == "all" and (app.startswith(app_identity.PREFIX) or _plain(folder)
                                       or any(drives.within(folder, place) for place in self._wide_places(app))):
                    return
                if folder not in named:
                    named.append(folder)
                self._set("folders", app, named)
                if level == "chooser":
                    self._set("files", app, ["folders"])
                self._history(app, "+", folder, by)
            else:
                if level == "all":
                    # Everything but this one: the other folders and drives stay.
                    named = [*self.visible_folders(), *self._wide_places(app), *(name for name in named if name.startswith("/"))]
                named = _without(list(dict.fromkeys(named)), folder, str(self.home))
                if level == "all":
                    self._set("files", app, ["folders"])
                self._set("folders", app, named)
                self._history(app, "-", folder, by)
        self._applied(app)

    def _drive(self, app: str, path: str, allowed: bool) -> str:
        """The real path of a drive or a folder on one, or ValueError. Taking one away works
        while the drive is not there."""
        if not allowed and path in self.named_folders(app):
            return path
        real = os.path.realpath(path)
        if app.startswith(app_identity.PREFIX):
            can = drives.allowed(real, str(self.home))
        else:
            from . import flatpak_places
            can = flatpak_places.on_drive(real) and not flatpak_places.closed(real, app) \
                and (not allowed or os.path.isdir(real))
        if not can:
            raise ValueError(f"{path!r} is not a drive that can be given to an application")
        return real

    def refused(self, app: str, folder: str) -> bool:
        """A refusal was seen. True exactly once per application and folder: offer it then."""
        if not app or not _plain(folder):
            return False
        with self.lock:
            if folder in self.granted_folders(app):
                return False
            for token in self._get("folder-history", app):
                if token[:1] in "?!" and token[1:].split("@")[0] == folder:
                    return False
            self._history(app, "?", folder, "refused")
        return True

    def answer_offer(self, app: str, folder: str, allow: bool) -> None:
        if allow:
            self.set_folder(app, folder, True, by="offer")
        else:
            with self.lock:
                self._history(app, "!", folder, "notnow")

    def record_use(self, app: str, what: str) -> None:
        with self.lock:
            used = [token for token in self._get("used", app) if token.split("@")[0] != what]
            used.append(f"{what}@{_now()}")
            self._set("used", app, used[-48:])

    def set_network(self, app: str, allowed: bool) -> None:
        self._set("network", app, ["on" if allowed else "off"])

    def set_background(self, app: str, allowed: bool) -> None:
        self._set("background", app, ["yes" if allowed else "no"], table="background")

    def set_autostart(self, app: str, allowed: bool) -> None:
        self._set("autostart", app, ["on" if allowed else "off"])

    def set_device(self, app: str, kind: str, allowed: bool) -> None:
        if kind in PORTAL_DEVICES:
            table, entry = PORTAL_DEVICES[kind]
            self._set(entry, app, portal_value(kind, allowed), table=table)
            return
        with self.lock:
            requested = [token for token in self.device_requests(app) if token.split(":")[0] == kind] or [kind]
            granted = [token for token in self.devices(app) if token.split(":")[0] != kind]
            if allowed:
                granted.extend(requested)
            self._set("devices", app, granted)

    def set_device_requests(self, app: str, allowed: bool) -> None:
        self._set("devices", app, self.device_requests(app) if allowed else [])

    def finish_review(self, app: str) -> None:
        self.store.delete(TABLE, "review", app)

    def widen_old_default(self) -> list[str]:
        """Desktop applications still on a default Luma gave earlier get today's.

        Until 2026-12 a deb, rpm, AppImage or store tree was recorded with the file
        picker only, or the folder of its kind; then with the usual folders
        (Amendment 2). Today's default is every visible folder and every drive
        (Amendment 3). Only a record that is exactly such a default moves: a level
        or folder picked in Settings, an offer answered, or another choice on the
        install sheet keeps it as it is. Flatpaks keep what they declare.
        """
        widened = []
        with self.lock:
            levels = self.store.lookup(TABLE, "files")
            for app, value in sorted(levels.items()):
                if not app.startswith(app_identity.PREFIX) or not self._old_default(app, value):
                    continue
                files = suggest(desktop_app=True)
                self._set("files", app, [str(files["level"])])
                self._set("folders", app, list(files["folders"]))
                self._set("suggested", app, [str(files["level"]), *files["folders"]])
                self._set("reason", app, [str(files["reason"])])
                widened.append(app)
        for app in widened:
            self._applied(app)
        return widened

    def _old_default(self, app: str, value: list[str]) -> bool:
        suggested, reason = self._get("suggested", app), (self._get("reason", app) or [""])[0]
        given_by = set()
        for token in self._get("folder-history", app):
            if token[:1] in "=-!":
                return False
            if token[:1] == "+":
                given_by.add(token.split("@")[-1])
        if not given_by <= {"install", "default", "earlier"}:
            return False
        if value == ["chooser"]:
            return suggested[:1] in ([], ["chooser"]) and reason in ("", "default")
        if value != ["folders"] or suggested[:1] != ["folders"]:
            return False
        named = set(self._get("folders", app))
        if given_by == {"earlier"}:
            return True  # written when it first started under permissions, never shown to anyone
        if reason in _KIND_FOLDERS and named == {_xdg_folder(_KIND_FOLDERS[reason])}:
            return True
        return reason == "desktop-app" and named >= {_xdg_folder(folder) for folder in STANDARD_FOLDERS}

    def forget(self, app: str) -> None:
        """An application was removed: its rows go with it."""
        for entry in ("files", "folders", "folder-history", "network", "autostart", "devices", "device-requests",
                      "uses", "used", "suggested", "review", "reason", "full-control", "blocked-told"):
            self.store.delete(TABLE, entry, app)
        self.store.delete("background", "background", app)
        for table, entry in PORTAL_DEVICES.values():
            self.store.delete(table, entry, app)

    def _applied(self, app: str) -> None:
        if self.apply is not None:
            try:
                self.apply(app)
            except Exception as error:  # noqa: BLE001 - a running app keeps its view; the grant is stored
                print(f"luma-app-permissions: {app}: {error}", file=sys.stderr)


def _plain(folder: str) -> bool:
    """A top-level folder name that may be given to an application."""
    return bool(folder) and "/" not in folder and not folder.startswith(".") and folder not in {"..", "."}


# -- applications on this device ------------------------------------------------------

def installed_records() -> dict[str, dict[str, object]]:
    """Permission key -> installer record, for every application the installer knows."""
    from .desktop import records_root
    found: dict[str, dict[str, object]] = {}
    root = records_root()
    for path in sorted(root.glob("*.json")) if root.is_dir() else []:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(record, dict):
            continue
        key = str(record.get("flatpak_id")) if record.get("format") == "flatpak" and record.get("flatpak_id") \
            else app_identity.desktop_app_id(path.stem)
        found[key] = {**record, "_id": path.stem}
    return found


_FLATPAKS: dict[str, object] = {"at": 0.0, "apps": {}}


def flatpak_apps() -> dict[str, dict[str, object]]:
    """Every installed Flatpak application, however it was installed (Depot, Flathub, the CLI)."""
    import subprocess
    if time.monotonic() - float(_FLATPAKS["at"]) < 30:  # type: ignore[arg-type]
        return dict(_FLATPAKS["apps"])  # type: ignore[arg-type]
    found: dict[str, dict[str, object]] = {}
    try:
        listed = subprocess.run(["flatpak", "list", "--app", "--columns=application,name,origin,version,installation"],
                                capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        listed = ""
    for line in listed.splitlines():
        parts = (line.split("\t") + ["", "", "", "", ""])[:5]
        if parts[0]:
            found[parts[0]] = {"format": "flatpak", "flatpak_id": parts[0], "name": parts[1] or parts[0],
                               "origin": parts[2], "version": parts[3], "installation": parts[4]}
    _FLATPAKS.update({"at": time.monotonic(), "apps": found})
    return found


def declared_level(app: str) -> str:
    """A Flatpak's own file level from its deployed metadata (no subprocess); "" if not a Flatpak."""
    from . import flatpak_permissions
    declared = flatpak_permissions.deployed_filesystems(app)
    return "" if declared is None else flatpak_permissions.level(declared)[0]


def _well_known(remote: str, installation: str) -> bool:
    """Whether REMOTE is the source its name says. Anybody's file can name a source for this person
    alone "flathub"; the device's own are an administrator's."""
    if installation != "user":
        return True
    from .depot_flatpak import REMOTES
    policy = REMOTES.get({"luma-system": "luma", "depot": "luma", "luma-depot": "luma"}.get(remote, remote))
    if policy is None:
        return remote.casefold() not in {"flathub", "luma", "depot", "built in", "fedora", "debian"}
    import configparser
    config = configparser.ConfigParser(interpolation=None, strict=False)
    home = Path(os.environ.get("FLATPAK_USER_DIR") or
                Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "flatpak")
    try:
        config.read(home / "repo/config", encoding="utf-8")
        section = config[f'remote "{remote}"']
        return section.get("url", "") in policy.urls and section.get("gpg-verify", "true").strip().lower() == "true"
    except (OSError, UnicodeError, KeyError, configparser.Error):
        return False


def origin(record: dict[str, object]) -> tuple[str, str]:
    """(format, where from) for Settings' origin line."""
    kind = str(record.get("format") or "")
    store = dict(record.get("store") or {})  # type: ignore[arg-type]
    userland = str(store.get("userland") or "")
    pretty = userland.replace("-", " ").title().replace("Lts", "LTS") if userland else ""
    if kind == "flatpak":
        remote = str(record.get("origin") or record.get("remote") or "")
        if remote in {"luma", "luma-system"} and str(record.get("flatpak_id") or "").startswith("org.projectluma.") \
                and str(record.get("installation") or "system") == "system":
            return "flatpak", "Built in"
        if remote and not _well_known(remote, str(record.get("installation") or "")):
            return "flatpak", "another source"
        return "flatpak", ("Depot" if remote in {"luma", "depot", "luma-depot"} else
                           "Flathub" if remote == "flathub" else remote or "Flatpak")
    if kind == "deb":
        return "deb", pretty or "Debian"
    if kind == "rpm":
        return "rpm", pretty or "Fedora"
    if kind == "appimage":
        return "appimage", "the developer"
    if kind == "portable":
        return "archive", "the developer"
    return kind or "unknown", ""


def data_folder(app: str, record: dict[str, object] | None) -> Path | None:
    if record and record.get("data_home"):
        return Path(str(record["data_home"]))
    if record and record.get("format") == "flatpak":
        return Path.home() / ".var/app" / str(record.get("flatpak_id") or app)
    if record and record.get("sha256"):
        return Path.home() / ".local/share/luma/installer/data" / str(record["sha256"])
    if not app.startswith(app_identity.PREFIX):
        return Path.home() / ".var/app" / app
    return None


def stray_documents(data: Path | None, limit: int = 50) -> list[str]:
    """Visible files an application left in its own data folder (ADR-052, Permissions 4)."""
    found: list[str] = []
    if data is None or not data.is_dir():
        return found
    for directory, folders, files in os.walk(data):
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(files):
            if not name.startswith(".") and not name.endswith((".lock", ".pid", ".sock")):
                found.append(str(Path(directory, name).relative_to(data)))
                if len(found) >= limit:
                    return found
    return found


def stray_sizes(data: Path | None, documents: list[str]) -> list[int]:
    """Each stray document's size in bytes, in the same order (0 when it cannot be read)."""
    sizes = []
    for relative in documents:
        try:
            sizes.append((data / relative).stat().st_size if data is not None else 0)
        except OSError:
            sizes.append(0)
    return sizes


def move_stray_documents(data: Path | None, name: str, destination: Path | None = None) -> list[str]:
    moved: list[str] = []
    destination = destination or Path.home() / _xdg_folder("Documents") / name
    for relative in stray_documents(data, limit=500):
        assert data is not None
        source = data / relative
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        stem, suffix, number = target.stem, target.suffix, 2
        while target.exists():
            target = target.with_name(f"{stem} ({number}){suffix}")
            number += 1
        shutil.move(str(source), str(target))
        moved.append(str(target))
    return moved


def folder_bytes(path: Path | None) -> int:
    total = 0
    if path is None or not path.exists():
        return total
    for directory, _folders, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(directory, name)).st_blocks * 512
            except OSError:
                continue
    return total


# -- applying a change to what runs -------------------------------------------------

def applier(model: "Permissions"):
    """What a stored change does to a running application, by format."""
    def apply(app: str) -> None:
        from . import flatpak_permissions, permission_views
        records = installed_records()
        record = records.get(app)
        if record is not None and record.get("format") == "flatpak" or (record is None and not app.startswith(app_identity.PREFIX)):
            flatpak_permissions.apply(app, model.level(app), model.named_folders(app))
            return
        from . import sandbox_permissions
        permission_views.apply_running(app, sandbox_permissions.effective_folders(model, app))
    return apply


def follow_drives(model: "Permissions", seen: list | None = None) -> list | None:
    """Bring the running applications in line after a drive came or went.

    The kernel carries mounts below a place into every sandbox by itself. This closes a
    mount of the system's own files that turned up there, lets go of a drive that was
    unmounted from a place of its own, and gives a named drive that came back."""
    from . import permission_views, sandbox_permissions
    now = sorted((mount.point, mount.device, mount.root) for mount in drives.mounts() if drives.drive_kind(mount.kind))
    if now == seen:
        return seen
    guard_flatpaks(seen)
    for app in permission_views.running_apps():
        permission_views.apply_running(app, sandbox_permissions.effective_folders(model, app))
    return now


_home_again: list | None = None


def guard_flatpaks(seen: list | None, runner=subprocess.run) -> bool:
    """Run the Flatpak guard when the disk Luma runs from was mounted a second time, or that mount
    went: a Flatpak given the drives would find its own overrides there. The guard leaves the
    mount out of every later start. One that is running keeps the view it started with."""
    global _home_again
    from . import flatpak_places
    before, _home_again = _home_again, sorted(flatpak_places.home_again())
    if seen is None or before is None or before == _home_again:
        return False
    unit = "luma-flatpak-guard.service"

    def run() -> None:
        try:
            # A run that has begun may have read the mounts before this change: after it, another.
            state = runner(["systemctl", "--user", "show", "-P", "ActiveState", unit], capture_output=True, text=True, timeout=10)
            for _ in range(2 if state.stdout.strip() == "activating" else 1):
                runner(["systemctl", "--user", "start", unit], capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"luma-app-permissions: the Flatpak guard did not run: {error}", file=sys.stderr)

    thread = threading.Thread(target=run, name="flatpak-guard", daemon=True)
    thread.start()
    return True


def watch_drives(model: "Permissions") -> threading.Thread:
    """``follow_drives`` at every change of the mount table (the kernel reports it with POLLPRI)."""
    import select

    def serve() -> None:
        seen = None
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as table:
            poll = select.poll()
            poll.register(table, select.POLLERR | select.POLLPRI)
            while True:
                try:
                    seen = follow_drives(model, seen)
                except Exception as error:  # noqa: BLE001 - the next change is followed again
                    print(f"luma-app-permissions: drives not followed: {error}", file=sys.stderr)
                poll.poll()

    thread = threading.Thread(target=serve, name="drives", daemon=True)
    thread.start()
    return thread


# -- changes a running app takes only at its next start --------------------------------

def flatpak_instances(app: str, runner=subprocess.run) -> frozenset[str]:
    """The running instances of a Flatpak (``flatpak ps``)."""
    try:
        listed = runner(["flatpak", "ps", "--columns=instance,application"], capture_output=True, text=True,
                        timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(line.split("\t")[0] for line in listed.splitlines()
                     if "\t" in line and line.split("\t")[1].strip() == app)


class PendingRestart:
    """A change a running app can only take at its next start (today: a Flatpak's).

    Settings shows "<App> is open" under Files while one waits. It goes when every
    instance that was running at the change has closed (closed or restarted), or when
    the person puts the setting back the way the running app has it.
    """

    def __init__(self, state, running, live) -> None:
        self.state, self.running, self.live = state, running, live
        self.waiting: dict[str, tuple[frozenset, object]] = {}

    def before(self, app: str):
        """The app's state before a change: what its running instances have."""
        if self.live(app):
            return None
        held = self.waiting.get(app)
        return held[1] if held else self.state(app)

    def after(self, app: str, before) -> bool:
        """After a change: whether the app now waits for a restart."""
        if self.live(app) or before is None:
            return False
        instances = self.running(app)
        if not instances or self.state(app) == before:
            self.waiting.pop(app, None)
            return False
        held = self.waiting.get(app)
        self.waiting[app] = (held[0] if held else instances, before)
        return True

    def check(self) -> list[str]:
        """Apps that no longer wait: their instances from the change have all closed."""
        done = []
        for app, (instances, _before) in list(self.waiting.items()):
            if not (self.running(app) & instances):
                del self.waiting[app]
                done.append(app)
        return done

    def waits(self, app: str) -> bool:
        return app in self.waiting


# -- D-Bus ------------------------------------------------------------------------------

BUS_NAME = "org.projectluma.AppPermissions1"
FDO = "org.freedesktop.DBus"
OBJECT_PATH = "/org/projectluma/AppPermissions"
INTERFACE_XML = """
<node>
  <interface name="org.projectluma.AppPermissions1">
    <property name="Apps" type="a{sa{sv}}" access="read"/>
    <property name="AllFilesApps" type="as" access="read"/>
    <property name="ReviewPending" type="as" access="read"/>
    <method name="GetApp"><arg type="s" name="app" direction="in"/><arg type="a{sv}" name="detail" direction="out"/></method>
    <method name="Plan"><arg type="a{sv}" name="package" direction="in"/><arg type="a{sv}" name="plan" direction="out"/></method>
    <method name="SetFileLevel"><arg type="s" name="app" direction="in"/><arg type="s" name="level" direction="in"/></method>
    <method name="SetFolder"><arg type="s" name="app" direction="in"/><arg type="s" name="folder" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="AnswerOffer"><arg type="s" name="app" direction="in"/><arg type="s" name="folder" direction="in"/><arg type="b" name="allow" direction="in"/></method>
    <method name="AnswerBlocked"><arg type="s" name="app" direction="in"/><arg type="s" name="kind" direction="in"/><arg type="b" name="allow" direction="in"/></method>
    <method name="BlockedShown"><arg type="s" name="app" direction="in"/><arg type="s" name="kind" direction="in"/></method>
    <method name="ReportBlocked"><arg type="s" name="app" direction="in"/><arg type="s" name="kind" direction="in"/></method>
    <method name="AppOpened"><arg type="s" name="app" direction="in"/></method>
    <method name="SetNetwork"><arg type="s" name="app" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="SetBackground"><arg type="s" name="app" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="SetAutostart"><arg type="s" name="app" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="SetDevice"><arg type="s" name="app" direction="in"/><arg type="s" name="kind" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="SetDeviceRequests"><arg type="s" name="app" direction="in"/><arg type="b" name="allowed" direction="in"/></method>
    <method name="FinishReview"><arg type="s" name="app" direction="in"/></method>
    <method name="RequestReview"><arg type="s" name="app" direction="in"/></method>
    <method name="RestartApp"><arg type="s" name="app" direction="in"/></method>
    <method name="StrayDocuments"><arg type="s" name="app" direction="in"/><arg type="as" name="files" direction="out"/></method>
    <method name="MoveStrayDocuments"><arg type="s" name="app" direction="in"/><arg type="as" name="moved" direction="out"/></method>
    <method name="RecordUse"><arg type="s" name="app" direction="in"/><arg type="s" name="what" direction="in"/></method>
    <method name="Identify"><arg type="u" name="pid" direction="in"/><arg type="s" name="app" direction="out"/><arg type="s" name="kind" direction="out"/></method>
    <signal name="Changed"><arg type="s" name="app"/></signal>
    <signal name="Refused"><arg type="s" name="app"/><arg type="s" name="folder"/></signal>
    <signal name="Blocked"><arg type="s" name="app"/><arg type="s" name="kind"/></signal>
    <signal name="Used"><arg type="s" name="app"/><arg type="s" name="what"/></signal>
    <signal name="ReviewRequested"><arg type="s" name="app"/><arg type="s" name="name"/></signal>
    <signal name="RestartRequested"><arg type="s" name="app"/></signal>
  </interface>
</node>
"""

# Changes that reach a running Flatpak only at its next start.
_WAITING = {"SetFileLevel", "SetFolder", "AnswerOffer", "AnswerBlocked", "SetNetwork", "SetBackground", "SetAutostart"}
_CHANGES = {"SetFileLevel", "SetFolder", "AnswerOffer", "AnswerBlocked", "SetNetwork", "SetBackground", "SetAutostart",
            "SetDevice",
            "SetDeviceRequests", "FinishReview", "RequestReview", "MoveStrayDocuments", "RecordUse",
            "RestartApp"}


def _variant_dict(values: dict[str, object]):
    from gi.repository import GLib

    def wrap(value):
        if isinstance(value, bool):
            return GLib.Variant("b", value)
        if isinstance(value, int):
            return GLib.Variant("x", value)
        if isinstance(value, str):
            return GLib.Variant("s", value)
        if isinstance(value, dict):
            return GLib.Variant("a{sv}", {str(key): wrap(item) for key, item in value.items()})
        if isinstance(value, (list, tuple)):
            if all(isinstance(item, str) for item in value):
                return GLib.Variant("as", list(value))
            return GLib.Variant("av", [wrap(item) for item in value])
        return GLib.Variant("s", str(value))
    return {str(key): wrap(value) for key, value in values.items()}


def _with_own(app: str, shown: dict[str, object]) -> None:
    """Settings never shows a folder as off that the Flatpak still reads: its package's own count."""
    from . import flatpak_permissions, library_access
    folders = list(shown.get("folders") or [])  # type: ignore[call-overload]
    more = [name for name in (*flatpak_permissions.own_folders(app), *library_access.folders(app)) if name not in folders]
    if more and shown.get("level") != "all":
        shown["level"], shown["folders"] = "folders", [*folders, *more]


class AppPermissionsService:
    """``org.projectluma.AppPermissions1`` on the session bus."""

    def __init__(self, model: Permissions, connection) -> None:
        from gi.repository import Gio
        self.model, self.connection = model, connection
        node = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML)
        self.interface = node.interfaces[0]
        self.registration = connection.register_object(OBJECT_PATH, self.interface, self._call, self._property, None)
        self.pending = PendingRestart(self._state, flatpak_instances, self._live)
        self._pending_watch = 0
        self.blocked = None  # app_blocked.Blocked, once main() started it

    def _live(self, app: str) -> bool:
        """Whether a change reaches the running app at once (everything Luma launches itself)."""
        record = installed_records().get(app)
        return not (record is not None and record.get("format") == "flatpak"
                    or record is None and not app.startswith(app_identity.PREFIX))

    def _state(self, app: str):
        from . import flatpak_permissions, library_access
        own = () if app.startswith(app_identity.PREFIX) else \
            (*flatpak_permissions.own_folders(app), *library_access.folders(app))
        return (self.model.level(app), (*self.model.named_folders(app), *own), self.model.network(app),
                self.model.background(app), self.model.autostart(app))

    def _watch_pending(self) -> None:
        """While a change waits, look every few seconds for the app closing."""
        from gi.repository import GLib

        def tick():
            for app in self.pending.check():
                self.changed(app)
            if self.pending.waiting:
                return GLib.SOURCE_CONTINUE
            self._pending_watch = 0
            return GLib.SOURCE_REMOVE
        if self.pending.waiting and not self._pending_watch:
            self._pending_watch = GLib.timeout_add_seconds(3, tick)

    # the UI's view of every application
    def apps(self) -> dict[str, dict[str, object]]:
        records = {**flatpak_apps(), **installed_records()}
        listed: dict[str, dict[str, object]] = {}
        for app in sorted(set(records) | set(self.model.known())):
            record = records.get(app, {})
            kind, source = origin(record) if record else ("flatpak" if not app.startswith(app_identity.PREFIX) else "unknown", "")
            summary = self.model.summary(app)
            if kind == "flatpak" and not summary["recorded"]:
                # Not installed through Luma's sheet: what the bundle itself declares.
                declared = declared_level(app)
                if declared:
                    summary["level"] = declared
                    summary["reason"] = summary["reason"] or "declared"
            if kind == "flatpak":
                _with_own(app, summary)
            listed[app] = {"name": str(record.get("name") or app), "format": kind, "origin": source,
                           "icon": str(record.get("icon") or ""),
                           "application_id": str(record.get("application_id") or record.get("_id") or ""),
                           "installation": str(record.get("installation") or ""), **summary}
        return listed

    def all_files(self) -> list[str]:
        """Every app that can use all your files: recorded so, or a Flatpak that declares it."""
        return sorted(app for app, entry in self.apps().items() if entry.get("level") == "all")

    def detail(self, app: str) -> dict[str, object]:
        record = {**flatpak_apps(), **installed_records()}.get(app, {})
        data = data_folder(app, record)
        kind, source = origin(record) if record else ("", "")
        declared = ""
        if kind == "flatpak":
            from . import flatpak_permissions
            declared = flatpak_permissions.level(flatpak_permissions.declared_filesystems(app))[0]
        strays = stray_documents(data)
        shown = {**self.apps().get(app, {"name": app}), **self.model.detail(app)}
        if kind == "flatpak":
            _with_own(app, shown)
        return {**shown, "format": kind, "origin": source,
                # A Flatpak cannot be narrowed below what its package declares (flatpak_permissions).
                "declared_level": declared,
                "version": str(record.get("version") or ""), "data_folder": str(data or ""),
                "data_bytes": folder_bytes(data), "stray_documents": strays,
                # Settings' Remove sheet names each document with its size.
                "stray_sizes": stray_sizes(data, strays),
                # Settings' "<App> is open" row: a change that waits for the app's next start.
                "pending_restart": self.pending.waits(app)}

    def _property(self, _connection, _sender, _path, _interface, name):
        from gi.repository import GLib
        if name == "Apps":
            return GLib.Variant("a{sa{sv}}", {app: _variant_dict(values) for app, values in self.apps().items()})
        if name == "AllFilesApps":
            return GLib.Variant("as", self.all_files())
        if name == "ReviewPending":
            return GLib.Variant("as", self.model.review_apps())
        return None

    def _caller_trusted(self, sender: str) -> bool:
        """Changes come from the desktop, never from an application's sandbox."""
        from gi.repository import GLib
        try:
            pid = self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                            "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)),
                                            GLib.VariantType.new("(u)"), 0, 5000, None).unpack()[0]
        except GLib.Error:
            return False
        return app_identity.identify(int(pid))[1] == "host"

    def _call(self, _connection, sender, _path, _interface, method, parameters, invocation):
        from gi.repository import GLib
        arguments = parameters.unpack()
        try:
            if method in _CHANGES and not self._caller_trusted(sender):
                invocation.return_dbus_error("org.projectluma.AppPermissions1.Error.NotAllowed",
                                             "Applications cannot change permissions.")
                return
            app = str(arguments[0]) if arguments and isinstance(arguments[0], str) else ""
            result = None
            before = self.pending.before(app) if method in _WAITING else None
            if method == "GetApp":
                result = GLib.Variant("(a{sv})", (_variant_dict(self.detail(app)),))
            elif method == "Plan":
                package = {key: value for key, value in arguments[0].items()}
                result = GLib.Variant("(a{sv})", (_variant_dict(plan(
                    categories=package.get("categories") or [], declared={"filesystems": package.get("filesystems") or []},
                    name=str(package.get("name") or ""), uses=package.get("uses") or [],
                    desktop_app=str(package.get("format") or "") not in {"", "flatpak", "flatpakref"})),))
            elif method == "SetFileLevel":
                from . import library_access
                self._narrowable(app, arguments[1])
                self.model.set_level(app, arguments[1])
                if arguments[1] == "chooser":
                    library_access.close(app)
            elif method == "SetFolder":
                from . import library_access
                if not library_access.choose(app, arguments[1], bool(arguments[2])):
                    self.model.set_folder(app, arguments[1], bool(arguments[2]))
            elif method == "AnswerOffer":
                self.model.answer_offer(app, arguments[1], bool(arguments[2]))
            elif method == "AnswerBlocked":
                self._blocked_for(sender).answer(app, arguments[1], bool(arguments[2]))
                if arguments[2]:
                    self._allow_blocked(app, arguments[1])
            elif method == "BlockedShown":
                self._blocked_for(sender).shown(app, arguments[1])
            elif method == "AppOpened":
                self._blocked_for(sender).opened(app)
            elif method == "ReportBlocked":
                from . import app_blocked
                if arguments[1] not in app_blocked.FROM_PORTAL:
                    raise ValueError(f"the portal does not refuse the {arguments[1]}")
                self._blocked_for(sender, app_blocked.PORTAL_NAME).refused(app, arguments[1])
            elif method == "SetNetwork":
                self.model.set_network(app, bool(arguments[1]))
                self._flatpak_network(app, bool(arguments[1]))
            elif method == "SetBackground":
                self.model.set_background(app, bool(arguments[1]))
            elif method == "SetAutostart":
                self.model.set_autostart(app, bool(arguments[1]))
                autostart(app, bool(arguments[1]))
            elif method == "SetDevice":
                self.model.set_device(app, arguments[1], bool(arguments[2]))
                self._device_access()
            elif method == "SetDeviceRequests":
                self.model.set_device_requests(app, bool(arguments[1]))
                self._device_access()
            elif method == "FinishReview":
                self.model.finish_review(app)
            elif method == "RestartApp":
                # The shell asks the app to quit the normal way (its unsaved-work prompt can
                # appear) and opens it again once it has; nothing here ends it.
                self.emit("RestartRequested", GLib.Variant("(s)", (app,)))
            elif method == "RequestReview":
                self.model.store.set(TABLE, "review", app, ["pending"])
                self.review(app, str(self.apps().get(app, {}).get("name") or app))
            elif method == "StrayDocuments":
                result = GLib.Variant("(as)", (stray_documents(data_folder(app, installed_records().get(app))),))
            elif method == "MoveStrayDocuments":
                record = installed_records().get(app) or {}
                moved = move_stray_documents(data_folder(app, record), str(record.get("name") or app))
                result = GLib.Variant("(as)", (moved,))
            elif method == "RecordUse":
                self.model.record_use(app, arguments[1])
                self.emit("Used", GLib.Variant("(ss)", (app, arguments[1])))
            elif method == "Identify":
                found, kind = app_identity.identify(int(arguments[0]))
                result = GLib.Variant("(ss)", (found, kind))
            if method in _WAITING:
                self.pending.after(app, before)
                self._watch_pending()
            if method in _CHANGES:
                self.changed(app)
            invocation.return_value(result)
        except (ValueError, OSError) as error:
            invocation.return_dbus_error("org.projectluma.AppPermissions1.Error.Failed", str(error))

    def _narrowable(self, app: str, level: str) -> None:
        if app.startswith(app_identity.PREFIX):
            return
        from . import flatpak_permissions
        declared = flatpak_permissions.level(flatpak_permissions.declared_filesystems(app))[0]
        if LEVELS.index(level if level in LEVELS else "chooser") < LEVELS.index(declared):
            raise ValueError(f"{app} needs {declared} to keep its files; it is narrowed by excluding keys and passwords")

    def _device_access(self) -> None:
        device_access(self.model)

    def _flatpak_network(self, app: str, allowed: bool) -> None:
        from . import app_blocked
        if app.startswith(app_identity.PREFIX) or app_blocked.flatpak_declares_network(app) is False:
            return  # Luma's launcher reads the row; a Flatpak that never asked has nothing to switch
        from .errors import InstallerError
        from .valet_permissions import apply_flatpak_choices
        try:
            # The person's own override, wherever the Flatpak is installed and whoever installed it.
            apply_flatpak_choices({"format": "flatpak", "flatpak_id": app, "installation": "user"},
                                  {"network": allowed})
        except InstallerError as error:
            raise ValueError(str(error)) from error

    def _blocked_for(self, sender: str, name: str = "org.gnome.Shell"):
        """``app_blocked.Blocked``, for the one program that may speak to it."""
        from . import app_blocked
        if self.blocked is None or not app_blocked.owns(self.connection, sender, name):
            raise ValueError(f"only {name} may say so")
        return self.blocked

    def _allow_blocked(self, app: str, kind: str) -> None:
        """The person's click on the Shell's card."""
        from gi.repository import GLib
        if kind != "network":
            self.model.set_device(app, kind, True)
            return
        self._flatpak_network(app, True)
        self.model.set_network(app, True)
        # An application has the network, or not, from its start; the card said it restarts.
        self.emit("RestartRequested", GLib.Variant("(s)", (app,)))

    def emit(self, signal: str, parameters) -> None:
        self.connection.emit_signal(None, OBJECT_PATH, BUS_NAME, signal, parameters)

    def changed(self, app: str) -> None:
        from gi.repository import GLib
        self.emit("Changed", GLib.Variant("(s)", (app,)))
        self.connection.emit_signal(None, OBJECT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                    GLib.Variant("(sa{sv}as)", (BUS_NAME, {}, ["Apps", "AllFilesApps", "ReviewPending"])))

    def refused(self, app: str, folder: str) -> None:
        from gi.repository import GLib
        if self.model.refused(app, folder):
            self.emit("Refused", GLib.Variant("(ss)", (app, folder)))
            self.changed(app)

    def review(self, app: str, name: str) -> None:
        from gi.repository import GLib
        self.emit("ReviewRequested", GLib.Variant("(ss)", (app, name)))


def device_access(model: "Permissions", wait: bool = False) -> None:
    """The system's udev rules for every granted device request, through polkit."""
    import subprocess
    tokens = sorted({token for values in model.store.lookup(TABLE, "devices").values() for token in values
                     if token.split(":")[0] not in PORTAL_DEVICES})
    process = subprocess.Popen(["pkexec", "/usr/libexec/luma-installer-system", "device-access", *tokens],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if wait:
        process.wait(timeout=120)


def autostart(app: str, enabled: bool) -> None:
    """Start at sign-in: the application's launcher in ~/.config/autostart, or not."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"
    target = config / f"{app}.desktop"
    if not enabled:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    from .desktop import applications_root
    for root in (applications_root(), Path.home() / ".local/share/flatpak/exports/share/applications",
                 Path("/var/lib/flatpak/exports/share/applications")):
        source = root / f"{app}.desktop"
        if source.is_file():
            config.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8") + "\nX-Luma-Autostart=true\n", encoding="utf-8")
            return


# -- refusals from the system watch -----------------------------------------------------

def refusal_socket() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "luma-permissions" / "refusals.sock"


def listen_for_refusals(service: AppPermissionsService) -> threading.Thread:
    """Refusals arrive from ``luma-refusal-watch`` (root) on a socket only it may write to."""
    from gi.repository import GLib
    path = refusal_socket()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    os.chmod(path, 0o600)
    server.listen(16)

    def serve() -> None:
        while True:
            connection, _ = server.accept()
            with connection:
                try:
                    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    _pid, uid, _gid = __import__("struct").unpack("3i", credentials)
                    if uid != 0:
                        continue
                    data = b""
                    connection.settimeout(2)
                    while chunk := connection.recv(4096):
                        data += chunk
                        if len(data) > 65536:
                            break
                except OSError:
                    continue
            for line in data.decode("utf-8", "replace").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                app = app_identity.resolve(str(event.get("level") or ""), None) if event.get("level") else ""
                folder = str(event.get("folder") or "")
                if app and folder:
                    GLib.idle_add(lambda a=app, f=folder: service.refused(a, f) and False)

    thread = threading.Thread(target=serve, name="refusals", daemon=True)
    thread.start()
    return thread


def main(argv: list[str] | None = None) -> int:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    loop = GLib.MainLoop()
    state: dict[str, object] = {}

    def acquired(connection, _name):
        model = Permissions(PortalStore(connection))
        model.apply = applier(model)
        from . import flatpak_permissions
        model.choose = flatpak_permissions.choose
        service = AppPermissionsService(model, connection)
        state["service"] = service
        try:
            for app in model.widen_old_default():
                service.changed(app)
        except Exception as error:  # noqa: BLE001 - the rows stay as they were; Settings can still change them
            print(f"luma-app-permissions: old default not widened: {error}", file=sys.stderr)
        try:
            listen_for_refusals(service)
        except OSError as error:
            print(f"luma-app-permissions: refusals are not reported: {error}", file=sys.stderr)
        watch_drives(model)
        try:
            from . import app_media_ask
            state["asker"] = app_media_ask.start(model, connection)
        except Exception as error:  # noqa: BLE001 - recordings are then refused, not held for ever
            print(f"luma-app-permissions: recordings are not asked about: {error}", file=sys.stderr)
        try:
            from . import app_blocked
            service.blocked = app_blocked.start(service)
        except Exception as error:  # noqa: BLE001 - an earlier "no" then stays silent, as before
            print(f"luma-app-permissions: earlier answers are not offered again: {error}", file=sys.stderr)
        try:
            from . import native_messaging
            state["broker"] = native_messaging.Broker(model)
            state["broker"].start()
        except Exception as error:  # noqa: BLE001 - the broker is optional to the store
            print(f"luma-app-permissions: native messaging broker: {error}", file=sys.stderr)

    failed = {"code": 0}

    def lost(*_args) -> None:
        # Taken outright or not at all: a holder already there would answer
        # in this service's place.
        print(f"luma-app-permissions: the bus name {BUS_NAME} is held by another process", file=sys.stderr)
        failed["code"] = 1
        loop.quit()

    Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired, None, lost)
    loop.run()
    return failed["code"]


if __name__ == "__main__":
    sys.exit(main())
