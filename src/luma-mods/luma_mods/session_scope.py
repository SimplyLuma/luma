# SPDX-License-Identifier: Apache-2.0
"""Session-scoped settings: a shell Mod's changes to shared dconf settings stay in its own sessions.

A desktop or shell Mod lists, in its manifest's "session_scoped_settings", the dconf paths its shell
changes in the person's database (Phosh: /sm/puri/phosh/, some of /org/gnome/desktop/). The build writes
them to /usr/share/luma/mods/MOD/session-scoped-settings and refuses Prairie's own (/org/gnome/shell/,
/org/project-luma/). The Mod's session wrapper (session-bound) runs `luma-mod-session start MOD` before
the shell and `end MOD` after it:

  start  Prairie's values of those paths -> ~/.local/state/luma/mods/MOD/settings-prairie.ini, then the
         journal (session-scope.json), then the paths are reset and the Mod's own saved values loaded
         (settings-MOD.ini; the first time the Mod's defaults, /usr/share/luma/mods/MOD/session-defaults.ini)
  end    the Mod's values -> settings-MOD.ini, the paths reset, Prairie's loaded back, the journal gone

Absent keys stay absent: only the listed paths are dumped, reset and loaded. A session that ended without
`end` (killed, crashed, power lost) leaves its journal; luma-session-scope-restore.service, a user unit
ordered before every graphical session, runs `restore`, which finishes it once that session is gone.
Inert without a journal or a Mod that lists paths.

`notice` shows the note the session trial (session_trial.py) left when a Mod's session failed and the
person was sent back to Prairie.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

MODS = Path(os.environ.get("LUMA_MODS_SHARE", "/usr/share/luma/mods"))
SESSIONS = Path("/run/systemd/sessions")
NOTICE_RETRY = 3.0  # seconds
NOTICES = Path(os.environ.get("LUMA_MODS_NOTICES", "/var/lib/luma/mod-notices"))
JOURNAL = "session-scope.json"
UNSCOPABLE = ("/org/gnome/shell/", "/org/project-luma/")
NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")


def state_root() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "luma/mods"


def valid_path(item: str) -> bool:
    parts = item.strip("/").split("/")
    if not item.startswith("/") or "//" in item or len(parts) < 2 \
            or any(not part or not all(c.isalnum() or c in "-_." for c in part) for part in parts):
        return False
    directory = item if item.endswith("/") else item + "/"
    return not any(directory.startswith(path) or path.startswith(directory) for path in UNSCOPABLE)


def scoped_paths(mod: str) -> list[str]:
    """The Mod's scoped paths, checked again here: the base never trusts a layer's list."""
    if not mod or set(mod) - NAME_CHARS:
        return []
    try:
        lines = (MODS / mod / "session-scoped-settings").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    return sorted({line.strip() for line in lines if valid_path(line.strip())})


class Dconf:
    """The person's dconf database, through the dconf tool."""

    def _run(self, *args: str, text: str | None = None) -> str:
        result = subprocess.run(["dconf", *args], input=text, capture_output=True, text=True, check=False,
                                timeout=60)
        if result.returncode != 0:
            raise OSError(f"dconf {args[0]}: {result.stderr.strip()}")
        return result.stdout

    def dump(self, directory: str) -> str:
        return self._run("dump", directory)

    def read(self, key: str) -> str:
        return self._run("read", key).strip()

    def reset(self, path: str) -> None:
        self._run("reset", *(["-f"] if path.endswith("/") else []), path)

    def load(self, text: str) -> None:
        if text.strip():
            self._run("load", "/", text=text)


def capture(dconf, paths: list[str]) -> str:
    """The paths' values as one dconf keyfile rooted at /."""
    out: list[str] = []
    for path in paths:
        if path.endswith("/"):
            base = path.strip("/")
            for line in dconf.dump(path).splitlines():
                if line.startswith("[") and line.endswith("]"):
                    inner = line[1:-1].strip("/")
                    line = f"[{base}/{inner}]" if inner else f"[{base}]"
                out.append(line)
        else:
            value = dconf.read(path)
            if value:
                parent, _sep, key = path.strip("/").rpartition("/")
                out += [f"[{parent}]", f"{key}={value}", ""]
    return "\n".join(out).strip() + "\n" if any(line.strip() for line in out) else ""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _reset(dconf, paths: list[str]) -> None:
    for path in paths:
        dconf.reset(path)


def session_alive(session: str) -> bool:
    """Whether a logind session still runs (its state file is there and it is not closing)."""
    if not session or not session.isalnum():
        return False
    text = _read(SESSIONS / session)
    return bool(text) and "STATE=closing" not in text.splitlines()


def start(mod: str, dconf=None, session: str | None = None) -> bool:
    dconf = dconf or Dconf()
    restore(dconf)
    paths = scoped_paths(mod)
    if not paths:
        return False
    root = state_root() / mod
    _write(root / "settings-prairie.ini", capture(dconf, paths))
    session = os.environ.get("XDG_SESSION_ID", "") if session is None else session
    _write(root / JOURNAL, json.dumps({"mod": mod, "paths": paths, "session": session, "phase": "mod"}) + "\n")
    _reset(dconf, paths)
    own = root / f"settings-{mod}.ini"
    dconf.load(_read(own) if own.is_file() else _read(MODS / mod / "session-defaults.ini"))
    return True


def end(mod: str, dconf=None) -> bool:
    """The Mod's values saved, Prairie's back. Safe to run twice: the journal's phase says how far it got."""
    dconf = dconf or Dconf()
    root = state_root() / mod
    try:
        journal = json.loads(_read(root / JOURNAL))
    except ValueError:
        journal = None
    if not isinstance(journal, dict) or not isinstance(journal.get("paths"), list):
        (root / JOURNAL).unlink(missing_ok=True)
        return False
    paths = [path for path in journal["paths"] if isinstance(path, str) and valid_path(path)]
    if journal.get("phase") == "mod":
        _write(root / f"settings-{mod}.ini", capture(dconf, paths))
        journal["phase"] = "restoring"
        _write(root / JOURNAL, json.dumps(journal) + "\n")
    _reset(dconf, paths)
    dconf.load(_read(root / "settings-prairie.ini"))
    (root / JOURNAL).unlink(missing_ok=True)
    return True


def restore(dconf=None, alive=session_alive) -> list[str]:
    """Finish every restore whose session is gone."""
    finished = []
    root = state_root()
    for journal in sorted(root.glob(f"*/{JOURNAL}")) if root.is_dir() else ():
        try:
            session = json.loads(_read(journal)).get("session", "")
        except (ValueError, AttributeError):
            session = ""
        if alive(str(session)):
            continue
        end(journal.parent.name, dconf or Dconf())
        finished.append(journal.parent.name)
    return finished


def notice() -> bool:
    """The session trial's note for this person, shown once."""
    try:
        note = json.loads(_read(NOTICES / f"{os.getuid()}.json"))
    except ValueError:
        return False
    if not isinstance(note, dict) or not note.get("id") or not note.get("text"):
        return False
    seen = state_root() / "notice-seen"
    if _read(seen).strip() == note["id"]:
        return False
    # "@i -1": a bare -1 is an option to gdbus, which then calls nothing.
    command = ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
               "--object-path", "/org/freedesktop/Notifications",
               "--method", "org.freedesktop.Notifications.Notify", "Mods", "0", "org.projectluma.Mods",
               "Back in Prairie", str(note["text"]).lstrip("-"), "[]", "{}", "@i -1"]
    for attempt in range(3):  # the shell may still be starting
        if attempt:
            time.sleep(NOTICE_RETRY)
        done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
        if done.returncode == 0:
            break
    else:
        print(f"the note was not shown: {done.stderr.strip()[:200]}", file=sys.stderr)
        return False
    _write(seen, note["id"] + "\n")
    return True


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) == 2 and argv[0] in {"start", "end"}:
            (start if argv[0] == "start" else end)(argv[1])
        elif argv == ["restore"]:
            for mod in restore():
                print(f"luma-mod-session: put Prairie's settings back after {mod}")
        elif argv == ["notice"]:
            notice()
        else:
            print("usage: luma-mod-session start MOD | end MOD | restore | notice", file=sys.stderr)
            return 2
    except (OSError, subprocess.SubprocessError) as error:
        print(f"luma-mod-session: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
