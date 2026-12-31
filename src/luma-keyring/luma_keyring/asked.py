# SPDX-License-Identifier: MPL-2.0
"""What asks for the login keyring, and answering it while gnome-keyring can do nothing else.

gnome-keyring serves the Secret portal (what a Flatpak uses) on its one main
loop: from the moment it asks for the login keyring's password until that
question is answered it takes no call at all. Reading the keyring's state,
unlocking it, changing its key: each would wait for the very answer it is
meant to prepare. So the waiting question is answered first, with the
password itself, and everything else follows. An app on the Secret Service
(libsecret) is asked for on a thread; there the calls work and come first.

Only a question of gnome-keyring's own, for the login keyring, may be given
the login keyring's password. Anything on the session bus can ask the
prompter for one: gpg's pinentry does, for a passphrase.

Nor is anything else served meanwhile: pam_gnome_keyring waits, without a
limit, to hand over the password typed at the lock screen
(someone_at_the_door). The question steps aside for it.

GTK-free, so it is tested without a display.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Callable

from .secrets import BUS_NAME
from .state import other_keyrings

__all__ = ("by_keyring", "for_login", "offer", "someone_at_the_door", "let_go",
           "OFFER_SECONDS")

log = logging.getLogger("luma-keyring")

# How long gnome-keyring gets to say whether a password was right.
OFFER_SECONDS = 30
PROMPTS_PATH = "/org/gnome/keyring/Prompt"


def _process(bus, name: str) -> int | None:
    from gi.repository import Gio, GLib

    try:
        return bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "GetConnectionUnixProcessID", GLib.Variant("(s)", (name,)),
                             GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NO_AUTO_START, 5000, None).unpack()[0]
    except GLib.Error:
        return None


def by_keyring(request) -> bool:
    """Whether the keyring daemon itself asks: the process that owns the Secret Service."""
    if request.by_keyring is None:
        asker = _process(request.bus, request.sender)
        request.by_keyring = asker is not None and asker == _process(request.bus, BUS_NAME)
        if not request.by_keyring:
            log.info("keyring prompt %s: not from the keyring daemon", request.path)
    return request.by_keyring


def for_login(request) -> bool:
    """Whether the login keyring's password is what this question is for."""
    if request.kind != "password" or request.properties.get("password-new") or not by_keyring(request):
        return False
    # gnome-keyring names any other keyring in its words, in the person's language.
    words = str(request.properties.get("description") or "")
    return not any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", words)
                   for label in other_keyrings() for name in {label, _markup(label)})


def _markup(text: str) -> str:
    from gi.repository import GLib

    return GLib.markup_escape_text(text)


def offer(request, secret: str, turn: Callable[[], None], post: Callable[[Callable[[], None]], None],
          seconds: float = OFFER_SECONDS) -> bool | None:
    """Answer REQUEST with SECRET and wait for gnome-keyring's word.

    True: taken. False: refused, and it asks again (REQUEST waits for the
    next answer). None: the question went away, or no word came. `post` runs
    the answer where the bus is served, `turn` waits a moment.
    """
    before = request.answers
    request.ours = True

    def answer() -> None:
        if request.waiting and not request.closed:
            request.answer(secret)

    post(answer)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if request.closed:
            return True if request.finished and request.answers > before else None
        if request.waiting and request.answers > before:
            return False
        turn()
    return None


def let_go(bus=None) -> int:
    """Answer "no" to the questions of gnome-keyring that lost their prompter. How many there were.

    When the process that showed one dies, gnome-keyring goes on waiting for
    its answer, for ever: with it every app that needs a saved password, and
    the next password typed at the lock screen. Each question is an object of
    its own on the bus, which answers while the daemon's loop is stopped.
    """
    import xml.etree.ElementTree as ElementTree

    from gi.repository import Gio, GLib

    bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(path, iface, method, params, reply):
        return bus.call_sync(BUS_NAME, path, iface, method, params, reply,
                             Gio.DBusCallFlags.NO_AUTO_START, 2000, None)
    try:
        (xml,) = call(PROMPTS_PATH, "org.freedesktop.DBus.Introspectable", "Introspect", None,
                      GLib.VariantType.new("(s)")).unpack()
        names = [node.get("name") for node in ElementTree.fromstring(xml).findall("node")]
    except (GLib.Error, ElementTree.ParseError) as error:
        log.info("no questions to look at: %s", error)
        return 0
    answered = 0
    for name in names:
        try:
            call(f"{PROMPTS_PATH}/{name}", "org.gnome.keyring.internal.Prompter.Callback", "PromptReady",
                 GLib.Variant("(sa{sv}s)", ("no", {}, "")), None)
            answered += 1
        except GLib.Error as error:
            log.info("question %s: %s", name, error.message)
    log.info("questions without anybody to show them: %d of %d answered", answered, len(names))
    return answered


def someone_at_the_door(sockets: Path = Path("/proc/net/unix")) -> bool:
    """Whether a connection to gnome-keyring's control socket waits to be let in.

    That is where pam_gnome_keyring brings each password typed at a sign-in or
    the lock screen. A connection not accepted yet has the socket's path and
    no inode of its own.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    door = f"{runtime}/keyring/control"
    try:
        with open(sockets, encoding="utf-8", errors="replace") as table:
            for line in table:
                # Num RefCount Protocol Flags Type St Inode Path
                fields = line.split(None, 7)
                if len(fields) == 8 and fields[7].rstrip("\n") == door and fields[6] == "0":
                    return True
    except OSError as error:
        log.info("%s: %s", sockets, error)
    return False
