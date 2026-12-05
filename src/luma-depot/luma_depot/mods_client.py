# SPDX-License-Identifier: Apache-2.0
"""Built-in Mods: the client for org.projectluma.ModTransactions1 and the words Depot shows.

The service owns removing and reinstalling a built-in Mod (Android on Luma);
Depot lists what it reports, starts a transaction and follows it. Every call
is asynchronous on the system bus. A service that is missing, or too old to
know these methods, makes the Mods page say Mods are not available here;
nothing else in Depot depends on it.

`FakeModsClient` stands in for the service in Depot's fixture and preview
modes (LUMA_DEPOT_FIXTURE_STATE=mods, mods:remove-sheet, mods:removing,
mods:removed, mods:error, mods:unavailable).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from typing import Callable

BUS_NAME = "org.projectluma.ModTransactions1"
OBJECT_PATH = "/org/projectluma/ModTransactions1"
INTERFACE = "org.projectluma.ModTransactions1"
SCHEMA = "org.luma.builtin-mods/v1"
REFUSED = "org.projectluma.ModTransactions1.Error.Refused"

#: Errors that mean the service is not on this computer (or does not know these methods).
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
NO_ANSWER = frozenset({
    "org.freedesktop.DBus.Error.NoReply",
    "org.freedesktop.DBus.Error.Timeout",
    "org.freedesktop.DBus.Error.TimedOut",
})

STATES = ("installed", "removed", "needs-repair")
RESULTS = ("running", "done", "rolled-back", "failed")
UNAVAILABLE = "Mods are not available on this computer"

#: Words that belong to one Mod; any other Mod gets the general ones.
_MOD_WORDS = {
    "android": {"apps": "Android apps", "kept": "your Android apps are kept",
                "kept_toast": "Your Android apps are kept"},
}


@dataclass(frozen=True)
class Mod:
    name: str
    id: str
    title: str
    kind: str
    summary: str
    state: str
    code_bytes: int = 0
    data_bytes: int = 0
    kept_data: bool = False


@dataclass(frozen=True)
class Transaction:
    id: str
    mod: str
    action: str
    step: str
    progress: float
    result: str
    message: str = ""
    delete_data: bool = False

    @property
    def running(self) -> bool:
        return self.result == "running"


class ModsError(Exception):
    """A call that did not work, in words a person can read. `absent`: the service is not here."""

    def __init__(self, message: str, *, absent: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.absent = absent


# ── reading what the service says ─────────────────────────────────────────

def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def parse_transaction(value: object) -> Transaction | None:
    """GetBuiltinTransaction's object (or its JSON text); None when there is none."""
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else None
    if not isinstance(value, dict) or not _string(value.get("id")):
        return None
    result = _string(value.get("result"))
    progress = value.get("progress")
    progress = float(progress) if isinstance(progress, (int, float)) and not isinstance(progress, bool) else 0.0
    return Transaction(
        id=value["id"], mod=_string(value.get("mod")), action=_string(value.get("action")),
        step=_string(value.get("step")), progress=min(1.0, max(0.0, progress)),
        result=result if result in RESULTS else "failed", message=_string(value.get("message")),
        delete_data=value.get("delete_data") is True)


def parse_listing(text: str) -> tuple[tuple[Mod, ...], Transaction | None]:
    """ListBuiltin's JSON: the Mods and the transaction in flight (or the last one)."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("not a built-in Mods list")
    mods = []
    for entry in data.get("mods") or ():
        if not isinstance(entry, dict) or not _string(entry.get("name")):
            continue
        state = _string(entry.get("state"))
        mods.append(Mod(
            name=entry["name"], id=_string(entry.get("id")),
            title=_string(entry.get("title")) or entry["name"], kind=_string(entry.get("kind")),
            summary=_string(entry.get("summary")), state=state if state in STATES else "needs-repair",
            code_bytes=_count(entry.get("code_bytes")), data_bytes=_count(entry.get("data_bytes")),
            kept_data=entry.get("kept_data") is True))
    return tuple(mods), parse_transaction(data.get("transaction"))


def split_remote_error(message: str) -> tuple[str, str]:
    """GDBus puts the remote error's name in front of its message: "GDBus.Error:<name>: <text>"."""
    if message.startswith("GDBus.Error:"):
        name, _sep, text = message[len("GDBus.Error:"):].partition(": ")
        return name.strip(), text.strip()
    return "", message.strip()


def error_words(name: str, text: str, action: str = "") -> ModsError:
    """A D-Bus error as a person reads it; never a traceback (only the message's first line is kept)."""
    text = text.strip().splitlines()[0].strip() if text.strip() else ""
    verb = {"remove": "Uninstall", "reinstall": "Reinstall"}.get(action, "")
    if name in ABSENT:
        return ModsError(UNAVAILABLE, absent=True)
    if name == REFUSED:
        return ModsError(text or (f"{verb} was not allowed." if verb else "That was not allowed."))
    if name in NOT_ALLOWED:
        return ModsError(f"{verb} was not allowed." if verb else "That was not allowed.")
    if name in NO_ANSWER:
        return ModsError("The Mods service did not answer.")
    return ModsError("Depot could not reach the Mods service.")


# ── words ─────────────────────────────────────────────────────────────────

def size_words(value: int) -> str:
    """Decimal, as Depot's sizes are (window.megabytes): 2.4 GB, 380 MB."""
    if value <= 0:
        return ""
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.1f} GB"
    return f"{max(1, round(value / 1_000_000))} MB"


def _words(mod_name: str, key: str) -> str:
    general = {"apps": "its data", "kept": "its data is kept", "kept_toast": "Its data is kept"}
    return _MOD_WORDS.get(mod_name, general)[key]


def status_words(mod: Mod) -> str:
    """The card's state line: "Installed · 2.4 GB", "Removed · your Android apps are kept"."""
    size = size_words(mod.code_bytes + mod.data_bytes)
    if mod.state == "installed":
        return f"Installed · {size}" if size else "Installed"
    if mod.state == "removed":
        return f"Removed · {_words(mod.name, 'kept')}" if mod.kept_data else "Removed"
    return f"Needs repair · {size}" if size else "Needs repair"


def action_for(mod: Mod) -> str:
    """The one action a Mod offers: "remove" while it is installed, else "reinstall" (a repair too)."""
    return "remove" if mod.state == "installed" else "reinstall"


def delete_label(mod: Mod) -> tuple[str, str]:
    """The remove sheet's switch: its words and the quiet line under them. "Also delete Android apps and
    their data" in one line is cut short in a phone's panel, so "and their data" goes under it."""
    if mod.name in _MOD_WORDS:
        return f"Also delete {_words(mod.name, 'apps')}", "And their data"
    return "Also delete its data", ""


def sheet_body(mod: Mod, delete_data: bool) -> str:
    if mod.name in _MOD_WORDS:
        apps = _words(mod.name, "apps")
        if delete_data:
            return f"{apps} and their data are deleted too. This cannot be undone."
        return f"{apps} and their data are kept. Reinstall brings them back."
    if delete_data:
        return "Its data is deleted too. This cannot be undone."
    return "Its data is kept. Reinstall brings it back."


def finished_words(title: str, mod_name: str, transaction: Transaction) -> str:
    """The toast for a transaction that is done."""
    if transaction.action == "reinstall":
        return f"{title} reinstalled"
    if transaction.delete_data:
        return f"{title} uninstalled with its apps and data" if mod_name in _MOD_WORDS else \
            f"{title} uninstalled with its data"
    return f"{title} uninstalled. {_words(mod_name, 'kept_toast')}"


def failure_words(transaction: Transaction) -> str:
    """What the card says when a transaction did not finish: the service's message, and whether anything
    changed."""
    verb = "Uninstall" if transaction.action == "remove" else "Reinstall"
    message = transaction.message.strip().splitlines()[0].strip() if transaction.message.strip() else \
        f"{verb} did not finish."
    if transaction.result == "rolled-back" and "nothing was changed" not in message.casefold():
        if not message.endswith((".", "!", "?")):
            message += "."
        return f"{message} Nothing was changed."
    return message


# ── the client ────────────────────────────────────────────────────────────

Reply = Callable[[object, "ModsError | None"], None]


class ModsClient:
    """org.projectluma.ModTransactions1 on the system bus; every call is async, every reply arrives on
    the main loop as callback(value, error)."""

    def __init__(self) -> None:
        from gi.repository import Gio
        self._bus = None
        self._waiting: list = []
        self.cancellable = Gio.Cancellable()

    def close(self) -> None:
        self.cancellable.cancel()

    def _with_bus(self, then: Callable[[object, ModsError | None], None]) -> None:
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
                error = ModsError(UNAVAILABLE, absent=True)
            for callback in waiting:
                callback(self._bus, error)

        Gio.bus_get(Gio.BusType.SYSTEM, self.cancellable, got)

    def _call(self, method: str, parameters, reply: Reply, *, action: str = "", interactive: bool = False,
              transform: Callable[[str], object] = lambda value: value) -> None:
        from gi.repository import GLib, Gio

        def with_bus(bus, error: ModsError | None) -> None:
            if error is not None:
                reply(None, error)
                return
            flags = Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION if interactive else Gio.DBusCallFlags.NONE
            # A polkit prompt waits for the person: no timeout on a call that may ask.
            timeout = GLib.MAXINT if interactive else -1
            bus.call(BUS_NAME, OBJECT_PATH, INTERFACE, method, parameters, GLib.VariantType.new("(s)"),
                     flags, timeout, self.cancellable, finished)

        def finished(bus, result) -> None:
            try:
                value = bus.call_finish(result).unpack()[0]
            except GLib.Error as error:
                if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    return
                remote, text = split_remote_error(error.message or "")
                name = Gio.DBusError.get_remote_error(error) or remote
                reply(None, error_words(name, text, action))
                return
            try:
                value = transform(value)
            except (ValueError, TypeError, KeyError):
                reply(None, ModsError("Depot could not read what the Mods service said."))
                return
            reply(value, None)

        self._with_bus(with_bus)

    def list(self, reply: Reply) -> None:
        self._call("ListBuiltin", None, reply, transform=parse_listing)

    def transaction(self, reply: Reply) -> None:
        self._call("GetBuiltinTransaction", None, reply, transform=parse_transaction)

    def remove(self, name: str, delete_data: bool, reply: Reply) -> None:
        from gi.repository import GLib
        self._call("RemoveBuiltin", GLib.Variant("(sbb)", (name, delete_data, True)), reply,
                   action="remove", interactive=True)

    def reinstall(self, name: str, reply: Reply) -> None:
        from gi.repository import GLib
        self._call("ReinstallBuiltin", GLib.Variant("(sb)", (name, True)), reply,
                   action="reinstall", interactive=True)


# ── the fixture's stand-in ────────────────────────────────────────────────

ANDROID = Mod(name="android", id="org.projectluma.mod.android", title="Android on Luma", kind="compatibility",
              summary="Run Android apps next to your Luma apps.", state="installed",
              code_bytes=1_600_000_000, data_bytes=820_000_000)

STEPS = {
    "remove": ("Stopping Android", "Removing Android on Luma", "Cleaning up"),
    "remove-data": ("Stopping Android", "Removing Android on Luma", "Deleting Android apps and their data",
                    "Cleaning up"),
    "reinstall": ("Downloading Android on Luma", "Installing Android on Luma", "Starting Android"),
}
SCENES = ("installed", "remove-sheet", "removing", "removed", "error", "unavailable")


def fixture_scene(state: str) -> str | None:
    """LUMA_DEPOT_FIXTURE_STATE → the fake's scene: "mods" is "installed", "mods:<scene>" is <scene>."""
    if state == "mods":
        return "installed"
    if state.startswith("mods:") and state[5:] in SCENES:
        return state[5:]
    return None


class FakeModsClient:
    """The Mods service for a fixture or preview: one Android Mod, a transaction that moves one step a poll.

    A scene's own transaction ("removing") holds still, so its screenshot is the same every time; one the
    person starts runs to the end. `defer=False` answers at once (tests).
    """

    def __init__(self, scene: str = "installed", *, defer: bool = True) -> None:
        self.defer = defer
        self.absent = scene == "unavailable"
        self.mod = ANDROID
        self.current: Transaction | None = None
        self.frozen = False
        self._count = 0
        if scene == "removing":
            self.current = Transaction("fixture-1", "android", "remove", "Removing Android on Luma", 0.45,
                                       "running")
            self.frozen = True
        elif scene == "removed":
            self.mod = replace(ANDROID, state="removed", code_bytes=0, kept_data=True)
        elif scene == "error":
            self.current = Transaction("fixture-1", "android", "remove", "Stopping Android", 0.2, "rolled-back",
                                       "Android could not be stopped.")

    def close(self) -> None:
        pass

    def _answer(self, reply: Reply, value: object, error: ModsError | None = None) -> None:
        if not self.defer:
            reply(value, error)
            return
        from gi.repository import GLib
        GLib.timeout_add(120, lambda: (reply(value, error), False)[1])

    def _absent(self, reply: Reply) -> bool:
        if self.absent:
            self._answer(reply, None, ModsError(UNAVAILABLE, absent=True))
        return self.absent

    def list(self, reply: Reply) -> None:
        if not self._absent(reply):
            self._answer(reply, ((self.mod,), self.current))

    def transaction(self, reply: Reply) -> None:
        if self._absent(reply):
            return
        current = self.current
        if current is not None and current.running and not self.frozen:
            steps = STEPS["remove-data" if current.delete_data else current.action]
            done = min(1.0, current.progress + 1 / (len(steps) + 1))
            if done >= 1.0:
                current = replace(current, progress=1.0, result="done", step="")
                self.mod = (replace(self.mod, state="removed", code_bytes=0,
                                    data_bytes=0 if current.delete_data else self.mod.data_bytes,
                                    kept_data=not current.delete_data)
                            if current.action == "remove" else
                            replace(ANDROID, data_bytes=self.mod.data_bytes or ANDROID.data_bytes))
            else:
                current = replace(current, progress=done, step=steps[min(len(steps) - 1, int(done * len(steps)))])
            self.current = current
        self._answer(reply, current)

    def _start(self, action: str, delete_data: bool, reply: Reply) -> None:
        if self._absent(reply):
            return
        if self.current is not None and self.current.running:
            self._answer(reply, None, ModsError("Another change to Mods is running."))
            return
        self._count += 1
        self.frozen = False
        steps = STEPS["remove-data" if delete_data else action]
        self.current = Transaction(f"fixture-{self._count + 1}", self.mod.name, action, steps[0], 0.0, "running",
                                   delete_data=delete_data)
        self._answer(reply, self.current.id)

    def remove(self, name: str, delete_data: bool, reply: Reply) -> None:
        self._start("remove", delete_data, reply)

    def reinstall(self, name: str, reply: Reply) -> None:
        self._start("reinstall", False, reply)
