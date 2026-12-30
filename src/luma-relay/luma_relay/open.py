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
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import on_screen
from .config import load_config
from .errors import RelayError

_ = gettext.translation("luma-relay", fallback=True).gettext
SUFFIXES = (".exe", ".msi")
SETTLE_SECONDS = 4
OFFER_SECONDS_AFTER_EXIT = 120
LONGEST_WAIT = 90
#: Most programs have their window by then. One that hasn't gets a note, so that nobody wonders or clicks again.
SLOW_SECONDS = 2
#: How long a desktop gets to show a note; a busy one takes seconds.
NOTE_SECONDS = 20
SERVICE = "org.freedesktop.Notifications"
#: A note that is shown, or about to be: its number, 0 when the desktop never showed it.
Note = Callable[[], int]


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

    def send(self, icon: str, title: str, text: str, actions: list[str], replaces: int = 0, *, stays: bool = False) -> int:
        hints = {"desktop-entry": self.GLib.Variant("s", "io.luma.Valet")}
        if stays:  # until it is closed; others go after some seconds
            hints["urgency"] = self.GLib.Variant("y", 2)
        reply = self.bus.call_sync(
            SERVICE, "/org/freedesktop/Notifications", SERVICE, "Notify",
            self.GLib.Variant("(susssasa{sv}i)", (
                "Valet", replaces, icon, title, text, actions,
                hints, 0 if stays else -1)),
            self.GLib.VariantType("(u)"), self.Gio.DBusCallFlags.NONE, NOTE_SECONDS * 1000, None)
        return reply.unpack()[0]

    def close(self, identity: int) -> None:
        try:
            self.bus.call_sync(SERVICE, "/org/freedesktop/Notifications", SERVICE, "CloseNotification",
                               self.GLib.Variant("(u)", (identity,)), None, self.Gio.DBusCallFlags.NONE, 5000, None)
        except self.GLib.Error:
            pass  # it went by itself


def stay(engine, manifest: dict, process: subprocess.Popen, note: Note | None = None) -> None:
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
    before = on_screen.windows() if note else None
    waiting = note() if note else 0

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
        nonlocal waiting
        if waiting and state["running"]:
            if _still_opening(before, began):
                return GLib.SOURCE_CONTINUE
            # The offer never takes the place of "Cancel": a click that comes late would say yes to it.
            notes.close(waiting)
            waiting = 0
            GLib.timeout_add_seconds(SETTLE_SECONDS, offer)
            return GLib.SOURCE_REMOVE
        if state["running"] and not manifest.get("kept") and not manifest.get("offered"):
            try:
                state["id"] = notes.send(icon, name, _("Opened from its file."),
                                         ["default", "", "keep", _("Keep in Applications")])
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
    GLib.timeout_add_seconds(1 if waiting else SETTLE_SECONDS, offer)
    loop.run()


def say_it_takes_longer(name: str, longer: str, cancel: Callable[[], None] = lambda: None,
                        slow: Callable[[], bool] = lambda: True) -> Note | None:
    """The very first Windows program, or the first after an update, may wait a minute.

    Say so at once, for as long as it lasts, with a way out: "Cancel" ends this
    process after ``cancel``, and the sandboxes it is waiting for end with it.
    Nothing waits for the desktop to show it. ``slow`` is asked first, and may
    take its time to find out whether there is anything to say.
    """
    try:
        notes = _Notes()
    except Exception:  # noqa: BLE001 - it opens without the message too
        return None
    GLib, Gio = notes.GLib, notes.Gio
    shown, note = threading.Event(), {"id": 0}

    def answered(_connection, _sender, _path, _interface, _member, parameters):
        identity, action = parameters.unpack()
        if identity == note["id"] and action == "cancel":
            # First the program, then the note: a busy desktop may take seconds to answer.
            try:
                cancel()
            finally:
                threading.Timer(1, os._exit, (0,)).start()
                notes.close(identity)
                os._exit(0)

    def show():
        if not slow():
            shown.set()
            return
        # One thread sends it and then listens: an answer that comes at once waits until its number is known.
        context = GLib.MainContext.new()
        context.push_thread_default()
        notes.bus.signal_subscribe(SERVICE, SERVICE, "ActionInvoked", "/org/freedesktop/Notifications", None,
                                   Gio.DBusSignalFlags.NONE, answered)
        try:
            note["id"] = notes.send(
                "io.luma.Valet", _("Opening {name}").format(name=name),
                _("Getting ready for Windows programs. This can take a minute, but only this once.") if longer == "minute"
                else _("Getting ready for Windows programs. This takes some seconds, but only this once.") if longer
                else "",
                ["cancel", _("Cancel")], stays=True)
        except GLib.Error:
            return
        finally:
            shown.set()
        GLib.MainLoop.new(context, False).run()

    def number() -> int:
        shown.wait(NOTE_SECONDS)
        return note["id"]

    threading.Thread(target=show, daemon=True).start()
    return number


def open_and_say(engine, package) -> tuple[dict, subprocess.Popen, Note | None]:
    """Open a program, with a note while that takes longer than usual, for ``stay``."""
    opened: list[subprocess.Popen] = []
    turn = threading.Lock()  # a program is started and known, or it is not started: never in between

    def start(app_id: str) -> subprocess.Popen:
        with turn:
            opened.append(engine.launch(app_id))
        return opened[-1]

    def cancel() -> None:
        turn.acquire()  # for good: nothing starts after it
        for process in opened:
            try:
                os.killpg(process.pid, signal.SIGKILL)  # its session with the sandbox, even one that only begins
            except OSError:
                process.kill()

    def slow() -> bool:
        before, began = on_screen.windows(), time.monotonic()
        time.sleep(SLOW_SECONDS)
        return before is not None and _still_opening(before, began) and not any(map(_ended, opened))

    longer = engine.takes_longer(package)
    waiting = say_it_takes_longer(package.name, longer, cancel, *(() if longer else (slow,)))
    try:
        manifest, process = engine.open_program(package, start)
    except BaseException:
        if waiting:
            close_note(waiting)
        raise
    return manifest, process, waiting


def _ended(process: subprocess.Popen) -> bool:
    """Its answer is left for whoever waits for it."""
    try:
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except OSError:
        return True


def _still_opening(before: set[int] | None, began: float) -> bool:
    """Whether the program has no window yet, as far as anybody can tell."""
    waited = time.monotonic() - began
    if before is None or waited > LONGEST_WAIT:
        return waited < SETTLE_SECONDS
    return not (on_screen.windows() or set()) - before


def close_when_open(note: Note) -> None:
    """Take the note away as soon as there is a new window; doesn't wait for it."""
    before, began = on_screen.windows(), time.monotonic()

    def watch():
        while _still_opening(before, began):
            time.sleep(0.5)
        close_note(note)

    threading.Thread(target=watch, daemon=True).start()


def close_note(note: Note) -> None:
    try:
        _Notes().close(note())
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
        manifest, process, waiting = open_and_say(engine, package)
    except (RelayError, OSError, subprocess.SubprocessError) as error:
        print(f"luma-install: {error}", file=sys.stderr)
        return None
    stay(engine, manifest, process, waiting)
    return 0
