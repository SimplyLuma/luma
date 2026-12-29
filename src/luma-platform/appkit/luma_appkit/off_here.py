# SPDX-License-Identifier: Apache-2.0
"""OffHere: the line an app shows while its things stay on this device, with Turn On right there.

    self.sidebar.append_footer(OffHere("notes"))                    # above the sidebar's foot
    content.prepend(OffHere("notes", placement="row"))              # a phone: the first row of the list

It asks Luma Connect Sync by itself (GetHere) whether the app's service is on here, follows its changes, and takes no room
while it is on, while nobody is signed in, or while that isn't known. Turn On opens Luma Connect's page; nothing is turned
on without it. The person can close the line; it doesn't come back in that app on this device.
"""
from __future__ import annotations

import gettext
import json
import os
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

__all__ = ("OffHere", "off_here_text")

BUS, PATH = "org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1"


def N_(text: str) -> str:
    return text


#: Whole sentences for each device: other languages bend the noun.
TEXTS = {
    "notes": {"computer": N_("These notes are only on this computer."), "phone": N_("These notes are only on this phone."),
              "": N_("These notes are only on this device.")},
    "contacts": {"computer": N_("These contacts are only on this computer."), "phone": N_("These contacts are only on this phone."),
                 "": N_("These contacts are only on this device.")},
    "calendar": {"computer": N_("This calendar is only on this computer."), "phone": N_("This calendar is only on this phone."),
                 "": N_("This calendar is only on this device.")},
    # Not encrypted on Luma's server yet: off is the good answer, so the button is quiet and says what it does.
    "photos": {"computer": N_("Photos stay on this computer until they’re encrypted."), "phone": N_("Photos stay on this phone until they’re encrypted."),
               "": N_("Photos stay on this device until they’re encrypted.")},
    "photos-locks": {"computer": N_("These photos are only on this computer."), "phone": N_("These photos are only on this phone."),
                     "": N_("These photos are only on this device.")},      # ... and once they would be
}
TURN_ON, TURN_ON_ANYWAY, CLOSE = N_("Turn On"), N_("Turn On Anyway"), N_("Close")


def _(text: str) -> str:
    return gettext.dgettext("luma-appkit", text)


def off_here_text(service: str, noun: str) -> str:
    words = TEXTS[service]
    return _(words.get(noun, words[""]))


def _closed_file() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "luma-off-here.json"


def _closed() -> list:
    try:
        value = json.loads(_closed_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return value if isinstance(value, list) else []


class OffHere(Gtk.Box):
    """`placement`: "foot" (over a sidebar's foot), "row" (first in a phone's list) or "float" (over a page)."""

    __gtype_name__ = "LumaUIOffHere"

    def __init__(self, service: str, *, placement: str = "foot", ask: bool = True) -> None:
        from .content_controls import TextButton
        from .lumaui import device_noun
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL if placement == "float" else Gtk.Orientation.VERTICAL,
                         spacing=12 if placement == "float" else 10, visible=not ask)
        self.service, self._bus, self._watch, self._window = service, None, 0, None
        self.add_css_class("lumaui-off-here")
        self.add_css_class(placement)
        quiet = service == "photos"
        self.words = words = Gtk.Label(label=off_here_text(service, device_noun().removeprefix("this ")), xalign=0, wrap=True, hexpand=True)
        words.add_css_class("words")
        close = Gtk.Button(icon_name="lumaui-x-symbolic", valign=Gtk.Align.CENTER)
        close.add_css_class("close")
        close.update_property([Gtk.AccessibleProperty.LABEL], [_(CLOSE)])
        close.connect("clicked", lambda *_a: self.close())
        self.button = button = TextButton(_(TURN_ON_ANYWAY if quiet else TURN_ON), style="fill" if quiet else "key", on_click=self.turn_on)
        if placement == "float":
            for part in (words, button, close):
                self.append(part)
        else:
            line = Gtk.Box(spacing=8)
            line.append(words)
            line.append(close)
            self.append(line)
            self.append(button)
        if ask:
            self.connect("map", lambda *_a: self._ask())
            self.connect("realize", self._follow)
            self.connect("unrealize", self._leave)
            GLib.idle_add(lambda: (self._ask(), False)[1])

    @classmethod
    def in_sidebar(cls, sidebar, service: str) -> "OffHere":
        """At its place in a NavigationSidebar: over the foot, or on a phone, where the sidebar is the list, over its rows."""
        from .context import AppContext
        phone = AppContext.from_environment().device_class == "handheld"
        line = cls(service, placement="row" if phone else "foot")
        (sidebar.append_header if phone else sidebar.append_footer)(line)
        return line

    @classmethod
    def over(cls, overlay: Gtk.Overlay, service: str) -> "OffHere":
        """Over a page that has no sidebar foot, clear of the action bar."""
        line = cls(service, placement="float")
        line.set_halign(Gtk.Align.CENTER)
        line.set_valign(Gtk.Align.END)
        from .context import AppContext
        line.set_margin_bottom(100 if AppContext.from_environment().device_class == "handheld" else 84)     # a phone's bar is taller
        line.set_margin_start(16)
        line.set_margin_end(16)
        overlay.add_overlay(line)
        return line

    def _session(self):
        if self._bus is None:
            try:
                self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error:
                return None
        return self._bus

    def _follow(self, *_args) -> None:
        bus = self._session()
        if bus is not None and not self._watch:
            self._watch = bus.signal_subscribe(BUS, BUS, "StateChanged", PATH, None, Gio.DBusSignalFlags.NONE, lambda *_a: self._ask())

        window = self.get_root()
        if isinstance(window, Gtk.Window) and self._window is None:     # back from where it was turned on
            self._window = (window, window.connect("notify::is-active", lambda w, _p: w.is_active() and self._ask()))

    def _leave(self, *_args) -> None:
        if self._window is not None:
            self._window[0].disconnect(self._window[1])
            self._window = None
        if self._watch:
            self._bus.signal_unsubscribe(self._watch)
            self._watch = 0

    def _ask(self) -> None:
        bus = self._session()
        if bus is None or self.service in _closed():
            self.set_visible(False)
            return
        self._follow()

        def answered(connection, result) -> None:
            try:
                here = json.loads(connection.call_finish(result).unpack()[0])
            except (GLib.Error, ValueError):
                here = {}               # nobody signed in, or a system without it: nothing to say
            if self.service == "photos" and here.get("locks"):
                self._locks()
            self.set_visible(here.get("on") is False and not here.get("joining"))
        bus.call(BUS, PATH, BUS, "GetHere", GLib.Variant("(s)", (self.service,)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                 20000, None, answered)

    def _locks(self) -> None:
        """Photos turned on now go up encrypted: the line and its button are those of any app."""
        from .lumaui import device_noun
        self.words.set_label(off_here_text("photos-locks", device_noun().removeprefix("this ")))
        self.button.label_widget.set_label(_(TURN_ON))
        self.button.remove_css_class("fill")
        self.button.add_css_class("key")

    def turn_on(self, *_args) -> None:
        bus = self._session()
        if bus is not None:
            token = self.get_display().get_app_launch_context().get_startup_notify_id(None, []) or ""
            bus.call(BUS, PATH, BUS, "OpenConnect", GLib.Variant("(s)", (token,)), None, Gio.DBusCallFlags.NONE, 25000, None, None)

    def close(self, *_args) -> None:
        self.set_visible(False)
        path = _closed_file()
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(sorted({*_closed(), self.service})), encoding="utf-8")
        except OSError:
            pass                        # closed for this time only
