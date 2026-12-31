# SPDX-License-Identifier: MPL-2.0
"""The keyring itself, over D-Bus.

The Secret Service can unlock a keyring and read what is in it, but it has
no way to change the password of one. gnome-keyring's own interface has,
under a name that says how it feels about being used
(``InternalUnsupportedGuiltRiddenInterface``); Seahorse has changed keyring
passwords through it for years, and it is the only way to re-key a keyring
in place. Everything Luma does with it lives here, in three calls, so a
keyring daemon without it means "this repair is not available here" rather
than a failure halfway through.

No password reaches a log, a state file or a exception message: they are
passed straight into a D-Bus call and forgotten.
"""

from __future__ import annotations

import logging
import os
import socket
import struct
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Gio, GLib

__all__ = ("Keyring", "KeyringError", "NoAnswer", "LOGIN_PATH")

log = logging.getLogger("luma-keyring")

BUS_NAME = "org.freedesktop.secrets"
SERVICE_PATH = "/org/freedesktop/secrets"
LOGIN_PATH = "/org/freedesktop/secrets/collection/login"
SERVICE_IFACE = "org.freedesktop.Secret.Service"
COLLECTION_IFACE = "org.freedesktop.Secret.Collection"
ITEM_IFACE = "org.freedesktop.Secret.Item"
INTERNAL_IFACE = "org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface"
PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"

CALL_TIMEOUT_MS = 20_000
CONTROL_UNLOCK = 1  # GKD_CONTROL_OP_UNLOCK


class KeyringError(Exception):
    """Something the person needs told in plain words."""


class NoAnswer(Exception):
    """The keyring daemon did not answer in time, or went away before it did.

    It stops at its own question for a password (see asked): that is what
    this nearly always means. Not a KeyringError, which is the daemon's own
    "no": what was asked for may still happen once it is free. Whoever was
    changing a key keeps the new one, and nobody may read it as "wrong
    password" or "no keyring".
    """


@dataclass(frozen=True)
class Collection:
    path: str
    locked: bool
    label: str
    answered: bool = True  # False: the daemon did not say; it stops at a question for a password


def _no_answer(error: GLib.Error) -> bool:
    return (error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT)
            or any(error.matches(Gio.dbus_error_quark(), code) for code in (
                Gio.DBusError.NO_REPLY, Gio.DBusError.TIMEOUT, Gio.DBusError.TIMED_OUT)))


class Keyring:
    """The session's keyring daemon, or as much of it as is there."""

    def __init__(self, bus: Gio.DBusConnection | None = None,
                 timeout_ms: int = CALL_TIMEOUT_MS) -> None:
        self._bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._session: str | None = None
        self._timeout_ms = timeout_ms

    # -- plumbing ---------------------------------------------------------
    def _call(self, path: str, iface: str, method: str,
              params: GLib.Variant | None, reply: str) -> GLib.Variant:
        try:
            return self._bus.call_sync(
                BUS_NAME, path, iface, method, params,
                GLib.VariantType.new(reply) if reply else None,
                Gio.DBusCallFlags.NONE, self._timeout_ms, None)
        except GLib.Error as error:
            if _no_answer(error):
                raise NoAnswer(error.message) from None
            raise KeyringError(error.message) from None

    def answers(self) -> bool:
        """Whether the daemon takes calls now (its own loop, not the bus library's thread)."""
        try:
            self._call(LOGIN_PATH, PROPERTIES_IFACE, "Get",
                       GLib.Variant("(ss)", (COLLECTION_IFACE, "Locked")), "(v)")
        except KeyringError:
            return True  # no such keyring, but it said so
        except NoAnswer:
            return False
        return True

    def must_answer(self) -> None:
        """Before anything that changes a key or a file: never leave that waiting at a closed door."""
        if not self.answers():
            raise NoAnswer("the keyring daemon is waiting for a password")

    def running(self) -> bool:
        try:
            self._bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "NameHasOwner",
                GLib.Variant("(s)", (BUS_NAME,)), GLib.VariantType.new("(b)"),
                Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error:
            return False
        answer = self._bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "NameHasOwner",
            GLib.Variant("(s)", (BUS_NAME,)), GLib.VariantType.new("(b)"),
            Gio.DBusCallFlags.NONE, 5000, None)
        return bool(answer.unpack()[0])

    def activate(self) -> None:
        """Ask the bus to start the keyring daemon, if it can be started."""
        try:
            self._bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "StartServiceByName",
                GLib.Variant("(su)", (BUS_NAME, 0)), GLib.VariantType.new("(u)"),
                Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)
        except GLib.Error as error:
            log.info("the keyring daemon could not be started: %s", error)

    def supports_repair(self) -> bool:
        """Whether this keyring daemon can change a keyring's password."""
        try:
            xml = self._call(SERVICE_PATH, "org.freedesktop.DBus.Introspectable",
                             "Introspect", None, "(s)").unpack()[0]
        except (KeyringError, NoAnswer):
            return False
        return INTERNAL_IFACE in xml

    def _open_session(self) -> str:
        if self._session:
            return self._session
        result = self._call(
            SERVICE_PATH, SERVICE_IFACE, "OpenSession",
            GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))), "(vo)")
        self._session = result.unpack()[1]
        return self._session

    def _secret(self, password: str) -> GLib.Variant:
        """A Secret Service secret: session, parameters, value, content type."""
        return GLib.Variant(
            "(oayays)",
            (self._open_session(), b"", password.encode("utf-8"), "text/plain"))

    # -- what is there ----------------------------------------------------
    def collection(self, path: str = LOGIN_PATH) -> Collection | None:
        try:
            locked = self._call(path, PROPERTIES_IFACE, "Get",
                                GLib.Variant("(ss)", (COLLECTION_IFACE, "Locked")),
                                "(v)").unpack()[0]
            label = self._call(path, PROPERTIES_IFACE, "Get",
                               GLib.Variant("(ss)", (COLLECTION_IFACE, "Label")),
                               "(v)").unpack()[0]
        except KeyringError:
            return None
        except NoAnswer:
            # It is stopped at a question for a password: something is locked.
            return Collection(path=path, locked=True, label="", answered=False)
        return Collection(path=path, locked=bool(locked), label=str(label))

    def items(self, path: str = LOGIN_PATH) -> list[str]:
        """What is stored, as far as the keyring will say.

        A locked keyring keeps its labels to itself; the caller says so
        plainly rather than pretending the keyring is empty.
        """
        try:
            paths = self._call(path, PROPERTIES_IFACE, "Get",
                               GLib.Variant("(ss)", (COLLECTION_IFACE, "Items")),
                               "(v)").unpack()[0]
        except KeyringError:
            return []
        labels = []
        for item in paths:
            try:
                labels.append(str(self._call(
                    item, PROPERTIES_IFACE, "Get",
                    GLib.Variant("(ss)", (ITEM_IFACE, "Label")), "(v)").unpack()[0]))
            except KeyringError:
                continue
        return labels

    # -- the three calls that matter --------------------------------------
    def unlock_with(self, password: str, path: str = LOGIN_PATH) -> None:
        """Open the keyring with a password, without asking the person again."""
        self._call(SERVICE_PATH, INTERNAL_IFACE, "UnlockWithMasterPassword",
                   GLib.Variant("(o(oayays))", (path, self._secret(password))), "")
        if path == LOGIN_PATH:
            self.forget_failed_login(password)

    def forget_failed_login(self, password: str) -> bool:
        """Tell the daemon that PASSWORD, which opens the login keyring, is its password.

        pam_gnome_keyring gives the daemon every password typed at a sign-in or
        the lock screen. One that did not open the login keyring (a PIN, where
        the keyring is on its device key) is remembered, and the next prompt
        that does open it re-keys the keyring to the remembered one
        (fix_login_keyring_if_unlock_failed): the device seal would then hold a
        key the keyring is no longer on. The daemon forgets it when a login
        unlock succeeds on its control socket, the one pam_gnome_keyring uses.
        Best effort: only a password that opens the keyring may be passed, as
        the daemon makes a login keyring where there is none. Whether the daemon
        heard it.
        """
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        secret = password.encode("utf-8")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC) as control:
                control.settimeout(5)
                control.connect(str(Path(runtime) / "keyring" / "control"))
                peer = control.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                if struct.unpack("3i", peer)[1] != os.getuid():
                    return False
                # gkd-control: a credentials byte; then length, operation and one string.
                control.sendall(b"\0" + struct.pack(">III", 12 + len(secret), CONTROL_UNLOCK, len(secret))
                                + secret)
                reply = control.recv(8, socket.MSG_WAITALL)
        except OSError as error:
            log.info("the keyring daemon's control socket: %s", error)
            return False
        if password and reply != struct.pack(">II", 8, 0):
            log.info("the keyring daemon did not take the login keyring's password")
        return len(reply) == 8

    def forget_mistyped(self) -> bool:
        """Have the daemon forget a password that did not open the login keyring.

        The answer to its own question re-keys the keyring to that one (see
        forget_failed_login), and it may be a slip at the lock screen: the
        saved passwords would be on a password nobody knows. An empty one
        takes its place, which the daemon leaves alone. Only for a keyring
        that is there, open or not: the daemon would make a missing one.
        False: it did not hear it, and may still remember one.
        """
        login = self.collection()
        if login is None:
            return True  # nothing to re-key
        return login.answered and self.forget_failed_login("")

    def lock(self, path: str = LOGIN_PATH) -> None:
        """Shut the keyring again (what a login that cannot unlock leaves)."""
        self._call(SERVICE_PATH, SERVICE_IFACE, "Lock",
                   GLib.Variant("(ao)", ([path],)), "(aoo)")

    def change_password(self, old: str, new: str, path: str = LOGIN_PATH) -> None:
        """Re-key the keyring, keeping everything in it."""
        self.must_answer()
        self._call(SERVICE_PATH, INTERNAL_IFACE, "ChangeWithMasterPassword",
                   GLib.Variant("(o(oayays)(oayays))",
                                (path, self._secret(old), self._secret(new))), "")

    def create_login(self, password: str, label: str = "login") -> str:
        """A new login keyring, locked with the account password.

        The label is what names the file and the path, so "login" is what
        makes this the login keyring -- the one pam_gnome_keyring opens at
        the next login.
        """
        self.must_answer()
        attributes = {
            "org.freedesktop.Secret.Collection.Label": GLib.Variant("s", label),
        }
        created = self._call(
            SERVICE_PATH, INTERNAL_IFACE, "CreateWithMasterPassword",
            GLib.Variant("(a{sv}(oayays))", (attributes, self._secret(password))),
            "(o)").unpack()[0]
        try:
            self._call(SERVICE_PATH, SERVICE_IFACE, "SetAlias",
                       GLib.Variant("(so)", ("login", created)), "")
        except KeyringError as error:
            # gnome-keyring only aliases 'default'; the name is what counts.
            log.info("the login alias was not set (%s)", error)
        return created
