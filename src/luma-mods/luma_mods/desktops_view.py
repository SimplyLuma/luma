# SPDX-License-Identifier: Apache-2.0
"""The Desktops section of Mods: Prairie and each desktop Mod on this computer, one card each.

A card holds the desktop's name, one line about it, its state, and its one switch. Turning it on or off
is the whole action: no sheet, no question, no password. While the change runs the card shows the step
and a ProgressLine and every switch is off; the end is a toast, and a failure stays on the card in the
service's words ("Nothing was changed"). The desktop the window runs in can't be turned off from inside
it: its switch is off and the card says it is in use.

A turned-on Mod's card has Use now: a confirmation sheet, then the service's UseDesktop (its session for
the next sign-in, and this session ends). Inside a Mod's session, Prairie's card has Use Prairie. Neither is
shown where the service can't do it (a Luma before UseDesktop): the desktop is then picked at sign-in.

On a phone (presentation profile "mobile") the service lists only the Mods made for it, mobile shells,
and the section is titled Shells (one column of cards, the switch at each card's end). A tablet lists
desktops and shells.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from luma_appkit import Button, Card, Confirm, ProgressLine, SectionLabel, Switch, apply_type, icons  # noqa: E402

from . import desktops as model  # noqa: E402

ICON = "monitor"
POLL_MS = 700
RETRY_MS = 3000


def _text(value: str, role: str, *, muted: bool = False) -> Gtk.Label:
    label = Gtk.Label(label=value, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    return apply_type(label, role, muted=muted)


def has_gallery(shells: bool, held: str, desktops) -> bool:
    """The gallery is for a system that can keep apps open while the desktop changes; an older one keeps its list."""
    return not shells and (bool(held) or any(desktop.keeps_apps for desktop in desktops))


class DesktopsSection:
    """Reads the desktops, switches one, follows the change. `changed()` asks the window to redraw the
    sections (build() again); `toast(text)` says how a change ended."""

    def __init__(self, client, *, changed: Callable[[], None], toast: Callable[[str], None],
                 environ=None) -> None:
        import os
        self.client = client
        self.changed = changed
        self.toast = toast
        self.environ = os.environ if environ is None else environ
        self.desktops: tuple[model.Desktop, ...] = ()
        self.transaction: model.Transaction | None = None
        self.failures: dict[str, str] = {}
        self.loaded = False
        self.unavailable = False
        self.shells = False
        self.can_use = False
        self._listing = False
        self._poll = 0
        self._closed = False
        self.held = ""
        self._views: dict[str, tuple[ProgressLine, Gtk.Label]] = {}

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
        if error is not None:
            if error.absent:
                # No service here (a phone, an older Luma): the section is left out.
                self.loaded, self.unavailable, self.desktops = True, True, ()
                self.changed()
            else:
                # Busy or briefly gone (a change reloads the managers and buses): keep what the cards show
                # and ask again.
                self._retry()
            return
        self.loaded = True
        self.unavailable = False
        self.desktops, transaction = value
        self.shells = getattr(value, "shells", False)
        self.can_use = getattr(value, "use", False)
        if transaction is not None and transaction.running and self._desktop(transaction.mod) is not None:
            self.transaction = transaction
            self._follow()
        else:
            if transaction is not None and transaction.result in ("failed", "rolled-back") \
                    and self.transaction is None and self._desktop(transaction.mod) is not None:
                self.failures.setdefault(transaction.mod, model.failure_words(transaction))
            self.transaction = None
        self.changed()

    def _retry(self) -> None:
        if self._closed or self._poll:
            return

        def again() -> bool:
            self._poll = 0
            self.load()
            return GLib.SOURCE_REMOVE

        self._poll = GLib.timeout_add(RETRY_MS, again)

    def _follow(self) -> None:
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
            self.transaction = None
            if watched is not None and not error.absent:
                self.failures[watched.mod] = error.message
            self.load()
            return
        if value is None or (watched is not None and watched.id and value.id != watched.id and not value.running):
            self.transaction = None
            self.load()
            return
        self.transaction = value
        if value.running:
            self._show_progress(value)
            self._follow()
            return
        self.transaction = None
        desktop = self._desktop(value.mod)
        title = desktop.title if desktop is not None else value.mod
        if value.result == "done":
            self.failures.pop(value.mod, None)
            self.toast(model.finished_words(title, value))
        else:
            self.failures[value.mod] = model.failure_words(value)
        self.load()

    def switch(self, name: str, on: bool) -> None:
        desktop = self._desktop(name)
        if desktop is None or self.busy or desktop.on == on and not desktop.needs_repair:
            return
        self.failures.pop(name, None)
        action = "reinstall" if on else "remove"
        # Every switch is off until the service answers: a second flick must not start a second change.
        self.transaction = model.Transaction("", name, action, "Starting", 0.0, "running")
        self.changed()

        def started(value, error) -> None:
            if self._closed:
                return
            if error is not None:
                self.transaction = None
                self.failures[name] = error.message
                self.load()
                return
            self.transaction = model.Transaction(str(value), name, action, "Starting", 0.0, "running")
            self._follow()

        self.client.switch(name, on, started)

    def use(self, where: Gtk.Widget, name: str, title: str) -> None:
        """Use now (a Mod) or Use Prairie: the sheet, then UseDesktop. Where desktops change under open apps
        the gallery does it."""
        if model.held_now():
            self.open_gallery()
            return
        question, line = model.use_words(title)
        Confirm.ask(where, title=question, body=line, icon="log-out", destructive=False,
                    action="Use Prairie" if name == "prairie" else "Use now",
                    on_confirm=lambda _checked: self._use(name, title))

    def _use(self, name: str, title: str) -> None:
        def answered(_value, error) -> None:
            if error is not None and not self._closed:
                self.toast(f"Luma could not switch to {title}. {error.message}")

        self.client.use(name, answered)

    def close(self) -> None:
        self._closed = True
        if self._poll:
            GLib.source_remove(self._poll)
            self._poll = 0
        self.client.close()

    @property
    def busy(self) -> bool:
        return self.transaction is not None and self.transaction.running

    def _desktop(self, name: str) -> model.Desktop | None:
        return next((desktop for desktop in self.desktops if desktop.name == name), None)

    def _show_progress(self, transaction: model.Transaction) -> None:
        view = self._views.get(transaction.mod)
        if view is None:
            self.changed()
            return
        line, step = view
        line.set_fraction(transaction.progress)
        step.set_label(transaction.step or "Working")

    # ── drawing ───────────────────────────────────────────────────────────

    def build(self, *, only_on: bool = False) -> Gtk.Widget | None:
        """The section (heading and cards), or None when there is nothing to show: no desktop Mods here
        (a phone, or a computer without any), or, with `only_on`, none turned on."""
        self._views.clear()
        self.held = model.held_now()
        if not self.loaded:
            self.load()
            return None
        desktops = [desktop for desktop in self.desktops if desktop.on or not only_on]
        if self.unavailable or not desktops:
            return None
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        section.append(SectionLabel("Shells" if self.shells else "Desktops", variant="content"))
        if not only_on:
            section.append(_text(("Turn one on, then use it now or pick it when you sign in." if self.can_use else
                                  "Turn one on, then pick it when you sign in.") + " Prairie is always there.",
                                 "body", muted=True))
        if not only_on:
            if has_gallery(self.shells, self.held, self.desktops):
                section.append(self._gallery_button())
            section.append(self._prairie())
            if has_gallery(self.shells, self.held, self.desktops):
                section.append(self._keeping())
        for desktop in desktops:
            section.append(self._card(desktop))
        return section

    def _gallery_button(self) -> Gtk.Widget:
        button = Button("See the desktops", variant="fill", size="md", icon=ICON)
        button.set_halign(Gtk.Align.START)
        button.connect("clicked", lambda _b: self.open_gallery())
        return button

    def open_gallery(self) -> None:
        from . import desktop_change
        desktop_change.start()

    def _head(self, title: str, summary: str, status: str) -> tuple[Gtk.Box, Gtk.Box]:
        head = Gtk.Box(spacing=12)
        glyph = icons.image(ICON, pixel_size=24)
        glyph.set_valign(Gtk.Align.START)
        head.append(glyph)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        words.append(_text(title, "title-2"))
        if summary:
            words.append(_text(summary, "body"))
        words.append(_text(status, "caption", muted=True))
        head.append(words)
        return head, words

    def _current(self, desktop: model.Desktop) -> bool:
        return desktop.name == self.held if self.held else desktop.current(self.environ)

    def _prairie(self) -> Gtk.Widget:
        current = not any(self._current(desktop) for desktop in self.desktops)
        head, words = self._head(model.PRAIRIE, "Luma's own shell." if self.shells else "Luma's own desktop.",
                                 "In use now" if current else "Always on")
        if not current and self.can_use:
            self._use_button(words, "prairie", model.PRAIRIE, "Use Prairie")
        card = Card(head)
        card.update_property([Gtk.AccessibleProperty.LABEL], [model.PRAIRIE])
        return card

    def _keeping(self) -> Gtk.Widget:
        """Whether apps stay open when the desktop changes: what is true now, and the switch for the next sign-in."""
        on = model.wants_kept()
        head, _words = self._head("Keep apps open", "", model.kept_words(on, bool(self.held), model.why_not_held()))
        switch = Switch(active=on, label="Keep apps open when the desktop changes")
        switch.connect("notify::active", lambda widget, _p: GLib.idle_add(lambda: self._keep(widget.get_active()) and False))
        head.append(switch)
        card = Card(head)
        card.update_property([Gtk.AccessibleProperty.LABEL], ["Keep apps open"])
        return card

    def _keep(self, on: bool) -> None:
        def answered(_value, error) -> None:
            if not self._closed:
                if error is not None:
                    self.toast(error.message)
                self.changed()

        self.client.set_keep_apps(on, answered)

    def _use_button(self, words: Gtk.Box, name: str, title: str, label: str) -> None:
        button = Button(label, variant="fill", size="sm", icon="log-out")
        button.set_halign(Gtk.Align.START)
        button.set_margin_top(6)
        button.connect("clicked", lambda widget: self.use(widget, name, title))
        words.append(button)

    def _card(self, desktop: model.Desktop) -> Gtk.Widget:
        current = self._current(desktop)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        left_out = model.left_out(desktop.name)
        head, words = self._head(desktop.title, desktop.summary, model.status_words(desktop, current, left_out))
        running = self.transaction if self.busy and self.transaction.mod == desktop.name else None
        shown = desktop.on and not desktop.needs_repair
        if running is not None:
            shown = running.turning_on
        locked = self.busy or (desktop.on and (current or desktop.in_use) and not desktop.needs_repair)
        switch = Switch(active=shown, label=f"{desktop.title} on")
        switch.set_sensitive(not locked)
        # The section is drawn again from the handler's change: not inside the switch's own signal.
        switch.connect("notify::active", lambda widget, _p, name=desktop.name: GLib.idle_add(
            lambda: self.switch(name, widget.get_active()) and False))
        head.append(switch)
        body.append(head)
        if self.can_use and desktop.on and not desktop.needs_repair and not current and not self.busy:
            self._use_button(words, desktop.name, desktop.title, "Try again" if left_out else "Use now")
        if running is not None:
            line = ProgressLine(running.progress, label=running.step or "Working")
            line.set_margin_top(8)
            step = _text(running.step or "Working", "caption", muted=True)
            body.append(line)
            body.append(step)
            self._views[desktop.name] = (line, step)
        elif desktop.name in self.failures:
            problem = Gtk.Box(spacing=8)
            problem.set_margin_top(8)
            alert = icons.image("circle-alert", pixel_size=16)
            alert.set_valign(Gtk.Align.START)
            problem.append(alert)
            problem.append(_text(self.failures[desktop.name], "body"))
            body.append(problem)
        card = Card(body)
        card.update_property([Gtk.AccessibleProperty.LABEL], [desktop.title])
        return card
