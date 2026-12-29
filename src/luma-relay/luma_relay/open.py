"""A double click on a Windows file.

A program that runs as it is opens at once: no window of ours comes first, and
nothing asks. Once it is up, one quiet notification offers to keep it in
Applications. An installer, and a file that cannot run here, is Valet's: its
sheet says what it is or, in one sentence, why it can't be opened.

Nothing here imports GTK, so the program's own window is the first thing the
person sees.
"""
from __future__ import annotations

import gettext
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import load_config
from .errors import RelayError

_ = gettext.translation("luma-relay", fallback=True).gettext
SUFFIXES = (".exe", ".msi")
SETTLE_SECONDS = 4
OFFER_SECONDS_AFTER_EXIT = 120
SERVICE = "org.freedesktop.Notifications"


def is_windows_file(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        if path.name.lower().endswith(SUFFIXES):
            return True
        with path.open("rb") as stream:
            head = stream.read(64)
            if len(head) < 64 or head[:2] != b"MZ":
                return False
            stream.seek(int.from_bytes(head[60:64], "little"))
            return stream.read(4) == b"PE\0\0"
    except OSError:
        return False


class _Notes:
    """One notification of the desktop, under the program's name and icon."""

    def __init__(self) -> None:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def send(self, icon: str, title: str, text: str, actions: list[str], replaces: int = 0) -> int:
        reply = self.bus.call_sync(
            SERVICE, "/org/freedesktop/Notifications", SERVICE, "Notify",
            self.GLib.Variant("(susssasa{sv}i)", (
                "Valet", replaces, icon, title, text, actions,
                {"desktop-entry": self.GLib.Variant("s", "io.luma.Valet")}, -1)),
            self.GLib.VariantType("(u)"), self.Gio.DBusCallFlags.NONE, 5000, None)
        return reply.unpack()[0]

    def close(self, identity: int) -> None:
        try:
            self.bus.call_sync(SERVICE, "/org/freedesktop/Notifications", SERVICE, "CloseNotification",
                               self.GLib.Variant("(u)", (identity,)), None, self.Gio.DBusCallFlags.NONE, 5000, None)
        except self.GLib.Error:
            pass  # it went by itself


def _stay(engine, manifest: dict, process: subprocess.Popen, waiting: int = 0) -> None:
    """Offer to keep the program once it is open; say so when it never opened."""
    try:
        notes = _Notes()
    except Exception:  # noqa: BLE001 - no desktop to tell anything
        return
    GLib, Gio = notes.GLib, notes.Gio
    loop = GLib.MainLoop()
    began = time.monotonic()
    name = str(manifest["name"])
    icon = str(manifest.get("icon") or "io.luma.Valet")
    state = {"id": 0, "running": True}

    def finish(*_args):
        loop.quit()
        return GLib.SOURCE_REMOVE

    def exited(_pid, status, *_args):
        state["running"] = False
        if state["id"]:
            GLib.timeout_add_seconds(OFFER_SECONDS_AFTER_EXIT, finish)
            return
        if os.waitstatus_to_exitcode(status) and time.monotonic() - began < 15:
            try:
                notes.send(icon, _("{name} didn't open").format(name=name),
                           _("It ended with an error of its own. It may need something this computer doesn't have."),
                           [], waiting)
            except GLib.Error:
                pass
        elif waiting:
            notes.close(waiting)
        loop.quit()

    def signal(_connection, _sender, _path, _interface, member, parameters):
        values = parameters.unpack()
        if not state["id"] or values[0] != state["id"]:
            return
        if member == "ActionInvoked" and values[1] == "keep":
            try:
                engine.keep(manifest["app_id"])
            except (RelayError, OSError) as error:
                notes.send(icon, name, str(error), [])
        loop.quit()

    def offer():
        if state["running"] and not manifest.get("kept") and not manifest.get("offered"):
            try:
                state["id"] = notes.send(icon, name, _("Opened from its file."),
                                         ["default", "", "keep", _("Keep in Applications")], waiting)
                engine.note_offered(manifest["app_id"])
            except GLib.Error:
                loop.quit()
        else:
            if waiting:
                notes.close(waiting)
            if not state["running"]:
                loop.quit()
        return GLib.SOURCE_REMOVE

    for member in ("ActionInvoked", "NotificationClosed"):
        notes.bus.signal_subscribe(SERVICE, SERVICE, member, "/org/freedesktop/Notifications", None,
                                   Gio.DBusSignalFlags.NONE, signal)
    GLib.child_watch_add(GLib.PRIORITY_DEFAULT, process.pid, exited)
    GLib.timeout_add_seconds(SETTLE_SECONDS, offer)
    loop.run()


def say_it_takes_longer(name: str) -> int:
    """The very first Windows program, or the first after an update, waits some seconds; say so at once."""
    try:
        return _Notes().send("io.luma.Valet", _("Opening {name}").format(name=name),
                             _("This takes a few seconds longer the first time."), [])
    except Exception:  # noqa: BLE001 - it opens without the message too
        return 0


def close_note(identity: int) -> None:
    try:
        _Notes().close(identity)
    except Exception:  # noqa: BLE001 - it goes by itself
        pass


def _prepare_meanwhile() -> None:
    """While the person reads Valet's sheet, this account gets ready for the installer."""
    try:
        subprocess.Popen(["/usr/bin/nice", "-n15", "/usr/bin/luma-relay", "prepare"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def _may_start(package) -> bool:
    """The one place where a question before a program's first start would stand; there is none."""
    return True


def main_for_open(values: list[str]) -> int | None:
    """luma-install FILE: a Windows program opens; None leaves the file to Valet."""
    if len(values) != 1 or values[0].startswith("-") or os.environ.get("LUMA_VALET_FIXTURE"):
        return None
    path = Path(values[0]).expanduser().absolute()
    if not is_windows_file(path):
        return None
    from . import base
    from .engine import WineEngine
    from .package import cannot_run, inspect_windows_package
    config = load_config()
    engine = WineEngine(config)
    try:
        # The file itself, not a link to it: its folder is the program's folder.
        package = inspect_windows_package(path.resolve(strict=True), config.max_package_bytes)
        if not engine.available:
            return None
        if package.suggested_action != "open":
            if not base.ready() and not cannot_run(package):
                _prepare_meanwhile()
            return None
        if not _may_start(package):
            return 0
        waiting = say_it_takes_longer(package.name) if engine.takes_longer(package) else 0
        manifest, process = engine.open_program(package)
    except (RelayError, OSError, subprocess.SubprocessError) as error:
        print(f"luma-install: {error}", file=sys.stderr)
        return None
    _stay(engine, manifest, process, waiting)
    return 0
