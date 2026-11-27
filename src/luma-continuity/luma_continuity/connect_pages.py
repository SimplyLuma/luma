# SPDX-License-Identifier: Apache-2.0
"""Luma Connect's places (Design Center 531e1b4, mockups/apps/connect): the account, Overview and every device.

Read from org.projectluma.ConnectSync1 (GetState) and its read-only Overview interface; the words come from
connect_overview.py. Switches: Prairie rows through luma-connect-sync (cloud_sync.set_service), the rest through
ConnectSync1.SetCategory. The action bar (LumaUI ActionCenter) holds Sync now and Add a device, and grows into a
selected category's actions: "Keep this computer's own" (a quiet stop, nothing deleted), Open <app>, Done.
Phones paired without an account (Connect1) keep their own place, Phones.
"""
from __future__ import annotations

import json
import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from . import connect_overview as V

SYNC_BUS = "org.projectluma.ConnectSync1"
SYNC_PATH = "/org/projectluma/ConnectSync1"
OVERVIEW = "org.projectluma.ConnectSync1.Overview"
APP_ICONS = {"cast": "luma-connect-cast-symbolic", "cloud-upload": "luma-connect-cloud-upload-symbolic",
             "external-link": "luma-connect-external-symbolic", "bell-ring": "luma-connect-ring-symbolic"}
TOGETHER = (("continue", "Continue", "square-stack"), ("clipboard", "Clipboard", "clipboard"),
            ("camera", "Phone camera", "camera"), ("nearby", "Nearby", "radar"), ("cast", "Cast", "cast"))

STYLE = '''
.cn-page-box { padding-top: 26px; }
.cn-hero { border-radius: 22px; padding: 18px 20px; background: alpha(currentColor, .045); }
.cn-hero-title { font-size: 20px; font-weight: 700; letter-spacing: -0.3px; }
.cn-hero-line { font-size: 13px; }
.cn-st { min-width: 40px; min-height: 40px; border-radius: 13px; background: alpha(currentColor, .07); }
.cn-st.warn image { color: @warning_color; }
.cn-st.spin image { color: @accent_color; }
.cn-quota trough, .cn-mini trough { min-height: 6px; border-radius: 3px; }
.cn-quota progress, .cn-mini progress { min-height: 6px; border-radius: 3px; }
.cn-mini trough, .cn-mini progress { min-height: 3px; }
.cn-quota-line { font-size: 12px; }
.cn-lock { font-size: 12px; }
.cn-h6 { font-size: 13px; font-weight: 600; }
.cn-dev, .cn-tile { padding: 14px; border-radius: 16px; background: alpha(currentColor, .045); }
.cn-dev:hover, .cn-tile:hover { background: alpha(currentColor, .08); }
.cn-dev.me { box-shadow: inset 0 0 0 1.5px @accent_bg_color; }
.cn-dic { min-width: 38px; min-height: 38px; border-radius: 11px; background: alpha(currentColor, .07); margin-bottom: 8px; }
.cn-on { min-width: 10px; min-height: 10px; border-radius: 5px; margin: 0 -2px 6px 0; background: alpha(currentColor, .35); }
.cn-on.on { background: @success_color; }
.cn-dev-name, .cn-tile-name { font-size: 13px; font-weight: 600; }
.cn-dev-line, .cn-tile-line { font-size: 11.5px; }
.cn-c { min-width: 14px; min-height: 14px; }
.cn-c > box { min-width: 8px; min-height: 8px; margin: 3px; border-radius: 4px; }
.cn-c.k-ok > box { background: @success_color; }
.cn-c.k-wait > box { background: @warning_color; }
.cn-c.k-bad > box { background: @error_color; }
.cn-c.k-own > box { box-shadow: inset 0 0 0 1.5px @success_color; }
.cn-c.k-paused > box, .cn-c.k-new > box { box-shadow: inset 0 0 0 1.5px alpha(currentColor, .45); }
.cn-c.k-soon > box { min-height: 2px; margin: 6px 3px; border-radius: 1px; background: alpha(currentColor, .35); }
.cn-cols image { color: alpha(currentColor, .5); }
row.cn-cat.sel { background: alpha(currentColor, .06); box-shadow: inset 0 0 0 1.5px @accent_bg_color; border-radius: 12px; }
row.cn-cat.soon .title, row.cn-cat.soon .cn-app { opacity: .55; }
.cn-t-wait { color: @warning_color; }
.cn-t-bad, .cn-red { color: @error_color; }
.cn-legend { font-size: 12px; }
.cn-k-bad { color: @error_color; }
.cn-k-warn, .cn-k-wait { color: @warning_color; }
.cn-big { min-width: 64px; min-height: 64px; border-radius: 18px; background: alpha(currentColor, .045); }
.cn-dhd-title { font-size: 26px; font-weight: 700; letter-spacing: -0.5px; }
.cn-dhd-line { font-size: 13px; }
.cn-me-chip { font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 9px; background: alpha(currentColor, .08); }
.cn-note { font-size: 12px; }
.cn-store-total { font-size: 22px; font-weight: 700; }
.cn-stack { min-height: 8px; border-radius: 4px; background: alpha(currentColor, .08); }
.cn-stack .s0 { background: @accent_bg_color; } .cn-stack .s1 { background: #a37ee0; } .cn-stack .s2 { background: alpha(currentColor, .45); }
.cn-stack .s3 { background: #4bb4a8; } .cn-stack .s4 { background: #d8a24a; }
.cn-count { min-width: 18px; min-height: 18px; border-radius: 9px; padding: 0 5px; font-size: 11px; font-weight: 650;
            background: @warning_color; color: #1b1404; }
.cn-wide .cn-devs flowboxchild, .cn-mid .cn-devs flowboxchild { padding: 0; }
.cn-phone .cn-dhd-title { font-size: 22px; }
.cn-phone .cn-big { min-width: 52px; min-height: 52px; border-radius: 15px; }
'''


def ic(name: str) -> str:
    return APP_ICONS.get(name, f"lumaui-{name}-symbolic")


def label(text: str, *classes: str, xalign: float = 0, wrap: bool = False, ellipsize: bool = False) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    for name in classes:
        widget.add_css_class(name)
    return widget


def mark(kind: str | None, name: str = "") -> Gtk.Widget:
    box = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
    box.add_css_class("cn-c")
    box.add_css_class(f"k-{kind or 'none'}")
    box.append(Gtk.Box(hexpand=True, vexpand=True))
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}: {V.MARK.get(kind, V.MARK[None])}" if name else V.MARK.get(kind, "")])
    return box


class OverviewMixin:
    """Mixed into ConnectWindow. self.ov is None until ConnectSync1 answers (then the old places stay)."""

    ov: dict | None = None
    ov_place = "home"
    ov_selected: str | None = None
    ov_busy = False

    # ── data ───────────────────────────────────────────────────────────────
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
        if self.ov_bus is None or self.closed:
            return
        self.ov_serial += 1
        serial, answers = self.ov_serial, {}
        calls = (("state", SYNC_BUS, "GetState"), ("devices", OVERVIEW, "GetDevices"), ("categories", OVERVIEW, "GetCategories"),
                 ("storage", OVERVIEW, "GetStorage"), ("progress", OVERVIEW, "GetProgress"))

        def got(connection, result, key):
            try:
                answers[key] = json.loads(connection.call_finish(result).unpack()[0])
            except (GLib.Error, ValueError):
                answers[key] = None
            if len(answers) == len(calls) and serial == self.ov_serial and not self.closed:
                if answers["state"] is None or answers["devices"] is None or answers["categories"] is None:
                    return      # no Connect Sync here (or not signed in): the places Connect had stay
                answers["storage"] = answers["storage"] or {"used": 0, "quota": 0, "kinds": []}
                answers["progress"] = answers["progress"] or {"items": []}
                self.ov = answers
                self._update()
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
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, SYNC_BUS, method, GLib.Variant(signature, values) if signature else None, None,
                         Gio.DBusCallFlags.NONE, 25000, None, finished)

    # ── what is shown ──────────────────────────────────────────────────────
    def _ov_me(self) -> dict:
        return next((d for d in self.ov["devices"] if d.get("this_device")), {"device": "", "name": "This device"})

    def _ov_categories(self) -> list[dict]:
        """The service's list, with Connect1's clipboard (Between devices) before Continue when this device has it."""
        rows = list(self.ov["categories"])
        item = next((i for i in ((self.state or {}).get("sync") or {}).get("items") or [] if i.get("id") == "clipboard"), None)
        if item is not None and item.get("available", True):
            me = self._ov_me()["device"]
            on = bool(item.get("enabled"))
            clip = {"id": "clipboard", "group": "between", "group_name": "Between devices", "name": "Clipboard", "owner_app": None,
                    "engine": "connect1", "enabled": on, "state": "ok" if on else "own", "last_success_at": None,
                    "item_count": None, "waiting_count": None, "problem": None, "devices": {me: "ok" if on else "own"},
                    "line": "On" if on else "Off"}
            at = next((n for n, r in enumerate(rows) if r["id"] == "continue"), len(rows))
            rows.insert(at, clip)
        return rows

    def _ov_issues(self) -> list[dict]:
        return V.issues(self.ov["state"], self.ov["categories"], self.ov["devices"])

    def _ov_mode(self) -> str:
        width = self.get_width() or 1200
        return "phone" if self.compact or width < 640 else "mid" if width < 980 else "wide"

    def ov_panels(self) -> list[tuple]:
        """(key, title, icon, subtitle, trailing) for the sidebar: the account, Overview, every device, Phones."""
        storage = V.storage_line(self.ov["storage"])
        out = [("account", self._account_name(), None, f"{storage['used']} of {storage['quota']}", ""),
               ("home", "Overview", ic("cloud"), "", str(len(self._ov_issues()) or ""))]
        for device in self.ov["devices"]:
            out.append((f"dev:{device['device']}", device["name"], ic(V.icon(device)), "",
                        "This device" if device.get("this_device") else ""))
        out.append(("phones", "Phones", "luma-connect-phone-symbolic", "", ""))
        return out

    # ── pages ──────────────────────────────────────────────────────────────
    def _ov_page_box(self) -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, hexpand=True)
        scroller.add_css_class("luma-connect-page")
        phone = self._ov_mode() == "phone"
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22, margin_top=26, margin_bottom=110,
                      margin_start=14 if phone else 28, margin_end=14 if phone else 28)
        box.add_css_class("cn-page-box")
        scroller.set_child(Adw.Clamp(maximum_size=760, tightening_threshold=600, child=box))
        back = self._back() if self.ov_place != "home" else None
        if back is not None:          # phone: Back sits top left (the places are the drawer)
            back.set_halign(Gtk.Align.START)
            box.append(back)
        return scroller, box

    def _ov_group(self, box: Gtk.Box, title: str | None, *, cols: bool = False) -> Adw.PreferencesGroup:
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if title:
            head = Gtk.Box(spacing=8, margin_start=6, margin_end=6)
            head.append(label(title, "cn-h6", "dim-label"))
            if cols:
                head.append(Gtk.Box(hexpand=True))
                strip = Gtk.Box(spacing=8, margin_end=72 if self._ov_mode() != "phone" else 68)
                strip.add_css_class("cn-cols")
                for device in self.ov["devices"]:
                    image = Gtk.Image(icon_name=ic(V.icon(device)), pixel_size=13, width_request=14, tooltip_text=device["name"])
                    strip.append(image)
                head.append(strip)
            section.append(head)
        group = Adw.PreferencesGroup()
        section.append(group)
        box.append(section)
        group.section = section
        return group

    def _ov_hero(self, box: Gtk.Box) -> None:
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        hero = V.hero(state, self.ov["progress"] if not self.syncing_now else {**self.ov["progress"], "items": [1]},
                      len(self._ov_issues()))
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.add_css_class("cn-hero")
        card.set_name("cn-hero")
        line = Gtk.Box(spacing=14)
        badge = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        badge.add_css_class("cn-st")
        if hero["tone"]:
            badge.add_css_class(hero["tone"])
        badge.append(Adw.Spinner(hexpand=True) if hero["tone"] == "spin" else
                     Gtk.Image(icon_name=ic(hero["icon"]), pixel_size=20, hexpand=True, vexpand=True))
        line.append(badge)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        words.append(label(hero["title"], "cn-hero-title"))
        if hero["line"]:
            words.append(label(hero["line"], "cn-hero-line", "dim-label", wrap=True))
        line.append(words)
        card.append(line)
        if storage["quota"] != "0 MB":
            quota = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            bar = Gtk.ProgressBar(fraction=storage["fraction"])
            bar.add_css_class("cn-quota")
            quota.append(bar)
            text = Gtk.Box(spacing=12)
            text.append(label(f"{storage['used']} of {storage['quota']}", "cn-quota-line", "dim-label"))
            if storage["kinds"] and self._ov_mode() != "phone":
                text.append(label(" · ".join(f"{k} {v}" for k, v, _ in storage["kinds"]), "cn-quota-line", "dim-label",
                                  xalign=1, ellipsize=True))
                text.get_last_child().set_hexpand(True)
            quota.append(text)
            card.append(quota)
        box.append(card)
        count = len(self.ov["devices"])
        lock = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        lock.append(Gtk.Image(icon_name=ic("lock"), pixel_size=12, css_classes=["dim-label"]))
        lock.append(label(f"{count} {'device' if count == 1 else 'devices'} · only they can read what syncs", "cn-lock", "dim-label"))
        box.append(lock)

    def _ov_device_card(self, device: dict) -> Gtk.Widget:
        card = V.card(device)
        button = Gtk.Button(hexpand=True)
        button.add_css_class("cn-dev")
        button.add_css_class("flat")
        if card["me"]:
            button.add_css_class("me")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        icon = Gtk.Overlay(halign=Gtk.Align.START)
        tile = Gtk.Box()
        tile.add_css_class("cn-dic")
        tile.append(Gtk.Image(icon_name=ic(card["icon"]), pixel_size=20, hexpand=True, vexpand=True))
        icon.set_child(tile)
        dot = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.END)
        dot.add_css_class("cn-on")
        if card["online"]:
            dot.add_css_class("on")
        icon.add_overlay(dot)
        inner.append(icon)
        inner.append(label(card["name"], "cn-dev-name", ellipsize=True))
        for text in (card["kind"], card["cpu"]):
            if text:
                inner.append(label(text, "cn-dev-line", "dim-label", ellipsize=True))
        if card["seen"]:
            inner.append(label(card["seen"], "cn-dev-line", ellipsize=True))
        button.set_child(inner)
        button.connect("clicked", lambda *_: self.ov_go(f"dev:{card['device']}"))
        return button

    def _ov_grid(self, widgets: list[Gtk.Widget], per_line: int, name: str) -> Gtk.Widget:
        if self._ov_mode() == "phone" and name == "cn-devices":
            strip = Gtk.Box(spacing=10)
            for widget in widgets:
                widget.set_size_request(148, -1)
                widget.set_hexpand(False)
                strip.append(widget)
            scroller = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, child=strip)
            scroller.set_name(name)
            return scroller
        grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        grid.set_name(name)
        grid.add_css_class(name)
        for index, widget in enumerate(widgets):
            grid.attach(widget, index % per_line, index // per_line, 1, 1)
        for index in range(len(widgets), per_line):
            grid.attach(Gtk.Box(), index, 0, 1, 1)      # cards keep their width with fewer devices than columns
        return grid

    def _ov_category_row(self, row: dict, *, home: bool) -> Adw.ActionRow:
        devices = self.ov["devices"]
        words, tone = (row["line"], "") if "line" in row else V.category_line(row, devices)
        action = Adw.ActionRow(title=row["name"], subtitle=words, use_markup=False, activatable=home)
        action.add_css_class("cn-cat")
        if row["state"] == "soon":
            action.add_css_class("soon")
        if self.ov_selected == row["id"]:
            action.add_css_class("sel")
        if tone:
            action.add_css_class(f"cn-t-{tone}")
        if row.get("owner_app") and row["engine"] == "prairie":
            prefix = self._app_icon(row["owner_app"], ic(V.CATEGORY_ICON.get(row["id"], "cloud")), 30)
            prefix.add_css_class("cn-app")
        else:
            prefix = Gtk.Image(icon_name=ic(V.CATEGORY_ICON.get(row["id"], "cloud")), pixel_size=18)
        action.add_prefix(prefix)
        dots = Gtk.Box(spacing=8 if self._ov_mode() != "phone" else 4, valign=Gtk.Align.CENTER, margin_end=14)
        for device, kind in zip(devices, V.marks(row, devices)):
            dots.append(mark(kind, device["name"]))
        action.add_suffix(dots)
        switch = Gtk.Switch(active=row["enabled"] and row["state"] not in {"own", "soon"}, valign=Gtk.Align.CENTER,
                            sensitive=V.switchable(row) and not self.ov_busy)
        switch.update_property([Gtk.AccessibleProperty.LABEL], [row["name"]])
        switch.connect("notify::active", lambda widget, _p, r=row: self._ov_switch(r, widget.get_active()))
        action.add_suffix(switch)
        if home:
            action.connect("activated", lambda *_r, r=row: self.ov_select(None if self.ov_selected == r["id"] else r["id"]))
        return action

    def ov_home_page(self) -> Gtk.Widget:
        scroller, box = self._ov_page_box()
        self._ov_hero(box)
        mode = self._ov_mode()
        devices = self._ov_group(box, "Devices")
        devices.section.remove(devices)
        devices.section.append(self._ov_grid([self._ov_device_card(d) for d in self.ov["devices"]],
                                             4 if mode == "wide" else 2, "cn-devices"))
        found = self._ov_issues()
        if found:
            group = self._ov_group(box, "Needs a look")
            for issue in found:
                row = Adw.ActionRow(title=issue["title"], subtitle=issue["detail"], use_markup=False)
                image = Gtk.Image(icon_name=ic(issue["icon"]), pixel_size=18)
                image.add_css_class(f"cn-k-{issue['k']}")
                row.add_prefix(image)
                row.add_suffix(self._suffix_button(issue["action"], lambda i=issue: self._ov_do(i["do"])))
                group.add(row)
        groups = V.groups(self._ov_categories())
        for index, (title, rows) in enumerate(groups):
            group = self._ov_group(box, title, cols=True)
            for row in rows:
                group.add(self._ov_category_row(row, home=True))
            if index == len(groups) - 1:
                legend = Gtk.Box(spacing=16, margin_start=6, margin_top=4)
                legend.add_css_class("cn-legend")
                for kind, words in V.LEGEND:
                    item = Gtk.Box(spacing=4)
                    item.append(mark(kind))
                    item.append(label(words, "dim-label"))
                    legend.append(item)
                group.section.append(legend)
        tiles = []
        for key, title, glyph in TOGETHER:
            tile = Gtk.Button(hexpand=True)
            tile.add_css_class("cn-tile")
            tile.add_css_class("flat")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            inner.append(Gtk.Image(icon_name=ic(glyph), pixel_size=20, halign=Gtk.Align.START, margin_bottom=10))
            inner.append(label(title, "cn-tile-name"))
            inner.append(label(self._ov_tile_line(key), "cn-tile-line", "dim-label", ellipsize=True))
            tile.set_child(inner)
            tile.connect("clicked", lambda *_k, k=key: self._ov_together(k))
            tiles.append(tile)
        together = self._ov_group(box, "Use them together")
        together.section.remove(together)
        together.section.append(self._ov_grid(tiles, 5 if mode == "wide" else 3, "cn-together"))
        return scroller

    def ov_device_page(self, device_id: str) -> Gtk.Widget:
        device = next((d for d in self.ov["devices"] if d["device"] == device_id), None)
        if device is None:
            return self.ov_home_page()
        scroller, box = self._ov_page_box()
        head = V.device_header(device)
        header = Gtk.Box(spacing=18)
        big = Gtk.Box(valign=Gtk.Align.CENTER)
        big.add_css_class("cn-big")
        big.append(Gtk.Image(icon_name=ic(head["icon"]), pixel_size=32 if self._ov_mode() != "phone" else 26, hexpand=True, vexpand=True))
        header.append(big)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.CENTER)
        title = Gtk.Box(spacing=10)
        title.append(label(head["name"], "cn-dhd-title", ellipsize=True))
        if head["me"]:
            title.append(label("This device", "cn-me-chip", "dim-label"))
        words.append(title)
        for line in head["lines"]:
            if line:
                words.append(label(line, "cn-dhd-line", "dim-label", wrap=True))
        header.append(words)
        box.append(header)
        for group_name, rows in V.groups(self._ov_categories()):
            shown = [(row, V.device_rows(row, device)) for row in rows]
            shown = [(row, said) for row, said in shown if said is not None]
            if not shown:
                continue
            group = self._ov_group(box, group_name)
            for row, (kind, said) in shown:
                action = Adw.ActionRow(title=row["name"], subtitle=said, use_markup=False)
                action.add_css_class("cn-cat")
                if row["state"] == "soon":
                    action.add_css_class("soon")
                if kind in {"wait", "bad"}:
                    action.add_css_class(f"cn-t-{kind}")
                action.add_prefix(Gtk.Image(icon_name=ic(V.CATEGORY_ICON.get(row["id"], "cloud")), pixel_size=18)
                                  if row["engine"] != "prairie" else self._app_icon(row["owner_app"], ic("cloud"), 30))
                if device.get("this_device"):
                    switch = Gtk.Switch(active=kind not in {"own", "soon", None}, valign=Gtk.Align.CENTER,
                                        sensitive=V.switchable(row) and not self.ov_busy)
                    switch.connect("notify::active", lambda widget, _p, r=row: self._ov_switch(r, widget.get_active()))
                    action.add_suffix(switch)
                else:
                    action.add_suffix(mark(kind, device["name"]))
                group.add(action)
        if not device.get("this_device"):
            box.append(label(f"Switches for {device['name']} are on {device['name']}.", "cn-note", "dim-label", wrap=True))
        group = self._ov_group(box, None)
        if device.get("this_device"):
            row = Adw.ActionRow(title="Name", subtitle=device["name"], use_markup=False)
            row.add_suffix(self._suffix_button("Rename…", lambda: self._ov_settings("system")))
            group.add(row)
            leave = Adw.ActionRow(title="Leave this account…", subtitle="Nothing here is deleted", use_markup=False, activatable=True)
            leave.connect("activated", lambda *_: self._confirm_sign_out_here())
        else:
            leave = Adw.ActionRow(title="Remove from account…", subtitle="It stops syncing. Nothing on it is deleted.",
                                  use_markup=False, activatable=True)
            leave.connect("activated", lambda *_: self._ov_remove(device))
        leave.add_css_class("cn-red")
        group.add(leave)
        return scroller

    def ov_account_page(self) -> Gtk.Widget:
        scroller, box = self._ov_page_box()
        state, storage = self.ov["state"], V.storage_line(self.ov["storage"])
        header = Gtk.Box(spacing=18)
        from luma_appkit import Avatar
        header.append(Avatar(self._account_name()))
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.CENTER)
        words.append(label(self._account_name(), "cn-dhd-title"))
        count = len(self.ov["devices"])
        words.append(label(f"Luma account · {count} {'device' if count == 1 else 'devices'}", "cn-dhd-line", "dim-label"))
        header.append(words)
        box.append(header)
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        section.append(label("Storage", "cn-h6", "dim-label", xalign=0))
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("cn-hero")
        total = Gtk.Box(spacing=6)
        total.append(label(storage["used"], "cn-store-total"))
        total.append(label(f"of {storage['quota']}", "dim-label", "cn-dhd-line"))
        card.append(total)
        stack = Gtk.Box(spacing=2, margin_top=12, margin_bottom=10)
        stack.add_css_class("cn-stack")
        legend = Gtk.Box(spacing=18)
        legend.add_css_class("cn-legend")
        for index, (kind, amount, fraction) in enumerate(storage["kinds"]):
            part = Gtk.Box(width_request=max(2, int(fraction * 600)))
            part.add_css_class(f"s{index % 5}")
            stack.append(part)
            item = Gtk.Box(spacing=6)
            swatch = Gtk.Box(width_request=8, height_request=8, valign=Gtk.Align.CENTER)
            swatch.add_css_class(f"s{index % 5}")
            item.append(swatch)
            item.append(label(f"{kind} {amount}", "dim-label"))
            legend.append(item)
        if not storage["kinds"]:
            part = Gtk.Box(width_request=max(2, int(storage["fraction"] * 600)))
            part.add_css_class("s0")
            stack.append(part)
        card.append(stack)
        if storage["kinds"]:
            legend.get_first_child().get_last_child().set_name("cn-kind-first")
            stack.add_css_class("measured")
            card.append(legend)
        section.append(card)
        box.append(section)
        group = self._ov_group(box, "Recovery key")
        saved = (state.get("recovery") or {}).get("saved_at")
        row = Adw.ActionRow(title="Recovery key", use_markup=False,
                            subtitle=f"Saved {V.ago(saved)}" if saved else "Not saved yet · the only way back if you lose every device")
        if not saved:
            row.add_css_class("cn-t-wait")
        row.add_prefix(Gtk.Image(icon_name=ic("key-round"), pixel_size=18))
        row.add_suffix(self._suffix_button("Save key…" if not saved else "Show…", lambda: self._ov_settings("recovery"),
                                           style=None if saved else "suggested-action"))
        group.add(row)
        replace = Adw.ActionRow(title="Replace recovery key", subtitle="Every device keeps syncing; the old words stop working",
                                use_markup=False)
        replace.add_prefix(Gtk.Image(icon_name=ic("refresh-cw"), pixel_size=18))
        replace.add_suffix(self._suffix_button("Replace…", lambda: self._ov_settings("recovery")))
        group.add(replace)
        group = self._ov_group(box, None)
        me = self._ov_me()
        self._link_row(group, f"Sync on {me['name']}", "Turn it off in Settings › Luma account", ic("sliders-horizontal"),
                       lambda: self._ov_settings("sync"))
        return scroller

    # ── the action bar ─────────────────────────────────────────────────────
    def ov_bar(self) -> None:
        center = getattr(self, "ov_center", None)
        if center is None:
            return
        from luma_appkit import BarAction
        phone = self._ov_mode() == "phone"
        items = []
        if self.ov_selected:
            row = next((r for r in self._ov_categories() if r["id"] == self.ov_selected), None)
            if row:
                items = [BarAction(ic("house"), V.keep_own_label(self._ov_me()), lambda r=row: self._ov_keep(r),
                                   sensitive=V.switchable(row) and row["state"] != "own"),
                         BarAction(ic("external-link"), None if phone else f"Open {row['name'] if row['engine'] == 'prairie' else 'Settings'}",
                                   lambda r=row: self._ov_open(r), tooltip=f"Open {row['name']}"),
                         BarAction("", "Done", lambda: self.ov_select(None), primary=True)]
        elif self.ov_place == "home":
            items = [BarAction(ic("plus"), None if phone else "Add a device", self._invite_dialog, tooltip="Add a device"),
                     BarAction(ic("refresh-cw"), "Syncing…" if self.syncing_now else "Sync now", self._ov_sync_now,
                               primary=True, sensitive=not self.syncing_now)]
        elif self.ov_place.startswith("dev:"):
            device = next((d for d in self.ov["devices"] if d["device"] == self.ov_place[4:]), {})
            if device and not device.get("this_device"):
                items = [BarAction(ic("refresh-cw"), "Sync now", self._ov_sync_now, primary=True, sensitive=not self.syncing_now)]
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
        self.ov_selected = category
        self.page_key = None
        self._render_page()

    def _ov_switch(self, row: dict, on: bool) -> None:
        if row["engine"] == "connect1":
            self._invoke("SetSyncEnabled", "(sb)", ("clipboard", on))
            return
        if row["engine"] == "prairie":
            services = {"messages": ("messages", "calls")}.get(row["id"]) or {"clocks": ("world-clocks",),
                        "weather": ("weather-places",), "books": ("leaf-books",), "music": ("tide-sources",)}.get(row["id"], (row["id"],))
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
        else:
            self._ov_call("SetCategory", "(sb)", (row["id"], on))

    def _ov_keep(self, row: dict) -> None:
        self.ov_selected = None
        self._ov_switch(row, False)
        self._say(f"{row['name']} stays as it is on {self._ov_me()['name']}")

    def _ov_sync_now(self) -> None:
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
                self._refresh_cloud()
                self._ov_refresh()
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
        try:
            Gio.Subprocess.new(["gnome-control-center", "luma-account" if page != "system" else "system"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self._say("Settings didn’t open.")

    def _ov_remove(self, device: dict) -> None:
        dialog = Adw.AlertDialog(heading=f"Remove {device['name']}?",
                                 body="It stops syncing with your account. Nothing on it is deleted.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "remove" and self._ov_call("RemoveDevice", "(sb)", (device["device"], False)))
        dialog.present(self)

    def _ov_do(self, action: tuple) -> None:
        kind, value = action
        if kind == "go":
            self.ov_go(value)
        elif kind == "sync":
            self._ov_sync_now()
        elif kind == "versions":
            self._ov_settings("sync")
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
        page = (self.ov_account_page() if place == "account" else self.ov_device_page(place[4:]) if place.startswith("dev:")
                else self.ov_home_page())
        mode = self._ov_mode()
        for name in ("wide", "mid", "phone"):
            (self.add_css_class if name == mode else self.remove_css_class)(f"cn-{name}")
        GLib.idle_add(lambda: (self.ov_bar(), False)[1])
        return page

    def ov_key(self) -> str:
        return json.dumps([self.ov_place, self.ov_selected, self.ov_busy, self._ov_mode(), self.ov, int(time.time() // 60)],
                          sort_keys=True, default=str)
