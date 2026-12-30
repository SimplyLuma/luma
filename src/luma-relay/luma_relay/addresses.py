"""A program's own addresses (discord://...): the way back from the browser, after signing in there.

A program enters them in its registry, as on Windows. Here the desktop gets to
know them, with that program as the app for them, but only those nothing else
on this computer opens. What a page then says to the program reaches it as one
address, never as a command.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import select
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from . import inside
from .links import clean
from .registry import state_root
from .shortcuts import split_arguments

#: One line of the pipe to a running program (session.py) has to go through it in one piece.
LONGEST = 4000
MOST = 20
SETTLE_SECONDS, REST_SECONDS = 1, 20
ANSWER_SECONDS = 20
_MOVED_TO = 0x80
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]{1,39}")
#: The web's, the desktop's and Luma's own, whether something opens them here or not.
_NEVER = re.compile(
    r"https?|wss?|ftps?|sftp|ssh|telnet|gopher|file|mailto|news|nntp|tel|sms|callto|geo|webcals?|data|javascript|vbscript|blob|"
    r"about|view-source|intent|content|resource|smb|cifs|nfs|afp|davs?|mtp|gphoto2|afc|dns-sd|trash|recent|computer|network|admin|"
    r"burn|archive|dbus|unix|portal|xdg.*|gnome.*|kde.*|appstream|apt|snap|flatpak.*|luma.*|prairie.*|viola.*|chrome.*|moz-.*|"
    r"res|its|mk|mhtml|ldaps?|rlogin|tn3270|shell|search.*|ms-.*|windows.*|otpauth.*")
_LARGEST_REGISTRY = 32 * 1024 * 1024
_CLASSES = "software\\\\classes\\\\"
_COMMAND = "\\\\shell\\\\open\\\\command"
_DEFAULT = re.compile(r'^@=(?:str\(2\):)?"((?:[^"\\\n]|\\.)*)"', re.M)


def _words(command: str) -> list[str]:
    """What a registry command starts, split where Windows splits it, with %1 for the address; empty if it isn't usable."""
    command = re.sub(r"\\(.)", r"\1", command).strip()
    if command.startswith('"'):
        program, _quote, rest = command[1:].partition('"')
    elif found := re.search(r"\.exe(?=\s|$)", command, re.I):
        program, rest = command[:found.end()], command[found.end():]
    else:
        return []
    words = [program, *split_arguments(re.sub("%[lL]", "%1", rest))]
    if (not re.match(r"[A-Za-z]:\\[^%]+\.exe$", program, re.I) or program.lower().startswith("c:\\windows\\")
            or not any("%1" in word for word in words) or len(words) > 30 or len(command) > 2000
            or not inside.one_line(command)):
        return []
    return words


def registered(prefix: Path) -> dict[str, list[str]]:
    """The addresses a program entered for itself, and what it starts for them; Wine's own are none of them."""
    found: dict[str, list[str]] = {}
    for name in ("system.reg", "user.reg"):  # the person's own entry goes first, as on Windows
        try:
            text = inside.read(prefix, name, _LARGEST_REGISTRY).decode("utf-8", "replace")
        except OSError:
            continue
        claimed, commands = set(), {}
        for part in ("\n" + text).split("\n["):
            if part[:len(_CLASSES)].lower() != _CLASSES:
                continue
            key = part[len(_CLASSES):part.find("]")].lower()
            if key.endswith(_COMMAND) and (command := _DEFAULT.search(part)):
                commands[key.removesuffix(_COMMAND)] = _words(command[1])
            elif "\\" not in key and '\n"url protocol"=' in part.lower():
                claimed.add(key)
        found.update({scheme: words for scheme in claimed if _SCHEME.fullmatch(scheme) and not _NEVER.fullmatch(scheme)
                      and (words := commands.get(scheme))})
    return dict(sorted(found.items())[:MOST])


def desktop_id(app_id: str) -> str:
    return f"org.projectluma.Relay.Windows.{app_id}.desktop"


def others(scheme: str, app_id: str) -> list[Any]:
    """The other apps that open these addresses, the desktop's first choice first."""
    from gi.repository import Gio
    return [app for app in Gio.AppInfo.get_all_for_type(f"x-scheme-handler/{scheme}") if app.get_id() != desktop_id(app_id)]


def _taken(scheme: str, app_id: str) -> bool:
    try:
        return bool(others(scheme, app_id))
    except (ImportError, ValueError):
        return True  # unknown


def of(app_id: str) -> list[str]:
    """What the desktop gives to this program."""
    try:
        known = json.loads((state_root(app_id) / "addresses.json").read_text(encoding="utf-8"))
        return [scheme for scheme in known if _SCHEME.fullmatch(scheme) and not _NEVER.fullmatch(scheme)][:MOST]
    except (OSError, ValueError, TypeError):
        return []


def look(app_id: str, prefix: Path) -> bool:
    """Read them again; whether something changed."""
    now = [scheme for scheme in registered(prefix) if not _taken(scheme, app_id)]
    return write(app_id, now)


def give_back(app_id: str) -> bool:
    """Those that another app opens meanwhile; whether there were any."""
    return write(app_id, [scheme for scheme in of(app_id) if not _taken(scheme, app_id)])


def write(app_id: str, now: list[str]) -> bool:
    """Give these to the program and no others; whether something changed."""
    if now == of(app_id):
        return False
    path = state_root(app_id, make=True) / "addresses.json"
    temporary = path.with_name(f".addresses-{os.getpid()}")
    temporary.write_text(json.dumps(now) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return True


def tell_desktop(applications: Path) -> None:
    """The desktop finds the app for an address in a list, which is made from the entries."""
    try:
        subprocess.run(["/usr/bin/update-desktop-database", str(applications)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def fit(address: str) -> str:
    """An address a program may have for its own, fit to be handed on; ValueError for any other."""
    address = clean(address, LONGEST)
    scheme, colon, rest = address.partition(":")
    scheme = scheme.lower()
    if not colon or not _SCHEME.fullmatch(scheme) or _NEVER.fullmatch(scheme):
        raise ValueError("not an address of a program")
    return f"{scheme}:{rest}"


def answer(app_id: str, address: str) -> str:
    """An address for this program, fit to be handed to it; ValueError for any other."""
    address = fit(address)
    if address.partition(":")[0] not in of(app_id):
        raise ValueError("not an address of this program")
    return address


def hand_to(app: Any, address: str) -> None:
    """Open an address with another app, and stay until it has it; GLib.Error (a RuntimeError) when it can't be opened.

    An app started over the bus is only asked from the main loop: ending
    before it answers can lose the address. One that takes longer has been asked.
    """
    from gi.repository import GLib
    context = GLib.MainContext.new()
    context.push_thread_default()
    try:
        loop = GLib.MainLoop.new(context, False)
        answers: list[Any] = []
        app.launch_uris_async([address], None, None, lambda _app, answer: (answers.append(answer), loop.quit()))
        limit = GLib.timeout_source_new_seconds(ANSWER_SECONDS)
        limit.set_callback(lambda *_: loop.quit())
        limit.attach(context)
        loop.run()
        limit.destroy()
        if answers:
            app.launch_uris_finish(answers[0])
    finally:
        context.pop_thread_default()


def prepare(app_id: str, prefix: Path, address: str, before: Callable[[str], list[str]]) -> str:
    """Write down, where the sandbox reads it, what the program entered for this address: a word on each line.

    Wine's own start.exe doesn't find what a person's registry has, and puts
    the environment's values in place of %NAME% in an address.
    """
    address = answer(app_id, address)
    scheme = address.partition(":")[0]
    words = registered(prefix).get(scheme)
    if not words or _taken(scheme, app_id):
        raise ValueError("no longer an address of this program")
    folder = state_root(app_id, make=True) / "run"
    folder.mkdir(mode=0o700, exist_ok=True)
    temporary = folder / f".open-{os.getpid()}"
    temporary.write_text("".join(f"{word}\n" for word in [*before(words[0]), *words]), encoding="utf-8")
    os.replace(temporary, folder / f"open-{scheme}")
    return address


def window_class(app_id: str, address: str) -> str:
    """What the windows of the program for this address are called, from what ``prepare`` wrote down."""
    from . import icons
    words = (state_root(app_id) / "run" / f"open-{address.partition(':')[0]}").read_text(encoding="utf-8").splitlines()
    return next(icons.window_class(word) for word in words if re.match(r"[A-Za-z]:", word))


class Watch:
    """Calls ``changed`` at once, for what a program entered the last time, and whenever Wine has written a registry."""

    def __init__(self, prefix: Path, changed: Callable[[], object]) -> None:
        self._changed = changed
        self._stop = os.pipe()
        self._thread = threading.Thread(target=self._run, args=(os.fsencode(prefix),), daemon=True)
        self._thread.start()

    def close(self) -> None:
        os.close(self._stop[1])
        self._thread.join(timeout=3)

    def _run(self, prefix: bytes) -> None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            events = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if events < 0 or libc.inotify_add_watch(events, prefix, _MOVED_TO) < 0:
                return
        except (OSError, AttributeError):
            return
        self._tell()
        while not self._ends([events]):
            # Both registries come in one go; and a program that writes all the time is not read all the time.
            if self._ends([], SETTLE_SECONDS):
                return
            if self._registry_in(events):
                self._tell()
                if self._ends([], REST_SECONDS):
                    return

    def _tell(self) -> None:
        try:
            self._changed()
        except Exception:  # noqa: BLE001 - what is in there never ends the program
            pass

    def _ends(self, others: list[int], seconds: float | None = None) -> bool:
        return self._stop[0] in select.select([self._stop[0], *others], [], [], seconds)[0]

    @staticmethod
    def _registry_in(events: int) -> bool:
        found = False
        for _more in range(100):
            try:
                names = os.read(events, 65536)
            except OSError:
                break
            found = found or b"user.reg\0" in names or b"system.reg\0" in names
        return found
