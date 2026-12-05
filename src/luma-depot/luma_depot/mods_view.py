# SPDX-License-Identifier: Apache-2.0
"""The Mods page's cards and bar, shared by both Depot windows.

One card per built-in Mod (title, summary, state and size) and one action in
the bar for the selected Mod: Uninstall while it is installed, Reinstall when
it is not. Uninstall grows the bar into the remove sheet (no dialog). While a
transaction runs its card shows the step and a ProgressLine and the action is
off; the end is a toast, a failure stays on the card in the service's words.

The host (DepotWindow, or the redesigned shell's ModsPage) supplies the
ActionCenter, a toast and `changed()`, which redraws the page and the bar if
they show.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from luma_appkit import BarAction, Card, EmptyState, ProgressLine, apply_type, icons  # noqa: E402

from . import mods_client as mods  # noqa: E402

__all__ = ["ModsController", "make_client", "ICON"]

#: The Mods place's Lucide glyph (Lucide's puzzle is not in the kit's set; component is the nearest).
ICON = "component"
POLL_MS = 1000


def make_client(scene: str | None):
    """The real service, or the fixture's stand-in when there is a scene."""
    return mods.FakeModsClient(scene) if scene is not None else mods.ModsClient()


def _text(value: str, role: str, *, muted: bool = False, wrap: bool = True) -> Gtk.Label:
    label = Gtk.Label(label=value, xalign=0, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR)
    return apply_type(label, role, muted=muted)


class ModsController:
    def __init__(self, client, *, center: Callable[[], object], toast: Callable[[str, str], None],
                 changed: Callable[[], None], open_sheet: bool = False) -> None:
        self.client = client
        self._center = center
        self.toast = toast
        self.changed = changed
        self.mods: tuple[mods.Mod, ...] = ()
        self.transaction: mods.Transaction | None = None
        self.loaded = False
        self.unavailable = False
        self.list_error = ""
        #: Mod name → what went wrong last time, until the next action on it.
        self.failures: dict[str, str] = {}
        self.selected = ""
        self.delete_data = False
        self._open_sheet = open_sheet
        self._poll = 0
        self._listing = False
        self._views: dict[str, tuple[ProgressLine, Gtk.Label]] = {}
        self._closed = False

    # ── the service ───────────────────────────────────────────────────────

    def load(self) -> None:
        if self._listing or self._closed:
            return
        self._listing = True
        self.client.list(self._listed)

    def _listed(self, value, error) -> None:
        self._listing = False
        if self._closed:
            return
        self.loaded = True
        if error is not None:
            self.unavailable = error.absent
            self.list_error = "" if error.absent else error.message
            self.mods = ()
            self.changed()
            return
        self.unavailable, self.list_error = False, ""
        self.mods, transaction = value
        if transaction is not None:
            if transaction.running:
                self.transaction = transaction
                self._follow()
            else:
                if transaction.result in ("failed", "rolled-back") and self.transaction is None:
                    # Depot was closed (or the person left) while it ran: say what happened.
                    self.failures.setdefault(transaction.mod, mods.failure_words(transaction))
                self.transaction = None
        else:
            self.transaction = None
        if not any(mod.name == self.selected for mod in self.mods):
            self.selected = self.mods[0].name if self.mods else ""
        self.changed()
        if self._open_sheet:
            self._open_sheet = False
            GLib.idle_add(lambda: (self.open_remove_sheet(), False)[1])

    def _follow(self) -> None:
        """Ask how the transaction is doing once a second while it runs."""
        if self._poll or self._closed:
            return
        self._poll = GLib.timeout_add(POLL_MS, self._ask)

    def _ask(self) -> bool:
        self._poll = 0
        self.client.transaction(self._answered)
        return GLib.SOURCE_REMOVE

    def _answered(self, value, error) -> None:
        if self._closed:
            return
        watched = self.transaction
        if error is not None:
            # The service went away mid-way (it restarts, or the bus does): read the list again.
            self.transaction = None
            if watched is not None and not error.absent:
                self.failures[watched.mod] = error.message
            self.load()
            return
        if value is None or (watched is not None and value.id != watched.id and not value.running):
            self.transaction = None
            self.load()
            return
        self.transaction = value
        if value.running:
            self._show_progress(value)
            self._follow()
            return
        self.transaction = None
        title = self._title(value.mod)
        if value.result == "done":
            self.failures.pop(value.mod, None)
            self.toast(mods.finished_words(title, value.mod, value), "done")
        else:
            self.failures[value.mod] = mods.failure_words(value)
        self.load()

    def _title(self, name: str) -> str:
        return next((mod.title for mod in self.mods if mod.name == name), name)

    def _started(self, mod: mods.Mod, action: str, delete_data: bool):
        def started(value, error) -> None:
            if self._closed:
                return
            if error is not None:
                self.transaction = None
                if error.absent:
                    self.unavailable = True
                else:
                    self.failures[mod.name] = error.message
                self.changed()
                return
            self.transaction = mods.Transaction(str(value), mod.name, action, "Starting…", 0.0, "running",
                                                delete_data=delete_data)
            self.changed()
            self._follow()
        return started

    def remove(self, name: str, delete_data: bool) -> None:
        mod = self._mod(name)
        if mod is None or self.busy:
            return
        self.failures.pop(name, None)
        # Off until the service answers: a second press must not start a second transaction.
        self.transaction = mods.Transaction("", name, "remove", "Waiting for permission", 0.0, "running",
                                            delete_data=delete_data)
        self.changed()
        self.client.remove(name, delete_data, self._started(mod, "remove", delete_data))

    def reinstall(self, name: str) -> None:
        mod = self._mod(name)
        if mod is None or self.busy:
            return
        self.failures.pop(name, None)
        self.transaction = mods.Transaction("", name, "reinstall", "Waiting for permission", 0.0, "running")
        self.changed()
        self.client.reinstall(name, self._started(mod, "reinstall", False))

    def close(self) -> None:
        self._closed = True
        if self._poll:
            GLib.source_remove(self._poll)
            self._poll = 0
        self.client.close()

    @property
    def busy(self) -> bool:
        return self.transaction is not None and self.transaction.running

    def _mod(self, name: str) -> mods.Mod | None:
        return next((mod for mod in self.mods if mod.name == name), None)

    # ── drawing ───────────────────────────────────────────────────────────

    def build(self) -> Gtk.Widget:
        """The cards (no page title: each window draws its own)."""
        self._views.clear()
        if not self.loaded:
            self.load()
            return _text("Reading Mods…", "body", muted=True)
        if self.unavailable:
            return EmptyState(mods.UNAVAILABLE, "", icons.icon_name(ICON), compact=True)
        if self.list_error:
            return EmptyState("Depot could not read the Mods", self.list_error, icons.icon_name("circle-alert"),
                              compact=True, primary=("Try again", self.retry))
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for mod in self.mods:
            column.append(self._card(mod))
        return column

    def retry(self) -> None:
        self.loaded, self.list_error = False, ""
        self.changed()

    def _card(self, mod: mods.Mod) -> Gtk.Widget:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head = Gtk.Box(spacing=12)
        glyph = icons.image(ICON, pixel_size=24)
        glyph.set_valign(Gtk.Align.START)
        head.append(glyph)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        words.append(_text(mod.title, "title-2"))
        if mod.summary:
            words.append(_text(mod.summary, "body"))
        words.append(_text(mods.status_words(mod), "caption", muted=True))
        head.append(words)
        body.append(head)
        running = self.transaction if self.busy and self.transaction.mod == mod.name else None
        if running is not None:
            step = _text(running.step or "Working…", "caption", muted=True)
            line = ProgressLine(running.progress, label=running.step or "Working")
            line.set_margin_top(8)
            body.append(line)
            body.append(step)
            self._views[mod.name] = (line, step)
        elif mod.name in self.failures:
            problem = Gtk.Box(spacing=8)
            problem.set_margin_top(8)
            alert = icons.image("circle-alert", pixel_size=16)
            alert.set_valign(Gtk.Align.START)
            problem.append(alert)
            problem.append(_text(self.failures[mod.name], "body"))
            body.append(problem)
        card = Card(body)
        card.update_property([Gtk.AccessibleProperty.LABEL], [mod.title])
        if len(self.mods) > 1:
            pick = Gtk.GestureClick()
            pick.connect("released", lambda *_a, name=mod.name: self.select(name))
            card.add_controller(pick)
        return card

    def select(self, name: str) -> None:
        if name != self.selected:
            self.selected = name
            self.changed()

    def _show_progress(self, transaction: mods.Transaction) -> None:
        view = self._views.get(transaction.mod)
        if view is None:
            self.changed()
            return
        line, step = view
        line.set_fraction(transaction.progress)
        step.set_label(transaction.step or "Working…")

    def bar_items(self) -> list:
        mod = self._mod(self.selected)
        if mod is None or self.unavailable:
            return []
        busy = self.busy
        if mods.action_for(mod) == "remove":
            return [BarAction("trash-2", "Uninstall", on_activate=lambda: self.open_remove_sheet(mod.name),
                              tooltip=f"Uninstall {mod.title}", sensitive=not busy, keep_label=True,
                              key=f"mods-remove:{mod.name}")]
        return [BarAction("rotate-ccw", "Reinstall", on_activate=lambda: self.reinstall(mod.name),
                          tooltip=f"Reinstall {mod.title}", primary=True, sensitive=not busy, keep_label=True)]

    # ── the remove sheet: the bar grows ───────────────────────────────────

    def open_remove_sheet(self, name: str = "") -> None:
        mod = self._mod(name or self.selected)
        center = self._center()
        if mod is None or center is None or self.busy or mods.action_for(mod) != "remove":
            return
        center.grow(f"mods-remove:{mod.name}", lambda: self.remove_sheet(mod), wide=True)

    def remove_sheet(self, mod: mods.Mod) -> Gtk.Widget:
        from luma_appkit.bar_panel import PanelConfirm, PanelSwitch
        self.delete_data = False
        sheet = PanelConfirm(title=f"Uninstall {mod.title}?", body=mods.sheet_body(mod, False), action="Uninstall",
                             on_confirm=lambda: self.remove(mod.name, self.delete_data))
        title = sheet.get_first_child()
        body = title.get_next_sibling()

        def toggled(active: bool) -> None:
            self.delete_data = active
            words = mods.sheet_body(mod, active)
            body.set_label(words)
            sheet.update_property([Gtk.AccessibleProperty.DESCRIPTION], [words])

        label, subtitle = mods.delete_label(mod)
        switch = PanelSwitch("trash-2", label, subtitle=subtitle, active=False, on_toggle=toggled)
        sheet.insert_child_after(switch, body)
        sheet.delete_switch = switch
        return sheet
