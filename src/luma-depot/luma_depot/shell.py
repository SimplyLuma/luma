# SPDX-License-Identifier: Apache-2.0
"""Depot's window, redesigned (7 Nov 2026): the shell only.

The sidebar (handoff 2.2), the page stack in the rounded island, the action
bar it hosts (2.4), the floating Back (2.5), history and search in the bar
(12). Pages live in `pages/`, Depot-only composites in `parts/`, pictures in
`pictures/`, and the rules pages follow in `model/`.

Until the redesign reaches every page this window is opt-in
(`LUMA_DEPOT_REDESIGN=1`); `window.DepotWindow` stays the default.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gdk, Gtk  # noqa: E402

from luma_appkit import (  # noqa: E402
    ActionCenter, AppWindow, Command, CommandGroup, CommandRegistry, BarSearch, BarWidget, CountBadge, Island, NavigationSidebar, RowLead, ScrollView, SidebarRow,
    SidebarToggle, Toast, ToastHost, Tooltip, add_style_sheet, icons,
)

from .model import rules  # noqa: E402
from .model.world import World, load_fixture  # noqa: E402

__all__ = ["DepotShell", "PLACES"]

ICON_NAME = "org.projectluma.Depot"
PORTAL = "https://simplyluma.com/connect/developer"

#: (key, title, Lucide glyph, group heading) as 2.2: Today · Browse: Apps, Looks, Tweaks · Yours, then Mods
#: (Luma's built-in Mods; Lucide's puzzle is not in the kit's set, component is the nearest).
PLACES: tuple[tuple[str, str, str, str], ...] = (
    ("today", "Today", "sparkles", ""),
    ("apps", "Apps", "blocks", "Browse"),
    ("looks", "Looks", "palette", "Browse"),
    ("tweaks", "Tweaks", "sliders-horizontal", "Browse"),
    ("library", "Library", "layers", "Yours"),
    ("updates", "Updates", "refresh-cw", "Yours"),
    ("mods", "Mods", "component", "Yours"),
)


_BUTTONS = Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK | Gdk.ModifierType.BUTTON3_MASK


@dataclass
class Visit:
    """Where Back returns to: the page, the item, its scroll and its filters."""

    place: str
    item: tuple[str, str] | None = None
    scroll: float = 0.0
    state: dict = field(default_factory=dict)
    query: str = ""


def default_fixture() -> Path:
    here = Path(__file__).resolve()
    for root in (here.parents[3], Path("/usr/share/luma-depot")):
        candidate = root / "tests/fixtures/depot-redesign/world.json"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("no Depot world: set LUMA_DEPOT_FIXTURE to a world.json")


class DepotShell(AppWindow):
    """The window: sidebar, island, bar."""

    def __init__(self, application: Adw.Application, world: World | None = None) -> None:
        from .model.store import SampleStore
        fixture = os.environ.get("LUMA_DEPOT_FIXTURE", "")
        if world is not None:
            self.store = SampleStore(world)
        elif fixture.endswith(".json") or os.environ.get("LUMA_DEPOT_PREVIEW") == "1":
            # The approved sample: the design fixture, a preview, a screenshot run.
            # The sample's own device is the one it runs on: the phone on a phone, else the computer (the mockup's here()).
            from luma_appkit import lumaui
            here = os.environ.get("LUMA_DEPOT_HERE") or ("tv" if lumaui.tv_posture() else
                                                         "fp6" if lumaui.mobile_form_factor() else "xps")
            self.store = SampleStore(load_fixture(fixture if fixture.endswith(".json") else default_fixture(),
                                                  here=here))
        else:
            from .model.live import LiveStore
            self.store = LiveStore.of(application, self._world_changed)
        self.world = self.store.world
        self.tv = None  # Depot's TV presentation while the shell is in TV posture (_apply_posture)
        super().__init__(application=application, app_id=application.get_application_id() or "org.projectluma.Depot",
                         title="Depot", icon_name=ICON_NAME, commands=self._commands(), default_width=1180,
                         default_height=740, minimum_width=360, minimum_height=440)
        self.add_css_class("dq")  # not "luma-depot": the old window's sheet stays with the old window
        _install_style()

        from .pages import create_pages
        self.pages = create_pages(self)
        self.place = "today"
        self.item: tuple[str, str] | None = None
        self.history: list[Visit] = []
        self.query = ""
        self._bar_page = None
        self._search: BarSearch | None = None

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.sidebar = self._build_sidebar()
        body.append(self.sidebar)
        body.append(self._build_main())
        self.set_body(body)
        # The sidebar always shows beside the page; on a phone the places button opens it as a drawer.
        self.sidebar_toggle = SidebarToggle(self.sidebar)
        self.sidebar_toggle.set_control_visible(False)
        self.title_bar.pack_start(self.sidebar_toggle)

        # Phone and compact (16.1): the sidebar becomes the places sheet behind a menu button,
        # Back moves into the bar, grids narrow; each tier change redraws the page.
        from luma_appkit.structure_adapt import WidthWatch
        from luma_appkit import lumaui
        self.width_tier = "regular"
        if lumaui.mobile_form_factor():
            self._apply_tier("phone")  # before the first page, so it is drawn for the phone
        self._width_watch = WidthWatch(self.host, on_tier=self._tier_changed)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self._pressed = self._body_waits = False
        self._body_source = 0
        presses = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        presses.connect("event", self._pointer)
        self.add_controller(presses)
        self.show_place("today")
        # TV posture: the same world and store drawn for the room (tv_views), followed live, since a
        # sandbox learns the posture just after it starts.
        self.connect("notify::tv-posture", lambda *_a: self._apply_posture())
        self._came_back_at = time.monotonic()
        self.connect("notify::is-active", lambda *_a: self._came_back())
        GLib.timeout_add_seconds(20, self._at_updates)
        self._apply_posture()
        if os.environ.get("LUMA_DEPOT_STATE"):
            GLib.idle_add(self._stage_state, os.environ["LUMA_DEPOT_STATE"])
        elif os.environ.get("LUMA_DEPOT_FIXTURE_STATE", "").partition(":")[0] == "mods" and \
                isinstance(self.store, SampleStore):
            GLib.idle_add(self._stage_state, "place:mods")  # pages/mods reads the scene from the same variable

    def _apply_posture(self) -> None:
        tv = bool(self.tv_posture)
        if tv == (self.tv is not None):
            return
        rebuild = getattr(self.store, "rebuild", None)  # the live world's device becomes a TV, or stops being one
        if tv:
            from .tv_views import DepotTV
            self._desktop_body = self.body.get_first_child()
            if rebuild is not None:
                rebuild()
            self.tv = DepotTV(self)
            self.set_body(self.tv.stage)
        else:
            self.tv.close()
            self.tv = None
            self.set_body(self._desktop_body)
            if rebuild is not None:
                rebuild()
            self._render()

    def _stage_state(self, spec: str) -> bool:
        """A measured state for tools/lumaui-conform: "place:apps;item:app:tide;demo:filters;query:photo"."""
        for step in filter(None, (part.strip() for part in spec.split(";"))):
            kind, _sep, value = step.partition(":")
            if kind == "place":
                self.go(value)
            elif kind == "item":
                item_kind, _s, item_id = value.partition(":")
                self.open_item(item_kind, item_id)
            elif kind == "query":
                self._search_changed(value)
            elif kind == "scroll":
                GLib.timeout_add(300, lambda v=float(value): (self.scroller.get_vadjustment().set_value(v), False)[1])
            elif kind == "demo":
                demo = getattr(self.current_page, f"demo_{value.replace('-', '_')}", None)
                if demo is not None:
                    demo()
        return False

    # ── building ──────────────────────────────────────────────────────────

    def _commands(self) -> CommandRegistry:
        places = tuple(Command(f"depot.go.{key}", title, lambda k=key: self.go(k), f"lumaui-{glyph}-symbolic",
                               shortcut=("Ctrl", str(index)))
                       for index, (key, title, glyph, _g) in enumerate(PLACES, 1))
        return CommandRegistry((
            CommandGroup("", (Command("depot.search", "Search Depot", self.focus_search, "lumaui-search-symbolic",
                                      shortcut=("Ctrl", "F")),
                              Command("depot.back", "Back", self.back, "lumaui-chevron-left-symbolic",
                                      shortcut=("Alt", "Left")))),
            CommandGroup("Browse", places),
            CommandGroup("", (Command("depot.quit", "Quit Depot", self.close, "lumaui-log-out-symbolic",
                                      shortcut=("Ctrl", "Q")),)),
        ))

    def focus_search(self) -> None:
        if self.item is not None:
            self.back()
        if self._search is not None and self._search.entry is not None:
            self._search.entry.grab_focus()

    def _build_sidebar(self) -> NavigationSidebar:
        sidebar = NavigationSidebar(variant="places")
        sidebar.set_name("dq-side")
        sidebar.add_css_class("dq-side")
        self.rows: dict[str, Gtk.Widget] = {}
        heading = ""
        for key, title, glyph, group in PLACES:
            if group != heading:
                sidebar.append_section(group, ruled=True)
                heading = group
            row = SidebarRow(title, lead=RowLead.icon(glyph))
            row.destination = key
            if key == "updates":
                self.update_badge = CountBadge(attention=True)
                row.set_trail(self.update_badge)
            sidebar.append_row(row)
            self.rows[key] = row
        sidebar.list.connect("row-activated", lambda _l, row: self.go(row.destination)
                             if hasattr(row, "destination") else None)
        # "Your apps" (platform plan, decision 9): the developer portal, in the browser, for everyone.
        from .assets import data_dir
        theme = Gtk.IconTheme.get_for_display(self.get_display() or Gdk.Display.get_default())
        theme.add_search_path(str(data_dir() / "icons"))
        portal = Gtk.Button()
        portal.add_css_class("dq-portal")
        line = Gtk.Box()
        glyph = Gtk.Image(icon_name="lumaui-code-xml-symbolic")
        line.append(glyph)
        line.append(Gtk.Label(label="Your apps", xalign=0, hexpand=True))
        portal.set_child(line)
        portal.update_property([Gtk.AccessibleProperty.LABEL], ["Your apps, opens the developer portal"])
        portal.connect("clicked", lambda _b: Gtk.UriLauncher.new(PORTAL).launch(self, None, None, None))
        sidebar.append_footer(portal)
        self._refresh_badge()
        return sidebar

    def _build_main(self) -> Gtk.Widget:
        island = Island()
        island.set_name("dq-main")
        island.set_hexpand(True)
        overlay = Gtk.Overlay(vexpand=True, hexpand=True)
        self.overlay = overlay
        self.scroller = ScrollView()
        self.scroller.set_name("dq-body")
        self.frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.frame.add_css_class("dq-page")
        self.scroller.set_child(self.frame)
        overlay.set_child(self.scroller)
        # Back floats in the top-left corner of an item page (2.5); the phone puts it in the bar.
        self.back_button = Gtk.Button(halign=Gtk.Align.START, valign=Gtk.Align.START, visible=False)
        self.back_button.add_css_class("dq-fback")
        self.back_button.set_child(icons.image("chevron-left"))
        Tooltip.attach(self.back_button, "Back")
        self.back_button.connect("clicked", lambda _b: self.back())
        overlay.add_overlay(self.back_button)
        # On a phone the title row is gone: the places' ☰ floats where the phone frame puts the row's pills
        # (16 in, 48 down: under the clock, centred in the 52 row) and opens the kit's places drawer.
        self.places_button = Gtk.Button(halign=Gtk.Align.START, valign=Gtk.Align.START, visible=False)
        self.places_button.add_css_class("dq-places")
        # The ☰ is the pill's own drawing (as the mockup's phone .lsidebtn draws it), not a separate image.
        self.places_button.update_property([Gtk.AccessibleProperty.LABEL], ["Places"])
        self.places_button.connect("clicked", lambda _b: self.sidebar_toggle.toggle())
        overlay.add_overlay(self.places_button)
        island.append(overlay)
        self.host = ToastHost(island)
        self.center = ActionCenter().attach(self.host)
        self.center.set_name("dq-bar")
        return self.host

    # ── where we are ──────────────────────────────────────────────────────

    @property
    def current_page(self):
        if self.item is not None:
            return self.pages["item"]
        if self.place == "search":
            return self.pages["search"]
        return self.pages[self.place]

    def _visit(self) -> Visit:
        page = self.current_page
        return Visit(self.place, self.item, self.scroller.get_vadjustment().get_value(), page.snapshot(), self.query)

    def go(self, place: str) -> None:
        """A sidebar place: the history clears and the place's filters reset (2.3)."""
        if self.tv is not None:
            self.tv.show_place(place)
            return
        if self.item is not None:
            self.pages["item"].reset()
        self.history.clear()
        self.query = ""
        self.pages[place].reset()
        self.show_place(place)

    def show_place(self, place: str, *, scroll: float = 0.0) -> None:
        self.place, self.item = place, None
        self._render(scroll=scroll)

    def open_item(self, kind: str, item_id: str) -> None:
        if self.tv is not None:
            self.tv.open_item(kind, item_id)
            return
        self.history.append(self._visit())
        self.item = (kind, item_id)
        self.pages["item"].reset()
        self._render()

    def back(self) -> None:
        if self.item is not None:
            self.pages["item"].reset()  # leaving stops a Look being tried
        if not self.history:
            self.go("today")
            return
        visit = self.history.pop()
        self.place, self.item, self.query = visit.place, visit.item, visit.query
        page = self.current_page
        page.restore(visit.state)
        self._render(scroll=visit.scroll, keep_search=self.place == "search")

    # ── drawing ───────────────────────────────────────────────────────────

    def _render(self, *, scroll: float = 0.0, keep_search: bool = False) -> None:
        page = self.current_page
        sidebar_place = self.place if self.place != "search" else (self.history[-1].place if self.history else "today")
        for key, row in self.rows.items():
            if key == sidebar_place:
                self.sidebar.list.select_row(row)
        self._set_body(page.build())
        self.back_button.set_visible(self.item is not None and not self.is_phone())
        self.places_button.set_visible(self.is_phone())
        if not (keep_search and self._bar_page is not None and self._search is not None):
            self.refresh_bar()
        GLib.idle_add(lambda: (self.scroller.get_vadjustment().set_value(scroll), False)[1])

    def _set_body(self, widget: Gtk.Widget) -> None:
        self._body_waits = False
        focus = self.get_focus()
        if focus is not None and focus.is_ancestor(self.frame):
            # GTK would hand the focus to whatever control is next, such as a row's hidden Uninstall.
            # The page itself takes it: Tab goes on into the page, the arrow keys scroll it.
            self.scroller.grab_focus()
        while (child := self.frame.get_first_child()) is not None:
            self.frame.remove(child)
        self.frame.append(widget)
        self._pointer_finds_body()

    def _pointer_finds_body(self) -> None:
        """A pointer that rests finds the new page. After a layout GTK looks for what is under the pointer once
        the compositor has shown the frame; a page drawn the same again sends no frame, GTK never looks, and the
        next press goes to the page that is gone. So GTK is told to look, after the layout and after the scroll."""
        frames = iter(range(3))

        def look(_widget, clock) -> bool:
            clock.request_phase(Gdk.FrameClockPhase.FLUSH_EVENTS)
            return next(frames, None) is not None
        self.add_tick_callback(look)

    def refresh_body(self) -> None:
        """Rebuild only the page body: the bar, its open menu and the search field's focus stay (3.11)."""
        if self._pressed:
            self._body_waits = True  # a new page under the finger would swallow the press
            return
        adjustment = self.scroller.get_vadjustment()
        scroll = adjustment.get_value()
        self._set_body(self.current_page.build())
        GLib.idle_add(lambda: (adjustment.set_value(min(scroll, adjustment.get_upper())), False)[1])

    def _body_soon(self) -> None:
        """The same, once, for however many changes come together (Update all starts every update at once)."""
        self._body_waits = True
        if not self._body_source:
            self._body_source = GLib.idle_add(self._body_now)

    def _body_now(self) -> bool:
        self._body_source = 0
        if self._body_waits and self.get_application() is not None:
            self.refresh_body()
        return GLib.SOURCE_REMOVE

    def _pointer(self, controller, _event) -> bool:
        event = controller.get_current_event()  # the signal's own argument is None in Python
        if event is None:
            return False
        kind = event.get_event_type()
        if kind in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.TOUCH_BEGIN):
            self._pressed = True
        elif self._pressed and (
                kind in (Gdk.EventType.BUTTON_RELEASE, Gdk.EventType.TOUCH_END, Gdk.EventType.TOUCH_CANCEL,
                         Gdk.EventType.GRAB_BROKEN)
                or kind in (Gdk.EventType.MOTION_NOTIFY, Gdk.EventType.ENTER_NOTIFY)
                and not event.get_modifier_state() & _BUTTONS):  # let go where this window heard nothing
            self._pressed = False
            if self._body_waits:
                self._body_soon()  # after the button has had its press
        return False

    def refresh_bar(self) -> None:
        page = self.current_page
        self._bar_page = page
        items: list = []
        if self.item is not None:
            if self.is_phone():
                from luma_appkit import BarAction
                items.append(BarAction("chevron-left", tooltip="Back", on_activate=self.back))
            items += page.bar_items()
        else:
            self._search = BarSearch("Search Depot", text=self.query, span="medium", collapsed=self.is_compact(),
                                     on_change=self._search_changed)
            self._search.on_escape_empty = self._search_escaped
            items.append(self._search)
            items += page.bar_items()
        # On a phone the bar spans the width, keeping the same buttons (16.1).
        self.center.show_bar(items, fill="edge" if self.is_phone() else False)

    # ── search (12) ───────────────────────────────────────────────────────

    def _search_changed(self, text: str) -> None:
        self.query = text
        if text.strip():
            if self.place != "search":
                self.history.append(self._visit())
                self.place = "search"
            self._set_body(self.pages["search"].build())
            self.back_button.set_visible(False)
        elif self.place == "search":
            self._search_escaped()

    def _search_escaped(self) -> None:
        """Escape clears the query and returns to the page before the search."""
        self.query = ""
        if self.place == "search" and self.history:
            visit = self.history.pop()
            self.place, self.item = visit.place, visit.item
            self.current_page.restore(visit.state)
            self._set_body(self.current_page.build())
            self.refresh_bar()

    # ── the person's keys ─────────────────────────────────────────────────

    def _key(self, _controller, keyval: int, _code: int, state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.center.grown is not None:
                self.center.fold_panel()
                return True
            lightbox = getattr(self.pages.get("item"), "lightbox_open", None)
            if lightbox and lightbox():
                return False
            if self.place == "search":
                self._search_escaped()
                return True
            return False
        if keyval in (Gdk.KEY_f, Gdk.KEY_F) and state & Gdk.ModifierType.CONTROL_MASK:
            if self._search is not None and self._search.entry is not None:
                self._search.entry.grab_focus()
                return True
        if keyval == Gdk.KEY_Left and state & Gdk.ModifierType.ALT_MASK and self.history:
            self.back()
            return True
        return False

    # ── things pages ask for ──────────────────────────────────────────────

    def try_look(self, look) -> None:
        """Wear a Look in this window only (None takes it off): a theme's class on the window."""
        for name in [c for c in self.get_css_classes() if c.startswith("dq-trying-")]:
            self.remove_css_class(name)
        if look is not None:
            self.add_css_class(f"dq-trying-{look.theme or look.kind.lower()}")

    def is_compact(self) -> bool:
        return self.is_phone() or self.width_tier == "compact"

    def is_phone(self) -> bool:
        from luma_appkit import lumaui
        return lumaui.mobile_form_factor() or self.width_tier == "phone"

    def _apply_tier(self, tier: str) -> None:
        """Phone and compact (16.1): on a phone the kit's ☰ opens the places as its drawer, and the page runs
        under the clock, insetting itself."""
        self.width_tier = tier
        phone = self.is_phone()
        self.set_phone_bleed(phone)
        lumaui_set = __import__("luma_appkit").lumaui.set_css_class
        lumaui_set(self, "dq-phone", phone)
        lumaui_set(self, "dq-compact", self.is_compact())

    def _tier_changed(self, tier: str) -> None:
        if tier == self.width_tier:
            return
        self._apply_tier(tier)
        self._render(scroll=self.scroller.get_vadjustment().get_value())

    def toast(self, message: str, kind: str = "done") -> None:
        if self.tv is not None:
            self.tv.toast(message, lead="circle-alert" if kind == "error" else "check")
            return
        Toast.show(self.host, message, kind=kind)

    # ── links and views (luma-depot://, appstream://, --view) ─────────────

    def _find_app(self, identifier: str):
        world = self.world
        for app in world.apps:
            if identifier in (app.app_id, app.flatpak_id, app.slug):
                return world.item("app", app.app_id)
        return None

    def open_uri(self, uri: str) -> None:
        from luma_installer.depot_links import parse
        link = parse(uri)
        if link is None:
            return
        item = self._find_app(link.target) if link.action in ("app", "install", "app-data") else None
        if item is not None:
            self.open_item("app", item.id)
        elif link.action != "app-data":
            self.go("apps")
        if link.action == "app-data":
            self.review_app_data(link.target, item.name if item is not None else link.target.rsplit(".", 1)[-1])

    def review_app_data(self, app_id: str, name: str) -> None:
        """An app found data in both its versions: the bar grows into the choice (no dialog)."""
        from . import app_data_review
        from .parts.grow_panels import app_data_panel

        def chosen(result, error: str) -> None:
            self.center.fold_panel()
            self.toast(error or f"{name} is ready to open", kind="error" if error else "done")

        def choose(choice: str) -> None:
            app_data_review.resolve(app_id, choice, chosen)

        def fetched(review, error: str) -> None:
            if error or review is None:
                self.toast(error or "The review could not be read.", kind="error")
                return
            if review.get("state") != "conflict":
                self.toast(f"{name} is ready to open", kind="done")
                return
            self.center.grow(f"data:{app_id}", lambda: app_data_panel(name, review, on_cancel=self.center.fold_panel,
                                                                       on_choose=choose), wide=True)

        app_data_review.fetch(app_id, fetched)

    def show_view(self, view: str) -> None:
        if view.startswith("app:"):
            item = self._find_app(view.split(":", 1)[1])
            if item is not None:
                self.open_item("app", item.id)
            return
        self.go({"home": "today", "mine": "library", "updates": "updates", "mods": "mods"}.get(view, "today"))

    def done(self, world: World, words: str = "") -> None:
        """An action finished: the world changes, the bar follows (a key may flip), then the toast.
        One that ends after this window closed is for the window opened since, if there is one."""
        if self.get_application() is None:
            shown = self.store.application.shown_window() if getattr(self.store, "application", None) else None
            if isinstance(shown, DepotShell) and shown is not self:
                (shown.tv or shown).done(world, words)
            return
        self.set_world(world)
        if self.center.grown is not None:
            self.center.fold_panel()
        self.refresh_bar()
        self._body_soon()
        if words:
            self.toast(words, kind=rules.toast_kind(words))

    def app_updates_changed(self, run) -> None:
        """The background app update (autoupdate.AppUpdateRun) moved on: once an app is done, or the
        run ends, what is installed is read again, and the Updates page says where the run stands."""
        done = (len(run.completed), run.active)
        if done != getattr(self, "_app_updates_seen", (0, True)) and getattr(self.store, "reload", None):
            installer = getattr(self.store, "installer", None)
            if not run.active and hasattr(installer, "force_update_check"):
                installer.force_update_check = True  # the run is over: ask the remotes again
            self.store.reload()
        self._app_updates_seen = done
        if self.tv is not None:
            self.tv.changed()
            return
        if self.place == "updates" and self.item is None and self.center.grown is None:
            self.refresh_bar()
            self._body_soon()

    def app_update_run(self):
        """The background app update running in this process, if one is."""
        application = self.get_application()
        run = getattr(application, "app_updates", None) if application is not None else None
        return run if run is not None and run.active else None

    def _came_back(self) -> None:
        """The person is back at this window, or stays at Updates: Luma's own service updates apps too, and
        what it has done leaves the list by itself."""
        check = getattr(self.store, "check_installed", None)
        now = time.monotonic()
        if check is not None and self.is_active() and now - self._came_back_at > 10:
            self._came_back_at = now
            check()

    def _at_updates(self) -> bool:
        if self.get_application() is None:
            return GLib.SOURCE_REMOVE
        if self.place == "updates":
            self._came_back()
        return GLib.SOURCE_CONTINUE

    def _world_changed(self, world: World) -> None:
        """The live store reloaded: redraw what shows, unless the person is typing or a panel is grown."""
        if not hasattr(self, "pages") or self.get_application() is None:
            return
        self.set_world(world)
        if self.tv is not None:
            self.tv.changed()
            return
        if self.center.grown is None and self.place != "search":
            self._body_soon()

    def set_world(self, world: World) -> None:
        """The world changed (an install, an update): the badge and the page follow; the bar is redrawn
        only when its buttons change (an item page's key flips)."""
        self.world = world
        self._refresh_badge()
        if self.tv is None and self.item is not None and world.item(*self.item) is None:
            # Its page went with it: an app Depot doesn't list was uninstalled.
            gone, self.item = self.item, None
            self.history = [visit for visit in self.history if visit.item != gone]
            self.pages["item"].reset()
            if self.center.grown is not None:
                self.center.fold_panel()
            self.back()

    def _refresh_badge(self) -> None:
        count = self.world.update_count()
        self.update_badge.set_count(count)
        self.update_badge.set_visible(count > 0)


def _install_style() -> None:
    from .assets import data_dir
    sheet = data_dir() / "depot-redesign.css"
    if sheet.is_file():
        add_style_sheet(str(sheet))
