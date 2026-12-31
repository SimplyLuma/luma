"""Links in a Windows program open in the person's browser or mail app.

Neither can run in the program's sandbox. So a program hands over an address,
as data, and it is opened out here, after a look at it: only the web and mail,
only the characters of an address, only a few in a short time. No file, no
other kind of address and no command ever comes through this door.
"""
from __future__ import annotations

import gettext
import hashlib
import os
import re
import selectors
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote_to_bytes, urlsplit

from . import inside

_ = gettext.translation("luma-relay", fallback=True).gettext
#: Where Wine finds ``xdg-open`` and ``xdg-email`` in a sandbox (links/xdg-open).
HELPERS = "/usr/libexec/luma-relay/links"
LONGEST = 8000
#: Besides letters, digits and "-._~": what an address is made of, and "%".
_ADDRESS = "%:/?#[]@!$&'()*+,;="
#: What a link may fill in of a letter. Not "attach": that would name one of the person's files.
_LETTER = {"to", "cc", "bcc", "subject", "body", "in-reply-to"}
#: (links, seconds): more than that is a program in a loop, not a person who clicks.
FEW = ((5, 10), (30, 300))
QUIET_SECONDS = 15
SAME_CLICK_SECONDS = 1
SAY_AGAIN_SECONDS = 60


def clean(address: str, longest: int = LONGEST) -> str:
    """The same address with nothing but the characters of one in it; ValueError when it can't be one."""
    if not inside.one_line(address):
        raise ValueError("control characters")
    address = quote(address.strip(" "), safe=_ADDRESS)
    if len(address) > longest:
        raise ValueError("too long")
    return address


def _one_header(value: str) -> bool:
    return not set(unquote_to_bytes(value)) & {0, 10, 13}


def checked(address: str) -> str:
    """An address of the web or of mail, fit to be opened; ValueError for everything else."""
    address = clean(address)
    scheme, _colon, rest = address.partition(":")
    scheme = scheme.lower()
    if scheme in ("http", "https"):
        if not rest.startswith("//") or not re.fullmatch(r"[\w.%:-]+", urlsplit(address).hostname or "", re.A):
            raise ValueError("no computer named")
        return f"{scheme}:{rest}"
    if scheme == "mailto":
        to, _mark, parts = rest.partition("#")[0].partition("?")
        kept = [part for part in parts.split("&")
                if (name := unquote_to_bytes(part.partition("=")[0]).decode("utf-8", "replace").lower()) in _LETTER
                and (name == "body" or _one_header(part))]
        if not _one_header(to) or set(unquote_to_bytes(to)) & set(b"?&"):
            raise ValueError("more than an address")
        # Some mail apps take ";" for the end of a part.
        return (f"mailto:{to}" + ("?" + "&".join(kept) if kept else "")).replace(";", "%3B")
    raise ValueError("another kind of address")


class Few:
    """Says no once a program opens more links than a person clicks, until it has been quiet for a while."""

    def __init__(self) -> None:
        self._recent: deque[float] = deque(maxlen=max(count for count, _seconds in FEW))
        self._last = 0.0
        self.stopped = False

    def allow(self, now: float) -> bool:
        waits = self.stopped and now - self._last <= QUIET_SECONDS
        self._last = now
        self.stopped = waits or any(
            sum(now - each < seconds for each in self._recent) >= count for count, seconds in FEW)
        if not self.stopped:
            self._recent.append(now)
        return not self.stopped


def open_outside(address: str) -> bool:
    """In the person's own browser or mail app; one without a window of its own must not end with the program."""
    try:
        return subprocess.run(["/usr/bin/gio", "open", address], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def folder(app_id: str) -> Path:
    """A short place of its own: the name of a socket may have 107 letters."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return runtime / "luma-relay" / f"{hashlib.sha256(app_id.encode()).hexdigest()[:16]}-links"


class Door:
    """The socket a program's sandbox gets for its links, and the one thread that answers it.

    ``network``: a program that may not use the network can't send anything out
    in the address of a page either.
    """

    def __init__(self, app_id: str, name: str, icon: str, *, network: bool = True,
                 open_link: Callable[[str], bool] = open_outside, say: Callable[[str], None] | None = None,
                 ) -> None:
        self.socket = folder(app_id) / "links.sock"
        self.name, self.icon, self.network = name, icon, network
        self._open, self._say = open_link, say or self._notify
        self._few = Few()
        self._opened = ("", 0.0)
        self._said: dict[str, float] = {}
        self._listener: socket.socket | None = None
        self._stop = os.pipe()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        """Whether the door is there; a program opens without it too."""
        try:
            self.socket.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.socket.unlink(missing_ok=True)
            self._listener = socket.socket(socket.AF_UNIX)
            self._listener.bind(str(self.socket))
            self.socket.chmod(0o600)
            self._listener.listen(8)
            self._listener.setblocking(False)
        except OSError:
            self.close()
            return False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return True

    def close(self) -> None:
        if self._stop:
            os.close(self._stop[1])
            if self._thread:
                self._thread.join(timeout=3)
            if self._thread is None or not self._thread.is_alive():
                os.close(self._stop[0])
            self._stop = ()
        if self._listener:
            self._listener.close()
        try:
            self.socket.unlink(missing_ok=True)
            self.socket.parent.rmdir()
        except OSError:
            pass

    def _serve(self) -> None:
        with selectors.DefaultSelector() as selector:
            selector.register(self._listener, selectors.EVENT_READ)
            selector.register(self._stop[0], selectors.EVENT_READ)
            while True:
                for key, _mask in selector.select():
                    if key.fileobj is not self._listener:
                        return
                    try:
                        connection, _address = self._listener.accept()
                        with connection:
                            asked = self._read(connection)
                        self.ask(asked)
                    except Exception:  # noqa: BLE001 - nothing a program sends ends the door
                        continue

    @staticmethod
    def _read(connection: socket.socket) -> str:
        asked, until = b"", time.monotonic() + 2
        while len(asked) <= 4 * LONGEST:
            connection.settimeout(max(0.01, until - time.monotonic()))
            part = connection.recv(65536)
            if not part:
                return asked.decode("utf-8")
            asked += part
        raise ValueError("too long")

    def ask(self, asked: str) -> None:
        now = time.monotonic()
        was_stopped = self._few.stopped
        if not self._few.allow(now):
            if not was_stopped:
                self._say_once(_("It opened many links in a short time. Luma stopped the rest."), now)
            return
        try:
            address = checked(asked)
        except ValueError:
            if re.match(r"(?i)\s*file:", asked):
                self._say_once(_("It can't open files in your other apps. You can open them yourself in Filer."), now)
            return
        if not self.network:
            self._say_once(_("It may not use the network, so its link was not opened."), now)
            return
        if self._opened[0] == address and now - self._opened[1] < SAME_CLICK_SECONDS:
            return
        self._opened = address, now
        if not self._open(address):
            self._say_once(_("No app on this computer could open its link."), now)

    def _say_once(self, text: str, now: float) -> None:
        if now - self._said.get(text, -SAY_AGAIN_SECONDS) >= SAY_AGAIN_SECONDS:
            self._said[text] = now
            self._say(text)

    def _notify(self, text: str) -> None:
        from .open import _Notes
        _Notes().send(self.icon, self.name, text, [])
