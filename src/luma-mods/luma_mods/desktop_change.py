# SPDX-License-Identifier: Apache-2.0
"""The gallery of desktops as a window of its own, and what it says to the controller that changes them.

Where that controller runs (`Door.open()` finds it) a desktop changes under open apps. The talk, one line each:
  we:   look NAME | leave | to NAME growing APP | grown
        now
  they: now NAME LIST..                         the desktop in use, and those it can change to
        picture SCREEN:WIDTH:HEIGHT:OFFSET ..   with a file: what that desktop shows by now, more than once
        shown | error SENTENCE
Everywhere else the person signs out and in again, through the Mods service (desktops.py), and is told so first.
"""
from __future__ import annotations

import mmap
import os
import socket
import sys
from dataclasses import replace
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import desktops as model  # noqa: E402
from .desktop_gallery import BROKEN, COLORS, MISSING, READY, DesktopGallery, Item, load_css  # noqa: E402

APP_ID = "org.projectluma.Mods.Desktops"
ASK = "/run/luma-swap/ask"
PICTURES = Path(__file__).parent / "pictures"
# The Mod's name here, and the desktop's name for the controller.
NAMES = {"kde-plasma": "kde"}
SIGN_OUT = 15  # seconds; without a question the session is over by then
CALLED_OFF = 4  # after a question: so long after it is gone, they said no
TRY_AGAIN = "You’re still in {here}, and nothing was closed."


def texture(fd: int, width: int, height: int, offset: int) -> Gdk.Texture | None:
    """A picture as the controller hands it over: plain lines of blue, green, red and an unused byte."""
    size = width * height * 4
    if not (0 < width <= 16384 and 0 < height <= 16384 and offset >= 0) or os.fstat(fd).st_size < offset + size:
        return None
    with mmap.mmap(fd, offset + size, prot=mmap.PROT_READ) as memory:
        data = GLib.Bytes.new(memory[offset:offset + size])  # copied: the file is used again
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.B8G8R8X8, data, width * 4)


class Door:
    """The connection to the controller. `heard(word, rest, fd)` for each line it says."""

    def __init__(self, connection: socket.socket, heard) -> None:
        self.socket, self.heard, self._text, self._files = connection, heard, b"", []
        self._watch = GLib.io_add_watch(connection.fileno(), GLib.PRIORITY_DEFAULT,
                                        GLib.IOCondition.IN | GLib.IOCondition.HUP, self._read)

    @classmethod
    def open(cls, heard, path: str = ASK) -> "Door | None":
        connection = socket.socket(socket.AF_UNIX)
        try:
            connection.connect(path)
        except OSError:
            connection.close()
            return None
        return cls(connection, heard)

    def ask(self, line: str) -> list[str]:
        """Its answer's words. Before anything else is said, and not for long: it may be in the middle of a change."""
        self.say(line)
        self.socket.settimeout(1.5)
        try:
            return self.socket.recv(4096).decode(errors="replace").split()
        except OSError:
            return []
        finally:
            self.socket.settimeout(None)

    def screen(self) -> Gdk.Texture | None:
        """What is on the screen now: the gallery opens out of it. Before its window is there, and not waited for long."""
        self.say("screen")
        self.socket.settimeout(0.7)
        try:
            data, files, _flags, _address = socket.recv_fds(self.socket, 4096, 1)
            width, height, offset = (int(part) for part in data.decode().split()[1].split(":")[1:])
            return texture(files[0], width, height, offset)
        except (OSError, ValueError, IndexError):
            return None
        finally:
            for fd in locals().get("files") or ():
                os.close(fd)
            self.socket.settimeout(None)

    def say(self, line: str) -> None:
        try:
            self.socket.sendall(line.encode() + b"\n")
        except OSError:
            pass  # the end of the connection is heard by _read

    def _read(self, _fd, _condition) -> bool:
        try:
            data, files, _flags, _address = socket.recv_fds(self.socket, 65536, 4)
        except OSError:
            data, files = b"", []
        self._files += files
        if not data:
            self._watch = 0
            self.heard("gone", "", None)
            return False
        self._text += data
        while b"\n" in self._text:
            line, self._text = self._text.split(b"\n", 1)
            word, _space, rest = line.decode(errors="replace").strip().partition(" ")
            fd = self._files.pop(0) if word == "picture" and rest != "none" and self._files else None
            self.heard(word, rest, fd)
            if fd is not None:
                os.close(fd)
        return True

    def close(self) -> None:
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        self.socket.close()


def items_of(found: tuple[model.Desktop, ...]) -> list[Item]:
    items = [Item("prairie", model.PRAIRIE, "Luma’s own desktop.", COLORS["prairie"])]
    for desktop in found:
        state, note = READY, ""
        if desktop.needs_repair or desktop.paused:
            state, note = BROKEN, model.status_words(desktop, False) + "."
        elif not desktop.on:
            state, note = MISSING, model.size_words(desktop.size)
        summary = model.status_words(desktop, False, True) if state == READY and model.left_out(desktop.name) else desktop.summary
        items.append(Item(desktop.name, desktop.title, summary, COLORS.get(desktop.name, ("#9aa4b2", "#ffffff")), state, note))
    return items


def knock(path: str = ASK):
    """The controller, what it says about the desktops, and the screen as it is."""
    door = Door.open(lambda *_words: None, path)
    if door is None:
        return None, [], None
    return door, door.ask("now"), door.screen()


class GalleryWindow(Gtk.ApplicationWindow):
    early = None  # knocked already, while the list of the desktops was on its way

    def __init__(self, app: Gtk.Application, found: tuple[model.Desktop, ...], client, *, door: str = ASK) -> None:
        super().__init__(application=app, title="Desktops", decorated=False, default_width=1280, default_height=720)
        # a desktop may leave the first size to the window, though it knows that it fills the screen: at once the right one, or it is seen small in a corner
        display = self.get_display()
        for monitor in list(display.get_monitors())[:1] if display is not None else ():
            size = monitor.get_geometry()
            self.set_default_size(size.width, size.height)
        self.client = client
        early, GalleryWindow.early = GalleryWindow.early, None
        self.door, answer, screen = early or knock(door)
        if self.door is not None:
            self.door.heard = self._heard
        current = next((desktop.name for desktop in found if desktop.current()), "prairie")
        items = items_of(found)
        if self.door is not None:
            if answer[:1] == ["now"] and len(answer) > 1:
                # asked, not read from the surroundings: those are of the desktop Mods was opened in
                current = next((item.name for item in items if NAMES.get(item.name, item.name) == answer[1]), current)
                items = [replace(item, signs_out=NAMES.get(item.name, item.name) not in answer[1:]) for item in items]
            else:
                self.door.close()
                self.door = None
        else:
            keeps = {desktop.name for desktop in found if desktop.keeps_apps}
            items = [replace(item, signs_out=item.name != "prairie" and item.name not in keeps) for item in items]
        self.view = DesktopGallery(items, current, live=self.door is not None, use=self._use, look=self._look, get=self._get, keep=self._keep)
        self.view.connect("leave", lambda _v: self.close())
        self.view.connect("grown", lambda _v: self.door and self.door.say("grown"))
        # who switched it off, or isn't alone on this computer, finds nothing different at the next sign-in either
        why = "" if self.door is not None else model.why_not_held()
        if why.startswith(("off", "other")):
            self.view.why = model.kept_words(why != "off", False, why)
        self.view.once = self.door is None and not self.view.why and any(not item.signs_out for item in items if item.name != "prairie")
        self.chosen = ""
        for item in self.view.items:
            self._stored(item.name)
        if screen is not None:
            self.view.set_picture(current, screen)
        self.set_child(self.view)
        self.asked_since = 0
        if any(item.signs_out for item in self.view.items) or self.view.once:
            self.connect("notify::is-active", lambda *_a: self.is_active() and self.client.unsaved(self.view.not_saved))
        self.connect("notify::default-width", lambda *_a: self._size())
        self.view.connect("map", lambda _v: self._size())
        if self.door is not None:
            # the desktop before this one, or the only other one: by the time it is chosen it stands ready
            others = [i for i, item in enumerate(items) if i != self.view.here and item.state == READY and not item.signs_out]
            self.view.likely = min(others, key=lambda i: answer.index(NAMES.get(items[i].name, items[i].name)), default=None)
            # not while the gallery opens: both at once would make it stumble
            self.view.connect("map", lambda _v: GLib.timeout_add(450, lambda: self.view.look_at(None)))
        self.fullscreen()

    def _size(self) -> None:
        (self.add_css_class if 0 < self.view.get_width() < 700 else self.remove_css_class)("lg-small")

    def _stored(self, name: str) -> None:
        """What an empty one looks like. The person's own is never kept: their windows would be on it."""
        try:
            self.view.set_picture(name, *(Gdk.Texture.new_from_filename(str(PICTURES / f"{name}{kind}.jpg")) for kind in ("", "-soft")))
        except GLib.Error:
            pass  # a desktop without one: its card has its colours

    # ── the controller ────────────────────────────────────────────────────

    def _look(self, name: str | None) -> None:
        self.door.say(f"look {NAMES.get(name, name)}" if name else "leave")

    def _use(self, name: str) -> None:
        self.chosen = name
        if self.door is not None and not next(item.signs_out for item in self.view.items if item.name == name):
            self.door.say(f"to {NAMES.get(name, name)} growing {APP_ID}")
        else:
            self.client.use(name, lambda _value, error: error is not None and self._failed(error.message))
            # this window ends with the session. Still here: an app asked to stay, or the person called it off
            self.asked_since = 0
            GLib.timeout_add_seconds(1, self._still_here, name)

    def _still_here(self, name: str) -> bool:
        if self.chosen != name:
            return False
        # while the question of an app that isn't saved is in front, this window isn't the active one
        self.asked_since = self.asked_since + 1 if self.is_active() else SIGN_OUT - CALLED_OFF
        if self.asked_since < SIGN_OUT:
            return True
        self._failed("You’re still signed in.", "Nothing was closed. You can try again.")
        return False

    def _failed(self, why: str = "", then: str = "") -> None:
        title = next((item.title for item in self.view.items if item.name == self.chosen), "It")
        here = self.view.items[self.view.here].title
        self.chosen = ""
        self.view.failed(f"{why or f'{title} didn’t start.'} {then or TRY_AGAIN.format(here=here)}")

    def _heard(self, word: str, rest: str, fd: int | None) -> None:
        if word == "picture" and self.chosen:
            picture = None
            if fd is not None:
                # one screen for now: the first, which is the one the gallery is on
                try:
                    _screen, width, height, offset = (int(part) for part in rest.split()[0].split(":"))
                    picture = texture(fd, width, height, offset)
                except (ValueError, IndexError, OSError):
                    picture = None
            self.view.ready(picture)
        elif word == "shown":
            self.close()
        elif word == "error" and self.chosen:
            print(f"luma-mods: {rest}", file=sys.stderr)
            self._failed("The screen is locked." if "locked" in rest else "")
        elif word == "gone":
            self.door = None
            self.view.live = False
            if self.chosen:
                self._failed()

    def _keep(self) -> None:
        self.client.keep_apps(lambda _value, error: self.view.was_prepared(error.message if error is not None else ""))

    # ── a desktop that isn't here yet ─────────────────────────────────────

    def _get(self, name: str) -> None:
        def started(_value, error) -> None:
            if error is not None:
                self.view.fetched(error.message)
            else:
                GLib.timeout_add(700, ask)

        def ask() -> bool:
            self.client.transaction(told)
            return False

        def told(value, error) -> None:
            if error is not None and not error.absent or value is not None and value.running:
                if value is not None:
                    self.view.fetching(value.progress)
                GLib.timeout_add(700, ask)
            else:
                done = value is not None and value.result == "done"
                self.view.fetched("" if done else model.failure_words(value) if value is not None else error.message)
                if done and self.view.once:
                    self._keep()  # who gets a desktop wants to change to it

        self.view.fetching(0.0)
        self.client.switch(name, True, started)

    def do_close_request(self) -> bool:
        if self.door is not None:
            self.door.close()
            self.door = None
        return False


def start() -> None:
    """From Mods: a process of its own, for while the desktop changes this window stays behind on the screen and
    Mods moves along with the other apps."""
    Gio.Subprocess.new([sys.executable, "-m", "luma_mods.desktop_change"], Gio.SubprocessFlags.NONE)


def main() -> int:
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    opening = []

    def activate(_app) -> None:
        if app.get_active_window():
            app.get_active_window().present()
            return
        if opening:
            return  # asked for twice before the first window is there: one is enough
        opening.append(True)
        load_css(Gdk.Display.get_default())
        client = model.DesktopsClient()
        app.hold()

        def listed(value, error) -> None:
            GalleryWindow(app, () if error is not None else value.desktops, client).present()
            app.release()

        client.list(listed)
        GalleryWindow.early = knock()

    app.connect("activate", activate)
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())
