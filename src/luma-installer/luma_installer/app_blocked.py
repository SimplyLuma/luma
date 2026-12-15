# SPDX-License-Identifier: Apache-2.0
"""Say when an earlier "no" stops an application, and offer to undo it (ADR-052).

A stored "no" for the camera, the microphone, the location or the network is
never asked again, so the next use fails without a word. This is the way back:
``AppPermissions1`` emits ``Blocked(app, kind)``, the Shell shows its offer
card ("Player can't use the camera", Allow) when the person is using the
application and says so with ``BlockedShown``, and ``AnswerBlocked`` changes
the stored answer. Only the Shell is heard on either.

Who says an application was refused, never the application itself:

* camera, location: xdg-desktop-portal, when it answers from a stored "no"
  (``ReportBlocked``, taken from the owner of the portal's name only);
* microphone: WirePlumber, in the ``luma-application-refusals`` metadata
  (``data/pipewire/application-sound.lua``), which no application may write;
* network: nobody refuses anything, so it is said when the application opens
  its first window (``AppOpened``, from the Shell) with its network off.

A report counts only while the stored answer really is "no". It says nothing
for an answer given less than ``JUST_NOW`` ago and nothing a second time
within a day, or within a month of "Not now"; for the network, nothing until
it was on again in between. A new "no" starts afresh. The
Shell drops it for an application whose window is not the active one: windows
of X11 applications have no application ID outside the Shell (GetAppState of
the Background portal leaves them out), so the Shell is who can tell. What it
drops is not counted as said.
"""
from __future__ import annotations

import configparser
import time
from pathlib import Path

from . import app_identity

KINDS = ("camera", "microphone", "location", "network")
#: What xdg-desktop-portal answers itself, so only it can report it.
FROM_PORTAL = ("camera", "location")
PORTAL_NAME = "org.freedesktop.portal.Desktop"
JUST_NOW = 60.0
DAY = 24 * 60 * 60
#: After "Not now" the same card stays away this long.
DECLINED_FOR = 30 * DAY
#: luma / blocked-told: "camera@T", when the person was last told; "camera-declined@T", their last "Not now".
TOLD = "blocked-told"
METADATA = "luma-application-refusals"
#: A refusal older than this in the metadata was dealt with, or is from before this service started.
FRESH = 30


def is_no(kind: str, value: list[str]) -> bool:
    """A stored answer that refuses; an absent one, or "ask", is asked again by the portal."""
    if kind == "location":
        return len(value) >= 2 and value[0] == "NONE"
    if kind == "network":
        return value == ["off"]
    return value[:1] == ["no"]


def row(kind: str) -> tuple[str, str]:
    from . import app_permissions
    return (app_permissions.TABLE, "network") if kind == "network" else app_permissions.PORTAL_DEVICES[kind]


def refusals_in(batch, now: float | None = None) -> list[tuple[str, str]]:
    """The new refusals in one ``pw-dump`` batch: (application, kind)."""
    from . import app_media_ask
    now = time.time() if now is None else now
    found = []
    for app, value in app_media_ask.entries_in(batch, METADATA):
        at = value.get("at")
        if value.get("what") == "microphone" and isinstance(at, (int, float)) and abs(now - at) <= FRESH:
            found.append((app, "microphone"))
    return found


def _shared(path: Path) -> list[str] | None:
    """``shared=`` of a Flatpak's metadata or override; None when there is no such file."""
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    try:
        parser.read_string(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, configparser.Error):
        return None
    return [item.strip() for item in parser.get("Context", "shared", fallback="").split(";")]


def flatpak_roots(home: Path | None = None) -> tuple[Path, Path]:
    return ((home or Path.home()) / ".local/share/flatpak", Path("/var/lib/flatpak"))


def flatpak_declares_network(app: str, roots: tuple[Path, ...] | None = None) -> bool | None:
    """Whether a Flatpak's package asks for the network; None when it is not found."""
    for root in roots or flatpak_roots():
        shared = _shared(root / "app" / app / "current/active/metadata")
        if shared is not None:
            return "network" in shared
    return None


def flatpak_network_off(app: str, roots: tuple[Path, ...] | None = None) -> bool:
    """Whether a Flatpak that asks for the network is kept off it by the person's override."""
    roots = roots or flatpak_roots()
    return bool(flatpak_declares_network(app, roots)) and "!network" in (_shared(roots[0] / "overrides" / app) or [])


class Blocked:
    """Decides when to say so; ``show(app, kind)`` tells the Shell."""

    def __init__(self, model, show, *, flatpak_off=flatpak_network_off, monotonic=time.monotonic,
                 now=time.time) -> None:
        self.model, self.show = model, show
        self.flatpak_off, self.monotonic, self.now = flatpak_off, monotonic, now
        self.answered_at: dict[tuple[str, str], float] = {}
        self.noes = {kind: self._noes(kind, model.store.lookup(*row(kind))) for kind in KINDS}

    # the stored answers
    @staticmethod
    def _noes(kind: str, rows: dict[str, list[str]]) -> set[str]:
        return {app for app, value in rows.items() if is_no(kind, list(value))}

    def answers_changed(self, table: str, entry: str, rows: dict[str, list[str]]) -> None:
        """The permission store changed: remember when a "no" is new."""
        for kind in KINDS:
            if row(kind) != (table, entry):
                continue
            current = self._noes(kind, rows)
            for app in current - self.noes[kind]:
                self.answered_at[(app, kind)] = self.monotonic()
                self._forget_declined(app, kind)
            self.noes[kind] = current

    def refuses(self, app: str, kind: str) -> bool:
        """Whether the stored answer stops the application now."""
        if kind == "network" and not app.startswith(app_identity.PREFIX):
            return self.flatpak_off(app)
        return is_no(kind, self.model.store.lookup(*row(kind)).get(app, []))

    def just_answered(self, app: str, kind: str) -> bool:
        if app not in self.noes[kind] and is_no(kind, self.model.store.lookup(*row(kind)).get(app, [])):
            # Stored a moment ago: the store's signal has not arrived yet.
            self.noes[kind].add(app)
            self.answered_at[(app, kind)] = self.monotonic()
            self._forget_declined(app, kind)
        return self.monotonic() - self.answered_at.get((app, kind), float("-inf")) < JUST_NOW

    # what the person was told
    def told(self, app: str, kind: str) -> int | None:
        for token in self.model.store.lookup("luma", TOLD).get(app, []):
            what, _, when = token.partition("@")
            if what == kind and when.isdigit():
                return int(when)
        return None

    def _write_told(self, app: str, kind: str, when: int | None) -> None:
        tokens = [token for token in self.model.store.lookup("luma", TOLD).get(app, [])
                  if token.partition("@")[0] != kind]
        if when is not None:
            tokens.append(f"{kind}@{when}")
        if tokens:
            self.model.store.set("luma", TOLD, app, tokens)
        else:
            self.model.store.delete("luma", TOLD, app)

    def _forget_declined(self, app: str, kind: str) -> None:
        if self.told(app, f"{kind}-declined") is not None:
            self._write_told(app, f"{kind}-declined", None)

    def due(self, app: str, kind: str) -> bool:
        if not app or kind not in KINDS or not self.refuses(app, kind) or self.just_answered(app, kind):
            return False
        declined = self.told(app, f"{kind}-declined")
        if declined is not None and 0 <= self.now() - declined < DECLINED_FOR:
            return False
        last = self.told(app, kind)
        if last is None:
            return True
        return kind != "network" and not 0 <= self.now() - last < DAY

    # what happened
    def refused(self, app: str, kind: str) -> None:
        """Something the application asked for was refused."""
        if self.due(app, kind):
            self.show(app, kind)

    def opened(self, app: str) -> None:
        """The application opened its first window."""
        if self.refuses(app, "network"):
            self.refused(app, "network")
        elif self.told(app, "network") is not None:
            self._write_told(app, "network", None)  # on again: the next "off" is news
            self._forget_declined(app, "network")

    def shown(self, app: str, kind: str) -> None:
        """The Shell shows the card: the day's one, and now it may be answered."""
        if not self.due(app, kind):
            raise ValueError(f"nothing to say about {app} and the {kind}")
        self._write_told(app, kind, int(self.now()))

    def answer(self, app: str, kind: str, allow: bool) -> None:
        """The Shell's card was answered: only one that was shown."""
        if self.told(app, kind) is None:
            raise ValueError(f"{app} was not offered the {kind}")
        self._write_told(app, f"{kind}-declined", None if allow else int(self.now()))


# -- D-Bus ---------------------------------------------------------------------------

def owns(connection, sender: str, name: str) -> bool:
    """Whether ``sender`` (a unique name the bus gave) holds ``name`` now."""
    from gi.repository import GLib
    try:
        owner = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                     "GetNameOwner", GLib.Variant("(s)", (name,)), GLib.VariantType.new("(s)"),
                                     0, 5000, None).unpack()[0]
    except GLib.Error:
        return False
    return bool(sender) and owner == sender


def start(service, *, watch=None) -> Blocked:
    """Follow the store and WirePlumber for ``AppPermissionsService``."""
    from gi.repository import Gio, GLib

    from . import app_media_ask
    from .app_permissions import PortalStore
    connection = service.connection
    blocked = Blocked(service.model, lambda app, kind: service.emit("Blocked", GLib.Variant("(ss)", (app, kind))))
    connection.signal_subscribe(
        PortalStore.NAME, PortalStore.NAME, "Changed", PortalStore.PATH, None, Gio.DBusSignalFlags.NONE,
        lambda _c, _s, _p, _i, _n, values: blocked.answers_changed(
            values.get_child_value(0).get_string(), values.get_child_value(1).get_string(),
            {} if values.get_child_value(2).get_boolean() else values.get_child_value(4).unpack()))
    (watch or app_media_ask.watch)(None, command=("pw-dump", "-m", "-N", METADATA), read=refusals_in,
                                   idle=lambda app, kind: GLib.idle_add(lambda: blocked.refused(app, kind) and False))
    return blocked
