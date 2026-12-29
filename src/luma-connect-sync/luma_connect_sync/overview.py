# SPDX-License-Identifier: Apache-2.0
"""The account at a glance, for the Luma Connect app (org.projectluma.ConnectSync1.Overview, read-only).

Two engines sync an account: luma-connect-syncd (apps, app data, settings, Continue) and Prairie's luma-connect-sync
(calendar, notes, contacts, photos, clocks, weather, books, music sources, messages, calls). This module joins them
into one device list, one category list with one mark per device, storage by kind and sync progress. It never writes
to the Hub; the only record it depends on is each device's own profile (profile.py).

Marks, per device and category: ok | wait | bad | own (that device keeps its own) | paused | soon (not syncing yet) |
na (doesn't apply to that kind of device) | new (on, not synced yet) | null (that device hasn't said).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import device_data, profile, settings_sync
from .files import FILE_ZONES
from .keystore import KeystoreError

PRAIRIE_TTL = 60
STORAGE_TTL = 300

# The order the app shows them in, and who owns each (owning-app parity). engine: connect-sync | prairie | none.
# services: the Prairie service ids one row covers.
CATEGORIES = (
    ("things", "notes", "Notes", "org.projectluma.Notes", "prairie", ("notes",)),
    ("things", "photos", "Photos", "org.projectluma.Photos", "prairie", ("photos",)),
    ("things", "contacts", "Contacts", "org.projectluma.Contacts", "prairie", ("contacts",)),
    ("things", "calendar", "Calendar", "org.projectluma.Calendar", "prairie", ("calendar",)),
    ("things", "tasks", "Tasks", "org.projectluma.Tasks", "prairie", ("tasks",)),
    ("things", "clocks", "Clocks", "org.projectluma.Clock", "prairie", ("world-clocks",)),
    ("things", "weather", "Weather", "org.projectluma.Weather", "prairie", ("weather-places",)),
    ("things", "books", "Books", "org.projectluma.Leaf", "prairie", ("leaf-books",)),
    ("things", "music", "Music", "org.projectluma.Tide", "prairie", ("tide-sources",)),
    ("things", "messages", "Messages and calls", "org.projectluma.Messages", "prairie", ("messages", "calls")),
    ("apps", "apps", "Apps follow me", "org.projectluma.Depot", "connect-sync", ()),
    ("apps", "app_data", "App data", "", "connect-sync", ()),
    ("setup", "settings", "System settings", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "appearance", "Appearance", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "wallpaper", "Wallpaper", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "keyboard", "Keyboard", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "dock", "Dock", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "wifi", "Wi-Fi networks", "org.gnome.Settings", "connect-sync", ()),
    ("setup", "passwords", "Passwords", "", "connect-sync", ()),
    ("between", "continue", "Continue", "", "connect-sync", ()),
)
GROUPS = {"things": "Your things", "apps": "Apps", "setup": "This device’s setup", "between": "Between devices"}

# What a TV never carries (ADR-054 §3: secrets never reach a TV; no keyboard or personal stores on a shared screen).
NOT_ON_TV = {"notes", "contacts", "calendar", "books", "messages", "keyboard", "passwords", "app_data"}


def _prairie_mark(row: dict | None) -> str | None:
    if row is None:
        return None
    if not row.get("enabled", True):
        return "own"
    if row.get("status") not in (None, "available"):
        return "bad"
    return "ok" if row.get("last_success_at") else "new"


def _switches() -> int:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    try:
        return (data / "luma/connect/services.json").stat().st_mtime_ns
    except OSError:
        return 0


class Overview:
    def __init__(self, sync, prairie=None) -> None:
        self.sync = sync
        self._prairie = prairie            # tests pass a callable returning the status dict
        self._prairie_cache: tuple[float, dict] = (0.0, {})
        self._prairie_switches = 0              # services.json when that was asked: an app's line goes as its switch is on
        self._storage_cache: tuple[float, dict] = (0.0, {})
        self._lock = threading.Lock()

    # ------------------------------------------------------------ sources
    def prairie(self) -> dict:
        """`luma-connect-sync status --json`, at most once a minute and after a switch; {} when Prairie sync isn't here or
        fails."""
        with self._lock:
            (at, value), switches = self._prairie_cache, _switches()
            if time.monotonic() - at < PRAIRIE_TTL and at and switches == self._prairie_switches:
                return value
            self._prairie_switches = switches
            value = {}
            try:
                if self._prairie is not None:
                    value = self._prairie()
                elif shutil.which("luma-connect-sync"):
                    done = subprocess.run(["luma-connect-sync", "status", "--json"], capture_output=True, text=True, timeout=20)
                    value = json.loads(done.stdout) if done.returncode == 0 else {}
            except (OSError, ValueError, subprocess.SubprocessError):
                value = {}
            self._prairie_cache = (time.monotonic(), value if isinstance(value, dict) else {})
            return self._prairie_cache[1]

    def _profiles(self) -> dict[str, dict]:
        if not self.sync.account.activated() or self.sync.account.waiting_join():
            return {}                           # nothing readable before this device is in
        try:
            self.sync.account.bundle_to_show()
            return profile.read_all(self.sync)
        except KeystoreError:
            return {}                           # GetState says it

    def _held(self, kind: str) -> dict | None:
        """Why a data type doesn't sync because of whose it is, as a category's problem. Being checked passes by itself, and
        what the person keeps here is none."""
        owners = getattr(self.sync, "owners", None)
        reason = owners.reason(kind) if owners is not None and not owners.kept(kind) else ""
        return {"reason": reason, "detail": owners.held(kind)} if reason and (reason != device_data.CHECKING or owners.problem) else None

    # ------------------------------------------------------------ devices
    def devices(self) -> list[dict]:
        """Every member device, each with what it says about itself and its marks.
        [{device, name, class, form, vendor, model, cpu, arch, os: {name, version, build}, this_device, state,
          last_seen, online: true|false|null, profile_at, categories: {id: mark}}]"""
        members = self.sync.devices()
        profiles = self._profiles()
        prairie = {row.get("id"): row for row in self.prairie().get("devices", []) if not row.get("revoked")}
        cats = self.categories(members=members, profiles=profiles, prairie_devices=prairie)
        out = []
        for member in members:
            device = member["device"]
            mine = profiles.get(device, {})
            here = profile.local(self.sync.device_class) if member["this_device"] else {}
            facts = {**mine, **here}
            connection = (prairie.get(device) or {}).get("connection")
            out.append({"device": device, "name": member["name"], "class": member["class"],
                        "form": facts.get("form"), "vendor": facts.get("vendor") or None, "model": facts.get("model") or None,
                        "cpu": facts.get("cpu") or None, "arch": facts.get("arch") or None, "os": facts.get("os") or None,
                        "this_device": member["this_device"], "state": member["state"], "last_seen": member["last_sync"],
                        "online": True if member["this_device"] or connection == "connected" else False if connection else None,
                        "profile_at": mine.get("at"),
                        "apps_follow": self.sync.settings().get("apps_follow", "on") if member["this_device"] else mine.get("apps_follow"),
                        "categories": {c["id"]: c["devices"].get(device) for c in cats}})
        return out

    # ------------------------------------------------------------ categories
    def categories(self, *, members=None, profiles=None, prairie_devices=None) -> list[dict]:
        """One list across both engines, in the app's order.
        [{id, group, group_name, name, owner_app, engine, enabled, state, last_success_at, item_count, waiting_count,
          problem, devices: {device: mark}}]; enabled and state are this device's."""
        members = self.sync.devices() if members is None else members
        profiles = self._profiles() if profiles is None else profiles
        status = self.prairie()
        if prairie_devices is None:
            prairie_devices = {row.get("id"): row for row in status.get("devices", []) if not row.get("revoked")}
        here_services = {s["id"]: s for s in status.get("services", [])}
        local_marks = profile.category_states(self.sync)
        settings = self.sync.settings()
        last = self.sync.local.get("last", {})
        app_infos = {app: self.sync.appdata.info(app) for app in profile._local_apps(self.sync)}
        attention = self.sync.state().get("attention") if self.sync.account.activated() else None
        forms = {m["device"]: (profiles.get(m["device"], {}).get("form") or ("tv" if m["class"] == "tv" else None)) for m in members}
        if self.sync.hub.device in forms:
            forms[self.sync.hub.device] = profile.form()
        out = []
        for group, cid, name, owner, engine, services in CATEGORIES:
            row = {"id": cid, "group": group, "group_name": GROUPS[group], "name": name, "owner_app": owner or None, "engine": engine,
                   "enabled": False, "state": "soon", "last_success_at": None, "item_count": None, "waiting_count": None,
                   "problem": None, "devices": {}}
            if engine == "prairie":
                parts = [here_services[s] for s in services if s in here_services]
                if parts:
                    row["enabled"] = any(p.get("enabled") for p in parts)
                    successes = [p["last_success_at"] for p in parts if p.get("last_success_at")]
                    row["last_success_at"] = max(successes) if successes else None
                    counts = [p["item_count"] for p in parts if isinstance(p.get("item_count"), int)]
                    row["item_count"] = sum(counts) if counts else None
                    row["state"] = "ok" if row["enabled"] and row["last_success_at"] else "new" if row["enabled"] else "own"
                for m in members:
                    reports = {s.get("id"): s for s in (prairie_devices.get(m["device"]) or {}).get("services", [])}
                    marks = [_prairie_mark(reports.get(s)) for s in services]
                    known = [mark for mark in marks if mark]
                    row["devices"][m["device"]] = None if not known else "ok" if "ok" in known else known[0]
            elif engine == "connect-sync":
                if cid == "continue":
                    row["enabled"] = bool(settings["enabled"])
                    row["problem"] = self._held("continue") if settings["enabled"] else None
                    owners = getattr(self.sync, "owners", None)
                    row["state"] = "own" if not settings["enabled"] else "held" if owners is not None and owners.reason("continue") else "ok"
                    for m in members:
                        row["devices"][m["device"]] = row["state"] if m["this_device"] else None
                else:
                    row["enabled"] = bool(settings["categories"].get(cid)) and settings["enabled"]
                    row["state"] = local_marks.get(cid, "soon")
                    for m in members:
                        theirs = local_marks if m["this_device"] else (profiles.get(m["device"]) or {}).get("categories", {})
                        row["devices"][m["device"]] = theirs.get(cid)
                    if cid == "dock":
                        # Each kind of device has a dock of its own: only this one's group shares it.
                        dock = self.sync.dock(fresh=False)
                        row["label"], row["dock_group"] = dock["label"], dock["group"]
                        same = {d["device"] for d in dock["devices"]}
                        for m in members:
                            if not m["this_device"] and m["device"] not in same:
                                row["devices"][m["device"]] = "na"
                    if cid == "apps" and row["state"] != "soon":
                        installs = self.sync._kv_prefix("install:").values()
                        row["item_count"] = sum(1 for e in installs if e.get("state") == "ready")
                        row["waiting_count"] = sum(1 for e in installs if e.get("state") in {"installing", "restoring", "waiting"})
                        row["last_success_at"] = last.get("last_sync")
                    if cid == "apps":
                        # Apps follow me (on | ask | off) and the apps waiting in Depot for one tap (GetOffers' offered rows).
                        row["follow"] = settings.get("apps_follow", "on")
                        row["offered_count"] = sum(1 for e in self.sync._kv_prefix("install:").values() if e.get("state") == "offered")
                    elif cid == "app_data" and row["state"] != "soon":
                        row["item_count"] = sum(1 for i in app_infos.values() if i.get("last_synced"))
                        row["waiting_count"] = sum(1 for i in app_infos.values() if i.get("state") in {"waiting", "waiting_update", "restoring"})
                        synced = [i["last_synced"] for i in app_infos.values() if i.get("last_synced")]
                        row["last_success_at"] = max(synced) if synced else None
                        if attention and attention.get("reason") == "conflict":
                            row["problem"] = {"reason": "conflict", "detail": attention.get("detail"), "app": attention.get("app"),
                                              "from": attention.get("from"),
                                              "from_name": next((m["name"] for m in members if m["device"] == attention.get("from")), None)}
                    elif cid in settings_sync.CATEGORIES and row["state"] != "soon":
                        row["last_success_at"] = (self.sync.local.get("settings_last") or {}).get("at")
                    elif cid in {"wifi", "passwords"} and row["state"] != "soon":
                        row["last_success_at"] = (self.sync.local.get(f"{cid}_last") or {}).get("at")
                    if row["state"] == "held":
                        row["problem"] = self._held(cid if cid in device_data.TYPES else "settings")
                    elif cid == "app_data" and row["state"] not in {"soon", "own", "paused"} and not row["problem"] \
                            and getattr(self.sync, "owners", None) is not None \
                            and self.sync.owners.rows().get("sign_ins", {"local_count": 0}).get("local_count") != 0:
                        row["problem"] = self._held("sign_ins")         # they have no category of their own
            if engine == "prairie" and not any(s in here_services for s in services):
                row["state"], row["devices"] = "soon", {m["device"]: "soon" for m in members}   # this Prairie doesn't sync it yet
            for m in members:
                if cid in NOT_ON_TV and forms.get(m["device"]) == "tv":
                    row["devices"][m["device"]] = "na"
                elif engine == "none":
                    row["devices"][m["device"]] = "soon"
            out.append(row)
        return out

    # ------------------------------------------------------------ storage
    def _labels(self) -> dict[str, str]:
        """Zone id -> kind for every zone label this device can name."""
        from . import appdata
        kinds: dict[str, str] = {}

        def add(label: str, kind: str) -> None:
            try:
                kinds[self.sync.engine.zone_id(label)] = kind
            except Exception:   # noqa: BLE001 - no key bundle yet
                pass
        add("apps", "apps")
        add("continue", "continue")
        add(profile.ZONE, "devices")
        for category in settings_sync.CATEGORIES:
            for suffix in (*settings_sync.CLASSES, "shared"):
                add(f"settings-{category}-{suffix}", "settings")
        for target in appdata.targets(self.sync.hub.device).values():
            add(target.zone, "app_data")
        return kinds

    def storage(self) -> dict:
        """{used, quota, kinds: [{kind, bytes}], measured: bool}. Kinds: app_data, app_sync (apps' own synced data,
        ADR-057), apps, settings, continue, devices, and things (everything the Hub holds outside these zones: Prairie's
        photos, notes, contacts…). measured is false when the Hub doesn't report bytes per zone. photos: bytes of the
        encrypted photos, which have room of their own and are in none of the others."""
        with self._lock:
            at, value = self._storage_cache
            if at and time.monotonic() - at < STORAGE_TTL:
                return value
        state = self.sync.state()
        used, quota = state["storage"]["used"], state["storage"]["quota"]
        result = {"used": used, "quota": quota, "kinds": [], "measured": False}
        if self.sync.account.activated():
            zones = self.sync.engine.refresh_zones()
            if zones and all(isinstance(z.get("bytes"), int) for z in zones.values()) and any(z.get("bytes") for z in zones.values()):
                labels = self._labels()
                sums: dict[str, int] = {}
                apart = {self.sync.engine.zone_id(label) for label in FILE_ZONES}
                result["photos"] = sum(int(info["bytes"]) for zone, info in zones.items() if zone in apart)
                for zone, info in zones.items():
                    if zone in apart:
                        continue
                    kind = labels.get(zone) or ("app_sync" if info.get("owner") else "app_data")
                    sums[kind] = sums.get(kind, 0) + int(info["bytes"])
                sums["things"] = max(0, used - sum(sums.values()))
                result["kinds"] = [{"kind": k, "bytes": b} for k, b in sorted(sums.items(), key=lambda kv: -kv[1]) if b]
                result["measured"] = True
        with self._lock:                    # not measured (Sync has only just been turned on, say): asked again soon
            self._storage_cache = (time.monotonic() - (0 if result["measured"] else STORAGE_TTL - 15), result)
        return result

    # ------------------------------------------------------------ progress
    def progress(self) -> dict:
        """What a sync is doing now: {state, since, items: [{app, name, state, progress, bytes}], bytes_total, bytes_done}.
        Read again on StateChanged and RestoreChanged; nothing here asks the Hub."""
        last = self.sync.local.get("last", {})
        items = []
        for row in self.sync.restore():
            if row["state"] in {"installing", "restoring"}:
                items.append({"app": row["app"], "name": row["name"], "state": row["state"], "progress": row["progress"], "bytes": row["bytes"]})
        for app, info in ((a, self.sync.appdata.info(a)) for a in profile._local_apps(self.sync)):
            if info.get("state") == "restoring" and not any(i["app"] == app for i in items):
                items.append({"app": app, "name": app, "state": "restoring", "progress": info.get("progress"), "bytes": info.get("total")})
        total = sum(i["bytes"] or 0 for i in items)
        done = sum(int((i["bytes"] or 0) * (i["progress"] or 0)) for i in items)
        return {"state": last.get("state", "new"), "since": last.get("since"), "items": items,
                "bytes_total": total or None, "bytes_done": done if total else None}
