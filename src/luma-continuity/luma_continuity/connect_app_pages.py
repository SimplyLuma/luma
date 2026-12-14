# SPDX-License-Identifier: Apache-2.0
"""Luma Connect's App data places: every app with its state, and an app with its other versions.

Read from org.projectluma.ConnectSync1.AppData on its own, so a slow answer never holds the Overview up; the words
come from connect_apps.py, the parts from connect_pages.py. These pages are built once and then changed in place:
each row belongs to an app, a version or a device and keeps its widget, its focus and its place in the list while
the state behind it changes.
"""
from __future__ import annotations

import json
import time

from gi.repository import Adw, Gio, GLib, Gtk

from . import connect_apps as W
from . import connect_overview as V

SYNC_BUS = "org.projectluma.ConnectSync1"
SYNC_PATH = "/org/projectluma/ConnectSync1"
APP_DATA = "org.projectluma.ConnectSync1.AppData"
BACK_KEYS = (0xff1b, 0x1008ff26, 0xff08)     # Escape, a remote's Back, BackSpace
USE_TIMEOUT = 600_000       # a version may have to come from the account first


def _hours24() -> bool:
    from .connect_view import _uses_24_hour
    return _uses_24_hour()


def on_press(widget: Gtk.Widget, callback) -> None:
    """A row of plain boxes as the Overview's: pointer, Enter and Space."""
    widget.set_focusable(True)
    click = Gtk.GestureClick()
    click.connect("released", lambda *_a: callback())
    widget.add_controller(click)
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda _c, key, *_a: key in (0xff0d, 0xff8d, 0x020) and (callback() or True))
    widget.add_controller(keys)


SAYS = {"wait": "clock", "bad": "circle-alert"}     # a glyph before the words; only what needs the person has a colour


def said_box(line: Gtk.Label) -> Gtk.Box:
    box = Gtk.Box()
    box.add_css_class("cn-said")
    box.mark = Gtk.Image(pixel_size=13, valign=Gtk.Align.START, visible=False)
    box.append(box.mark)
    line.set_hexpand(True)
    box.append(line)
    return box


def say_line(box: Gtk.Box, line: Gtk.Label, words: str, tone: str = "") -> None:
    """The words, with the tone's glyph. Waiting looks like any other line but for its clock."""
    line.set_label(words)
    box.set_visible(bool(words))
    box.mark.set_visible(tone in SAYS)
    if tone in SAYS:
        box.mark.set_from_icon_name(f"lumaui-{SAYS[tone]}-symbolic")
    for widget in (box, line):
        (widget.add_css_class if tone == "bad" else widget.remove_css_class)("bad")


class LiveRow(Gtk.Box):
    """connect_pages._ov_row with words that can change: the hairline above it, the lead, title over line, controls.
    ``lines``: the most its line takes."""

    def __init__(self, lead: Gtk.Widget | None, trail: list[Gtk.Widget], *css: str, below: bool = False, lines: int = 0) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        from .connect_pages import label
        self.rule = Gtk.Box()
        self.rule.add_css_class("cn-rule")
        self.append(self.rule)
        self.row = Gtk.Box()
        for name in ("cn-row", *css):
            self.row.add_css_class(name)
        self.append(self.row)
        if lead is not None:
            lead.add_css_class("cn-lead")
            lead.set_valign(Gtk.Align.CENTER)
            self.row.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.title, self.tone = label("", "cn-row-title", wrap=True), ""
        self.line = label("", "cn-row-sub", wrap=True, ellipsize=bool(lines), lines=lines)
        self.said = said_box(self.line)
        words.append(self.title)
        words.append(self.said)
        self.row.append(words)
        if trail:
            end = Gtk.Box(valign=Gtk.Align.CENTER)
            end.add_css_class("cn-trail")
            for widget in trail:
                end.append(widget)
            if below:       # a phone: the buttons under the words
                end.add_css_class("cn-below")
                end.set_halign(Gtk.Align.START)
            (words if below else self.row).append(end)

    def place(self, first: bool) -> None:
        self.rule.set_visible(not first)
        (self.row.remove_css_class if first else self.row.add_css_class)("after")

    def say(self, title: str, line: str = "", tone: str = "") -> None:
        if (title, line, tone) == (self.title.get_label(), self.line.get_label(), self.tone):
            return
        self.title.set_label(title)
        say_line(self.said, self.line, line, tone)
        self.tone = tone
        self.row.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, {line}" if line else title])


class LiveCard(Gtk.Box):
    """A group with its card, whose rows are found again by key."""

    def __init__(self, section: Gtk.Box, card: Gtk.Box) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.section, self.card, self.rows = section, card, {}

    def show(self, items: list[tuple[str, object]], make, say) -> None:
        """items in order; make(item) -> LiveRow for a new one, say(row, item) for every one."""
        wanted = [key for key, _item in items]
        for key in [k for k in self.rows if k not in wanted]:
            self.card.remove(self.rows.pop(key))
        before = None
        for key, item in items:
            row = self.rows.get(key)
            if row is None:
                row = self.rows[key] = make(item)
                self.card.insert_child_after(row, before)
            elif row.get_prev_sibling() is not before:
                self.card.reorder_child_after(row, before)
            row.place(before is None)
            say(row, item)
            before = row
        self.section.set_visible(bool(items))


class AppDataMixin:
    """Mixed into ConnectWindow beside OverviewMixin, which it uses for its bus and parts."""

    apps: dict | None = None            # {"apps", "devices"} as answered; None: not yet; {"error": words}
    app_versions: dict
    app_busy: tuple | None = None       # (app, version) being put in place or deleted
    ov_version: str | None = None       # the version the phone's bar acts on

    # ── data ───────────────────────────────────────────────────────────────
    def _ap_start(self) -> None:
        self.app_versions, self.apps_serial, self.apps_timer = {}, 0, 0
        if self.ov_bus is not None:
            self.ov_bus.signal_subscribe(SYNC_BUS, APP_DATA, "Changed", SYNC_PATH, None, Gio.DBusSignalFlags.NONE,
                                         lambda *_: self._ap_soon())
            self._ap_refresh()

    def _ap_soon(self) -> None:
        if not self.apps_timer:
            self.apps_timer = GLib.timeout_add(150, self._ap_tick)

    def _ap_tick(self) -> bool:
        self.apps_timer = 0
        self._ap_refresh()
        return GLib.SOURCE_REMOVE

    def _ap_read(self, method: str, values: GLib.Variant | None, got) -> None:
        def finished(connection, result):
            try:
                answer = json.loads(connection.call_finish(result).unpack()[0])
            except (GLib.Error, ValueError):
                answer = None
            if not self.closed:
                got(answer)
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, APP_DATA, method, values, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 25000,
                         None, finished)

    def _ap_refresh(self) -> None:
        if self.ov_bus is None or self.closed:
            return
        self.apps_serial += 1
        serial, answers = self.apps_serial, {}

        def got(key, answer):
            answers[key] = answer
            if len(answers) < 2 or serial != self.apps_serial:
                return
            self.apps = {"error": True} if answers["apps"] is None else {"apps": answers["apps"], "devices": answers["devices"] or []}
            self._update()
        self._ap_read("ListApps", None, lambda a: got("apps", a))
        self._ap_read("Devices", None, lambda a: got("devices", a))
        if self.panel.startswith("app:"):
            self._ap_read_versions(self.panel[4:])

    def _ap_read_versions(self, app: str) -> None:
        self.versions_serial = serial = getattr(self, "versions_serial", 0) + 1

        def got(answer):
            if serial != self.versions_serial:
                return
            self.app_versions[app] = answer if answer is not None else False
            self._update()
        if self.ov_bus is not None:
            self._ap_read("Versions", GLib.Variant("(s)", (app,)), got)

    def _ap_do(self, method: str, values: tuple, name: str, done=None, *, timeout: int = 25000) -> None:
        def finished(connection, result):
            said = None
            try:
                answer = connection.call_finish(result)
            except GLib.Error as error:
                answer, remote = None, Gio.dbus_error_get_remote_error(error)
                Gio.dbus_error_strip_remote_error(error)
                said = W.problem(remote, error.message, name)
            if self.closed:
                return
            self.app_busy = None
            if said:
                self._say(said)
            elif done:
                done(answer)
            self._ap_refresh()
            self._update()
        if self.ov_bus is None:
            return
        self.ov_bus.call(SYNC_BUS, SYNC_PATH, APP_DATA, method, GLib.Variant(f"({'s' * len(values)})", values), None,
                         Gio.DBusCallFlags.NONE, timeout, None, finished)

    # ── what is shown ──────────────────────────────────────────────────────
    def _ap_rows(self) -> list[dict]:
        return (self.apps or {}).get("apps") or []

    def _ap_row(self, app: str) -> dict | None:
        return next((r for r in self._ap_rows() if r["app"] == app), None)

    def _ap_issues(self) -> list[dict]:
        found = W.issue(self._ap_rows(), here="this TV" if self.ov_tv() else "this device")
        return [found] if found else []

    def _ap_icon(self, app: str, size: int) -> Gtk.Widget:
        from .connect_pages import face
        icon = self._app_icon(app, "lumaui-app-window-symbolic", size)
        if getattr(icon, "app_id", None) is None and not isinstance(icon, Gtk.Image):     # no icon of its own
            return face("cn-ri" if size <= 32 else "cn-big", "app-window", 16 if size <= 32 else 32)
        if size <= 32:
            icon.add_css_class("cn-app")
        return icon

    def _ap_group(self, box: Gtk.Box, title: str | None) -> LiveCard:
        section = self._ov_group(box, title)
        return LiveCard(section, self._ov_card(section))

    def _ap_quiet(self, box: Gtk.Box) -> Gtk.Box:
        """Where a page says that it is still reading, has nothing or couldn't read."""
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.add_css_class("cn-grp")
        holder.said = None
        box.append(holder)
        return holder

    def _ap_say_quiet(self, holder: Gtk.Box, said: tuple | None) -> None:
        if holder.said == said:
            return
        holder.said = said
        while (child := holder.get_first_child()) is not None:
            holder.remove(child)
        holder.set_visible(said is not None)
        if said is None:
            return
        if said[0] == "reading":
            holder.append(Adw.Spinner(halign=Gtk.Align.CENTER, width_request=24, height_request=24, margin_top=24))
            return
        from luma_appkit import EmptyState
        title, line, icon, again = said
        holder.append(EmptyState(title, line, f"lumaui-{icon}-symbolic", compact=True,
                                 primary=("Try Again", self._ap_again) if again else None))

    UNREAD = ("App data couldn’t be read", "Sync didn’t answer. Nothing on this device changed.", "cloud-alert", True)

    def _ap_list_quiet(self, apps: list) -> tuple | None:
        return (("reading",) if self.apps is None else self.UNREAD if self.apps.get("error") else
                ("No app data yet", "Apps you use on this device show up here.", "app-window", False) if not apps else None)

    def _ap_app_quiet(self, known: bool, versions: list | bool | None) -> tuple | None:
        return (self.UNREAD if (self.apps or {}).get("error") else ("reading",) if self.apps is None else
                ("This app isn’t on this device any more", "", "app-window", False) if not known else
                ("Other versions couldn’t be read", "", "cloud-alert", True) if versions is False else
                ("reading",) if versions is None else None)

    def _ap_category_on(self) -> bool:
        category = next((c for c in self.ov["categories"] if c["id"] == "app_data"), None)
        return category is None or bool(category.get("enabled"))

    def _ap_again(self) -> None:
        self.apps = None
        self.app_versions = {}
        self._render_page()
        self._ap_refresh()

    def _ap_page(self, refresh) -> tuple[Gtk.Widget, Gtk.Box]:
        scroller, box = self._tv_page_box() if self.ov_tv() else self._ov_page_box()
        box.add_css_class("cn-live")
        scroller.cn_mode = self._ov_mode()
        scroller.cn_refresh = refresh
        return scroller, box

    # ── every app ──────────────────────────────────────────────────────────
    def ov_apps_page(self) -> Gtk.Widget:
        from .connect_pages import face, label
        scroller, box = self._ap_page(None)
        lines = self._ov_header(box, face("cn-big", "app-window", 32), "App data", [" "])
        cards = self._ap_group(box, None)
        only = self._ap_group(box, None)
        quiet = self._ap_quiet(box)

        def make(row: dict) -> LiveRow:
            count = label("", "cn-12", "cn-dim")
            chevron = self._ap_chevron()
            made = LiveRow(self._ap_icon(row["app"], 30), [count, chevron], "cat", lines=2 if scroller.cn_mode == "phone" else 1)
            made.count = count
            on_press(made.row, lambda app=row["app"]: self.ov_go(f"app:{app}"))
            return made

        def say(made: LiveRow, row: dict) -> None:
            made.say(row["name"], *W.line(row))
            count = row.get("versions") or 0
            made.count.set_label(f"{count} other {'version' if count == 1 else 'versions'}")
            made.count.set_visible(bool(count) and scroller.cn_mode != "phone")

        def make_device(device: dict) -> LiveRow:
            button = self._ov_button("Remove from List", lambda d=device: self._ap_remove_device(d))
            return LiveRow(face("cn-ri", self._ap_device_icon(device), 16), [button])

        def refresh() -> None:
            apps, devices = W.ordered(self._ap_rows()), (self.apps or {}).get("devices") or []
            count = len(apps)
            lines[0].set_label(f"{count} {'app' if count == 1 else 'apps'} on this device" if count else "")
            lines[0].set_visible(bool(count))
            cards.show([(r["app"], r) for r in apps], make, say)
            only.show([(d["device"], d) for d in devices], make_device, lambda made, d: made.say(W.only_on(d), W.names(d)))
            self._ap_say_quiet(quiet, self._ap_list_quiet(apps))
        scroller.cn_refresh = refresh
        refresh()
        return scroller

    def _ap_chevron(self) -> Gtk.Widget:
        from .connect_pages import glyph
        chevron = glyph("chevron-right", 15)
        chevron.add_css_class("cn-dim")
        return chevron

    def _ap_device_icon(self, device: dict) -> str:
        known = next((d for d in self.ov["devices"] if d["device"] == device["device"]), None)
        return V.icon(known or device)

    def _ap_remove_device(self, device: dict) -> None:
        self._ap_do("RemoveDevice", (device["device"],), device["name"],
                    lambda _a: self._say(f"{device['name']} is off this list. It stays in your account."))

    # ── one app ────────────────────────────────────────────────────────────
    def ov_app_page(self, app: str) -> Gtk.Widget:
        from .connect_pages import face
        scroller, box = self._ap_page(None)
        phone = self._ov_mode() == "phone"
        first = self._ap_row(app) or {"app": app, "name": ""}
        if not phone:
            from luma_appkit import TextButton
            back = TextButton("App data", icon="chevron-left", style="fill", small=True, on_click=lambda: self.ov_go("apps"))
            back.set_halign(Gtk.Align.START)
            back.add_css_class("cn-up")
            box.append(back)
        reason, when = self._ov_header(box, self._ap_icon(app, 52 if phone else 64), first["name"], [" ", " "])
        words = reason.get_parent()
        words.remove(reason)
        said_by = said_box(reason)
        said_by.mark.set_pixel_size(14)
        said_by.mark.set_margin_top(5)
        words.insert_child_after(said_by, words.get_first_child())
        told = self._ap_group(box, None)
        waits = self._ap_group(box, None)
        here = self._ap_group(box, None)
        kept = self._ap_group(box, "Other Versions")
        only = self._ap_group(box, None)
        quiet = self._ap_quiet(box)

        def make_notice(said: dict) -> LiveRow:
            trail = [self._ov_button("OK", lambda i=said["id"]: self._ap_seen(app, i))]
            if said["kind"] == "replaced":
                trail.insert(0, self._ov_button("Switch Back", lambda i=said["id"]: self._ap_use(app, i)))
            made = LiveRow(face("cn-ri", "refresh-cw" if said["kind"] == "replaced" else "app-window", 16), trail, below=phone)
            made.buttons = trail
            return made

        def say_notice(made: LiveRow, said: dict) -> None:
            made.say(said["title"], said["body"])
            for button in made.buttons:
                button.set_sensitive(self.app_busy is None)

        def make_here(key: str) -> LiveRow:
            if key == "room":
                made = LiveRow(None, [self._ap_chevron()], "cat")
                on_press(made.row, lambda: self.ov_go("account"))
                return made
            from luma_appkit import Switch
            made = LiveRow(None, [])
            made.switch = Switch(active=self._ap_on(app), label="Sync on this device")
            made.switch.set_valign(Gtk.Align.CENTER)
            made.handler = made.switch.connect("notify::active", lambda w, _p: self._ap_set(app, w.get_active()))
            made.row.append(made.switch)
            return made

        def say_here(made: LiveRow, key: str) -> None:
            if key == "room":
                made.say("Storage", "See what uses your account")
                return
            on = self._ap_category_on()
            made.say("Sync on this device", "" if on else "App data is off on this device")
            made.switch.set_sensitive(on)
            if made.switch.get_active() != self._ap_on(app) and not self.app_setting:
                with made.switch.handler_block(made.handler):
                    made.switch.set_active(self._ap_on(app))

        def make_version(row: dict) -> LiveRow:
            key = row["id"]
            if not key:
                made = LiveRow(None, [])
                made.buttons = []
                return made
            lead = face("cn-ri", "history", 16)
            if phone:
                from .connect_pages import glyph
                more = glyph("ellipsis", 16)
                more.add_css_class("cn-dim")
                made = LiveRow(lead, [more], "cat")
                made.buttons = []
                on_press(made.row, lambda: self._ap_select(key))
                return made
            from luma_appkit import AppContext, IconButton
            more = IconButton("lumaui-ellipsis-symbolic", "More", context=AppContext.from_environment(), quiet=True)
            more.set_valign(Gtk.Align.CENTER)
            more.connect("clicked", lambda *_a: self._ap_more(more, app, key))
            trail = [self._ov_button("Use This Version", lambda: self._ap_use(app, key)), more]
            made = LiveRow(lead, trail)
            made.buttons = trail
            return made

        def say_version(made: LiveRow, row: dict) -> None:
            if not row["id"]:
                made.say("No other versions")
                return
            said = W.version(row, self._ap_my_name(), hours24=_hours24())
            busy = self.app_busy == (app, row["id"])
            made.say(said["title"] + (" (this device)" if said["me"] else ""), "One moment…" if busy else said["line"])
            for button in made.buttons:
                button.set_sensitive(self.app_busy is None)
            (made.row.add_css_class if phone and self.ov_version == row["id"] else made.row.remove_css_class)("sel")

        def refresh() -> None:
            row, versions = self._ap_row(app), self.app_versions.get(app)
            known = row is not None
            scroller.title.set_label((row or first)["name"])
            say_line(said_by, reason, *(W.line(row) if known else ("", "")))
            when.set_label(W.under(row) if known else "")
            when.set_visible(bool(when.get_label()))
            said = W.notice(row) if known else None
            told.show([(said["id"], said)] if said else [], make_notice, say_notice)
            waits.show([(one["path"], one) for one in (W.wanted(row) if known else [])],
                       lambda one: LiveRow(face("cn-ri", "clock", 16), [self._ov_button("Stop Waiting", lambda: self._ap_give_up(app, one))], below=phone),
                       lambda made, one: made.say(one["line"], one["path"]))
            here.show(([("sync", "sync")] if known else []) + ([("room", "room")] if known and row.get("reason") == "no-room" else []),
                      make_here, say_here)
            rows = versions or []
            if self.ov_version and not any(v["id"] == self.ov_version for v in rows):
                self.ov_version = None
            kept.show([(v["id"], v) for v in rows or ([{"id": ""}] if known and versions == [] else [])], make_version, say_version)
            devices = [d for d in (self.apps or {}).get("devices") or [] if any(a["app"] == app for a in d.get("apps") or [])]
            only.show([(d["device"], d) for d in devices], lambda d: LiveRow(face("cn-ri", self._ap_device_icon(d), 16), []),
                      lambda made, d: made.say(W.only_on(d)))
            self._ap_say_quiet(quiet, self._ap_app_quiet(known, versions))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, key, *_a: key in BACK_KEYS and (self.ov_go("apps") or True))
        scroller.add_controller(keys)
        scroller.title = box.cn_title
        scroller.cn_refresh = refresh
        refresh()
        if self.app_versions.get(app) is None:
            self._ap_read_versions(app)
        return scroller

    app_setting = False

    def _ap_my_name(self) -> str:
        """This device's name, when no other device has it too."""
        name = self._ov_me()["name"]
        return name if sum(d["name"] == name for d in self.ov["devices"]) == 1 else ""

    def _ap_files(self) -> bool:
        from .application import runs_on_tv
        return not getattr(self, "tv_posture", False) or runs_on_tv("org.projectluma.Files")

    def _ap_on(self, app: str) -> bool:
        return (self._ap_row(app) or {}).get("reason") != "off"

    # ── actions ────────────────────────────────────────────────────────────
    def _ap_name(self, app: str) -> str:
        return (self._ap_row(app) or {}).get("name") or "This app"

    def _ap_version(self, app: str, version: str) -> dict:
        return next((v for v in self.app_versions.get(app) or [] if v["id"] == version), {})

    def _ap_set(self, app: str, on: bool) -> None:
        self.app_setting = True         # until the list says so too, the switch stays where it was put

        def done(problem=None):
            self.app_setting = False
            if problem:
                self._say("That didn’t work. Try again in a moment.")
            self._ap_refresh()
        self._ov_call("SetAppEnabled", "(sb)", (app, on), done)

    def _ap_select(self, version: str) -> None:
        self.ov_version = None if self.ov_version == version else version
        self._render_page()

    def _ap_use(self, app: str, version: str) -> None:
        if self.app_busy:
            return
        row = self._ap_version(app, version)
        if row.get("part") == "emptied":
            from luma_appkit import DestructiveDialog
            DestructiveDialog.ask(self.content_bin, title="Use this version?", body=W.empty_body(self._ap_name(app)), action="Use This Version",
                                  on_confirm=lambda _also: self._ap_use_now(app, version))
        else:
            self._ap_use_now(app, version)

    def _ap_use_now(self, app: str, version: str) -> None:
        if self.app_busy:
            return
        name, at = self._ap_name(app), self._ap_version(app, version).get("time")
        self.app_busy, self.ov_version = (app, version), None
        self._render_page()
        back = f"{name} is back to the version from {W.date(at)}" if at else f"{name} uses that version now"
        self._ap_do("UseVersion", (app, version), name, lambda _a: self._say(back), timeout=USE_TIMEOUT)

    def _ap_seen(self, app: str, notice: str) -> None:
        self._ap_do("SeenNotice", (app, notice), self._ap_name(app))

    def _ap_give_up(self, app: str, one: dict) -> None:
        from luma_appkit import DestructiveDialog
        DestructiveDialog.ask(self.content_bin, title="Stop waiting for this file?", body=W.give_up_body(one), action="Stop Waiting",
                              on_confirm=lambda _also: self._ap_do("GiveUpFile", (app, one["path"]), self._ap_name(app)))

    def _ap_files_of(self, app: str, version: str) -> None:
        def got(answer):
            path = answer.unpack()[0]
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(path))

            def opened(source, result):
                try:
                    source.launch_finish(result)
                except GLib.Error as error:
                    if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                        self._say("Files didn’t open.")
            launcher.launch(self, None, opened)
        self._ap_do("OpenVersion", (app, version), self._ap_name(app), got, timeout=USE_TIMEOUT)

    def _ap_delete(self, app: str, version: str) -> None:
        row = self._ap_version(app, version)
        if not row:
            return

        def delete(_also: bool) -> None:
            if not self.app_busy:
                self.app_busy, self.ov_version = (app, version), None
                self._render_page()
                self._ap_do("DeleteVersion", (app, version), self._ap_name(app))
        from luma_appkit import DestructiveDialog
        DestructiveDialog.ask(self.content_bin, title="Delete this version?", body=W.delete_body(row), action="Delete", on_confirm=delete)

    def _ap_more(self, anchor: Gtk.Widget, app: str, version: str) -> None:
        from luma_appkit.action_bubble import FloatingMenu, MenuItem
        items = [MenuItem("Delete…", icon="trash-2", danger=True, on_activate=lambda: self._ap_delete(app, version))]
        if self._ap_files():
            items = [MenuItem("Show Files", icon="folder-open", on_activate=lambda: self._ap_files_of(app, version)), None, *items]
        FloatingMenu(items, label="More").popup(anchor)

    def ap_bar(self) -> list | None:
        """The phone's bar for the version chosen on an app's page."""
        from luma_appkit import BarAction
        if self.ov_place == "apps":
            return [BarAction("refresh-cw", "Syncing…" if self.syncing_now else "Sync now", self._ov_sync_now, primary=True,
                              sensitive=not self.syncing_now)]
        app, version = self.ov_place[4:], self.ov_version
        if self._ov_mode() != "phone" or not version or self.app_busy:
            return []
        return [BarAction("trash-2", None, lambda: self._ap_delete(app, version), tooltip="Delete…", danger=True),
                BarAction("folder-open", None, lambda: self._ap_files_of(app, version), tooltip="Show Files"),
                BarAction("", "Use This Version", lambda: self._ap_use(app, version), primary=True)]

    def ap_bar_key(self) -> tuple:
        return (self.ov_place, self.ov_version, self.app_busy, self.syncing_now, self._ov_mode())
