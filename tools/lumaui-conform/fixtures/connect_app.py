# SPDX-License-Identifier: Apache-2.0
"""lumaui-conform fixture: Luma Connect's places (scenario connect-app) with synthetic state, no daemon.

The data mirrors the Design Center mockup's (mockups/apps/connect/data.js: fictional devices and counts) as
ConnectSync1.GetState and the Overview interface would answer, so the comparison measures layout, not content.
LUMA_CONFORM_CONNECT_STATE: home | sel | syncing | device | account | paused | question | kept, and plain-paused |
plain-question | plain-kept | plain-account for an account without Connect Sync. Nothing talks to D-Bus or the network.

App data (the service's own made-up scenes, luma_connect_sync/appdata_fake.py, answered as D-Bus would): apps |
apps-synced | apps-empty | apps-error | apps-reading | app | app-chosen | app-delete | app-used | app-changed | app-gone,
with LUMA_CONFORM_CONNECT_APP for the app and LUMA_CONFORM_CONNECT_SCROLL for how far down.

With LUMA_POSTURE=tv (scenario connect-app-tv, mockups/apps/connect/tv.html) the window is this TV ("Living room
TV", as tv.html sets it): home (the remote on Sync now), fold and tv (a device's page, the remote on its island row).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

Gio.DBusProxy.new_for_bus = staticmethod(lambda *a, **k: None)
from luma_continuity import application as A, cloud_sync  # noqa: E402

cloud_sync.CloudSync.status = lambda self, cb: None
cloud_sync.CloudSync.available = property(lambda self: True)
A.ConnectWindow._ov_start = lambda self: setattr(self, "ov_bus", None)

NOW = time.time()
MIN = 60
DEVICES = [
    {"device": "dell", "name": "Dell XPS 14", "class": "computer", "form": "laptop", "cpu": "Intel Core Ultra 7 155H", "arch": "x86_64",
     "model": None, "os": {"name": "Luma", "version": "2026.11.26"}, "this_device": True, "last_seen": NOW - 2 * MIN, "online": True},
    {"device": "surface", "name": "Surface Pro 11", "class": "computer", "form": "tablet", "cpu": "Snapdragon X Elite", "arch": "aarch64",
     "model": None, "os": {"name": "Luma", "version": "2026.11.26"}, "this_device": False, "last_seen": NOW - 48 * MIN, "online": None},
    {"device": "fold", "name": "Pixel 9 Pro Fold", "class": "handheld", "form": "phone", "cpu": "Tensor G4", "arch": "aarch64",
     "model": None, "os": {"name": "Luma", "version": "2026.11.25"}, "this_device": False, "last_seen": NOW - 6 * MIN, "online": True},
    {"device": "tv", "name": "Living room TV", "class": "tv", "form": "tv", "cpu": "Raspberry Pi 5", "arch": "aarch64",
     "model": None, "os": {"name": "Luma", "version": "2026.11.24"}, "this_device": False, "last_seen": NOW - 26 * 60 * MIN, "online": None},
]
TV = os.environ.get("LUMA_POSTURE") == "tv"
if TV:
    # tv.html: this TV is "me" (seen now), the Dell another device seen 2 min ago.
    DEVICES[0].update(this_device=False)
    DEVICES[3].update(this_device=True, last_seen=NOW, online=True)
IDS = [d["device"] for d in DEVICES]


def row(group, cid, name, engine, cells, *, owner=None, count=None, state="ok", enabled=True, problem=None, waiting=None):
    names = {"things": "Your things", "apps": "Apps", "setup": "This device’s setup", "between": "Between devices"}
    return {"id": cid, "group": group, "group_name": names[group], "name": name, "owner_app": owner, "engine": engine,
            "enabled": enabled, "state": state, "last_success_at": NOW - 2 * MIN if state == "ok" else None, "item_count": count,
            "waiting_count": waiting, "problem": problem, "devices": dict(zip(IDS, cells))}


CATEGORIES = [
    row("things", "notes", "Notes", "prairie", ["ok", "ok", "ok", "na"], owner="org.projectluma.Notes", count=318),
    row("things", "photos", "Photos", "prairie", ["ok", "ok", "ok", "ok"], owner="org.projectluma.Photos", count=2140),
    row("things", "contacts", "Contacts", "prairie", ["ok", "ok", "ok", "na"], owner="org.projectluma.Contacts", count=1204),
    row("things", "calendar", "Calendar", "prairie", ["ok", "ok", "ok", "na"], owner="org.projectluma.Calendar"),
    row("things", "tasks", "Tasks", "prairie", ["soon"] * 3 + ["na"], owner="org.projectluma.Tasks", state="soon", enabled=False),
    row("things", "clocks", "Clocks", "prairie", ["ok"] * 4, owner="org.projectluma.Clock", count=5),
    row("things", "books", "Books", "prairie", ["ok", "ok", "ok", "na"], owner="org.projectluma.Leaf", count=42),
    row("things", "music", "Music", "prairie", ["ok"] * 4, owner="org.projectluma.Tide", count=1),
    row("things", "messages", "Messages and calls", "prairie", ["ok", "ok", "ok", "na"], owner="org.projectluma.Messages"),
    row("apps", "apps", "Apps installed", "connect-sync", ["ok"] * 4, count=64),
    row("apps", "app_data", "App data", "connect-sync", ["bad", "bad", "ok", "na"], count=12, state="bad",
        problem={"reason": "conflict", "detail": "VLC changed on two devices", "app": "org.videolan.VLC", "from": "surface",
                 "from_name": "Surface Pro 11"}),
    row("setup", "settings", "System settings", "connect-sync", ["ok"] * 4),
    row("setup", "appearance", "Appearance", "connect-sync", ["ok"] * 4),
    row("setup", "wallpaper", "Wallpaper", "connect-sync", ["ok", "own", "ok", "ok"]),
    row("setup", "keyboard", "Keyboard", "connect-sync", ["ok", "ok", "ok", "na"]),
    {**row("setup", "dock", "Dock", "connect-sync", ["ok", "ok", "na", "na"]), "label": "Use the same dock as your other computers",
     "dock_group": "computer"},
    row("setup", "wifi", "Wi-Fi networks", "connect-sync", ["soon"] * 4, state="soon", enabled=False),
    row("setup", "passwords", "Passwords", "connect-sync", ["soon"] * 3 + ["na"], state="soon", enabled=False),
    row("between", "continue", "Continue", "connect-sync", ["ok"] * 4),
]
STATE = {"state": "attention", "member": True, "last_sync": NOW - 2 * MIN, "recovery": {"saved_at": None}, "enabled": True,
         "attention": {"reason": "conflict", "detail": "VLC changed on two devices", "app": "org.videolan.VLC", "from": "surface"}}
STORAGE = {"used": 1615264047, "quota": 10737418240, "measured": True,
           "kinds": [{"kind": "things", "bytes": 920 * 2 ** 20}, {"kind": "app_data", "bytes": 520 * 2 ** 20},
                     {"kind": "settings", "bytes": 180 * 2 ** 20}]}
CLOUD = {"signed_in": True, "reachable": True, "account": {"name": "Nick"}, "device": {"id": "tv" if TV else "dell"}, "devices": [],
         "profile": {"name": "Nick", "email": "nick@example.com", "email_verified": True, "email_verified_by": "Google",
                     "sign_in": {"method": "google", "name": "Google"}},
         "services": []}


def paused(window, phone: bool) -> None:
    """Notes, contacts and calendars whose account can't be told (connect_view.held_rows)."""
    names = {"dell": "Laptop", "surface": "Tablet", "fold": "Phone", "tv": "Living room TV"}
    order = ["fold", "dell", "surface", "tv"] if phone else IDS
    here = order[0]
    devices = [{**d, "name": names[d["device"]], "this_device": d["device"] == here}
               for d in sorted(DEVICES, key=lambda d: order.index(d["device"]))]
    rows = [{**r, "state": "ok", "problem": None, "devices": {**r["devices"], "dell": "ok", "surface": "ok"}}
            if r["id"] == "app_data" else r for r in CATEGORIES]
    held = os.environ.get("LUMA_CONFORM_CONNECT_HELD", "notes contacts calendar").split()
    window.cloud = {**CLOUD, "account": {"name": "Alex"}, "profile": {**CLOUD["profile"], "name": "Alex", "email": "alex@example.com"},
                    "library_question": {"account": "0" * 64, "device": "fixture"},
                    "services": [{"id": i, "name": i.title(), "enabled": True, "answers": True,
                                  **({"answer": "keep"} if os.environ.get("LUMA_CONFORM_CONNECT_STATE", "").endswith("kept") else {}), "held_reason": os.environ.get("LUMA_CONFORM_CONNECT_REASON", "owner-unknown"),
                                  "local_count": int(os.environ.get("LUMA_CONFORM_CONNECT_COUNT", "12"))} for i in held]}
    window.ov = {**window.ov, "devices": devices, "categories": rows,
                 "state": {"state": "idle", "member": True, "last_sync": NOW - 2 * MIN, "recovery": {"saved_at": NOW}, "enabled": True}}


def plain(window) -> None:
    """The same for an account without Connect Sync: no Overview, every service has its line on the Syncing page."""
    names = {"notes": "Notes", "contacts": "Contacts", "calendar": "Calendar", "photos": "Photos", "world-clocks": "Clocks",
             "weather-places": "Weather", "leaf-books": "Books", "tide-sources": "Music", "messages": "Messages", "calls": "Call history"}
    held = {item["id"]: {**item, "name": names[item["id"]]} for item in window.cloud["services"]}
    window.ov = None
    window.cloud = {**window.cloud, "devices": [{"id": "dell", "name": "Laptop"}, {"id": "fold", "name": "Phone"}], "services": [
        held.get(i) or {"id": i, "name": name, "enabled": True, "last_success_at": NOW - 2 * MIN, "item_count": 5} for i, name in names.items()]}


class Bus:
    """org.projectluma.ConnectSync1.AppData on a session bus that isn't there."""
    ANSWERS = {"ListApps": "overview", "Versions": "versions", "Devices": "devices"}
    ACTS = {"UseVersion": "use_version", "DeleteVersion": "delete_version", "SeenNotice": "seen", "RemoveDevice": "remove_device"}

    def __init__(self, scene: str) -> None:
        sys.path.insert(0, str(Path(A.__file__).resolve().parents[2] / "luma-connect-sync"))
        import types
        package = types.ModuleType("luma_connect_sync")     # only the scenes: not the service's imports
        package.__path__ = [sys.path[0] + "/luma_connect_sync"]
        account = types.ModuleType("luma_connect_sync.account")
        account.SyncStateError = type("SyncStateError", (Exception,), {})
        sys.modules.update({"luma_connect_sync": package, "luma_connect_sync.account": account})
        from luma_connect_sync.appdata_fake import FakeAppData
        self.scene, self.data = scene, FakeAppData(scene if scene in ("synced", "empty") else "full", int(NOW))

    def signal_subscribe(self, *_args) -> int:
        return 0

    def call(self, _name, _path, interface, method, values, _reply, _flags, _timeout, _cancel, got, *data) -> None:
        arguments = values.unpack() if values else ()

        class Answer:
            def call_finish(_self, _result):
                if self.scene == "error" or not interface.endswith("AppData"):
                    raise GLib.Error("GDBus.Error:org.projectluma.ConnectSync1.Error.Failed: no answer")
                if method in self.ACTS:
                    getattr(self.data, self.ACTS[method])(*arguments)
                    return None
                import json
                if arguments and not any(r["app"] == arguments[0] for r in self.data.state["apps"]):
                    raise GLib.Error("GDBus.Error:org.projectluma.ConnectSync1.Error.UnknownApp: gone")
                return GLib.Variant("(s)", (json.dumps(getattr(self.data, self.ANSWERS[method])(*arguments)),))
        if self.scene != "reading":
            GLib.idle_add(lambda: got(Answer(), None, *data) and False)


def app_data(window, which: str) -> None:
    place, _dash, state = which.partition("-")
    app = os.environ.get("LUMA_CONFORM_CONNECT_APP", "com.openlator.OpenLator")
    window.ov_bus = Bus(state)
    window._ov_refresh = lambda: None
    window.ov = {**window.ov, "state": {"state": "idle", "member": True, "last_sync": NOW - 2 * MIN, "recovery": {"saved_at": NOW}, "enabled": True},
                 "devices": [{**d, "name": n} for d, n in zip(DEVICES, ("Surface", "Zenbook", "Phone", "Living room TV"))],
                 "categories": [{**r, "state": "ok", "problem": None, "devices": {**r["devices"], "dell": "ok", "surface": "ok"}}
                                if r["id"] == "app_data" else r for r in CATEGORIES]}
    window.cloud = {**CLOUD, "account": {"name": "Alex"}, "profile": {**CLOUD["profile"], "name": "Alex", "email": "alex@example.com"}}
    window._ap_start()
    target = {"app": f"app:{app}", "apps": "apps"}.get(place, "home")
    window.ov_go("apps" if TV and place == "app" else target)
    steps = {"chosen": lambda: window._ap_select("v-games-1"), "delete": lambda: window._ap_delete(app, "v-games-2"),
             "used": lambda: window._ap_use(app, "v-games-1"),
             "more": lambda: more(window.content_bin).emit("clicked")}

    def more(widget):
        """The last version's ⋯."""
        if widget.has_css_class("luma-icon-button"):
            return widget
        child, found = widget.get_first_child(), None
        while child is not None:
            found = more(child) or found
            child = child.get_next_sibling()
        return found

    def changed() -> None:          # the service says Changed while the page is open and scrolled
        rows = window.ov_bus.data.state["apps"]
        rows[0].update(status="syncing", notice=None)
        rows.insert(0, {**rows[1], "app": "org.example.Boards", "name": "Boards"})
        rows.pop(4)
        window._ap_soon()

    def later() -> bool:
        if state == "changed":
            changed()
        elif state == "gone":
            window.ov_bus.data.state["apps"] = [r for r in window.ov_bus.data.state["apps"] if r["app"] != app]
            window._ap_soon()
        elif state in steps:
            steps[state]()
        return False

    def scroll() -> bool:
        adjustment = window.content_bin.get_child().get_vadjustment()
        adjustment.set_value(float(os.environ.get("LUMA_CONFORM_CONNECT_SCROLL", "0")))
        return False
    GLib.timeout_add(300, scroll)
    if TV and place == "app":       # as with a remote: the list, then OK on the app, once the TV frame stands
        GLib.timeout_add(900, lambda: window.ov_go(target) and False)
    GLib.timeout_add(1500 if TV else 500, later)


def build(app: Adw.Application) -> None:
    A.install_appkit()
    A.install_style()
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    theme.add_search_path(str(Path(A.__file__).resolve().parents[1] / "data" / "icons"))
    if os.environ.get("LUMA_CONFORM_CONNECT_ICONS"):     # an icon theme's folder, as the apps of the list have installed
        theme.add_search_path(os.environ["LUMA_CONFORM_CONNECT_ICONS"])
    which = os.environ.get("LUMA_CONFORM_CONNECT_STATE", "home")
    window = A.ConnectWindow(app)
    window.set_default_size(*((1920, 1080) if TV else (1180, 820)))
    window.state = {"account_status": "signed_out", "enabled": True,
                    "companion_devices": [{"fingerprint": "fold", "name": "Pixel 9 Pro Fold", "reachable": True}],
                    "sync": {"items": [{"id": "clipboard", "label": "Clipboard", "enabled": True, "available": True}]}}
    window.cloud = CLOUD
    window.ov = {"state": STATE, "devices": DEVICES, "categories": CATEGORIES, "storage": STORAGE, "progress": {"items": []}}
    if which.startswith(("paused", "question", "kept", "plain-")):
        paused(window, A.AppContext.from_environment().device_class == "handheld")
    if which.startswith("plain-"):
        plain(window)
        which = which.removeprefix("plain-")
    if which.startswith("app"):
        window._update()
        app_data(window, which)
        window.present()
        return
    window._update()
    if window.ov is None:
        window.select_panel("account" if which == "account" else "sync")
    elif TV and which in ("fold", "tv"):
        # ?place=dev:<id>: that device's page, the remote on its row in the island.
        window.ov_go(f"dev:{which}")
        GLib.timeout_add(400, lambda: (window.set_focus_visible(True), window.rows[f"dev:{which}"].grab_focus(), False)[2])
    elif which == "device":
        window.ov_go("dev:surface")
    elif which == "account":
        window.ov_go("account")
    else:
        window.ov_go("home")
    if which == "question":
        GLib.idle_add(lambda: window._ask_paused() and False)
    if which == "sel":
        window.ov_select("wallpaper")
    if which == "syncing":
        window.syncing_now = True
        window.page_key = None
        window._render_page()
    window.present()


def main() -> int:
    app = Adw.Application(application_id="org.projectluma.Connect", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", build)
    return app.run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
