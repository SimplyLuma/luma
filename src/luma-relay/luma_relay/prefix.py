"""A program's private Windows environment: made, kept current, set up for a start.

Making one with ``wineboot`` takes ten seconds and more and leaves hundreds of
megabytes. A runtime that ships a prepared environment (luma-wine) lets us copy
that in well under a second; its Windows libraries are links into /usr. Where
none is shipped, the first one made on this device is kept and copied.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import pwd
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from .config import data_home, relay_root
from .errors import RelayError

SHIPPED = Path("/usr/share/luma-relay/windows-template")
MARKER = ".luma-initialized"
PERSON = ".luma-person"
#: Windows folder of a person: the name in user-dirs.dirs, the folder in a new home.
FOLDERS = {
    "Desktop": ("DESKTOP", "Desktop"),
    "Documents": ("DOCUMENTS", "Documents"),
    "Downloads": ("DOWNLOAD", "Downloads"),
    "Music": ("MUSIC", "Music"),
    "Pictures": ("PICTURES", "Pictures"),
    "Videos": ("VIDEOS", "Videos"),
    "Templates": ("TEMPLATES", "Templates"),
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
        if folder.is_absolute() and folder != home and folder.is_dir():
            result[windows] = folder
    return result


def runtime_version(root: Path | None) -> str:
    """Changes when an environment has to be brought up to date with its Wine."""
    if root is None:
        return ""
    inf = Path("/usr/share/wine/wine.inf")
    try:
        # The date of a file in an image says nothing, its contents do.
        import hashlib
        return hashlib.sha256(inf.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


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


def edit(prefix: Path, name: str, section: str, values: dict[str, str]) -> None:
    """Change a registry file while no Wine of this environment runs."""
    path = prefix / name
    old = path.read_text(encoding="utf-8", errors="surrogateescape")
    new = set_values(old, section, values)
    if new != old:
        temporary = path.with_name(f".{name}.partial")
        temporary.write_text(new, encoding="utf-8", errors="surrogateescape")
        os.replace(temporary, path)


def _copy(source: Path, target: Path) -> None:
    """Copy an environment. Its library links stay links; data blocks are shared where they can be."""
    result = subprocess.run(
        ["cp", "-a", "--no-preserve=ownership,context,timestamps", "--reflink=auto", f"{source}/.", str(target)],
        check=False, capture_output=True, text=True,
    )
    if result.returncode:
        full = os.strerror(errno.ENOSPC) in result.stderr
        raise RelayError(
            "There is not enough free space for this program." if full
            else "The program's private Windows environment could not be made.",
            "no-space" if full else "prepare-failed",
        )


def _own(prefix: Path, person: str) -> None:
    """Give a copied environment to this person: the name appears in paths and in the registry."""
    for folder in (prefix, *(p for p in prefix.rglob("*") if p.is_dir() and not p.is_symlink())):
        folder.chmod(0o700)
    for path in prefix.glob("*.reg"):
        path.chmod(0o600)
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


def link_folders(prefix: Path, person: str, folders: dict[str, Path]) -> None:
    """Documents, Downloads and so on in Windows are the person's own.

    A folder the program already keeps files in stays what it is.
    """
    home = prefix / "drive_c/users" / person
    if not home.is_dir():
        return
    for name in FOLDERS:
        path = home / name
        target = folders.get(name)
        if path.is_symlink():
            if target is not None and path.readlink() == target:
                continue
            path.unlink()
        elif path.is_dir():
            try:
                path.rmdir()
            except OSError:
                continue
        if target is not None:
            path.symlink_to(target)
        else:
            path.mkdir(mode=0o700)


def _kept_template(version: str) -> Path:
    return relay_root() / "windows" / f"template-{version or 'unknown'}"


def create(
    prefix: Path,
    version: str,
    wineboot: Callable[[Path], None],
    *,
    shipped: Path | None = None,
) -> None:
    """Make the environment at ``prefix``, ready to start a program in."""
    if (prefix / MARKER).exists():
        return
    if shipped is None:
        shipped = SHIPPED
    person = person_name()
    if any(prefix.iterdir()):
        # An earlier start was interrupted before anything ran in here.
        shutil.rmtree(prefix)
        prefix.mkdir(mode=0o700)
    source = shipped if (shipped / "system.reg").is_file() else None
    if source is None:
        kept = _kept_template(version)
        lock = kept.with_name("template.lock")
        with lock.open("w") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if not (kept / MARKER).is_file():
                for stale in kept.parent.glob("template-*"):
                    shutil.rmtree(stale, ignore_errors=True)
                wineboot(prefix)
                _own(prefix, person)
                finish(prefix, version)
                try:
                    partial = kept.with_name(".template.partial")
                    shutil.rmtree(partial, ignore_errors=True)
                    partial.mkdir(mode=0o700)
                    _copy(prefix, partial)
                    partial.rename(kept)
                except (OSError, RelayError):
                    pass  # This program has its environment; the next one makes its own.
                return
        source = kept
    _copy(source, prefix)
    _own(prefix, person)
    finish(prefix, version)


def finish(prefix: Path, version: str) -> None:
    marker = prefix / MARKER
    marker.write_text(json.dumps({"schema": 2, "runtime": version}) + "\n", encoding="utf-8")
    marker.chmod(0o600)


def outdated(prefix: Path, version: str) -> bool:
    """Was this environment last used with another Wine?"""
    try:
        record = json.loads((prefix / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(version) and record.get("runtime") not in (None, version)


def prepare_start(prefix: Path, *, scale: float, folders: dict[str, Path], wayland: bool) -> None:
    """What may have changed since the last start: display scale, folders, display server."""
    link_folders(prefix, person_name(), folders)
    dots = max(96, min(480, round(96 * scale)))
    edit(prefix, "user.reg", r"Control Panel\Desktop", {"LogPixels": f"dword:{dots:08x}"})
    edit(prefix, "user.reg", r"Software\Wine\Drivers",
         {"Graphics": '"wayland,x11"' if wayland else '"x11"'})
