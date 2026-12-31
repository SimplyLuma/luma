# SPDX-License-Identifier: Apache-2.0
"""Session trial: a desktop or shell Mod whose session does not start sends the person back to Prairie.

A phone has no keyboard and no text console, so a broken shell must land in Prairie with nothing but the
PIN. luma-mod-session-trial.service (system, luma-mods) watches logind while a delivered desktop Mod is
here, and exits when none is.

- A trial: the first sign-in to a Mod's session after it was turned on (the engine arms it,
  untried/MOD) or after the person used another session. It passes once the session has run 60 s and
  its session-shells.d provider answers (/usr/libexec/luma-os/session-shell, the lookup greenboot uses).
  It fails when the session ends before the provider answered, or the provider has not answered after
  90 s (the session is then ended), unless the disk is still busy loading it: a first start from a slow
  disk gets up to 4 minutes. A session whose provider answered did start: ending it soon after is
  a person signing out or switching, not a failure, and the next sign-in is still a trial.
- Crash loops: sessions of the same Mod that end within 30 s, in a row with no other session between,
  are a failure too: two if the shell never answered, three if it did (it comes up and falls over, or a
  person signs out that fast, which nothing here can tell apart).
- Turning a Mod off (not a pause) drops its untried marker and failure count, and the last one off the
  per-person records too.
- On luma-hold nothing of this counts: it goes on with Prairie by itself in the same sign-in, keeps the person's
  choice, and leaves the desktop out after two failures until they try it again (Mods offers it).
- A failure: the person's AccountsService session goes back to "gnome" (Prairie), a note waits for
  Prairie (NOTICES/UID.json, shown by luma-mod-session notice), and the Mod's failure count goes up.
  Two failures in a row pause the Mod: the engine turns it off through its usual transaction, keeps its
  download, and Mods shows it as paused.

State: /var/lib/luma/mods/session-trial, for root alone like all of /var/lib/luma/mods; the notes are in
/var/lib/luma/mod-notices, where the person's session can read them. Failure drill: "MOD:session" in /run/luma/mods/inject-failure
makes the Mod's session wrapper fail.
"""
from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Callable

from . import sessions

STATE = Path(os.environ.get("LUMA_MODS_SESSION_TRIAL", "/var/lib/luma/mods/session-trial"))
NOTICES = Path(os.environ.get("LUMA_MODS_NOTICES", "/var/lib/luma/mod-notices"))
UNIT = "luma-mod-session-trial.service"
SESSION_SHELL = "/usr/libexec/luma-os/session-shell"
PRAIRIE = "gnome"
PASS_AFTER = 60
ANSWER_WITHIN = 90
ANSWER_AT_MOST = 240
DISK_BUSY = 20.0  # percent of the last 10 s in which something waited for the disk (/proc/pressure/io)
IO_PRESSURE = Path("/proc/pressure/io")
SHORT = 30
SHORT_LOOP = 2
SHORT_LOOP_ANSWERED = 3
FAILURES_TO_PAUSE = 2
TICK = 5
TICK_STARTING = 1  # while a session has not answered yet, so one left after a few seconds is known to have started
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def arm(mod: str) -> None:
    """The engine turned MOD on (or fetched a new build of it): its next sign-in is a trial."""
    (STATE / "untried").mkdir(mode=0o755, parents=True, exist_ok=True)
    (STATE / "untried" / mod).write_text("", encoding="utf-8")
    sessions.try_again(mod)
    _write(STATE / "failures" / f"{mod}.json", {"count": 0})
    run("systemctl", "start", "--no-block", UNIT)


def disarm(mod: str) -> None:
    """The engine turned MOD off: its trial records go, and the state folders with them once empty, so a
    Mod turned on and off leaves nothing behind. A pause keeps them (the trial still writes its count)."""
    (STATE / "untried" / mod).unlink(missing_ok=True)
    (STATE / "failures" / f"{mod}.json").unlink(missing_ok=True)
    sessions.try_again(mod)
    for notice in NOTICES.glob("*.json"):
        if _read(notice).get("mod") == mod:
            notice.unlink(missing_ok=True)
    if not any(any((STATE / folder).glob("*")) for folder in ("untried", "failures")):
        # No desktop Mod is left to try: what each person last signed in to means nothing either.
        for record in STATE.glob("*.json"):
            record.unlink(missing_ok=True)
    shutil.rmtree(STATE / "notices", ignore_errors=True)  # up to luma-mods 1.luma.33: no person could read it
    for folder in (STATE / "untried", STATE / "failures", NOTICES, STATE):
        try:
            folder.rmdir()
        except OSError:
            pass  # missing, or still holds another Mod's records or a person's


def run(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, env=ENV, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(list(args), 1, "", str(error))


def disk_busy() -> bool:
    """Whether programs are waiting for the disk right now: a session on a cold, slow disk is still loading."""
    try:
        for line in IO_PRESSURE.read_text(encoding="utf-8").splitlines():
            if line.startswith("some "):
                return float(dict(part.split("=", 1) for part in line.split()[1:])["avg10"]) >= DISK_BUSY
    except (OSError, ValueError, KeyError):
        pass
    return False


class Trials:
    """The rules, without logind: the service feeds it sessions and ticks."""

    def __init__(self, *, set_session: Callable[[int, str], None], provider_answers: Callable[[int, str, str], bool],
                 pause: Callable[[str, str], bool], end_session: Callable[[str], None],
                 titles: Callable[[str], str] = lambda mod: mod, loading: Callable[[], bool] = lambda: False,
                 held: Callable[[int], bool] = lambda uid: False) -> None:
        self.set_session, self.provider_answers, self.pause = set_session, provider_answers, pause
        self.end_session, self.titles, self.loading, self.held = end_session, titles, loading, held
        self.sessions: dict[str, dict] = {}

    def _user(self, uid: int) -> dict:
        return _read(STATE / f"{uid}.json")

    def session_new(self, session: str, uid: int, mod: str | None, stem: str, now: float) -> None:
        user = self._user(uid)
        last, user["last"] = user.get("last", ""), mod or ""
        if last != user["last"]:
            user["short"] = {}  # another session came between: nothing is looping
        _write(STATE / f"{uid}.json", user)
        if not mod:
            return
        trial = (STATE / "untried" / mod).exists() or last != mod
        self.sessions[session] = {"uid": uid, "mod": mod, "stem": stem, "started": now, "trial": trial,
                                  "answered": False}

    def starting(self, now: float) -> bool:
        """Whether a session is still to answer (a later session that has not by ANSWER_WITHIN is left alone)."""
        return any(not entry["answered"] and not entry.get("done") and now - entry["started"] < ANSWER_WITHIN
                   for entry in self.sessions.values())

    def tick(self, now: float) -> None:
        for session, entry in list(self.sessions.items()):
            age = now - entry["started"]
            entry["held"] = entry.get("held", False) or self.held(entry["uid"])
            if entry.get("done") or (not entry["trial"] and age >= ANSWER_WITHIN):
                continue
            if not entry["answered"]:
                entry["answered"] = self.provider_answers(entry["uid"], session, entry["stem"])
            if not entry["trial"]:
                continue
            if entry["answered"] and age >= PASS_AFTER:
                self._passed(entry)
            elif not entry["answered"] and age >= ANSWER_WITHIN and (age >= ANSWER_AT_MOST or not self.loading()):
                if entry["held"]:
                    entry["done"] = True  # luma-hold went on with Prairie by itself: signed in, with apps open
                    continue
                self._failed(entry, "its shell did not answer")
                self.end_session(session)

    def session_removed(self, session: str, now: float) -> None:
        entry = self.sessions.pop(session, None)
        if entry is None or entry.get("done") or entry.get("held"):
            return
        mod, uid = entry["mod"], entry["uid"]
        user = self._user(uid)
        short = user.get("short", {}) if isinstance(user.get("short"), dict) else {}
        if entry["trial"] and not entry["answered"]:
            self._failed(entry, "it ended before it started")
            return
        if now - entry["started"] < SHORT:
            short[mod] = int(short.get(mod, 0)) + 1
        else:
            short[mod] = 0
        user["short"] = short
        _write(STATE / f"{uid}.json", user)
        if short[mod] >= (SHORT_LOOP_ANSWERED if entry["answered"] else SHORT_LOOP):
            self._failed(entry, "it kept ending right after it started")

    def _passed(self, entry: dict) -> None:
        entry["done"] = True
        (STATE / "untried" / entry["mod"]).unlink(missing_ok=True)
        _write(STATE / "failures" / f"{entry['mod']}.json", {"count": 0})

    def _failed(self, entry: dict, reason: str) -> None:
        entry["done"] = True
        mod, uid = entry["mod"], entry["uid"]
        self.set_session(uid, PRAIRIE)
        user = self._user(uid)
        user["last"], user["short"] = "", {}
        _write(STATE / f"{uid}.json", user)
        count = int(_read(STATE / "failures" / f"{mod}.json").get("count", 0)) + 1
        title = self.titles(mod)
        text = f"{title} didn't start, so you're back in Prairie. Nothing was removed."
        if count >= FAILURES_TO_PAUSE and self.pause(mod, reason):
            count = 0
            text = f"{title} didn't start twice, so it's paused and you're back in Prairie. " \
                   "Turn it on in Mods to try again."
        _write(STATE / "failures" / f"{mod}.json", {"count": count, "last": reason})
        _write(NOTICES / f"{uid}.json", {"id": uuid.uuid4().hex, "mod": mod, "text": text}, mode=0o644)


# ── the service ─────────────────────────────────────────────────────────

def accounts_set_session(uid: int, session: str) -> None:
    accounts = ("org.freedesktop.Accounts", "/org/freedesktop/Accounts", "org.freedesktop.Accounts")
    found = run("busctl", "--json=short", "call", *accounts, "FindUserById", "x", str(uid))
    try:
        path = json.loads(found.stdout)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return
    run("busctl", "call", accounts[0], path, "org.freedesktop.Accounts.User", "SetSession", "s", session)


def provider_answers(uid: int, session: str, stem: str) -> bool:
    """The session's provider (session-shells.d) answers on the person's bus, as greenboot asks it. A Mod
    with no provider of its own is judged by time alone."""
    found = run(SESSION_SHELL, stem).stdout.strip()
    if not found or found.endswith("/gnome.conf"):
        return True
    values = {}
    try:
        for line in Path(found).read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                values[key.strip()] = value.strip()
    except OSError:
        return False
    if not values.get("BusName"):
        return True
    try:
        gid = pwd.getpwuid(uid).pw_gid
    except KeyError:
        return False
    if values.get("Property"):
        query = ["get-property", values["BusName"], values.get("ObjectPath", "/"), values.get("Interface", ""),
                 values["Property"]]
    else:
        query = ["--auto-start=no", "call", values["BusName"], values.get("ObjectPath") or "/", "org.freedesktop.DBus.Peer", "Ping"]
    return run("setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "env",
               f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus", "busctl", "--user", "--timeout=5",
               *query).returncode == 0


def saved_session(uid: int) -> str:
    """The person's AccountsService session (what GDM signs in to), casefolded; "" when unknown."""
    accounts = ("org.freedesktop.Accounts", "/org/freedesktop/Accounts", "org.freedesktop.Accounts")
    try:
        path = json.loads(run("busctl", "--json=short", "call", *accounts, "FindUserById", "x", str(uid)).stdout)["data"][0]
        value = json.loads(run("busctl", "--json=short", "get-property", accounts[0], path,
                               "org.freedesktop.Accounts.User", "Session").stdout)["data"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
    return value.casefold() if isinstance(value, str) else ""


def session_stem(uid: int, session: str) -> str:
    """XDG_SESSION_DESKTOP of a session (the session file's name under GDM), from its processes."""
    procs = Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/session-{session}.scope/cgroup.procs")
    try:
        pids = procs.read_text().split()
    except OSError:
        return ""
    for pid in pids:
        try:
            environment = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for entry in environment:
            if entry.startswith(b"XDG_SESSION_DESKTOP="):
                return entry.split(b"=", 1)[1].decode("utf-8", "replace").casefold()
    return ""


def mod_sessions() -> dict[str, str]:
    """Session file name -> desktop Mod, for the desktop Mods turned on here."""
    from . import builtin_engine as engine
    found = {}
    for name in engine.names():
        try:
            manifest = engine.load(name)
        except (engine.EngineError, OSError, ValueError):
            continue
        if engine.is_desktop(manifest) and engine.enabled(manifest):
            for path in manifest.get("desktop", {}).get("sessions", []):
                found[Path(path).stem.casefold()] = name
    return found


def pause(mod: str, reason: str) -> bool:
    """Through the engine's own transaction (luma-mod-builtin.service), like SetDesktop off."""
    from . import builtin_engine as engine
    current = engine.read_journal()
    if (current and current.get("result") == "running") or engine.REQUEST.exists():
        return False
    try:
        manifest = engine.load(mod)
    except (engine.EngineError, OSError, ValueError):
        return False
    engine._write_json(engine.REQUEST, engine.new_record(mod, "remove", False, manifest=manifest, pause=reason))
    return run("systemctl", "start", "--no-block", "luma-mod-builtin.service").returncode == 0


def title(mod: str) -> str:
    from . import builtin_engine as engine
    try:
        return engine.short_title(engine.load(mod))
    except (engine.EngineError, OSError, ValueError):
        return mod


def is_sign_in(values: dict[str, str]) -> bool:
    """Somebody signed in to a desktop, by logind's words for the session. Not the ones luma-hold opens for a
    desktop it starts ahead or changes to: it says itself when one fails, and one nobody chose ends early."""
    return values.get("Class") == "user" and values.get("Type") in {"wayland", "x11"} \
        and values.get("User", "").isdecimal() and values.get("Service") != "luma-desktop"


def main() -> int:
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    loop = GLib.MainLoop()
    trials = Trials(set_session=accounts_set_session, provider_answers=provider_answers, pause=pause,
                    end_session=lambda session: run("loginctl", "terminate-session", session), titles=title,
                    loading=disk_busy, held=lambda uid: sessions.held_seat() == uid)
    waiting: dict[str, tuple[int, float, str]] = {}
    quick = False

    def identify(now: float) -> None:
        if not waiting:
            return
        known = mod_sessions()
        for session, (uid, seen, saved) in list(waiting.items()):
            stem = session_stem(uid, session)
            if stem or now - seen > SHORT:
                del waiting[session]
                stem = stem or saved
                trials.session_new(session, uid, known.get(stem), stem, seen)

    def starting() -> bool:
        nonlocal quick
        now = time.monotonic()
        identify(now)
        trials.tick(now)
        quick = bool(waiting) or trials.starting(now)
        return GLib.SOURCE_CONTINUE if quick else GLib.SOURCE_REMOVE

    def signal(_bus, _sender, _path, _interface, name, parameters) -> None:
        nonlocal quick
        session, path = parameters.unpack()
        if name == "SessionRemoved":
            pending = waiting.pop(session, None)
            if pending is not None:
                # It ended before its processes could be read (a shell that exits at once): judged by the
                # session the person signed in to, which GDM saved before starting it.
                uid, seen, saved = pending
                trials.session_new(session, uid, mod_sessions().get(saved), saved, seen)
            trials.session_removed(session, time.monotonic())
            return
        shown = run("loginctl", "show-session", session, "-p", "User", "-p", "Class", "-p", "Type", "-p", "Service").stdout
        values = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        if is_sign_in(values):
            waiting[session] = (int(values["User"]), time.monotonic(), saved_session(int(values["User"])))
            if not quick:
                quick = True
                GLib.timeout_add_seconds(TICK_STARTING, starting)

    for member in ("SessionNew", "SessionRemoved"):
        bus.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", member,
                             "/org/freedesktop/login1", None, Gio.DBusSignalFlags.NONE, signal)

    def tick() -> bool:
        now = time.monotonic()
        identify(now)
        trials.tick(now)
        if not waiting and not trials.sessions and not mod_sessions():
            loop.quit()  # no desktop Mod is on: nothing to watch
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add_seconds(TICK, tick)
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
