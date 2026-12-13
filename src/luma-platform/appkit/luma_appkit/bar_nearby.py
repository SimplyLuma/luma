# SPDX-License-Identifier: Apache-2.0
"""LumaUI: Nearby in the share sheet (ADR-059; the service is org.projectluma.Nearby1.Hand).

Choosing the Nearby target shows what is sent, then the devices around you in
trust order (My devices, Contacts, Everyone), then Use a code. One row per
device, whatever reaches it; the row never names a protocol. A tap sends and
the row's trailing slot shows the transfer (a ring, then a check); a second tap
cancels. Contacts and everyone must accept first ("Waiting for them to
accept"). Discovery is held while the list is open ("Looking").

    service = NearbyService()                 # watches the bus name; `available` is False without it
    view = NearbyView(service, items=[{"path": "/home/me/Pictures/a.jpg"}], title="3 photos", subtitle="14 MB")

The share sheet does this itself for a `ShareSubject` with `items`.
CSS: luma-appkit-bar.css, `/* LumaUI: Nearby */`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from ._weakly import weakly
from . import icons, lumaui  # noqa: E402
from .content_cards import PersonAvatar  # noqa: E402

__all__ = ["BUS_NAME", "OBJECT_PATH", "INTERFACE", "GROUPS", "NearbyPeer", "NearbySends", "NearbyService",
           "NearbyView", "nearby_items"]

BUS_NAME = "org.projectluma.Nearby1.Hand"
OBJECT_PATH = "/org/projectluma/Nearby1"
INTERFACE = "org.projectluma.Nearby1.Hand"
#: (trust, heading) in the order the list shows them.
GROUPS = (("my-device", "My devices"), ("contact", "Contacts"), ("everyone", "Everyone"))
GLYPHS = {"phone": "smartphone", "tablet": "tablet", "computer": "laptop", "tv": "tv"}
CODE_SECONDS = 120


def nearby_items(items: Sequence[dict]) -> GLib.Variant:
    """Send's `aa{sv}`: each item has exactly one of "path", "text" or "uri"; "name" and "mime" are optional."""
    out = []
    for item in items:
        kinds = [k for k in ("path", "text", "uri") if k in item]
        if len(kinds) != 1:
            raise ValueError(f"a Nearby item has one of path, text or uri: {item!r}")
        out.append({k: GLib.Variant("s", str(v)) for k, v in item.items() if k in ("path", "text", "uri", "name", "mime")})
    return GLib.Variant("aa{sv}", out)


@dataclass(frozen=True)
class NearbyPeer:
    """A device from GetPeers/PeersChanged. `contact` (optional) is the person's name for a contact's device;
    `away` (optional) marks one of your devices reached over the internet."""

    id: str
    name: str
    kind: str = "unknown"
    trust: str = "everyone"
    verified: bool = False
    contact: str = ""
    away: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "NearbyPeer":
        trust = str(d.get("trust", "everyone"))
        if trust not in [t for t, _ in GROUPS]:
            trust = "everyone"
        return cls(str(d.get("id", "")), str(d.get("name", "")) or "Unnamed device", str(d.get("kind", "unknown")),
                   trust, bool(d.get("verified", False)), str(d.get("contact", "")), bool(d.get("away", False)))

    @property
    def title(self) -> str:
        return self.contact or self.name

    @property
    def line(self) -> str:
        if self.trust == "everyone":
            return "Not verified"
        if self.trust == "contact":
            return f"{self.name} · nearby" if self.contact else "Nearby"
        return "Over the internet" if self.away else "Nearby"

    @property
    def glyph(self) -> str:
        return GLYPHS.get(self.kind, "smartphone")


def group_peers(peers: Sequence[NearbyPeer]) -> list[tuple[str, list[NearbyPeer]]]:
    """(heading, peers) for each non-empty group, in trust order; peers keep the service's order."""
    return [(heading, [p for p in peers if p.trust == trust]) for trust, heading in GROUPS
            if any(p.trust == trust for p in peers)]


@dataclass
class _Send:
    state: str = ""          # "" | waiting | sending | sent | declined | failed
    fraction: float = 0.0
    transfer: str = ""


@dataclass
class NearbySends:
    """Which peer is being sent to and how far along, from taps, Progress and Finished (no GTK)."""

    sends: dict[str, _Send] = field(default_factory=dict)

    def state(self, peer_id: str) -> tuple[str, float]:
        s = self.sends.get(peer_id)
        return (s.state, s.fraction) if s else ("", 0.0)

    def busy(self, peer_id: str) -> str:
        """The transfer to cancel when this peer's row is tapped again, else ""."""
        s = self.sends.get(peer_id)
        return s.transfer if s and s.state in ("waiting", "sending") else ""

    def started(self, peer: NearbyPeer, transfer: str) -> None:
        # Your own devices take it at once; anyone else is asked first.
        self.sends[peer.id] = _Send("sending" if peer.trust == "my-device" else "waiting", 0.0, transfer)

    def cancelled(self, peer_id: str) -> None:
        self.sends.pop(peer_id, None)

    def _peer_of(self, transfer: str) -> str:
        return next((pid for pid, s in self.sends.items() if s.transfer == transfer), "")

    def progress(self, transfer: str, done: int, total: int) -> str:
        pid = self._peer_of(transfer)
        if pid:
            s = self.sends[pid]
            if s.state in ("waiting", "sending") and (done > 0 or s.state == "sending"):
                s.state, s.fraction = "sending", (min(1.0, done / total) if total else 0.0)
        return pid

    def finished(self, transfer: str, outcome: str) -> str:
        pid = self._peer_of(transfer)
        if pid:
            if outcome == "cancelled":
                self.sends.pop(pid)
            else:
                s = self.sends[pid]
                s.state = {"sent": "sent", "declined": "declined"}.get(outcome, "failed")
                s.fraction = 1.0 if outcome == "sent" else 0.0
        return pid

    @staticmethod
    def words(state: str, fraction: float) -> str:
        return {"waiting": "Waiting for them to accept", "sending": f"Sending · {round(fraction * 100)}%",
                "sent": "Sent", "declined": "They said no", "failed": "Didn't send"}.get(state, "")


class NearbyService:
    """org.projectluma.Nearby1.Hand on the session bus. `on_available(bool)` follows the bus name; peer,
    progress and finished callbacks follow its signals. Calls made while the name is absent do nothing."""

    def __init__(self, *, bus_type: Gio.BusType = Gio.BusType.SESSION, connection: Gio.DBusConnection | None = None) -> None:
        self.proxy: Gio.DBusProxy | None = None
        self.available = False
        self.listeners: list[object] = []
        self._holding = 0
        self._cancel = Gio.Cancellable()
        if connection is not None:
            self._watch = Gio.bus_watch_name_on_connection(connection, BUS_NAME, Gio.BusNameWatcherFlags.NONE,
                                                           self._appeared, self._vanished)
        else:
            self._watch = Gio.bus_watch_name(bus_type, BUS_NAME, Gio.BusNameWatcherFlags.NONE,
                                             self._appeared, self._vanished)

    def listen(self, listener: object) -> None:
        """A listener has any of available(bool), peers(list), progress(id, done, total), finished(id, outcome)."""
        self.listeners.append(listener)

    def forget(self, listener: object) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)

    def _emit(self, name: str, *args) -> None:
        for listener in list(self.listeners):
            fn = getattr(listener, name, None)
            if fn is not None:
                fn(*args)

    def _appeared(self, connection: Gio.DBusConnection, _name: str, owner: str) -> None:
        Gio.DBusProxy.new(connection, Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, None, owner, OBJECT_PATH,
                          INTERFACE, self._cancel, self._proxied)

    def _proxied(self, _source, result) -> None:
        try:
            self.proxy = Gio.DBusProxy.new_finish(result)
        except GLib.Error:
            return
        self.proxy.connect("g-signal", self._signal)
        self.available = True
        self._emit("available", True)
        if self._holding:
            self._call("StartDiscovery")

    def _vanished(self, _connection, _name: str) -> None:
        was = self.available
        self.proxy, self.available = None, False
        if was:
            self._emit("available", False)

    def _signal(self, _proxy, _sender, signal: str, params: GLib.Variant) -> None:
        args = params.unpack()
        if signal == "PeersChanged":
            self._emit("peers", [NearbyPeer.from_dict(p) for p in args[0]])
        elif signal == "Progress":
            self._emit("progress", args[0], int(args[1]), int(args[2]))
        elif signal == "Finished":
            self._emit("finished", args[0], args[1])

    def _call(self, method: str, params: GLib.Variant | None = None,
              done: Callable[[object | None, GLib.Error | None], None] | None = None) -> None:
        if self.proxy is None:
            if done is not None:
                done(None, GLib.Error.new_literal(Gio.io_error_quark(), "Nearby isn't running", Gio.IOErrorEnum.NOT_FOUND))
            return

        def finish(proxy, result):
            try:
                value = proxy.call_finish(result)
            except GLib.Error as error:
                if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED) and done is not None:
                    done(None, error)
                return
            if done is not None:
                done(value.unpack() if value is not None else None, None)

        self.proxy.call(method, params, Gio.DBusCallFlags.NONE, -1, self._cancel, finish)

    def hold_discovery(self) -> None:
        """StartDiscovery; reference counted by the service per caller, so one hold per open list."""
        self._holding += 1
        if self._holding == 1:
            self._call("StartDiscovery")

    def release_discovery(self) -> None:
        if self._holding:
            self._holding -= 1
            if not self._holding:
                self._call("StopDiscovery")

    def get_peers(self, done: Callable[[list[NearbyPeer]], None]) -> None:
        self._call("GetPeers", None, lambda v, e: done([] if e or v is None else [NearbyPeer.from_dict(p) for p in v[0]]))

    def send(self, peer_id: str, items: Sequence[dict], done: Callable[[str, GLib.Error | None], None]) -> None:
        self._call("Send", GLib.Variant.new_tuple(GLib.Variant("s", peer_id), nearby_items(items)),
                   lambda v, e: done(v[0] if v else "", e))

    def cancel(self, transfer: str) -> None:
        self._call("Cancel", GLib.Variant("(s)", (transfer,)))

    def show_code(self, done: Callable[[str, GLib.Error | None], None]) -> None:
        self._call("ShowCode", None, lambda v, e: done(v[0] if v else "", e))

    def close(self) -> None:
        if self._holding:
            self._holding = 1
            self.release_discovery()
        self._cancel.cancel()
        Gio.bus_unwatch_name(self._watch)
        self.listeners.clear()


class _Ring(Gtk.DrawingArea):
    """The transfer ring in a row's trailing slot: a faint track and the done part, in the row's ink."""

    __gtype_name__ = "LumaUINearbyRing"

    def __init__(self, fraction: float = 0.0) -> None:
        super().__init__(content_width=22, content_height=22, accessible_role=Gtk.AccessibleRole.PROGRESS_BAR)
        self.add_css_class("lumaui-nearby-ring")
        self.fraction = fraction
        self.set_draw_func(weakly(self._draw))

    def set_fraction(self, fraction: float) -> None:
        self.fraction = max(0.0, min(1.0, fraction))
        self.queue_draw()

    def _draw(self, _area, cr, width: int, height: int) -> None:
        import math
        color = self.get_color()
        r = min(width, height) / 2 - 1.25
        cx, cy = width / 2, height / 2
        cr.set_line_width(2.5)
        cr.set_source_rgba(color.red, color.green, color.blue, color.alpha * 0.18)
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.stroke()
        if self.fraction > 0:
            cr.set_line_cap(1)  # round
            cr.set_source_rgba(color.red, color.green, color.blue, color.alpha)
            cr.arc(cx, cy, r, -math.pi / 2, -math.pi / 2 + 2 * math.pi * self.fraction)
            cr.stroke()


class NearbyView(Gtk.Box):
    """The Nearby list. `on_back` returns to the share targets (hidden in a phone drawer)."""

    __gtype_name__ = "LumaUINearbyView"

    def __init__(self, service: NearbyService, *, items: Sequence[dict], title: str, subtitle: str = "",
                 picture: Gdk.Paintable | None = None, icon: str | None = None, image: bool = False,
                 on_back: Callable[[], None] | None = None, phone: bool = False) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("lumaui-nearby")
        lumaui.set_css_class(self, "phone", phone)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Nearby"])
        self.service, self.items, self.on_back = service, list(items), on_back
        self.peer_list: list[NearbyPeer] = []
        self.sends = NearbySends()
        self.rows: dict[str, tuple[Gtk.Button, Gtk.Label, Gtk.Box]] = {}
        self.code = ""
        self._code_timer = 0
        self._open = True

        top = Gtk.Box()
        top.add_css_class("lumaui-nearby-top")
        self.back = Gtk.Button(visible=not phone and on_back is not None, valign=Gtk.Align.CENTER)
        self.back.add_css_class("lumaui-nearby-back")
        self.back.set_child(icons.image("chevron-left"))
        self.back.update_property([Gtk.AccessibleProperty.LABEL], ["Back"])
        self.back.connect("clicked", weakly(self, lambda self, _b: self.on_back and self.on_back()))
        top.append(self.back)
        heading = Gtk.Label(label="Nearby", xalign=0, hexpand=True)
        heading.add_css_class("lumaui-nearby-title")
        top.append(heading)
        self.looking = Gtk.Box(visible=False, valign=Gtk.Align.CENTER)
        self.looking.add_css_class("lumaui-nearby-looking")
        dot = Gtk.Box(valign=Gtk.Align.CENTER)
        dot.add_css_class("lumaui-nearby-dot")
        self.looking.append(dot)
        self.looking.append(Gtk.Label(label="Looking"))
        top.append(self.looking)
        self.append(top)

        what = Gtk.Box()
        what.add_css_class("lumaui-nearby-items")
        thumb = Gtk.Box(valign=Gtk.Align.CENTER, hexpand=False, overflow=Gtk.Overflow.HIDDEN)
        thumb.add_css_class("lumaui-nearby-thumb")
        if picture is not None:
            pic = Gtk.Picture(paintable=picture, content_fit=Gtk.ContentFit.COVER, can_shrink=True)
            pic.set_size_request(38, 38)
            thumb.append(pic)
        else:
            glyph = icons.image(icon if icon and "." not in icon else "image" if image else "file-text")
            glyph.set_hexpand(True)
            thumb.append(glyph)
        what.append(thumb)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        name = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        name.add_css_class("lumaui-nearby-items-title")
        words.append(name)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.END)
            sub.add_css_class("lumaui-nearby-items-sub")
            words.append(sub)
        what.append(words)
        self.append(what)

        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.groups.add_css_class("lumaui-nearby-groups")
        self.groups.set_visible(False)
        self.append(self.groups)
        self.code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.code_box.add_css_class("lumaui-nearby-list")
        self.append(self.code_box)
        self._draw_code()

        service.listen(self)
        service.hold_discovery()
        self.looking.set_visible(service.available)
        service.get_peers(self.peers_ready)

    # ── service callbacks ────────────────────────────────────────────────

    def available(self, on: bool) -> None:
        self.looking.set_visible(on and self._open)
        if on:
            self.service.get_peers(self.peers_ready)

    def peers_ready(self, peers: list[NearbyPeer]) -> None:
        if self._open:
            self.peers(peers)

    def peers(self, peers: list[NearbyPeer]) -> None:
        self._draw_peers(peers)

    def progress(self, transfer: str, done: int, total: int) -> None:
        pid = self.sends.progress(transfer, done, total)
        if pid:
            self._update_row(pid)

    def finished(self, transfer: str, outcome: str) -> None:
        pid = self.sends.finished(transfer, outcome)
        if pid:
            self._update_row(pid)

    # ── drawing ──────────────────────────────────────────────────────────

    def _draw_peers(self, peers: list[NearbyPeer]) -> None:
        self.peer_list = list(peers)
        self.rows.clear()
        child = self.groups.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.groups.remove(child)
            child = following
        for heading, members in group_peers(self.peer_list):
            label = Gtk.Label(label=heading, xalign=0)
            label.add_css_class("lumaui-nearby-heading")
            self.groups.append(label)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.LIST)
            card.add_css_class("lumaui-nearby-list")
            card.update_property([Gtk.AccessibleProperty.LABEL], [heading])
            for peer in members:
                card.append(self._row(peer))
            self.groups.append(card)
        self.groups.set_visible(self.groups.get_first_child() is not None)

    def _row(self, peer: NearbyPeer) -> Gtk.Widget:
        button = Gtk.Button()
        button.add_css_class("lumaui-nearby-row")
        lumaui.set_css_class(button, "unverified", peer.trust == "everyone")
        line = Gtk.Box()
        if peer.trust == "contact" and peer.contact:
            lead = PersonAvatar(peer.contact, 34)
            lead.add_css_class("lumaui-nearby-face")
        else:
            lead = Gtk.Box(valign=Gtk.Align.CENTER, hexpand=False)
            lead.add_css_class("lumaui-nearby-glyph")
            glyph = icons.image(peer.glyph)
            glyph.set_hexpand(True)
            lead.append(glyph)
        lead.set_valign(Gtk.Align.CENTER)
        line.append(lead)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        title = Gtk.Label(label=peer.title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("lumaui-nearby-row-title")
        words.append(title)
        small = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        small.add_css_class("lumaui-nearby-row-line")
        words.append(small)
        line.append(words)
        tail = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.END, hexpand=False)
        tail.add_css_class("lumaui-nearby-tail")
        line.append(tail)
        button.set_child(line)
        button.connect("clicked", weakly(self, lambda self, _b, p=peer: self.tapped(p)))
        self.rows[peer.id] = (button, small, tail)
        self._update_row(peer.id)
        return button

    def _update_row(self, peer_id: str) -> None:
        if peer_id not in self.rows:
            return
        peer = next((p for p in self.peer_list if p.id == peer_id), None)
        button, small, tail = self.rows[peer_id]
        state, fraction = self.sends.state(peer_id)
        small.set_label(NearbySends.words(state, fraction) or (peer.line if peer else ""))
        for cls in ("waiting", "sending", "sent", "declined", "failed"):
            lumaui.set_css_class(button, cls, state == cls)
        child = tail.get_first_child()
        if child is not None:
            tail.remove(child)
        if state in ("waiting", "sending"):
            ring = _Ring(0.06 if state == "waiting" else fraction)
            tail.append(ring)
        elif state == "sent":
            tail.append(icons.image("check"))
        elif peer is not None and peer.away:
            tail.append(icons.image("cloud"))
        tail.set_visible(tail.get_first_child() is not None)
        verb = "Cancel sending to" if state in ("waiting", "sending") else "Send to"
        button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                               [f"{verb} {peer.title if peer else ''}", small.get_label()])

    def tapped(self, peer: NearbyPeer) -> None:
        """Tap = send; tapping a row that is sending or waiting cancels it."""
        transfer = self.sends.busy(peer.id)
        if transfer:
            self.service.cancel(transfer)
            self.sends.cancelled(peer.id)
            self._update_row(peer.id)
            return

        def sent(transfer_id: str, error: GLib.Error | None) -> None:
            if error is not None or not transfer_id:
                self.sends.sends[peer.id] = _Send("failed")
            else:
                self.sends.started(peer, transfer_id)
            self._update_row(peer.id)

        self.service.send(peer.id, self.items, sent)

    def _draw_code(self) -> None:
        child = self.code_box.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.code_box.remove(child)
            child = following
        if not self.code:
            button = Gtk.Button()
            button.add_css_class("lumaui-nearby-row")
            line = Gtk.Box()
            lead = Gtk.Box(valign=Gtk.Align.CENTER, hexpand=False)
            lead.add_css_class("lumaui-nearby-glyph")
            glyph = icons.image("hash")
            glyph.set_hexpand(True)
            lead.append(glyph)
            line.append(lead)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
            title = Gtk.Label(label="Use a code", xalign=0)
            title.add_css_class("lumaui-nearby-row-title")
            small = Gtk.Label(label="For a device that can't see this one", xalign=0, ellipsize=Pango.EllipsizeMode.END)
            small.add_css_class("lumaui-nearby-row-line")
            words.append(title)
            words.append(small)
            line.append(words)
            button.set_child(line)
            button.update_property([Gtk.AccessibleProperty.LABEL], ["Use a code"])
            button.connect("clicked", weakly(self, lambda self, _b: self.service.show_code(self._code_ready)))
            self.code_box.append(button)
            return
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("lumaui-nearby-code")
        hint = Gtk.Label(label="On the other device, open Nearby and type this code.", xalign=0, wrap=True)
        hint.add_css_class("lumaui-nearby-code-hint")
        card.append(hint)
        wells = Gtk.Box(accessible_role=Gtk.AccessibleRole.LABEL)
        wells.add_css_class("lumaui-nearby-wells")
        wells.update_property([Gtk.AccessibleProperty.LABEL], [f"Code {' '.join(self.code)}"])
        for digit in self.code:
            well = Gtk.Label(label=digit)
            well.add_css_class("lumaui-nearby-well")
            wells.append(well)
        card.append(wells)
        note = Gtk.Label(label="It works once, for the next 2 minutes.", xalign=0)
        note.add_css_class("lumaui-nearby-code-note")
        card.append(note)
        self.code_box.append(card)

    def _code_ready(self, code: str, error: GLib.Error | None) -> None:
        if error is not None or not code or not self._open:
            return
        self.code = code
        self._draw_code()
        if self._code_timer:
            GLib.source_remove(self._code_timer)
        self._code_timer = GLib.timeout_add_seconds(CODE_SECONDS, self._code_expired)

    def _code_expired(self) -> bool:
        self._code_timer = 0
        self.code = ""
        if self._open:
            self._draw_code()
        return GLib.SOURCE_REMOVE

    def close(self) -> None:
        """Let go of discovery and the service's signals (the sheet calls this when it leaves the list)."""
        if not self._open:
            return
        self._open = False
        if self._code_timer:
            GLib.source_remove(self._code_timer)
            self._code_timer = 0
        self.service.forget(self)
        self.service.release_discovery()
