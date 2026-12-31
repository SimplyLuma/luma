# SPDX-License-Identifier: Apache-2.0
"""Desktops: the desktop Mods (KDE Plasma, COSMIC, Hyprland) the person turns on and off in Mods.

A desktop Mod is a session the person picks at sign-in, beside Prairie, Luma's own desktop. The service
(org.projectluma.ModTransactions1: ListDesktops, SetDesktop, UseDesktop, GetBuiltinTransaction) switches one
on or off with the built-in Mod engine (builtin_engine.py: layer guard, rollback drill, journal, health). No
password is asked (polkit org.projectluma.mods.switch-desktop) and no question either: on means the
desktop is there at sign-in; off means it is gone and the person's settings for it are kept.

This module is the model, the words and the client; desktops_view.py draws it.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import socket
from typing import Callable

BUS_NAME = "org.projectluma.ModTransactions1"
OBJECT_PATH = "/org/projectluma/ModTransactions1"
INTERFACE = "org.projectluma.ModTransactions1"
SCHEMA = "org.luma.desktop-mods/v1"
REFUSED = "org.projectluma.ModTransactions1.Error.Refused"
ABSENT = frozenset({
    "org.freedesktop.DBus.Error.ServiceUnknown",
    "org.freedesktop.DBus.Error.NameHasNoOwner",
    "org.freedesktop.DBus.Error.SpawnServiceNotFound",
    "org.freedesktop.DBus.Error.UnknownObject",
    "org.freedesktop.DBus.Error.UnknownInterface",
    "org.freedesktop.DBus.Error.UnknownMethod",
})
NOT_ALLOWED = frozenset({
    "org.freedesktop.DBus.Error.AccessDenied",
    "org.freedesktop.PolicyKit1.Error.NotAuthorized",
})
RESULTS = ("running", "done", "rolled-back", "failed")
PRAIRIE = "Prairie"


@dataclass(frozen=True)
class Desktop:
    name: str
    title: str
    summary: str
    on: bool
    needs_repair: bool = False
    in_use: bool = False
    size: int = 0
    sessions: tuple[str, ...] = ()
    desktop_names: tuple[str, ...] = ()
    held: bool = False
    download: bool = False
    paused: bool = False
    keeps_apps: bool = False

    def current(self, environ=os.environ) -> bool:
        """Whether this window's own session is this desktop: by XDG_SESSION_DESKTOP, the session file's
        name (Prairie is gnome, the GNOME Mod luma-gnome, though both are GNOME). XDG_CURRENT_DESKTOP counts
        only without it, and only for the DesktopNames the engine lists: those no OS session declares."""
        session = environ.get("XDG_SESSION_DESKTOP", "").casefold()
        if session:
            return session in {name.casefold() for name in self.sessions}
        current = {name.casefold() for name in environ.get("XDG_CURRENT_DESKTOP", "").split(":") if name}
        return bool(current & {name.casefold() for name in self.desktop_names})


def held_now(path: str = "/run/luma-swap/ask") -> str:
    """The desktop on the screen, asked from the part of Luma that changes desktops under open apps ("" where
    it isn't used). A window's own surroundings are those of the desktop it was opened in."""
    try:
        with socket.socket(socket.AF_UNIX) as door:
            door.settimeout(0.4)
            door.connect(path)
            door.sendall(b"now\n")
            words = door.recv(4096).decode(errors="replace").split()
    except OSError:
        return ""
    return {"kde": "kde-plasma"}.get(words[1], words[1]) if words[:1] == ["now"] and len(words) > 1 else ""


def why_not_held(runtime: str | None = None) -> str:
    """Why this sign-in's apps can't stay open when the desktop changes: off, left-out, failed, elsewhere or "other NAME", as
    its session program wrote it down; "" where they can, or nobody says."""
    try:
        with open(os.path.join(runtime or os.environ.get("XDG_RUNTIME_DIR", "/nowhere"), "luma-hold-not"),
                  encoding="utf-8", errors="replace") as note:
            return note.readline().strip()[:100]
    except OSError:
        return ""


def left_out(name: str, state: str = "/var/lib/luma-hold") -> bool:
    """Whether Prairie comes in this desktop's place at this person's sign-ins: it didn't start at two in a row."""
    held = {"kde-plasma": "kde"}.get(name, name)
    try:
        with open(os.path.join(state, f"{os.getuid()}.failed-{held}"), encoding="utf-8", errors="replace") as marks:
            return len(marks.read(4096).splitlines()) >= 2
    except OSError:
        return False


def wants_kept(state: str = "/var/lib/luma-hold") -> bool:
    """On for everybody who has not switched it off; that lasts."""
    return not os.path.exists(os.path.join(state, f"{os.getuid()}.off"))


def kept_words(on: bool, live: bool, why: str) -> str:
    """What is true now, and from when on the other."""
    if live:
        return "Your apps stay open when you change the desktop." if on else \
            "Your apps stay open until you sign out. From your next sign-in on they close when you change the desktop."
    if not on:
        return "Your apps close when you change the desktop."
    if why.startswith("other"):
        name = why.partition(" ")[2] or "Somebody else"
        return f"{name} is signed in too. Until only you are, your apps close when you change the desktop."
    return {
        "left-out": "This didn’t start twice, so your apps close when you change the desktop. Luma tries again after the next update.",
        "elsewhere": "You didn’t sign in at this computer’s screen, so your apps close when you change the desktop.",
        "failed": "This didn’t start this time, so your apps close when you change the desktop. Luma tries again when you next sign in.",
    }.get(why, "From your next sign-in on, your apps stay open when you change the desktop.")


@dataclass(frozen=True)
class Transaction:
    id: str
    mod: str
    action: str
    step: str
    progress: float
    result: str
    message: str = ""

    @property
    def running(self) -> bool:
        return self.result == "running"

    @property
    def turning_on(self) -> bool:
        return self.action == "reinstall"


class DesktopsError(Exception):
    """A call that did not work, in words a person can read. `absent`: the service is not here."""

    def __init__(self, message: str, *, absent: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.absent = absent


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def parse_transaction(value: object) -> Transaction | None:
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else None
    if not isinstance(value, dict) or not _string(value.get("id")):
        return None
    progress = value.get("progress")
    progress = float(progress) if isinstance(progress, (int, float)) and not isinstance(progress, bool) else 0.0
    result = _string(value.get("result"))
    return Transaction(id=value["id"], mod=_string(value.get("mod")), action=_string(value.get("action")),
                       step=_string(value.get("step")), progress=min(1.0, max(0.0, progress)),
                       result=result if result in RESULTS else "failed", message=_string(value.get("message")))


@dataclass(frozen=True)
class Listing:
    desktops: tuple[Desktop, ...]
    transaction: Transaction | None
    presentation: str = "desktop"
    use: bool = False

    def __iter__(self):
        # (desktops, transaction), as callers unpack it.
        return iter((self.desktops, self.transaction))

    def __getitem__(self, index: int):
        return (self.desktops, self.transaction)[index]

    @property
    def shells(self) -> bool:
        """A phone lists mobile shells, and Mods titles the section Shells."""
        return self.presentation == "mobile"


def parse_listing(text: str) -> Listing:
    """ListDesktops' JSON: the desktop Mods offered on this device (made for its presentation, or still on
    it), the change in flight (or the last one), and the device's presentation profile."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("not a desktop Mods list")
    desktops = []
    for entry in data.get("mods") or ():
        if not isinstance(entry, dict) or not _string(entry.get("name")):
            continue
        state = _string(entry.get("state"))
        desktops.append(Desktop(
            name=entry["name"], title=_string(entry.get("title")) or entry["name"],
            summary=_string(entry.get("summary")), on=state == "installed", needs_repair=state == "needs-repair",
            in_use=entry.get("in_use") is True, size=_count(entry.get("code_bytes")),
            held=state == "held", download=entry.get("download") is True, paused=state == "paused",
            keeps_apps=entry.get("keeps_apps") is True,
            sessions=tuple(item for item in entry.get("sessions") or () if isinstance(item, str)),
            desktop_names=tuple(item for item in entry.get("desktop_names") or () if isinstance(item, str))))
    desktops.sort(key=lambda desktop: desktop.title.casefold())
    presentation = data.get("presentation")
    return Listing(tuple(desktops), parse_transaction(data.get("transaction")),
                   presentation if presentation in ("desktop", "tablet", "mobile") else "desktop",
                   data.get("use") is True)


def split_remote_error(message: str) -> tuple[str, str]:
    if message.startswith("GDBus.Error:"):
        name, _sep, text = message[len("GDBus.Error:"):].partition(": ")
        return name.strip(), text.strip()
    return "", message.strip()


def error_words(name: str, text: str) -> DesktopsError:
    text = text.strip().splitlines()[0].strip() if text.strip() else ""
    if name in ABSENT:
        return DesktopsError("Desktops can't be changed on this computer.", absent=True)
    if name == REFUSED and text:
        return DesktopsError(text)
    if name in NOT_ALLOWED or name == REFUSED:
        return DesktopsError("Only the person at this computer can change its desktops.")
    return DesktopsError("Mods could not reach the part of Luma that changes desktops.")


# ── words ─────────────────────────────────────────────────────────────────

def size_words(value: int) -> str:
    if value <= 0:
        return ""
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.1f} GB"
    return f"{max(1, round(value / 1_000_000))} MB"


def status_words(desktop: Desktop, current: bool, left_out: bool = False) -> str:
    """The card's quiet line."""
    if current:
        return "In use now"
    if left_out and desktop.on and not desktop.needs_repair:
        return f"{desktop.title} didn’t start twice. Try again?"
    if desktop.in_use:
        return "In use · sign out of it to turn it off"
    if desktop.needs_repair:
        return "Needs repair · turn it on again"
    if desktop.held:
        return "Paused after an update · turn it on to download it again"
    if desktop.paused:
        return "Paused · it didn't start twice · turn it on to try again"
    if desktop.on:
        return "On · pick it when you sign in"
    size = size_words(desktop.size)
    if desktop.download:
        return f"Off · {size} download" if size else "Off · downloads when you turn it on"
    return f"Off · {size}" if size else "Off"


def use_words(desktop_title: str) -> tuple[str, str]:
    """The Use now sheet: its question and its one line."""
    if desktop_title == PRAIRIE:
        return "Go back to Prairie?", "Your apps will close, and you'll sign in to Prairie."
    return (f"Use {desktop_title} now?",
            "Your apps will close. You can come back to Prairie from Mods or the sign-in screen.")


def finished_words(desktop_title: str, transaction: Transaction) -> str:
    if transaction.turning_on:
        return f"{desktop_title} is on. Pick it when you sign in."
    return f"{desktop_title} is off. Your settings for it are kept."


def failure_words(transaction: Transaction) -> str:
    verb = "on" if transaction.turning_on else "off"
    message = transaction.message.strip().splitlines()[0].strip() if transaction.message.strip() else \
        f"It could not be turned {verb}."
    if transaction.result == "rolled-back" and "nothing was changed" not in message.casefold():
        message = message.rstrip(".") + ". Nothing was changed."
    return message


# ── the client ────────────────────────────────────────────────────────────

Reply = Callable[[object, "DesktopsError | None"], None]


class DesktopsClient:
    """org.projectluma.ModTransactions1 on the system bus; every call is async and replies on the main
    loop as callback(value, error)."""

    def __init__(self) -> None:
        from gi.repository import Gio
        self._bus = None
        self._waiting: list = []
        self.cancellable = Gio.Cancellable()

    def close(self) -> None:
        self.cancellable.cancel()

    def _with_bus(self, then) -> None:
        from gi.repository import GLib, Gio
        if self._bus is not None:
            then(self._bus, None)
            return
        self._waiting.append(then)
        if len(self._waiting) > 1:
            return

        def got(_source, result) -> None:
            waiting, self._waiting = self._waiting, []
            try:
                self._bus = Gio.bus_get_finish(result)
                error = None
            except GLib.Error:
                error = DesktopsError("Desktops can't be changed on this computer.", absent=True)
            for callback in waiting:
                callback(self._bus, error)

        Gio.bus_get(Gio.BusType.SYSTEM, self.cancellable, got)

    def _call(self, method: str, parameters, reply: Reply, transform=lambda value: value, returns: str = "(s)") -> None:
        from gi.repository import GLib, Gio

        def with_bus(bus, error) -> None:
            if error is not None:
                reply(None, error)
                return
            # Never interactive: switching a desktop asks nothing (polkit says yes for the person at the
            # computer); anyone else is refused rather than shown a password prompt.
            bus.call(BUS_NAME, OBJECT_PATH, INTERFACE, method, parameters, GLib.VariantType.new(returns),
                     Gio.DBusCallFlags.NONE, 60_000, self.cancellable, finished)

        def finished(bus, result) -> None:
            try:
                value = (bus.call_finish(result).unpack() or (None,))[0]
            except GLib.Error as error:
                if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    return
                remote, text = split_remote_error(error.message or "")
                reply(None, error_words(Gio.DBusError.get_remote_error(error) or remote, text))
                return
            try:
                value = transform(value)
            except (ValueError, TypeError, KeyError):
                reply(None, DesktopsError("Mods could not read the list of desktops."))
                return
            reply(value, None)

        self._with_bus(with_bus)

    def list(self, reply: Reply) -> None:
        self._call("ListDesktops", None, reply, transform=parse_listing)

    def transaction(self, reply: Reply) -> None:
        self._call("GetBuiltinTransaction", None, reply, transform=parse_transaction)

    def switch(self, name: str, on: bool, reply: Reply) -> None:
        from gi.repository import GLib
        self._call("SetDesktop", GLib.Variant("(sbb)", (name, on, False)), reply)

    def use(self, name: str, reply: Reply) -> None:
        """The next sign-in is NAME ("prairie" or a turned-on desktop), and this session ends."""
        from gi.repository import GLib
        self._call("UseDesktop", GLib.Variant("(s)", (name,)), reply, returns="()")

    def unsaved(self, reply) -> None:
        """The names of the apps with work that isn't saved, as reply(list): empty where nobody knows."""
        from gi.repository import GLib, Gio
        from .profile_host import BUS, OBJECT

        def answered(bus, result) -> None:
            try:
                value = json.loads(bus.call_finish(result).unpack()[0])["unsaved"]
                reply([_string(name)[:90] for name in value if _string(name)])
            except (GLib.Error, ValueError, KeyError, TypeError):
                reply([])

        def got(_source, result) -> None:
            try:
                bus = Gio.bus_get_finish(result)
            except GLib.Error:
                reply([])
                return
            bus.call(BUS, OBJECT, BUS, "Call", GLib.Variant("(s)", ('{"operation": "unsaved"}',)), GLib.VariantType.new("(s)"),
                     Gio.DBusCallFlags.NONE, 10_000, self.cancellable, answered)

        Gio.bus_get(Gio.BusType.SESSION, self.cancellable, got)

    def set_keep_apps(self, on: bool, reply: Reply) -> None:
        """Whether apps stay open when the desktop changes, from the next sign-in on."""
        from gi.repository import GLib
        self._call("SetKeepApps", GLib.Variant("(b)", (on,)), reply, returns="()")

    def keep_apps(self, reply: Reply) -> None:
        """From the next sign-in on, desktops change under open apps. This session goes on as it is."""
        self._call("KeepApps", None, reply, returns="()")
