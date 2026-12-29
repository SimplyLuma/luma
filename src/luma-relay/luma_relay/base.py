"""The part of a Windows environment every program has in common.

Wine writes its own libraries into each new environment: 1.7 GB and minutes of
disk work, for every program again, and those copies go stale when Wine is
updated. Here they stay where the system installed them, and each environment
links to them. A library a program brings replaces the link, in that program's
environment only.

One base per person and Wine version holds what Wine has to compute (its
registry and a few folders). It is made once, in seconds, and a new
environment starts as a small copy of it.
"""
from __future__ import annotations

import fcntl
import filecmp
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

from .config import relay_root
from .errors import RelayError
from .wine_integration import wine_runtime_root

WINE_DATA = Path("/usr/share/wine")
#: Raise it when the way a base is made changes.
BASE_FORMAT = "6"
#: Folder in the environment -> folders of the Wine tree it links to, first one wins.
SYSTEM_FOLDERS = {
    "system32": ("aarch64-windows", "x86_64-windows"),
    "syswow64": ("i386-windows",),
}
_WILDCARD = re.compile(r"^1[01],,\*(\.msstyles)?(,-)?\s*$")
BUILTIN = b"Wine builtin DLL"
#: Resources Wine reads while it writes a library: its side-by-side version, its registry entries.
_REGISTERED = tuple(name.encode("utf-16-le") for name in ("WINE_MANIFEST", "WINE_REGISTRY"))
#: Libraries installers bring along. Some write over the file that is there,
#: which a link to the system would refuse: these are real files while an
#: installer runs.
BROUGHT_ALONG = re.compile(
    r"(msvc[pr]\d+|vcruntime\d+|concrt\d+|vccorlib\d+|vcomp\d+|mfc\d+|mfcm\d+|atl\d*|ucrtbase|api-ms-win-"
    r"|d3dx\d+|d3dcompiler_|xinput|xaudio2|x3daudio|xactengine|xapofx|msxml\d|gdiplus|openal32)[^/]*\.dll$", re.I)


SYSTEM_PLACES = tuple(Path(place) for place in ("/usr", "/etc", "/sys", "/proc", "/dev", "/relay", "/source"))
SESSION_PLACES = (Path("/tmp"), Path(f"/run/user/{os.getuid()}/bus"))
#: An environment that came with the system: with luma-wine on ARM, made for the image on x86 (ready_made.py).
SHIPPED = Path("/usr/share/luma-relay/windows-template")
MADE_FOR = ".luma-wine-version"


def _wine_tree() -> Path | None:
    return wine_runtime_root()


def version() -> str:
    """Names one build of Wine: its version, and its inf, which carries the registry."""
    tree = _wine_tree()
    digest = hashlib.sha256(BASE_FORMAT.encode())
    for path in (WINE_DATA / "wine.inf", *((tree / "x86_64-windows/ntdll.dll", tree / "aarch64-windows/ntdll.dll",
                                            tree / "i386-windows/ntdll.dll") if tree else ())):
        try:
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()[:20]


def available() -> bool:
    tree = _wine_tree()
    return bool(tree and (WINE_DATA / "wine.inf").is_file()
                and any((tree / name).is_dir() for name in ("x86_64-windows", "aarch64-windows")))


def _bases() -> Path:
    root = relay_root() / "windows" / "base"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _sources(folder: str) -> list[Path]:
    """The installed folders that belong in one system folder, first one wins."""
    tree = _wine_tree()
    if tree is None:
        return []
    sources = [tree / name for name in SYSTEM_FOLDERS[folder] if (tree / name).is_dir()][:1]
    if sources and folder == "system32":
        sources.append(WINE_DATA / "nls")
    return sources


def _link(folder: Path, name: str, target: Path) -> None:
    temporary = folder / f".{name}.luma-link"
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    os.replace(temporary, folder / name)


def _extras(folder: str) -> list[Path]:
    """Fedora's Wine Mono looks for this library in the system folder and doesn't bring it."""
    maker = {"system32": "x86_64", "syswow64": "i686"}[folder]
    library = Path(f"/usr/{maker}-w64-mingw32/sys-root/mingw/bin/iconv.dll")
    return [library] if library.is_file() and _sources(folder) else []


def _link_all(own: Path, folder: str, leave: Iterable[str] = ()) -> None:
    """Link everything Wine has and this environment does not have itself."""
    own.mkdir(mode=0o755, parents=True, exist_ok=True)
    present = {entry.name for entry in os.scandir(own)} | set(leave)
    for source in _sources(folder):
        try:
            entries = list(os.scandir(source))
        except OSError:
            continue
        for entry in entries:
            if entry.name not in present and entry.is_file():
                (own / entry.name).symlink_to(entry.path)
                present.add(entry.name)
    for path in _extras(folder):
        if path.name not in present:
            (own / path.name).symlink_to(path)


def _link_unchanged(own: Path, folder: str, *, builtin: bool = False) -> None:
    """Turn copies of the system's files back into links.

    ``builtin``: also Wine's own files of another version, which must not stay.
    """
    if own.is_symlink() or not own.is_dir():
        return
    for path in list(own.iterdir()):
        if path.is_symlink() or not path.is_file():
            continue
        for source in _sources(folder):
            same = source / path.name
            if same.is_file() and (filecmp.cmp(same, path, shallow=False) or (builtin and _is_builtin_copy(path))):
                _link(own, path.name, same)
                break


def link_copies(windows: Path) -> None:
    """Link the system's files that Wine copied elsewhere or under other names: 160 MB of side-by-side
    libraries, printer drivers, the theme."""
    installed: dict[int, list[Path]] = {}
    tree = _wine_tree()
    for folder in (*(tree / name for names in SYSTEM_FOLDERS.values() for name in names if tree), WINE_DATA / "nls"):
        if folder.is_dir():
            for entry in os.scandir(folder):
                if entry.is_file():
                    installed.setdefault(entry.stat().st_size, []).append(Path(entry.path))
    for place in (windows, windows.parent / "Program Files", windows.parent / "Program Files (x86)"):
        for path in sorted(place.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            for same in installed.get(path.stat().st_size, ()):
                if filecmp.cmp(same, path, shallow=False):
                    _link(path.parent, path.name, same)
                    break


def layered(root: Path) -> bool:
    return (root / "prefix/.luma-base").is_file()


def mounts(root: Path) -> list[str]:
    """bwrap arguments for one environment; they come after ``--bind root /relay``."""
    inf = _bases() / version() / "wine.inf"
    if not layered(root) or not inf.is_file():
        return []
    return ["--ro-bind", str(inf), str(WINE_DATA / "wine.inf")]


def _registered() -> list[str]:
    """Libraries Wine registers while it copies them, so they are not linked at first."""
    from .identify import section
    found = set()
    for folder in SYSTEM_FOLDERS:
        for source in _sources(folder)[:1]:
            for path in source.iterdir():
                resources = section(path, b".rsrc")
                if any(name in resources for name in _REGISTERED):
                    found.add(path.name)
    return sorted(found)


def _short_inf(destination: Path, stamp: str, copied: list[str]) -> None:
    """Wine's inf without "and every library there is": those are linked."""
    text = (WINE_DATA / "wine.inf").read_text(encoding="utf-8", errors="surrogateescape")
    lines = []
    for line in text.splitlines():
        match = _WILDCARD.match(line)
        if not match:
            lines.append(line)
        elif match.group(1) is None and line.startswith("11"):
            lines.extend(f"11,,{name}" for name in copied)
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8", errors="surrogateescape")
    # Wine brings an environment up to date when the inf's time changed. In an
    # image every file has the same time, so the time is made from the content.
    moment = 1_000_000_000 + int(stamp[:7], 16)
    os.utime(destination, (moment, moment))


@contextmanager
def _locked(path: Path, shared: bool = False):
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield descriptor
    finally:
        os.close(descriptor)


def ready() -> bool:
    return available() and (_bases() / version() / "complete").is_file()


def ensure() -> Path | None:
    """The base for the installed Wine, made now when there is none."""
    if not available():
        return None
    stamp = version()
    root = _bases()
    base = root / stamp
    if (base / "complete").is_file():
        return base
    with _locked(root / "make.lock"):
        if (base / "complete").is_file():
            return base
        for leftover in root.glob(".making-*"):
            shutil.rmtree(leftover)
        making = Path(tempfile.mkdtemp(prefix=".making-", dir=root))
        try:
            _make(making, stamp)
            if base.exists():
                shutil.rmtree(base)
            making.rename(base)
        except BaseException:
            shutil.rmtree(making)
            raise
        _forget_old(root, base)
    return base


def _settle(root: Path, inf: Path) -> subprocess.CompletedProcess[str]:
    """Let Wine write an environment's registry, or bring it up to date, out of sight."""
    from .sandbox import sandbox_command
    # Wine does it by itself before the first program runs; asking wineboot
    # would do it a second time. The registry is on disk when the server has
    # ended, not when the program has.
    argv, environment = sandbox_command(
        root, ["/bin/sh", "-c", "/usr/bin/wine cmd.exe /c exit; status=$?; /usr/bin/wineserver -w; exit $status"],
        network=False)
    at = argv.index("--chdir")
    argv[at:at] = ["--ro-bind", str(inf), str(WINE_DATA / "wine.inf")]
    # Nothing to show and nobody to ask.
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        environment.pop(name, None)
    environment["XDG_RUNTIME_DIR"] = "/tmp"
    return subprocess.run(argv, env=environment, check=False, capture_output=True, text=True, timeout=300)


#: Answers installers that ask PowerShell something (windows/powershell.c). On ARM luma-wine's own does.
POWERSHELL = Path("/usr/share/luma-relay/windows/powershell.exe")
#: What Wine lists beside a file dialog and nobody looks for there: "/", its trash, its control panel.
_NOT_LISTED = tuple(f"Explorer\\\\{place}\\\\Namespace\\\\{{{name}}}" for place, name in (
    ("Desktop", "9D20AAE8-0625-44B0-9CA7-71889C2254D9"), ("Desktop", "645FF040-5081-101B-9F08-00AA002F954E"),
    ("MyComputer", "21EC2020-3AEA-1069-A2DD-08002B30309D")))


def _tidy(prefix: Path) -> None:
    from .prefix import without_sections
    path = prefix / "system.reg"
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    path.write_text(without_sections(text, _NOT_LISTED), encoding="utf-8", errors="surrogateescape")
    if POWERSHELL.is_file():
        for folder in SYSTEM_FOLDERS:
            place = prefix / "drive_c/windows" / folder / "WindowsPowerShell/v1.0"
            if place.is_dir() and not place.is_symlink():
                _link(place, "powershell.exe", POWERSHELL)


def takes_longer(root: Path) -> bool:
    """Whether a start has more to do first than usual, and enough of it for a word."""
    return available() and (outdated(root) or not ready() and not _shipped())


def _shipped() -> bool:
    """Whether there is one, for the Wine that is installed; luma-wine's always is."""
    if not (SHIPPED / "system.reg").is_file():
        return False
    try:
        return (SHIPPED / MADE_FOR).read_text(encoding="utf-8").strip() == version()
    except FileNotFoundError:
        return True


def _take_shipped(making: Path) -> None:
    from .prefix import give_to, person_name
    prefix = making / "prefix"
    shutil.copytree(SHIPPED, prefix, symlinks=True, dirs_exist_ok=True)
    give_to(prefix, person_name())
    (prefix / ".update-timestamp").write_text(f"{int((making / 'wine.inf').stat().st_mtime)}\n", encoding="ascii")


def outdated(root: Path) -> bool:
    """Whether Wine would first bring this environment up to date, in a window of its own."""
    if not (root / "prefix/system.reg").is_file():
        return False
    try:
        done = (root / "prefix/.update-timestamp").read_text(encoding="ascii").strip()
        return done != str(int((_bases() / version() / "wine.inf").stat().st_mtime))
    except (OSError, ValueError):
        return available()


def update(root: Path) -> None:
    if layered(root) and outdated(root):
        _settle(root, _bases() / version() / "wine.inf")
        _tidy(root / "prefix")
        for folder in SYSTEM_FOLDERS:  # it copies what it registers
            if _sources(folder):
                _link_unchanged(root / "prefix/drive_c/windows" / folder, folder, builtin=True)


def _make(making: Path, stamp: str) -> None:
    for name in ("prefix", "run", "cache", "logs"):
        (making / name).mkdir(mode=0o700)
    copied = _registered()
    _short_inf(making / "wine.inf", stamp, copied)
    windows = making / "prefix/drive_c/windows"
    if _shipped():
        _take_shipped(making)
    else:
        for folder in SYSTEM_FOLDERS:
            if _sources(folder):
                _link_all(windows / folder, folder, leave=copied)
        result = _settle(making, making / "wine.inf")
        if result.returncode or not (making / "prefix/system.reg").is_file():
            raise RelayError(f"Windows support could not be prepared. {result.stderr[-400:]}".strip(), "prepare-failed")
    for folder in SYSTEM_FOLDERS:
        _link_unchanged(windows / folder, folder)
        if _sources(folder):
            _link_all(windows / folder, folder)
    link_copies(windows)
    _tidy(making / "prefix")
    shutil.rmtree(making / "run")
    (making / "prefix/.luma-base").write_text(stamp + "\n", encoding="utf-8")
    (making / "complete").write_text("", encoding="utf-8")


def _forget_old(root: Path, current: Path) -> None:
    for other in root.iterdir():
        if other == current or not other.is_dir() or other.name.startswith("."):
            continue
        try:
            with open(other / "complete", "rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            pass
        except OSError:
            continue  # a program is still running on it
        shutil.rmtree(other)


def hold() -> int | None:
    """Keep the base in place while a program runs; close the result afterwards."""
    try:
        descriptor = os.open(_bases() / version() / "complete", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    fcntl.flock(descriptor, fcntl.LOCK_SH)
    return descriptor


def _is_builtin_copy(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(96)[64:80] == BUILTIN
    except OSError:
        return False


def refresh(root: Path) -> None:
    """Before a program starts: every link leads to the Wine that is installed.

    An environment made before there was a base gives up its 1.7 GB of copies.
    Only Wine's own files are replaced, never one a program brought.
    """
    base = ensure()
    prefix = root / "prefix"
    if base is None or not (prefix / "system.reg").is_file():
        return
    marker = prefix / ".luma-base"
    if layered(root) and marker.read_text(encoding="utf-8").strip() == base.name:
        return
    for folder in SYSTEM_FOLDERS:
        own = prefix / "drive_c/windows" / folder
        if not _sources(folder) or own.is_symlink() or not own.is_dir():
            continue
        for path in list(own.iterdir()):
            if path.is_symlink() and not path.exists():
                path.unlink()
        _link_unchanged(own, folder, builtin=True)
        _link_all(own, folder)
    # Side-by-side libraries of the new Wine; those a program brought have other names.
    for part in ("winsxs", "winsxs/manifests"):
        source, target = base / "prefix/drive_c/windows" / part, prefix / "drive_c/windows" / part
        if source.is_dir() and not target.is_symlink():
            target.mkdir(parents=True, exist_ok=True)
            for item in source.iterdir():
                if item.name == "manifests":
                    continue
                if item.is_dir():
                    if (target / item.name).is_dir():
                        shutil.rmtree(target / item.name)
                    shutil.copytree(item, target / item.name, symlinks=True)
                else:
                    shutil.copyfile(item, target / item.name)
    _tidy(prefix)
    marker.write_text(base.name + "\n", encoding="utf-8")


def open_for_installer(root: Path) -> None:
    """Real files where an installer may write; ``close_after_installer`` undoes it."""
    if not layered(root):
        return
    for folder in SYSTEM_FOLDERS:
        own = root / "prefix/drive_c/windows" / folder
        if own.is_symlink() or not own.is_dir():
            continue
        for path in list(own.iterdir()):
            if path.is_symlink() and BROUGHT_ALONG.match(path.name) and path.is_file():
                temporary = path.with_name(f".{path.name}.luma-copy")
                shutil.copyfile(path, temporary)
                os.replace(temporary, path)


def close_after_installer(root: Path) -> None:
    if layered(root):
        for folder in SYSTEM_FOLDERS:
            _link_unchanged(root / "prefix/drive_c/windows" / folder, folder)


def create(root: Path) -> bool:
    """Fill a new environment from the base; False when this Wine has none."""
    base = ensure()
    if base is None:
        return False
    prefix = root / "prefix"
    if prefix.is_dir() and any(prefix.iterdir()):
        return False
    shutil.copytree(base / "prefix", prefix, symlinks=True, dirs_exist_ok=True)
    return True


def may_share(folder: Path) -> bool:
    """Whether a Windows program may be given this folder.

    Never the home folder, one above it, or anything hidden: that is where
    keys, browser profiles and the data of every other app lie. The folder is
    judged by where it really is, so a link or ".." changes nothing.
    """
    try:
        folder, home = folder.resolve(strict=True), Path.home().resolve()
    except (OSError, RuntimeError):
        return False
    if not folder.is_dir() or home.is_relative_to(folder) or any(part.startswith(".") for part in folder.parts):
        return False
    # Nor the system's own places, which the program has already, its own way.
    return not any(folder.is_relative_to(place) for place in SYSTEM_PLACES) and not any(
        place.is_relative_to(folder) for place in SESSION_PLACES)


def may_share_program_folder(folder: Path) -> bool:
    """A program may see the files it came with, unless it lies loose among everything else."""
    if not may_share(folder):
        return False
    folder = folder.resolve()
    # The top of a stick or disk, and folders like /tmp that everybody writes to.
    return not folder.is_mount() and not folder.stat().st_mode & stat.S_ISVTX


def hidden_in(folder: Path) -> list[tuple[str, bool]]:
    """(name, is a folder) of what is hidden at the top of a shared folder; links lead nowhere inside."""
    try:
        with os.scandir(folder) as entries:
            return sorted((entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries
                          if entry.name.startswith(".") and not entry.is_symlink())
    except OSError:
        return []


def usual_folders() -> list[Path]:
    """Documents, Downloads and the others, wherever this person has them."""
    from .prefix import person_folders
    return list(dict.fromkeys(person_folders().values()))


def person_grants(program_folder: Path | None = None) -> list[dict[str, str]]:
    """What a program may read and write: its own folder first, if it has one, then the person's usual ones."""
    folders = usual_folders()
    if program_folder:
        if not may_share_program_folder(program_folder):
            raise RelayError("This folder can't be shared with a program.")
        own = program_folder.resolve()
        folders = [own, *(folder for folder in folders if folder != own)]
    return [{"path": str(folder), "mode": "read-write"} for folder in folders]


def stands_alone(program: Path) -> bool:
    """False when the program came with files of its own beside it."""
    folder = program.parent.resolve()
    if not may_share_program_folder(folder) or folder in usual_folders():
        return True
    return not any(item.suffix.lower() in {".dll", ".dat", ".pak", ".ini", ".cfg", ".xml", ".json"}
                   or item.is_dir() for item in folder.iterdir())
