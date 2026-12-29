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

Everything else in the person's override is theirs and stays: a folder, a
drive, a device or a bus name given with ``flatpak override``, Flatseal or
Settings (the same file). Only the closed list is taken away again
(``flatpak_places.closed``; ``settle``), and the person is told once
(``flatpak_told``). Luma's own lines are recorded beside its backup, so a
change in Settings replaces exactly those, and Luma's permission store follows
what the person did elsewhere (``_adopt``), so Settings shows what is true.

Nothing here tells the person from a program writing the file as them: no
Flatpak can write it. Flatpak's data folder is covered for every one of them,
and the folders above it are mounts of their own, so they cannot be moved aside
(``flatpak_guard.anchors``).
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
from . import flatpak_places
from .flatpak_places import REMOVABLE
from .permission_views import PROTECTED, PROTECTED_FILES

_APP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}\Z")
_XDG = {"Desktop": "xdg-desktop", "Documents": "xdg-documents", "Downloads": "xdg-download", "Music": "xdg-music",
        "Pictures": "xdg-pictures", "Public": "xdg-public-share", "Templates": "xdg-templates", "Videos": "xdg-videos"}
_RANK = {"chooser": 0, "folders": 1, "all": 2}
# Names reserved for Luma. Whether an installed app is Luma's own is
# first_party.is_first_party, never this prefix.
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


def _keyfile(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string(text)
    return parser


def filesystems_from_metadata(text: str) -> list[str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return []
    value = parser.get("Context", "filesystems", fallback="")
    return [item.strip() for item in value.split(";") if item.strip() and not item.strip().startswith("!")]


def _real(item: str) -> str:
    """Where a Flatpak filesystem really lands, "" for a name that is not one place."""
    from .flatpak_guard import _HOST_PLACES, _base, _resolve, _unescape
    name = _base(item)
    if name == "home":
        return flatpak_places.home()
    if name in _HOST_PLACES:
        return ""
    path = _resolve(_unescape(name.replace("\\;", ";").replace("\\\\", "\\")), os.getuid())
    return os.path.realpath(path) if path else ""


def _whole(item: str) -> bool:
    """It shows the whole home folder: home, host, or a place above the home folder."""
    from .flatpak_guard import _base
    if _base(item) in {"home", "host", "host-root", "~", "~/"}:
        return True
    path = _real(item)
    return bool(path) and flatpak_places.within(flatpak_places.home(), path)


def level(filesystems: list[str]) -> tuple[str, list[str]]:
    """The Luma file level and named folders a list of Flatpak filesystems amounts to."""
    folders: list[str] = []
    for item in filesystems:
        base = item.split(":")[0]
        if _whole(item):
            return "all", []
        for name, xdg in _XDG.items():
            if base == xdg or base.startswith(xdg + "/"):
                folders.append(name)
        for root in ("~", str(Path.home()), flatpak_places.home()):
            name = base[len(root) + 1:].strip("/") if base.startswith(root + "/") else ""
            if name and "/" not in name and not name.startswith("."):
                folders.append(name)
    folders = list(dict.fromkeys(folders))
    return ("folders" if folders else "chooser"), folders


def exclusions(app_id: str, declared: list[str], given: list[str] = ()) -> list[str]:
    """``flatpak override`` arguments that keep the closed list out of what a bundle declares and
    the person gave it. Giving an application more never takes away a place its bundle names
    itself: that stays as it is."""
    from .flatpak_guard import _base, _split_mode
    from .first_party import is_first_party
    wide = [item for item in declared if _whole(item)]
    above = [_real(item) for item in given if _real(item)]  # ~/.config holds browser profiles
    if not (wide or given) or is_first_party(app_id):
        # Luma's own system applications (Filer and Viola included) keep what their signed
        # manifests declare: listed and installed from the pinned luma remote, never by name alone.
        return []
    arguments: list[str] = []
    everything = bool(wide) or any(_whole(item) for item in given)
    named = [] if wide else [_real(item) for item in declared if _real(item)]
    mine = flatpak_places.home()
    for path in PROTECTED:
        if app_id in path:
            continue  # its own data
        real = os.path.realpath(os.path.join(mine, path))
        if not everything and not any(flatpak_places.within(real, place) for place in above):
            continue
        if any(flatpak_places.within(real, place) for place in named):
            continue
        if path in PROTECTED_FILES:
            arguments.append(f"--filesystem=~/{path}:ro")
        else:
            arguments.append(f"--nofilesystem=~/{path}")
    hosts = [item for item in [*declared, *given] if _split_mode(item)[0] in {"host", "host-root"}
             or (_whole(item) and item in given and _base(item) not in {"home", "~", "~/"})]
    if hosts:
        arguments.extend(f"--nofilesystem={name}" for name in dict.fromkeys(_base(item) for item in hosts))
    if hosts or any(_whole(item) for item in given):
        # Read-only stays read-only where everything that gave it was.
        mode = "" if any(_split_mode(item)[1] != "ro" for item in [*wide, *given] if _whole(item)) else ":ro"
        arguments.append(f"--filesystem=home{mode}")
        arguments.extend(f"--filesystem={root}{mode}" for root in REMOVABLE)
    return arguments


def grants(level_name: str, folders: list[str]) -> list[str]:
    """``flatpak override`` arguments for a file level: the folders are names at the top of the home
    folder, or the absolute path of a drive or a folder on one."""
    if level_name == "all":
        return ["--filesystem=home", *[f"--filesystem={root}" for root in REMOVABLE],
                *[f"--filesystem={written(name)}" for name in folders if name.startswith("/")]]
    if level_name == "folders":
        return [f"--filesystem={written(name) if name.startswith('/') else _XDG.get(name, '~/' + written(name))}"
                for name in folders]
    return []


def written(path: str) -> str:
    """A path as it stands in an override file: Flatpak's own escapes (a ':' starts a mode), then
    the key file's (a ';' ends an item)."""
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("\\", "\\\\").replace(";", "\\;")


def split(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"(?<!\\);", value) if item.strip()]


def _state_path(app_id: str) -> Path:
    return _data_home() / "luma" / "installer" / "permission-backups" / f"{app_id}.luma.json"


def _recorded(app_id: str) -> dict:
    """What Luma last wrote into the application's override: its arguments, level and folders."""
    try:
        record = json.loads(_state_path(app_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _arguments(record: dict) -> list[str]:
    value = record.get("arguments")
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _given(arguments: list[str]) -> list[str]:
    """The grants among ``flatpak override`` arguments (not the read-only sign-in scripts)."""
    scripts = {f"~/{name}:ro" for name in PROTECTED_FILES}
    return [item.split("=", 1)[1] for item in arguments
            if item.startswith("--filesystem=") and item.split("=", 1)[1] not in scripts]


def _save(app_id: str, arguments: list[str], level_name: str, folders: list[str], declared: list[str]) -> None:
    state = _state_path(app_id)
    state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    override = _data_home() / "flatpak/overrides" / app_id
    state.write_text(json.dumps({"arguments": arguments, "level": level_name, "folders": folders,
                                 "declared": declared, "override_sha256": _digest(override)}), encoding="utf-8")


def apply(app_id: str, level_name: str, folders: list[str], *, runner=subprocess.run, declared: list[str] | None = None,
          force: bool = False) -> list[str]:
    """Settings, luma-appctl or an install decided: what Luma gave before and no longer gives goes,
    what is new is added, and everything else in the person's override stays as it is."""
    if not _APP_ID.fullmatch(app_id):
        raise InstallerError("The Flatpak application ID is invalid.")
    from .first_party import is_first_party
    from .valet_permissions import _backup_once
    declared = filesystems_from_metadata(declared_metadata(app_id, runner)) if declared is None else declared
    declared_level, _ = level(declared)
    asked = (level_name, list(folders))
    if _RANK.get(level_name, 0) < _RANK[declared_level]:
        # Narrower than the bundle needs: Flatpak would hide its folders behind
        # empty ones. Keep its declared level; exclusions still apply.
        level_name = declared_level
    root = _data_home()
    _backup_once(app_id, root)
    override = root / "flatpak" / "overrides" / app_id
    record = _recorded(app_id)
    before = _given(_arguments(record))
    wanted = grants(level_name, folders)
    if declared_level == "all" and is_first_party(app_id):
        wanted = [item for item in wanted if item.split("=", 1)[1] not in REMOVABLE]  # as its manifest says
    if not force and record.get("override_sha256") == _digest(override) and record.get("declared") == declared and \
            (record.get("level"), record.get("folders")) == asked:
        return _arguments(record)
    for _attempt in range(5):
        current = _read(override)
        present = _items(current, "filesystems")
        have = {_real(item) for item in present if not item.startswith("!")} - {""}
        refused = {_real(item[1:]) for item in present if item.startswith("!")} - {""}
        was = {_real(item) for item in before} - {""}
        gone = was - {_real(item) for item in _given(wanted)}
        new = []
        for argument in wanted:
            place = _real(argument.split("=", 1)[1])
            if place in have or (place in refused and (place in was or not before)):
                continue  # there already (however the person wrote it), or taken away by the person
            new.append(argument)
        keep = [item for item in present if item.startswith("!") or _real(item) not in gone]
        text, taken = settle(app_id, _with(current, keep), declared, record, new, runner=runner)
        if _replace(override, current, text):
            _tell(app_id, taken)
            break
    given = [item for item in _items(text, "filesystems") if not item.startswith("!") and item not in declared]
    arguments = list(dict.fromkeys([*exclusions(app_id, declared, given), *wanted]))
    _save(app_id, arguments, *asked, declared)
    return arguments


def _tell(app_id: str, taken: list[str]) -> None:
    if taken:
        from . import flatpak_told
        print(f"luma-flatpak-guard: {app_id}: kept closed: {', '.join(taken)}", file=sys.stderr)
        flatpak_told.add(app_id, taken)


def _with(text: str, items: list[str]) -> str:
    """An override with these filesystems entries."""
    try:
        parser = _keyfile(text)
    except configparser.Error:
        parser = _keyfile("")
    if items:
        if not parser.has_section("Context"):
            parser.add_section("Context")
        parser.set("Context", "filesystems", ";".join(items) + ";")
    elif parser.has_option("Context", "filesystems"):
        parser.remove_option("Context", "filesystems")
    return _text(parser)


def _text(parser: configparser.ConfigParser) -> str:
    from io import StringIO
    stream = StringIO()
    parser.write(stream, space_around_delimiters=False)
    return stream.getvalue()


def settle(app_id: str, text: str, declared: list[str], record: dict, new: list[str] = (), *,
           runner=subprocess.run) -> tuple[str, list[str]]:
    """The person's override with Luma's ``new`` grants, without the closed list: what it should
    say, and what of the person's was taken away (the words for it)."""
    from .first_party import is_first_party
    from .flatpak_guard import _base, _split_mode
    items = _items(text, "filesystems")
    taken: list[str] = []
    own = {_base(item) for item in declared}
    scripts = {f"~/{name}" for name in PROTECTED_FILES}
    if not is_first_party(app_id):
        again = flatpak_places.home_again()
        for item in list(items):
            if item.startswith("!") or _base(item) in own or _whole(item):
                continue
            path = _real(item)
            why = flatpak_places.closed(path, app_id, again) if path else ""
            if not why or (_split_mode(item)[1] == "ro" and os.path.relpath(path, flatpak_places.home()) in PROTECTED_FILES):
                continue
            taken.append(why)
            items.remove(item)
            if _base(item) not in scripts:
                items.append("!" + _base(item))
    given = [item for item in items if not item.startswith("!") and _base(item) not in own]
    whole = [item for item in given if _whole(item)]
    arguments = exclusions(app_id, declared, [*given, *_given(new)])
    closing = {item.split("=", 1)[1] for item in arguments if item.startswith("--nofilesystem=")}
    removals = {item[1:] for item in items if item.startswith("!")}
    if removals:  # (an override somebody reset is simply written again)
        lifted = {item.split("=", 1)[1] for item in _arguments(record) if item.startswith("--nofilesystem=~/")} & closing
        taken += [flatpak_places.kind(item[2:]) for item in sorted(lifted - removals)]
    if any(f"~/{name}" in closing - removals for name in PROTECTED) and \
            not any(_whole(item) for item in [*_given(_arguments(record)), *_given(new), *declared]):
        # The person gave it the whole home folder (or ~/.config), just now.
        taken += flatpak_places.HOME_LEAVES_OUT if whole else \
            [flatpak_places.kind(item[2:]) for item in sorted(closing - removals) if item[2:] in PROTECTED]
    # A whole-disk grant is now home and the drives; Luma's closing lines that no longer apply go.
    stale = {"!" + item.split("=", 1)[1] for item in _arguments(record)
             if item.startswith("--nofilesystem=") and item.split("=", 1)[1] not in closing}
    items = [item for item in items if item not in stale and not (item in whole and _base(item) in closing)]
    had = {_base(item) for item in _given(_arguments(record))} if removals else set()
    there = {_base(item.lstrip("!")) for item in items}
    arguments = [item for item in arguments if not item.startswith("--filesystem=")
                 or _base(item.split("=", 1)[1]) in scripts
                 # Home and the drives once, and not again where the person took one away.
                 or _base(item.split("=", 1)[1]) not in {*there, *had}]
    told = list(dict.fromkeys(taken))
    return _planned_override(app_id, _with(text, items), [*arguments, *new], declared, runner=runner), told


def _replace(path: Path, before: str, text: str) -> bool:
    """Write it unless somebody else changed it meanwhile (their change is read and kept)."""
    if _sections(text) == _sections(before) and (before or not text):
        return True
    if _read(path) != before:
        return False
    _write_atomically(path, text)
    return True


def _planned_override(app_id: str, current: str, arguments: list[str], declared: list[str], *,
                      runner=subprocess.run) -> str:
    """The whole override, composed before anything is written: what it says now, Luma's lines,
    and what the guard takes away, by flatpak's spelling (``flatpak_guard.cancellations``, read
    before writing so no start sees a wider override)."""
    from .flatpak_guard import (_base, CORE, LOCKED_FILES, STORE_NAMES, cancellations, escapes, guarded, squatted, without,
                                installations_of, permissions, warn)
    try:
        entries, shared = installations_of(app_id, runner=runner)
    except (OSError, subprocess.SubprocessError):
        entries, shared = [], ()
    own = {_base(item) for item in declared}
    items = _items(current, "filesystems")
    mine = {item for item in items if not item.startswith("!") and _base(item) not in own}
    redundant: list[str] = []
    places: list[str] = []
    names: list[str] = []
    locks: list[str] = []
    squats: list[str] = []
    control = False
    closed = not entries
    for ref, installation in entries:
        try:
            parser = permissions(ref, installation, runner=runner)
        except (OSError, configparser.Error, subprocess.SubprocessError) as error:
            warn(f"{app_id}: {ref}: {error}; written locked down")
            closed = True
            continue
        taken = squatted(app_id, parser)
        squats += taken
        parser = without(parser, taken)  # judged by what it keeps
        found_places, found_names = cancellations(app_id, parser, shared, locks=locks, mine=mine,
                                                  redundant=redundant)
        places += found_places
        names += found_names
        control = control or escapes(parser)
    if closed:  # fail closed: the guard's next run gives back what it can verify
        places += [*guarded(), *CORE]
        names += list(STORE_NAMES)
        locks += list(LOCKED_FILES)
        control = False
    from .flatpak_guard import record_covers
    stale = record_covers() - set(places)  # an earlier guard's cover; stops the start
    if redundant:
        current = _with(current, [item for item in items if item not in redundant])
    return compose(current, arguments, places, [*([] if control else names), *squats], read_only=locks,
                   dropped=stale)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _items(text: str, key: str) -> list[str]:
    try:
        parser = _keyfile(text)
    except configparser.Error:
        return []
    return split(parser.get("Context", key, fallback=""))


def compose(original: str | None, arguments: list[str], removed: list[str], silenced: list[str],
            read_only: list[str] = (), dropped: set[str] = frozenset()) -> str:
    """An override as ``flatpak override`` would leave it, built in one go."""
    from .flatpak_guard import _base
    try:
        parser = _keyfile(original or "")
    except configparser.Error:
        parser = _keyfile("")
    filesystems = [item for item in split(parser.get("Context", "filesystems", fallback=""))
                   if not (item.startswith("!") and item[1:].rstrip("/") in dropped)]
    if not filesystems and parser.has_option("Context", "filesystems"):
        parser.remove_option("Context", "filesystems")

    def put(item: str) -> None:
        base = _base(item.lstrip("!"))
        filesystems[:] = [entry for entry in filesystems if _base(entry.lstrip("!")) != base]
        filesystems.append(item)
    for argument in arguments:
        if argument.startswith("--filesystem="):
            put(argument.split("=", 1)[1])
        elif argument.startswith("--nofilesystem="):
            put("!" + argument.split("=", 1)[1])
    for place in removed:
        if place not in read_only:
            put("!" + place)
    for place in dict.fromkeys(read_only):
        put(place + ":ro")
    if filesystems:
        if not parser.has_section("Context"):
            parser.add_section("Context")
        parser.set("Context", "filesystems", ";".join(filesystems) + ";")
    if silenced:
        if not parser.has_section("Session Bus Policy"):
            parser.add_section("Session Bus Policy")
        for name in silenced:
            parser.set("Session Bus Policy", name, "none")
    return _text(parser)


def _sections(text: str) -> dict[str, dict[str, str]]:
    try:
        parser = _keyfile(text)
    except configparser.Error:
        return {}
    return {section: dict(parser.items(section)) for section in parser.sections()}


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.luma")
    with open(temporary, "w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _digest(path: Path) -> str:
    import hashlib
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _adopt(app_id: str, store, declared: list[str], before: list[str], text: str) -> tuple[str, list[str]]:
    """Luma's permission store says what the override now gives: what the person added or took
    away with ``flatpak override`` or Flatseal shows in Settings, and Settings' next change does
    not undo it. Places that are neither the home folder, a folder at its top nor on a drive stay
    in the override alone. ``before``: the grants Luma (or the person, adopted) had there."""
    from .flatpak_guard import given_places
    level_name = store.level(app_id)
    row = store.store.lookup("luma", "folders").get(app_id, [])
    folders = list(row)
    extra = given_places(app_id)
    now = [item for item in _items(text, "filesystems") if not item.startswith("!") and item not in extra]
    places = {_real(item) for item in now} - {""}
    refused = {_real(item[1:]) for item in _items(text, "filesystems") if item.startswith("!")}
    mine = flatpak_places.home()
    covered = {_real(item) for item in declared} - {""}

    def lost(item: str) -> bool:
        place = _real(item)
        return bool(place) and place not in places and (place not in covered or place in refused)
    if level_name == "all" and any(_whole(item) and lost(item) for item in before):
        level_name = "folders" if folders else "chooser"
    for item in before:
        if not _whole(item) and lost(item):
            folders = [name for name in folders if _real(name if name.startswith("/") else _XDG.get(name, "~/" + name))
                       != _real(item)]
    if any(_whole(item) for item in now):
        level_name = "all"
    for place in sorted(places):
        if flatpak_places.within(place, mine) and place != mine:
            name = next((key for key, xdg in _XDG.items() if _real(xdg) == place), os.path.relpath(place, mine))
            if "/" in name or name.startswith("."):
                continue
        elif place in {os.path.realpath(root) for root in REMOVABLE} or not flatpak_places.on_drive(place):
            continue
        else:
            name = place
        if name not in folders and (name.startswith("/") or level_name != "all"):
            folders.append(name)
    if level_name == "chooser" and folders:
        level_name = "folders"
    if level_name == "folders" and not folders:
        level_name = "chooser"
    if folders != row:
        store.store.set("luma", "folders", app_id, folders)
    if level_name != store.level(app_id):
        store.store.set("luma", "files", app_id, [level_name])
    return level_name, folders


def reassert(app_id: str, *, store=None, runner=subprocess.run, declared: list[str] | None = None) -> bool:
    """The override changed (a ``flatpak override``, Flatseal) or the bundle did: whatever the person
    gave stays, the closed list is taken away again and they are told once, and Luma's permission
    store follows. True if the override was rewritten."""
    if store is None or not store.store.lookup("luma", "files").get(app_id):
        return False
    override = _data_home() / "flatpak/overrides" / app_id
    record = _recorded(app_id)
    if declared is None:
        declared = filesystems_from_metadata(declared_metadata(app_id, runner))
    if record.get("override_sha256") == _digest(override) and record.get("declared") == declared:
        return False
    from .valet_permissions import _backup_once
    _backup_once(app_id, _data_home())
    rewritten = False
    for _attempt in range(5):
        current = _read(override)
        text, taken = settle(app_id, current, declared, record, runner=runner)
        if _replace(override, current, text):
            rewritten = _sections(text) != _sections(current)
            break
    else:
        return False  # still being changed: the next run
    level_name, folders = _adopt(app_id, store, declared, _given(_arguments(record)), text)
    given = [item for item in _items(text, "filesystems") if not item.startswith("!") and item not in declared]
    _save(app_id, list(dict.fromkeys([*exclusions(app_id, declared, given), *grants(level_name, folders)])),
          level_name, folders, declared)
    _tell(app_id, taken)
    return rewritten


def _spelled(path: str) -> str:
    """A real path as ``flatpak override --filesystem=`` takes it, "~/" inside the home folder."""
    mine = flatpak_places.home()
    if flatpak_places.within(path, mine) and path != mine:
        path = "~/" + os.path.relpath(path, mine)
    return path.replace("\\", "\\\\").replace(":", "\\:")


def give(app_id: str, folder: str, *, read_only: bool = False, runner=subprocess.run) -> str:
    """``luma-appctl give``: a folder or a drive, as the person's own line in the override. Returns
    the folder; InstallerError says in plain words why not."""
    path = os.path.realpath(os.path.expanduser(folder))
    if not os.path.isdir(path):
        raise InstallerError(f"There is no folder at {folder}.")
    if flatpak_places.within(flatpak_places.home(), path):
        raise InstallerError("That is your whole home folder or more. Choose a folder in it, or a drive.")
    why = flatpak_places.closed(path, app_id)
    if why:
        raise InstallerError(f"{folder} can’t be given to an app: Luma keeps every app out of {why}.")
    accept(app_id, path)
    _override(app_id, f"--filesystem={_spelled(path)}{':ro' if read_only else ''}", runner)
    return path


def take(app_id: str, folder: str, *, runner=subprocess.run) -> bool:
    """``luma-appctl take``: the application no longer has this folder, whoever gave it. False for
    the whole home folder where its own package gives that: it is narrowed one folder at a time."""
    path = os.path.realpath(os.path.expanduser(folder))
    declared = declared_filesystems(app_id, runner)
    refuse(app_id, path, declared)
    return not _reads(_items(_read(_override_path(app_id)), "filesystems"), declared, path)


def _override_path(app_id: str) -> Path:
    return _data_home() / "flatpak/overrides" / app_id


def _standing(items: list[str], declared: list[str]) -> list[str]:
    """The filesystems the override and the package give. The override's "no" takes away only the
    same spelling: of two spellings of one place Flatpak takes the one that gives more."""
    from .flatpak_guard import _base
    spelled = {_base(item.lstrip("!")) for item in items}
    return [*(item for item in items if not item.startswith("!")),
            *(item for item in declared if _base(item) not in spelled)]


def _reads(items: list[str], declared: list[str], path: str) -> bool:
    """Whether an application with this override reads ``path``: the nearest line above it decides."""
    def nearest(lines) -> int:
        places = [_real(item) for item in lines]
        return max((len(place) for place in places if place and flatpak_places.within(path, place)), default=0)
    given = nearest(_standing(items, declared))
    return given > 0 and given >= nearest(item[1:] for item in items if item.startswith("!"))


def _place(folder: str) -> str:
    """The real path of a folder as Luma names it: by name in the home folder, else by path."""
    return os.path.realpath(folder) if folder.startswith("/") else _real(_XDG.get(folder, "~/" + written(folder)))


def refuse(app_id: str, path: str, declared: list[str]) -> None:
    """The person took this folder away. Where the package itself names it, or a place in it, the
    override says no in the same spelling, the only one Flatpak takes as the same place; where a
    wider folder gives it, it is left out of that one."""
    from .flatpak_guard import _base
    mine = flatpak_places.home()
    override = _override_path(app_id)
    for _attempt in range(5):
        text = _read(override)
        items = [item for item in _items(text, "filesystems") if item.startswith("!") or _real(item) != path]
        if not flatpak_places.within(mine, path):
            refused = {_base(item[1:]) for item in items if item.startswith("!")}
            for item in declared:
                place = _real(item)
                if place and flatpak_places.within(place, path) and _base(item) not in refused:
                    items = [*(other for other in items if _base(other) != _base(item)), "!" + _base(item)]
                    refused.add(_base(item))
            if _reads(items, declared, path):
                items.append("!" + (written("~/" + os.path.relpath(path, mine)) if flatpak_places.within(path, mine)
                                    else written(path)))
        if items == _items(text, "filesystems") or _replace(override, text, _with(text, items)):
            return


def accept(app_id: str, path: str) -> None:
    """The person gave this folder: a "no" of theirs to it, or to a place in it, goes. The closed
    list's stay."""
    closed = {_real("~/" + name) for name in PROTECTED}
    override = _override_path(app_id)
    for _attempt in range(5):
        text = _read(override)
        items = _items(text, "filesystems")
        keep = [item for item in items if not item.startswith("!") or not _real(item[1:])
                or not flatpak_places.within(_real(item[1:]), path) or _real(item[1:]) in closed
                or flatpak_places.closed(_real(item[1:]), app_id)]
        if keep == items or _replace(override, text, _with(text, keep)):
            return


def choose(app_id: str, folder: str, allowed: bool) -> None:
    """Settings' switch for one folder of a Flatpak, before ``apply`` writes the rest."""
    place = _place(folder)
    if not _APP_ID.fullmatch(app_id) or not place:
        return
    if allowed:
        accept(app_id, place)
    else:
        refuse(app_id, place, deployed_filesystems(app_id) or [])


def deployed_filesystems(app_id: str) -> list[str] | None:
    """``declared_filesystems`` from the deployed metadata, without a subprocess; None if not installed."""
    for root in (_data_home() / "flatpak", Path("/var/lib/flatpak")):
        try:
            return filesystems_from_metadata((root / "app" / app_id / "current/active/metadata").read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
    return None


def own_folders(app_id: str) -> list[str]:
    """Folders of the home folder the application's own package gives it and its override does not
    refuse, by Luma's names. It reads them whatever Luma's permission store says."""
    declared = deployed_filesystems(app_id)
    if not declared:
        return []
    from .flatpak_guard import _base
    items = _items(_read(_override_path(app_id)), "filesystems")
    own = {_base(item) for item in declared}
    return level([item for item in _standing(items, declared) if _base(item) in own and _reads(items, declared, _real(item))])[1]


def _override(app_id: str, argument: str, runner) -> None:
    try:
        done = runner(["flatpak", "override", "--user", argument, app_id], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InstallerError(f"Flatpak could not be asked: {error}") from error
    if done.returncode:
        raise InstallerError(f"Flatpak refused: {(done.stderr or '').strip()[-300:]}")


def forget(app_id: str, *, installed: bool | None = None, runner=subprocess.run) -> None:
    """The application was removed: nothing of Luma's about it stays.

    While a copy of it is still installed (another installation or branch) it
    keeps what it was given, without the closed list; with the application
    gone there is nothing to keep the override for, and it is deleted. Then the backup and Luma's state go, and the
    guard's record of its own lines once no copy is left."""
    if not _APP_ID.fullmatch(app_id):
        return
    root = _data_home()
    override = root / "flatpak" / "overrides" / app_id
    backup_path = root / "luma/installer/permission-backups" / f"{app_id}.json"
    if installed is None:
        from .flatpak_guard import installed as installed_apps
        installed = app_id in installed_apps(root)
    try:
        backup = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        backup = None
    if isinstance(backup, dict) and "original_override" in backup:
        if installed:
            # The copy that stays keeps the guard's lines: composed as apply() composes.
            declared = filesystems_from_metadata(declared_metadata(app_id, runner))
            _write_atomically(override, settle(app_id, _read(override), declared, _recorded(app_id), runner=runner)[0])
        else:
            override.unlink(missing_ok=True)
    elif not installed:
        override.unlink(missing_ok=True)
    for path in (backup_path, _state_path(app_id), root / "luma/installer/library-access" / f"{app_id}.json"):
        path.unlink(missing_ok=True)
    if not installed:
        # While a copy stays, so do the guard's lines: its record stays with them, so its next run
        # can still withdraw the ones that no longer apply.
        (root / "luma/installer/flatpak-guard/locked" / f"{app_id}.json").unlink(missing_ok=True)
