# SPDX-License-Identifier: Apache-2.0
"""The approval sheet: one request at a time, oldest first, in an ordinary LumaUI window.

It shows what the Shell's card shows (the source line, the question, the verified line or the device class, the
code in two groups, one sentence) with the same two answers at equal width. The window appears when a request
arrives and goes away when none is left; closing it answers nothing (the request stays with its service, which
times it out or keeps it as the Shell would) and it comes back with the next request.
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from luma_appkit import TextButton, TypeLabel, install_lumaui  # noqa: E402

from . import APP_ID  # noqa: E402
from .bus import GioBus  # noqa: E402
from .requests import Approvals, Request  # noqa: E402


def _set_words(button: Gtk.Button, words: str) -> None:
    """TextButton's words in place (its label_widget), and what a screen reader says."""
    button.label_widget.set_label(words)
    button.update_property([Gtk.AccessibleProperty.LABEL], [words])


def _phone() -> bool:
    try:
        from luma_appkit import lumaui
        return bool(lumaui.mobile_form_factor())
    except (ImportError, AttributeError):
        return False


class Sheet(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, approvals: Approvals) -> None:
        install_lumaui()
        self.phone = _phone()
        if self.phone:
            super().__init__(application=application, title="Approve")
        else:
            super().__init__(application=application, title="Approve", default_width=440, default_height=-1,
                             resizable=False)
        self.approvals = approvals
        self.request: Request | None = None
        self.dismissed: set[str] = set()
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=28, margin_end=28,
                       margin_bottom=24)
        self.kicker = TypeLabel("", role="label")
        self.title_label = TypeLabel("", role="sheet_title", wrap=True)
        self.line = TypeLabel("", role="caption", wrap=True)
        self.code = TypeLabel("", role="numeric")
        self.body = TypeLabel("", role="sheet_text", wrap=True)
        for label in (self.kicker, self.title_label, self.line, self.code, self.body):
            label.label.set_hexpand(True)
            body.append(label)
        size = "touch" if self.phone else "regular"
        self.decline = TextButton("Decline", size=size, on_click=lambda: self._answer(False))
        self.accept = TextButton("Accept", style="key", size=size, on_click=lambda: self._answer(True))
        if self.phone:
            buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=6)
            for button in (self.accept, self.decline):
                button.set_hexpand(True)
                buttons.append(button)
        else:
            # Equal width, neither the default: an Enter pressed by habit answers nothing.
            buttons = Gtk.Box(spacing=10, homogeneous=True, margin_top=6)
            buttons.append(self.decline)
            buttons.append(self.accept)
        body.append(buttons)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_title=False)
        header.add_css_class("flat")
        toolbar.add_top_bar(header)
        toolbar.set_content(Adw.Clamp(maximum_size=440, child=body))
        self.set_content(toolbar)
        self.connect("close-request", self._on_close)

    def show_request(self, request: Request | None) -> None:
        self.request = request
        if request is None:
            self.set_visible(False)
            return
        self.kicker.set_text(request.kicker)
        self.title_label.set_text(request.title)
        self.line.set_text(request.line)
        self.line.set_visible(bool(request.line))
        self.code.set_text(request.code)
        self.code.set_visible(bool(request.code))
        self.body.set_text(request.body)
        self.body.set_visible(bool(request.body))
        busy = request.key in self.approvals.busy
        self.accept.set_visible(bool(request.accept))
        _set_words(self.accept, request.waiting or request.accept or "Accept")
        self.accept.set_sensitive(not busy and not request.waiting)
        self.decline.set_visible(bool(request.decline))
        _set_words(self.decline, request.decline or "Decline")
        self.decline.set_sensitive(not busy)
        if request.key not in self.dismissed:
            self.present()

    def _answer(self, accept: bool) -> None:
        if self.request is not None:
            self.approvals.answer(self.request, accept)

    def _on_close(self, *_args) -> bool:
        if self.request is not None:
            self.dismissed.add(self.request.key)
        self.set_visible(False)
        return True


class Application(Adw.Application):
    def __init__(self) -> None:
        # The application id is the bus name the approver identity must own (luma-approvals.conf BusName=); a
        # second instance becomes a remote of this one and never takes it.
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.sheet: Sheet | None = None
        self.approvals: Approvals | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.hold()
        self.approvals = Approvals(GioBus(self.get_dbus_connection()), changed=self._changed,
                                   log=lambda message: print(f"luma-approvals: {message}", flush=True))
        self.sheet = Sheet(self, self.approvals)
        self.approvals.start()

    def do_activate(self) -> None:
        pending = self.approvals.pending if self.approvals else []
        if pending and self.sheet is not None:
            self.sheet.dismissed.discard(pending[0].key)
            self.sheet.show_request(pending[0])

    def _changed(self) -> None:
        GLib.idle_add(self._show_first)

    def _show_first(self) -> bool:
        if self.sheet is not None and self.approvals is not None:
            pending = self.approvals.pending
            self.sheet.show_request(pending[0] if pending else None)
        return GLib.SOURCE_REMOVE


def run() -> int:
    return Application().run(None)
