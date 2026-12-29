"""What one start of a Windows program needs in its environment.

The person's folders and drives, the registry, and giving the prepared
environment that comes with luma-wine to the person who uses it. ``base``
makes the environments.
"""
from __future__ import annotations

import os
import pwd
import re
import shutil
from pathlib import Path
from typing import Any, Iterable

from . import base, inside

PERSON = ".luma-person"
#: Windows folder of a person: the name in user-dirs.dirs, the folder in a new home.
FOLDERS = {
    "Documents": ("DOCUMENTS", "Documents"),
    "Downloads": ("DOWNLOAD", "Downloads"),
    "Desktop": ("DESKTOP", "Desktop"),
    "Pictures": ("PICTURES", "Pictures"),
    "Music": ("MUSIC", "Music"),
    "Videos": ("VIDEOS", "Videos"),
}


def person_name() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return os.environ.get("USER") or "luma"


def person_folders(home: Path | None = None) -> dict[str, Path]:
    """The person's own folders as user-dirs.dirs names them, those that exist."""
    home = home or Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    named: dict[str, str] = {}
    try:
        for line in config.read_text(encoding="utf-8").splitlines():
            match = re.fullmatch(r'\s*XDG_([A-Z]+)_DIR="([^"]+)"\s*', line)
            if match:
                named[match.group(1)] = match.group(2).replace("$HOME", str(home), 1)
    except OSError:
        pass
    result: dict[str, Path] = {}
    for windows, (key, default) in FOLDERS.items():
        folder = Path(named.get(key, str(home / default)))
        # user-dirs.dirs switches a folder off by naming the home itself.
        if folder.is_absolute() and base.may_share(folder):
            result[windows] = folder.resolve()
    return result


def _escape(value: str) -> str:
    """A string as Wine's registry files spell it."""
    result = ""
    for character in value:
        if character in '\\"':
            result += "\\" + character
        elif ord(character) < 127:
            result += character
        else:
            encoded = character.encode("utf-16-be")
            result += "".join(f"\\x{encoded[i]:02x}{encoded[i + 1]:02x}" for i in range(0, len(encoded), 2))
    return result


def set_values(text: str, section: str, values: dict[str, str]) -> str:
    """Set values of one key in a registry file. ``values`` maps a name to its spelled value."""
    head = f"[{_escape(section)}]"
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.lower().startswith(head.lower())), None)
    if start is None:
        lines += ["", head]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    left = dict(values)
    for index in range(start + 1, end):
        for name in list(left):
            if lines[index].lower().startswith(f'"{_escape(name).lower()}"='):
                lines[index] = f'"{_escape(name)}"={left.pop(name)}'
    insert = start + 1
    while insert < end and lines[insert].startswith("#"):
        insert += 1
    lines[insert:insert] = [f'"{_escape(name)}"={value}' for name, value in left.items()]
    return "\n".join(lines) + "\n"


def without_sections(text: str, unwanted: tuple[str, ...]) -> str:
    """A registry file without the keys whose path ends in one of these."""
    kept, skipping = [], False
    for line in text.splitlines():
        if line.startswith("["):
            skipping = line.split("]", 1)[0].lower().endswith(tuple(item.lower() for item in unwanted))
        if not skipping:
            kept.append(line)
    return "\n".join(kept) + "\n"


def give_to(prefix: Path, person: str) -> None:
    """Give a copied environment to this person: the name appears in paths and in the registry."""
    for path in (prefix, *prefix.rglob("*")):
        if not path.is_symlink():
            path.chmod(0o700 if path.is_dir() else 0o600)
    marker = prefix / PERSON
    former = marker.read_text(encoding="utf-8").strip() if marker.is_file() else person
    if former != person:
        users = prefix / "drive_c/users"
        if (users / former).is_dir():
            (users / former).rename(users / person)
        old, new = f"C:\\\\users\\\\{_escape(former)}", f"C:\\\\users\\\\{_escape(person)}"
        for path in prefix.glob("*.reg"):
            text = path.read_text(encoding="utf-8", errors="surrogateescape")
            text = re.sub(re.escape(old) + r'(?=[\\"])', lambda _match: new, text, flags=re.IGNORECASE)
            path.write_text(text, encoding="utf-8", errors="surrogateescape")
        marker.write_text(person + "\n", encoding="utf-8")
    drives = prefix / "dosdevices"
    drives.mkdir(mode=0o700, exist_ok=True)
    for letter, target in (("c:", "../drive_c"), ("z:", "/")):
        if not (drives / letter).is_symlink():
            (drives / letter).symlink_to(target)


def link_folders(prefix: Path, folders: dict[str, Path]) -> None:
    """Documents, Downloads and so on in Windows are the person's own.

    A folder the program already keeps files in stays what it is.
    """
    try:
        home = inside.enter(prefix, f"drive_c/users/{person_name()}")
    except FileNotFoundError:
        return
    with home:
        for name in FOLDERS:
            target = folders.get(name)
            if home.link_target(name) is not None:
                if target is not None and home.link_target(name) == str(target):
                    continue
                home.remove(name)
            elif home.is_folder(name):
                with home.sub(name) as own:
                    if any(names for _folder, _folders, names, _descriptor in os.fwalk(".", dir_fd=own.descriptor)):
                        continue
                shutil.rmtree(name, dir_fd=home.descriptor)  # Wine makes some, with empty folders inside
            if target is not None:
                home.link(name, target)
            else:
                home.sub(name, make=True).close()
        # The first thing in the list beside a file dialog, under the names the person knows.
        if home.is_folder("Favorites"):
            wanted = {folder.name: str(folder) for folder in folders.values()}
            with home.sub("Favorites") as favourites:
                for name in favourites.names():
                    if favourites.link_target(name) not in (None, wanted.get(name)):
                        favourites.remove(name)
                for name, folder in wanted.items():
                    if not favourites.mode(name):
                        favourites.link(name, folder)


def link_drives(prefix: Path, grants: Iterable[dict[str, Any]]) -> None:
    """A drive for every shared folder that is not one of the usual ones: those are in the person's home."""
    letters = iter("defghijklmnopqrstuvwxy")
    usual = {str(folder) for folder in person_folders().values()}
    wanted = {}
    for grant in grants:
        grant.pop("drive", None)
        if grant["path"] not in usual:
            letter = next(letters)
            grant["drive"] = f"{letter.upper()}:"
            wanted[letter] = grant["path"]
    with inside.enter(prefix.parent, f"{prefix.name}/dosdevices", make=True) as drives:
        for letter in "defghijklmnopqrstuvwxy":
            name = f"{letter}:"
            target = drives.link_target(name)
            if target is not None and target != wanted.get(letter):
                drives.remove(name)
            if letter in wanted and target != wanted[letter]:
                drives.link(name, wanted[letter])


def set_folders(prefix: Path, grants: Iterable[dict[str, Any]]) -> None:
    """What was shared is where Windows programs look for it."""
    grants = list(grants)
    shared = {grant["path"] for grant in grants}
    link_folders(prefix, {name: folder for name, folder in person_folders().items() if str(folder) in shared})
    link_drives(prefix, grants)
