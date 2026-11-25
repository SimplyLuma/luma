# SPDX-License-Identifier: Apache-2.0
"""A Flatpak's file access as a Luma file level (ADR-052, "What each format becomes").

A bundle's ``home`` or ``host`` request is the level "all files"; ``xdg-music``
and the like are "these folders"; anything else is the file picker. Luma
narrows a Flatpak only by excluding the protected paths (keys, keyrings,
browser profiles, other applications' data, sign-in scripts), never by taking
``home`` away: Flatpak puts an empty temporary folder where access was removed,
and the application's saves would vanish there. ``host`` becomes ``home`` plus
the removable-drive roots, because ``host`` also shows the whole system under
``/run/host/root``, where an exclusion cannot reach.

A running Flatpak sees a change at once through its folder view
(``flatpak_view``, which Luma's flatpak starts every sandbox through); the
override below is what its next start gets in any case, view or not.

Widening (a folder, all files) and Luma's own exclusions are user overrides,
made with ``flatpak override --user`` after the person's previous override is
backed up once (``valet_permissions``). A change rebuilds the override from
that backup plus Luma's current choices, so removing a folder Luma added
removes exactly that line and nothing is ever hidden with an empty folder.
"""
from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .errors import InstallerError
from .permission_views import PROTECTED, PROTECTED_FILES

_APP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}\Z")
_XDG = {"Desktop": "xdg-desktop", "Documents": "xdg-documents", "Downloads": "xdg-download", "Music": "xdg-music",
        "Pictures": "xdg-pictures", "Public": "xdg-public-share", "Templates": "xdg-templates", "Videos": "xdg-videos"}
REMOVABLE = ("/media", "/run/media", "/mnt")
_RANK = {"chooser": 0, "folders": 1, "all": 2}
# Luma's own system apps (Depot is the installer and reads its records) keep
# what their signed manifests declare.
FIRST_PARTY = ("org.projectluma.", "io.luma.")


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def declared_metadata(app_id: str, runner=subprocess.run) -> str:
    """The installed bundle's own metadata (not its overrides)."""
    try:
        done = runner(["flatpak", "info", "--show-metadata", app_id], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def declared_filesystems(app_id: str, runner=subprocess.run) -> list[str]:
    """What the installed bundle itself asks for (its metadata, not overrides)."""
    return filesystems_from_metadata(declared_metadata(app_id, runner))


_FS_RANK = {"ro": 0, "create": 1, "rw": 2}
_BUS_RANK = {"none": 0, "see": 1, "talk": 2, "own": 3}
_LISTS = ("filesystems", "shared", "sockets", "devices", "features", "persistent")


def _keyfile(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string(text)
    return parser


def _fs_mode(item: str) -> tuple[str, int]:
    for mode in ("ro", "create", "rw"):
        if item.endswith(":" + mode):
            return item[: -len(mode) - 1], _FS_RANK[mode]
    return item, _FS_RANK["rw"]


def narrow_override(original: str | None, metadata: str) -> str | None:
    """The person's override as Luma may restore it: never wider than the bundle's own metadata.

    The backup lives in the person's data folder, which an application might
    have been able to write. Restoring it may only take things away: removals
    ("!...", "none") stay, and anything given is kept only where the metadata
    gives the same thing at least as widely. host, home, a bus name, a device
    the bundle never asked for are dropped."""
    if original is None:
        return None
    try:
        given, declared = _keyfile(original), _keyfile(metadata)
    except configparser.Error:
        return None
    out = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    out.optionxform = str  # type: ignore[assignment]
    if given.has_section("Context"):
        kept: dict[str, str] = {}
        for key in _LISTS:
            items = [item.strip() for item in given.get("Context", key, fallback="").split(";") if item.strip()]
            allowed = [item.strip() for item in declared.get("Context", key, fallback="").split(";") if item.strip()]
            keep = []
            for item in items:
                if item.startswith("!") or key == "persistent":
                    keep.append(item)
                elif key == "filesystems":
                    base, rank = _fs_mode(item)
                    if any(_fs_mode(other)[0] == base and _fs_mode(other)[1] >= rank for other in allowed):
                        keep.append(item)
                elif item in allowed:
                    keep.append(item)
            if keep:
                kept[key] = ";".join(keep) + ";"
        if kept:
            out["Context"] = kept
    for section in ("Session Bus Policy", "System Bus Policy"):
        if not given.has_section(section):
            continue
        kept = {}
        for name, value in given.items(section):
            ceiling = declared.get(section, name, fallback="none") if declared.has_section(section) else "none"
            if _BUS_RANK.get(value.strip(), 99) <= _BUS_RANK.get(ceiling.strip(), 0):
                kept[name] = value.strip()
        if kept:
            out[section] = kept
    if given.has_section("Environment"):
        out["Environment"] = dict(given.items("Environment"))  # inside the sandbox only
    if not out.sections():
        return ""
    from io import StringIO
    stream = StringIO()
    out.write(stream, space_around_delimiters=False)
    return stream.getvalue()


def filesystems_from_metadata(text: str) -> list[str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return []
    value = parser.get("Context", "filesystems", fallback="")
    return [item.strip() for item in value.split(";") if item.strip() and not item.strip().startswith("!")]


def level(filesystems: list[str]) -> tuple[str, list[str]]:
    """The Luma file level and named folders a list of Flatpak filesystems amounts to."""
    folders: list[str] = []
    for item in filesystems:
        base = item.split(":")[0]
        if base in {"home", "host", "host-os"} or base in {"~", "~/"} or base.startswith(("/home", "/var/home")):
            return "all", []
        for name, xdg in _XDG.items():
            if base == xdg or base.startswith(xdg + "/"):
                folders.append(name)
        if base.startswith("~/") and "/" not in base[2:].strip("/") and not base[2:].startswith("."):
            folders.append(base[2:].strip("/"))
    folders = list(dict.fromkeys(folders))
    return ("folders" if folders else "chooser"), folders


def exclusions(app_id: str, declared: list[str]) -> list[str]:
    """``flatpak override`` arguments that keep protected paths out of a bundle with home access."""
    arguments: list[str] = []
    broad = level(declared)[0] == "all"
    if not broad or app_id.startswith(FIRST_PARTY):
        return arguments
    for path in PROTECTED:
        if app_id in path:
            continue  # its own data
        if path in PROTECTED_FILES:
            arguments.append(f"--filesystem=~/{path}:ro")
        else:
            arguments.append(f"--nofilesystem=~/{path}")
    if any(item.split(":")[0] == "host" for item in declared):
        arguments.extend(("--nofilesystem=host", "--filesystem=home"))
        arguments.extend(f"--filesystem={root}" for root in REMOVABLE)
    return arguments


def grants(level_name: str, folders: list[str]) -> list[str]:
    if level_name == "all":
        return ["--filesystem=home"]
    if level_name == "folders":
        return [f"--filesystem={_XDG.get(name, '~/' + name)}" for name in folders]
    return []


def _state_path(app_id: str) -> Path:
    return _data_home() / "luma" / "installer" / "permission-backups" / f"{app_id}.luma.json"


def apply(app_id: str, level_name: str, folders: list[str], *, runner=subprocess.run, declared: list[str] | None = None,
          force: bool = False) -> list[str]:
    """Make the Flatpak's override say exactly: the person's own override, Luma's exclusions, Luma's grants."""
    if not _APP_ID.fullmatch(app_id):
        raise InstallerError("The Flatpak application ID is invalid.")
    from .valet_permissions import _backup_once
    metadata = declared_metadata(app_id, runner)
    declared = filesystems_from_metadata(metadata) if declared is None else declared
    declared_level, _ = level(declared)
    if _RANK.get(level_name, 0) < _RANK[declared_level]:
        # Narrower than the bundle needs: Flatpak would hide its folders behind
        # empty ones. Keep its declared level; exclusions still apply.
        level_name = declared_level
    root = _data_home()
    _backup_once(app_id, root)
    backup = json.loads((root / "luma/installer/permission-backups" / f"{app_id}.json").read_text(encoding="utf-8"))
    override = root / "flatpak" / "overrides" / app_id
    arguments = [*exclusions(app_id, declared), *grants(level_name, folders)]
    wanted = {"arguments": arguments}
    state = _state_path(app_id)
    try:
        recorded = json.loads(state.read_text(encoding="utf-8"))
        if not force and {"arguments": recorded.get("arguments")} == wanted and \
                recorded.get("override_sha256") == _digest(override):
            return arguments
    except (OSError, ValueError, AttributeError):
        pass
    # Back to the person's own override (never wider than the bundle itself), then Luma's lines on top.
    original = narrow_override(backup.get("original_override"), metadata)
    if original is None:
        try:
            override.unlink()
        except FileNotFoundError:
            pass
    else:
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text(original, encoding="utf-8")
    if arguments:
        try:
            done = runner(["flatpak", "override", "--user", *arguments, app_id], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise InstallerError("The app's file access could not be saved.") from error
        if done.returncode:
            raise InstallerError("The app's file access could not be saved: " + (done.stderr or "").strip()[-200:])
    # What it would reach inside Luma's own places stays taken away, as flatpak spells it.
    from .flatpak_guard import guard_application, installations_of
    installations, shared = installations_of(app_id)
    if installations:
        try:
            guard_application(app_id, installations, shared, runner=runner)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"luma-flatpak-guard: {app_id}: {error}", file=sys.stderr)
    state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    state.write_text(json.dumps({**wanted, "override_sha256": _digest(override)}), encoding="utf-8")
    return arguments


def _digest(path: Path) -> str:
    import hashlib
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def reassert(app_id: str, *, store=None, runner=subprocess.run) -> bool:
    """Luma's permission store decides: an override that changed since Luma last wrote it
    (by the application, or anyone) is written again from Luma's record. True if rewritten."""
    if store is None or not store.store.lookup("luma", "files").get(app_id):
        return False
    state = _state_path(app_id)
    try:
        recorded = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        recorded = {}
    if isinstance(recorded, dict) and recorded.get("override_sha256") == _digest(_data_home() / "flatpak/overrides" / app_id):
        return False
    apply(app_id, store.level(app_id), store.named_folders(app_id), runner=runner, force=True)
    return True


def forget(app_id: str) -> None:
    try:
        _state_path(app_id).unlink()
    except FileNotFoundError:
        pass
