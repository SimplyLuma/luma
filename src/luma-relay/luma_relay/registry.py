"""The record of each Windows program, and where it is kept.

``apps/ID`` is the program's own folder: it can write to it. ``state/ID`` is
ours: the record that says what the program may see, the lock, the log. No
sandbox gets to write there.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from . import inside
from .config import data_home, windows_apps_root
from .errors import RelayError


APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{7,80}$")
LARGEST_RECORD = 1024 * 1024


def validate_app_id(app_id: str) -> str:
    if not APP_ID.fullmatch(app_id):
        raise RelayError("The Relay application identifier is invalid.")
    return app_id


def capsule_root(app_id: str) -> Path:
    return windows_apps_root() / validate_app_id(app_id)


def state_root(app_id: str, *, make: bool = False) -> Path:
    root = windows_apps_root().parent / "state" / validate_app_id(app_id)
    if make:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def lock(app_id: str, *, wait: bool = False) -> TextIO | None:
    """Own a program's environment until the result is closed; None while somebody else does.

    A sandbox must never inherit it: whoever has the open lock can let go of it.
    """
    stream = (state_root(app_id, make=True) / "lock").open("a")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        stream.close()
        return None
    return stream


def manifest_path(app_id: str) -> Path:
    return state_root(app_id) / "manifest.json"


def label(value: object) -> str:
    """A name a program gave itself, fit for one line anywhere."""
    text = "".join(" " if character.isspace() else character for character in str(value)
                   if character.isspace() or inside.one_line(character)
                   and character not in "‪‫‬‭‮⁦⁧⁨⁩")
    return " ".join(text.split())[:120].strip() or "Windows Application"


def _valid(app_id: str, text: str | bytes) -> dict[str, Any]:
    payload = json.loads(text)
    if not isinstance(payload, dict) or payload.get("schema") != 1 or payload.get("app_id") != app_id:
        raise RelayError("The Relay application record is not valid.")
    return payload


def _take_over(app_id: str) -> dict[str, Any]:
    """The record of a program from before this folder: it lay where the program could change it.

    So it says what the program is called and where it is. It can't add to what
    the program may see: a folder that not every program gets has to be shared
    again. The old file stays, for an older Luma that is started again.
    """
    from . import base, icons
    old = _valid(app_id, inside.read(capsule_root(app_id), "manifest.json", LARGEST_RECORD))
    own, away = None, False
    try:
        source = Path(str(old["source_path"]))
        with inside.plain(source) as stream:
            same = hashlib.file_digest(stream, "sha256").hexdigest()[:12] == app_id[-12:]
        # A program that updated itself keeps its folder where every program may look anyway.
        if not same and not any(source.parent.resolve().is_relative_to(usual) for usual in base.usual_folders()):
            raise ValueError
        own = source.parent if base.may_share_program_folder(source.parent) else None
    except FileNotFoundError:
        away = True  # on a stick, perhaps
    except (KeyError, OSError, ValueError):
        source = None
    had = {str(grant.get("path")): grant.get("mode") for grant in old.get("grants") or [] if isinstance(grant, dict)}
    executable = str(old.get("executable", ""))
    outside = executable.startswith("/") and not executable.startswith("/relay/")
    if outside and own is None and not away:
        source = None  # opening the file again makes a new record
    elif not outside:
        own, source = None, None if away else source
    record = {key: str(old[key])[:4096] for key in (
        "platform", "engine", "engine_version", "processor", "source_name", "source_sha256", "installed_at",
        "arguments") if key in old}
    record.update({key: bool(old[key]) for key in (
        "source_authenticode_present", "network", "notifications", "portable", "kept", "offered", "console",
        "dotnet") if key in old})
    record.update(
        name=str(old.get("name", "")), executable=executable,
        grants=[{**grant, "mode": "read-write" if had[grant["path"]] == "read-write" else "read-only"}
                for grant in base.person_grants(own) if grant["path"] in had],
        components=[str(name)[:80] for name in old.get("components", []) if isinstance(name, str)][:20]
        if isinstance(old.get("components"), list) else [],
        icon=icons.icon_name(app_id) if old.get("icon") == icons.icon_name(app_id) else icons.GENERIC)
    if source is not None:
        record["source_path"] = str(source)
    if away and outside:
        # Not written down yet: its folder can only be known by the file.
        return {**record, "schema": 1, "app_id": app_id, "name": label(record["name"])}
    write_manifest(app_id, record)
    return read_manifest(app_id)


def read_manifest(app_id: str) -> dict[str, Any]:
    root, path = capsule_root(app_id), manifest_path(app_id)
    try:
        if not root.is_dir() or root.is_symlink():
            raise RelayError("This program is no longer installed.")
        if not path.is_file():
            return _take_over(app_id)
        return _valid(app_id, path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
        raise RelayError(f"Relay could not read the application record: {error}.") from error


def write_manifest(app_id: str, payload: dict[str, Any]) -> Path:
    capsule_root(app_id).mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = state_root(app_id, make=True) / "manifest.json"
    payload = dict(payload)
    payload["schema"] = 1
    payload["app_id"] = app_id
    payload["name"] = label(payload.get("name", ""))
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    fd, temporary = tempfile.mkstemp(prefix=".manifest-", dir=destination.parent, text=True)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        return destination
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def forget(app_id: str) -> None:
    shutil.rmtree(state_root(app_id), ignore_errors=True)


def list_manifests() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for path in sorted(windows_apps_root().iterdir()):
        if APP_ID.fullmatch(path.name):
            try:
                results.append(read_manifest(path.name))
            except RelayError:
                continue
    return results


def applications_directory() -> Path:
    root = data_home() / "applications"
    root.mkdir(mode=0o755, parents=True, exist_ok=True)
    return root
