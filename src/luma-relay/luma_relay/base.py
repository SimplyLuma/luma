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
from typing import BinaryIO, Iterable, Iterator

from . import inside
from .config import relay_root
from .errors import RelayError
from .inside import Folder
from .wine_integration import wine_runtime_root

WINE_DATA = Path("/usr/share/wine")
#: Raise it when the way a base is made changes.
BASE_FORMAT = "7"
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


SYSTEM_PLACES = tuple(Path(place) for place in (
    "/usr", "/etc", "/sys", "/proc", "/dev", "/run/user", "/relay", "/source"))
SESSION_PLACES = (Path("/tmp"), Path(f"/run/user/{os.getuid()}/bus"))
#: An environment that came with the system: luma-wine brings one, on x86 it is made with the image (ready_made.py).
SHIPPED = Path("/usr/share/luma-relay/windows-template")
MADE_FOR = ".luma-wine-version"
#: Its short inf. Without it every library of Wine is read once more to write that: 3000 files, slow from a cold disk.
SHORT_INF = ".luma-wine.inf"
INITIALIZED = ".luma-initialized"
_digests: dict[tuple[str, int, int, int], bytes] = {}


def _digest(path: Path) -> bytes:
    """Of the system's files, each read once by one process however often it is asked."""
    try:
        status = path.stat()
        key = str(path), status.st_ino, status.st_size, status.st_mtime_ns
        if key not in _digests:
            with path.open("rb") as stream:
                _digests[key] = hashlib.file_digest(stream, "sha256").digest()
        return _digests[key]
    except OSError:
        return b"-"


def _wine_tree() -> Path | None:
    return wine_runtime_root()


def version() -> str:
    """Names one build of Wine: its version, and its inf, which carries the registry."""
    tree = _wine_tree()
    digest = hashlib.sha256(BASE_FORMAT.encode())
    for path in (WINE_DATA / "wine.inf", *((tree / "x86_64-windows/ntdll.dll", tree / "aarch64-windows/ntdll.dll",
                                            tree / "i386-windows/ntdll.dll") if tree else ())):
        digest.update(_digest(path))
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


def _extras(folder: str) -> list[Path]:
    """Fedora's Wine Mono looks for this library in the system folder and doesn't bring it."""
    maker = {"system32": "x86_64", "syswow64": "i686"}[folder]
    library = Path(f"/usr/{maker}-w64-mingw32/sys-root/mingw/bin/iconv.dll")
    return [library] if library.is_file() and _sources(folder) else []


def _link_all(own: Folder, folder: str, leave: Iterable[str] = ()) -> None:
    """Link everything Wine has and this environment does not have itself."""
    present = set(own.names()) | set(leave)
    for source in _sources(folder):
        try:
            entries = list(os.scandir(source))
        except OSError:
            continue
        for entry in entries:
            if entry.name not in present and entry.is_file():
                os.symlink(entry.path, entry.name, dir_fd=own.descriptor)
                present.add(entry.name)
    for path in _extras(folder):
        if path.name not in present:
            own.link(path.name, path)


def _link_unchanged(own: Folder, folder: str, *, builtin: bool = False) -> None:
    """Turn copies of the system's files back into links.

    ``builtin``: also Wine's own files of another version, which must not stay.
    """
    for name in own.names():
        if not own.is_file(name):
            continue
        for source in _sources(folder):
            same = source / name
            if same.is_file():
                with own.open(name) as copy:
                    unchanged = _same(same, copy) or (builtin and _is_builtin_copy(copy))
                if unchanged:
                    own.link(name, same)
                break


def _same(path: Path, copy: BinaryIO) -> bool:
    if path.stat().st_size != os.fstat(copy.fileno()).st_size:
        return False
    with path.open("rb") as original:
        while block := original.read(1024 * 1024):
            if copy.read(len(block)) != block:
                return False
    return True


def _system_folders(root: Path, *, make: bool = False) -> Iterator[tuple[str, Folder]]:
    """The environment's own folders for Wine's libraries, those that this Wine fills."""
    for folder in SYSTEM_FOLDERS:
        if _sources(folder):
            try:
                own = inside.enter(root, f"prefix/drive_c/windows/{folder}", make=make)
            except FileNotFoundError:
                continue
            with own:
                yield folder, own


def link_copies(windows: Path) -> None:
    """Link the system's files that Wine copied elsewhere or under other names: 160 MB of side-by-side
    libraries, printer drivers, the theme. Only for an environment no program has been in yet."""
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
                    with inside.enter(path.parent) as folder:
                        folder.link(path.name, same)
                    break


def layered(root: Path) -> bool:
    return inside.is_file(root, "prefix/.luma-base")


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
    _date(destination, stamp)


def _date(inf: Path, stamp: str) -> None:
    # Wine brings an environment up to date when the inf's time changed. In an
    # image every file has the same time, so the time is made from the content.
    moment = 1_000_000_000 + int(stamp[:7], 16)
    os.utime(inf, (moment, moment))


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


def _tidy(root: Path) -> None:
    from .look import LARGEST_REGISTRY
    from .prefix import without_sections
    before = inside.read(root, "prefix/system.reg", LARGEST_REGISTRY).decode("utf-8", "surrogateescape")
    text = without_sections(before, _NOT_LISTED)
    if text != before:
        inside.write(root, "prefix/system.reg", text.encode("utf-8", "surrogateescape"))
    if POWERSHELL.is_file():
        for folder in SYSTEM_FOLDERS:
            try:
                with inside.enter(root, f"prefix/drive_c/windows/{folder}/WindowsPowerShell/v1.0") as place:
                    place.link("powershell.exe", POWERSHELL)
            except OSError:  # it has none, or something of its own there
                pass


def takes_longer(root: Path) -> str:
    """How long a start gets ready first when that is worth a word: "seconds", "minute" or ""."""
    if not available() or ready() and not outdated(root):
        return ""
    return "seconds" if ready() or _shipped() else "minute"


def _shipped() -> bool:
    """Whether there is one, for the Wine that is installed; luma-wine's always is."""
    if not (SHIPPED / "system.reg").is_file():
        return False
    try:
        return (SHIPPED / MADE_FOR).read_text(encoding="utf-8").strip() == version()
    except FileNotFoundError:
        return True


def _take_shipped(making: Path, stamp: str) -> None:
    from .prefix import give_to, person_name
    prefix = making / "prefix"
    shutil.copytree(SHIPPED, prefix, symlinks=True, dirs_exist_ok=True)
    give_to(prefix, person_name())
    if inside.is_file(making, f"prefix/{SHORT_INF}"):
        (prefix / SHORT_INF).rename(making / "wine.inf")
        _date(making / "wine.inf", stamp)
    else:
        _short_inf(making / "wine.inf", stamp, _registered())
    (prefix / ".update-timestamp").write_text(f"{int((making / 'wine.inf').stat().st_mtime)}\n", encoding="ascii")


def outdated(root: Path) -> bool:
    """Whether Wine would first bring this environment up to date, in a window of its own."""
    if not inside.is_file(root, "prefix/system.reg"):
        return False
    try:
        done = inside.read(root, "prefix/.update-timestamp", 64).decode("ascii").strip()
        return done != str(int((_bases() / version() / "wine.inf").stat().st_mtime))
    except (OSError, ValueError):
        return available()


def update(root: Path) -> None:
    if layered(root) and outdated(root):
        _settle(root, _bases() / version() / "wine.inf")
        _tidy(root)
        for folder, own in _system_folders(root):  # it copies what it registers
            _link_unchanged(own, folder, builtin=True)


def _make(making: Path, stamp: str) -> None:
    for name in ("prefix", "run", "cache", "logs"):
        (making / name).mkdir(mode=0o700)
    shipped = _shipped()
    if shipped:
        _take_shipped(making, stamp)
    else:
        copied = _registered()
        _short_inf(making / "wine.inf", stamp, copied)
        for folder, own in _system_folders(making, make=True):
            _link_all(own, folder, leave=copied)
        result = _settle(making, making / "wine.inf")
        if result.returncode or not (making / "prefix/system.reg").is_file():
            raise RelayError(f"Windows support could not be prepared. {result.stderr[-400:]}".strip(), "prepare-failed")
    for folder, own in _system_folders(making, make=True):
        _link_unchanged(own, folder)
        _link_all(own, folder)
    if not shipped:
        link_copies(making / "prefix/drive_c/windows")
    _tidy(making)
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


def _is_builtin_copy(stream: BinaryIO) -> bool:
    stream.seek(0)
    return stream.read(96)[64:80] == BUILTIN


def _put(source: Path, target: Folder) -> None:
    """Copy a folder of the base over one of an environment."""
    for item in source.iterdir():
        if item.is_symlink():
            target.link(item.name, item.readlink())
        elif item.is_dir():
            with target.sub(item.name, make=True) as inner:
                _put(item, inner)
        else:
            with item.open("rb") as stream:
                target.write(item.name, stream, 0o644)


def refresh(root: Path) -> None:
    """Before a program starts: every link leads to the Wine that is installed.

    An environment made before there was a base gives up its 1.7 GB of copies.
    Only Wine's own files are replaced, never one a program brought.
    """
    base = ensure()
    if base is None or not inside.is_file(root, "prefix/system.reg"):
        return
    try:
        if inside.read(root, "prefix/.luma-base", 64).decode("ascii", "replace").strip() == base.name:
            return
    except FileNotFoundError:
        pass
    for folder, own in _system_folders(root):
        for name in own.names():
            target = own.link_target(name)
            if target is not None and target.startswith("/usr/") and not os.path.exists(target):
                own.remove(name)
        _link_unchanged(own, folder, builtin=True)
        _link_all(own, folder)
    # Side-by-side libraries of the new Wine; those a program brought have other names.
    source = base / "prefix/drive_c/windows/winsxs"
    if source.is_dir():
        with inside.enter(root, "prefix/drive_c/windows/winsxs", make=True) as target:
            _put(source, target)
    _tidy(root)
    inside.write(root, "prefix/.luma-base", f"{base.name}\n".encode())


def open_for_installer(root: Path) -> None:
    """Real files where an installer may write; ``close_after_installer`` undoes it."""
    if not layered(root):
        return
    for folder, own in _system_folders(root):
        sources = _sources(folder)
        for name in own.names():
            target = own.link_target(name) if BROUGHT_ALONG.match(name) else None
            # Only what we linked: a link of the program's leads to nothing we would copy for it.
            if target is not None and Path(target).parent in sources and Path(target).is_file():
                with open(target, "rb") as stream:
                    own.write(name, stream, 0o644)


def close_after_installer(root: Path) -> None:
    if layered(root):
        for folder, own in _system_folders(root):
            _link_unchanged(own, folder)


def create(root: Path) -> bool:
    """Fill a new environment from the base; False when this Wine has none."""
    base = ensure()
    if base is None:
        return False
    prefix, copying = root / "prefix", ".luma-copying"
    if inside.is_file(root, f"prefix/{copying}"):
        shutil.rmtree(prefix)  # the person had enough of waiting, or the power went
    if prefix.is_dir() and any(prefix.iterdir()):
        return False
    prefix.mkdir(mode=0o700, exist_ok=True)
    inside.write(root, f"prefix/{copying}", b"")
    shutil.copytree(base / "prefix", prefix, symlinks=True, dirs_exist_ok=True)
    inside.write(root, f"prefix/{INITIALIZED}", b"schema=1\n")  # before it: complete, whatever ends us now
    (prefix / copying).unlink()
    return True


def _allowed(folder: Path) -> bool:
    """Whether a place, written without links, is one a program may see."""
    home = Path.home().resolve()
    if home.is_relative_to(folder) or any(part.startswith(".") for part in folder.parts):
        return False
    # Nor the system's own places, which the program has already, its own way.
    return not any(folder.is_relative_to(place) for place in SYSTEM_PLACES) and not any(
        place.is_relative_to(folder) for place in SESSION_PLACES)


def may_share(folder: Path) -> bool:
    """Whether a Windows program may be given this folder.

    Never the home folder, one above it, or anything hidden: that is where
    keys, browser profiles and the data of every other app lie. The folder is
    judged by where it really is, so a link or ".." changes nothing.
    """
    try:
        folder = folder.resolve(strict=True)
        return folder.is_dir() and _allowed(folder)
    except (OSError, RuntimeError):
        return False


def open_shared(folder: Path) -> tuple[Path, int] | None:
    """A folder the person shared, where it really is and held open for the sandbox, or None when it isn't shared any more.

    It was written down as it really is. A link that is there now is followed
    only where no program can have put it: not in a folder that could be
    shared itself. What is open in the end was reached without any link.
    """
    folder = Path(os.path.normpath(folder))
    for _turn in range(20):
        try:
            with inside.enter(Path("/"), folder.relative_to("/")) as opened:
                return (folder, os.dup(opened.descriptor)) if _allowed(folder) else None
        except (OSError, ValueError, RuntimeError):
            pass
        try:
            link = next((path for path in (*reversed(folder.parents), folder) if path.is_symlink()), None)
            if link is None or may_share(link.parent):
                return None
            folder = Path(os.path.normpath(link.parent / link.readlink() / folder.relative_to(link)))
        except OSError:
            return None
    return None


def may_share_program_folder(folder: Path) -> bool:
    """A program may see the files it came with, unless it lies loose among everything else."""
    if not may_share(folder):
        return False
    folder = folder.resolve()
    # The top of a stick or disk, and folders like /tmp that everybody writes to.
    return not folder.is_mount() and not folder.stat().st_mode & stat.S_ISVTX


def hidden_in(folder: int) -> list[tuple[str, bool]]:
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
