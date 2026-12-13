# SPDX-License-Identifier: Apache-2.0
"""The person's folders as an application sees them (ADR-052, Permissions 1-3).

Every folder at the top of the home folder is at its real path in the
application's sandbox. A folder it may use is the real folder; one it may not
use is a refusal stub: an empty folder the application can see (``stat``) and
not read, enter or write. With SELinux the stub is a person-owned folder of
type ``luma_application.refused`` (``luma_application.cil``), and every refusal
is an AVC naming the folder, which ``refusal_watch`` turns into one offer.
Without SELinux it is a root-owned folder of mode 0000 shipped in the image:
still a permission error, only not reported. It is a mount over the real
folder, so nothing in the sandbox can look past it, and a nested user
namespace (a browser's sandbox) inherits it locked.

Hidden folders are never mounted: the application's private home has its own
(``~/.ssh``, ``~/.gnupg``, keyrings, browser profiles, other applications'
data and sign-in scripts never appear). ``PROTECTED`` repeats that list for
the formats Luma does not launch itself (Flatpak).

Grants change while the application runs. Each start gets its own view,
``$XDG_RUNTIME_DIR/luma-permissions/views/APP/INSTANCE/FOLDER``, a stub
mounted in a *keeper* mount namespace with shared propagation; the sandbox
binds the stubs, and a grant mounts the real folder on top of the stub in the
keeper, which the sandbox receives as a slave. Revoking unmounts it again.

* Store trees and AppImages (bubblewrap): the keeper is
  ``luma-app-views.service``, a user namespace that only holds mounts.
  bubblewrap runs inside it (``nsenter``) and waits (``--block-fd``) until
  its binds exist and the grants are on top, so the application never starts
  before its folders are right.
* Capsules (podman): the keeper is podman's own rootless namespace
  (``podman unshare``). The stubs are shared with ``rslave``; folders granted
  when it starts are bound directly, so revoking one of those needs a restart.

Drives (``drives``) are views too, kept under ``.places``: every place (``/run/media``,
``/var/mnt``, a folder fstab mounts a drive on) at its real path, with everything
mounted below it. The kernel carries later mounts and unmounts on into the sandbox;
a mount that shows the running system's own files is covered by the closed stub.

Without a keeper (no user namespaces) the view is static: stubs and real
folders are bound at start, and a change applies at the next start.
"""
from __future__ import annotations

import ctypes
import fcntl
import gc
import json
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import drives

REFUSED_TYPE = "luma_application.refused"
CLOSED_STUB = Path("/usr/share/luma-installer/refused")
KEEPER_UNIT = "luma-app-views.service"
PLACES = ".places"  # no folder of the home folder is called this: hidden ones are never shown

# Never granted to any application, in any format (ADR-052, Permissions 1).
# Relative to the home folder. Store trees and capsules never see any hidden
# entry of the real home; Flatpaks are narrowed by these (flatpak_permissions).
PROTECTED = (
    ".ssh", ".gnupg", ".pki", ".password-store", ".local/share/keyrings", ".local/share/kwalletd",
    ".mozilla", ".librewolf", ".waterfox", ".thunderbird", ".config/google-chrome", ".config/chromium",
    ".config/BraveSoftware", ".config/microsoft-edge", ".config/vivaldi", ".config/opera",
    ".config/viola", ".var/app/com.rhyme.viola",
    ".local/share/luma", ".local/share/containers", ".local/share/flatpak",
    ".config/autostart", ".config/systemd", ".config/environment.d", ".config/plasma-workspace",
    ".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile", ".zshenv", ".zlogin",
    ".xprofile", ".xinitrc", ".xsession", ".config/fish",
)
# Files cannot be covered by an empty folder: these are listed for Flatpak as
# read-only, so a Flatpak with the home folder can read but never change them.
PROTECTED_FILES = frozenset({".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile",
                             ".zshenv", ".zlogin", ".xprofile", ".xinitrc", ".xsession"})

DRIVE_WAIT = 2.0  # seconds a start waits for its drives
VIEW_WAIT = 30  # and for anything else

_MS_BIND = 4096
_MS_REC = 16384
_MS_SLAVE = 1 << 19
_MS_SHARED = 1 << 20
_MNT_DETACH = 2
_SYS_OPEN_TREE = 428  # these numbers are the same on x86_64 and aarch64
_SYS_MOVE_MOUNT = 429
_SYS_MOUNT_SETATTR = 442
_OPEN_TREE_CLONE = 1
_MOVE_MOUNT_EMPTY = 0x44  # both ends are descriptors
_AT_RECURSIVE = 0x8000
_AT_EMPTY_PATH = 0x1000
_MOUNT_ATTR_NOSUID = 0x2
_MOUNT_ATTR_NODEV = 0x4
_UMOUNT_NOFOLLOW = 8
_SYS_OPENAT2 = 437  # the same number on x86_64 and aarch64
_RESOLVE_NO_MAGICLINKS = 0x02
_RESOLVE_NO_SYMLINKS = 0x04
_RESOLVE_BENEATH = 0x08
_BACKENDS = ("bwrap", "podman")


def runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def home() -> Path:
    return Path.home().resolve()


def folders(root: Path | None = None) -> list[str]:
    """The visible folders at the top of the home folder."""
    root = root or home()
    found = []
    try:
        entries = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith(".") or "/" in entry.name:
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                found.append(entry.name)
        except OSError:
            continue
    return found


def selinux_refusals() -> bool:
    """True where a refusal is reported: SELinux enforcing with the Luma policy loaded."""
    try:
        return Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    except OSError:
        return False


def stub(folder: str) -> Path:
    """The refusal stub for one folder name, made if needed."""
    if selinux_refusals() and plain(folder):
        root = runtime_dir() / "luma-refused"
        path = root / folder
        label = f"unconfined_u:object_r:{REFUSED_TYPE}:s0".encode()
        try:
            # Anything in the runtime directory may have been replaced by a link.
            for item in (root, path):
                try:
                    item.mkdir(mode=0o755)
                except FileExistsError:
                    pass
                info = item.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    return CLOSED_STUB
            for item in (root, path):
                if os.getxattr(item, "security.selinux", follow_symlinks=False).rstrip(b"\0") != label:
                    os.setxattr(item, "security.selinux", label, follow_symlinks=False)
            if not any(path.iterdir()):
                return path
        except OSError:
            pass
    return CLOSED_STUB


def plain(name: object) -> bool:
    """A visible top-level folder name: no separator, not hidden, not "." or ".."."""
    return isinstance(name, str) and bool(name) and "/" not in name and "\0" not in name and not name.startswith(".")


def view_root(app: str, instance: str) -> Path:
    return runtime_dir() / "luma-permissions" / "views" / _component(app) / _component(instance)


def _component(value: str) -> str:
    cleaned = "".join(character if character.isalnum() or character in "._-" else "_" for character in value)
    return cleaned.strip(".") or "_"


# -- mounts (run inside a keeper) --------------------------------------------

def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _check(result: int, what: str) -> None:
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"{what}: {os.strerror(error)}")


def bind(source: str, target: str) -> None:
    _check(_libc().mount(source.encode(), target.encode(), None, _MS_BIND, None), f"bind {target}")


def separate(target: str) -> None:
    """Keep what is mounted on ``target`` from now on to itself.

    A bind shares with its source: two applications' stubs for Music are one folder to the
    kernel, and a grant mounted on the first would be mounted on the second as well. It still
    receives what is mounted at the source (a drive), and hands its own on to the sandbox."""
    for change in (_MS_SLAVE, _MS_SHARED):
        _check(_libc().mount(None, target.encode(), None, change | _MS_REC, None), f"separate {target}")


def graft(source: int, target: int) -> None:
    """Put the folder ``source`` with every drive in it on ``target`` (both O_PATH descriptors).

    It is made the view's own before it gets there. The sandbox receives its copy at that moment
    and follows the mounts as they are then: separated afterwards, they would hand on what the
    host does and nothing that is done here, such as a cover over the system's partition.
    No set-user-ID programs and no device nodes from a drive, as bubblewrap does for its own binds."""
    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    tree = libc.syscall(ctypes.c_long(_SYS_OPEN_TREE), ctypes.c_int(source), b"",
                        ctypes.c_uint(_OPEN_TREE_CLONE | _AT_EMPTY_PATH | _AT_RECURSIVE | os.O_CLOEXEC))
    _check(min(tree, 0), "clone a folder")
    try:
        for propagation in (_MS_SLAVE, _MS_SHARED):
            attributes = (ctypes.c_uint64 * 4)(_MOUNT_ATTR_NOSUID | _MOUNT_ATTR_NODEV, 0, propagation, 0)
            _check(libc.syscall(ctypes.c_long(_SYS_MOUNT_SETATTR), ctypes.c_int(tree), b"",
                                ctypes.c_uint(_AT_EMPTY_PATH | _AT_RECURSIVE), ctypes.byref(attributes),
                                ctypes.c_size_t(ctypes.sizeof(attributes))), "separate a folder")
        _check(libc.syscall(ctypes.c_long(_SYS_MOVE_MOUNT), ctypes.c_int(tree), b"", ctypes.c_int(target), b"",
                            ctypes.c_uint(_MOVE_MOUNT_EMPTY)), "mount a folder")
    finally:
        os.close(tree)


def unmount(target: str) -> None:
    _check(_libc().umount2(target.encode(), _MNT_DETACH | _UMOUNT_NOFOLLOW), f"unmount {target}")


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


def openat2(directory: int, path: str, flags: int, resolve: int) -> int:
    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    how = _OpenHow(flags, 0, resolve)
    result = libc.syscall(ctypes.c_long(_SYS_OPENAT2), ctypes.c_int(directory), path.encode(), ctypes.byref(how),
                          ctypes.c_size_t(ctypes.sizeof(how)))
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, f"open {path}: {os.strerror(error)}")
    return int(result)


def open_beneath(root: str | Path, relative: str, *, create: bool = False) -> int:
    """An O_PATH descriptor of ``root/relative`` reached without following any link and
    without leaving ``root``; with ``create``, missing folders on the way are made."""
    flags = os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC
    resolve = _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS | _RESOLVE_NO_MAGICLINKS
    descriptor = os.open(str(root), flags | os.O_NOFOLLOW)
    try:
        for part in [part for part in relative.split("/") if part]:
            if part in (".", ".."):
                raise OSError(22, f"{relative}: not a plain path")
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            following = openat2(descriptor, part, flags, resolve)
            os.close(descriptor)
            descriptor = following
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _fd_path(descriptor: int) -> str:
    return f"/proc/self/fd/{descriptor}"


def _under(path: str, root: Path) -> str:
    """``path`` relative to ``root``; refused if it is not plainly below it."""
    relative = os.path.relpath(path, str(root))
    if relative.startswith("..") or os.path.isabs(relative) or "/../" in f"/{relative}/":
        raise OSError(1, f"{path} is not under {root}")
    return relative


def make_shared(target: str) -> None:
    _check(_libc().mount(None, target.encode(), None, _MS_SHARED, None), f"share {target}")


def mount_points() -> dict[str, int]:
    """Mount point -> how many mounts are stacked there, in this mount namespace."""
    counts: dict[str, int] = {}
    for mount in drives.mounts():
        counts[mount.point] = counts.get(mount.point, 0) + 1
    return counts


def _same(path: str, other: str) -> bool:
    try:
        a, b = os.stat(path), os.stat(other)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def sync(entries: list[dict[str, object]], *, share_root: str = "") -> list[str]:
    """Make each view folder show what it should. Runs in the keeper.

    ``entries``: {"view": path, "stub": path, "real": path, "granted": bool}.
    The stub stays at the bottom; a grant is the real folder on top of it.
    Every folder is opened without following links and bound from its
    descriptor: an application that can write to the runtime directory cannot
    point a view, a stub or a grant anywhere else. Returns what changed.
    """
    changed: list[str] = []
    runtime, person = runtime_dir(), home()
    if share_root:
        share = open_beneath(runtime, _view_path(share_root), create=True)
        try:
            if mount_points().get(share_root, 0) == 0:
                bind(_fd_path(share), share_root)
                make_shared(share_root)
        finally:
            os.close(share)
    for entry in entries:
        view, stub_path, real = str(entry["view"]), str(entry["stub"]), str(entry["real"])
        granted = bool(entry.get("granted"))
        place = entry.get("kind") == "place"
        name = os.path.basename(real)
        if place:
            if not drives.valid(real) or os.path.basename(view) != _escaped(real) \
                    or os.path.basename(os.path.dirname(view)) != PLACES or stub_path != str(CLOSED_STUB):
                raise OSError(1, f"refused view entry for {real!r}")
            # A drive that is gone, or a place that is the system's, shows the closed stub.
            granted = granted and drives.allowed(real, str(person))
        elif not plain(name) or real != str(person / name) or os.path.basename(view) != name:
            raise OSError(1, f"refused view entry for {name!r}")
        relative = _view_path(view)
        for _ in range(8):
            target = open_beneath(runtime, relative, create=True)
            try:
                stacked = mount_points().get(view, 0)
                real_fd = -1
                if granted and not place:
                    real_fd = open_beneath(person, name)
                elif granted:
                    try:
                        real_fd = os.open(real, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                    except OSError:  # unplugged, its folder too
                        granted = False
                try:
                    top_real = stacked > 0 and real_fd >= 0 and _same_fd(target, real_fd)
                    if stacked == 0:
                        source = _open_stub(stub_path, name)
                        try:
                            bind(_fd_path(source), _fd_path(target))
                            separate(view)
                        finally:
                            os.close(source)
                        changed.append(f"stub {view}")
                    elif granted and not top_real and stacked == 1:
                        graft(real_fd, target)
                        changed.append(f"grant {view}")
                    elif stacked > 1 and not (granted and top_real):
                        # Taken away, or no longer what is there: a drive unmounted outside must
                        # not stay in use here, and one mounted since has to appear.
                        unmount(view)
                        changed.append(f"revoke {view}")
                    else:
                        break
                finally:
                    if real_fd >= 0:
                        os.close(real_fd)
            finally:
                os.close(target)
        if granted:
            changed.extend(_cover(view, real, str(person)))
    return changed


def _fork(work) -> tuple[int, int]:
    """Run ``work`` in a process of its own: (its number, where its report is read).

    It keeps nothing of the caller's open, so one that a dead drive holds back holds
    back neither the caller nor whoever waits for the caller's output to end."""
    reader, writer = os.pipe()
    child = os.fork()
    if child:
        os.close(writer)
        return child, reader
    try:
        gc.disable()  # what the caller has of GLib is not this process's to free: its threads are not here
        signal.alarm(VIEW_WAIT)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
            signal.signal(number, signal.SIG_DFL)
        writer = fcntl.fcntl(writer, fcntl.F_DUPFD, 3)
        nothing = os.open("/dev/null", os.O_RDWR)
        for standard in range(3):
            os.dup2(nothing, standard)
        os.closerange(3, writer)
        os.closerange(writer + 1, 1 << 20)
        try:
            report = {"changed": work() or []}
        except Exception as error:  # noqa: BLE001 - told to the caller
            report = {"error": str(error) or type(error).__name__}
        os.write(writer, json.dumps(report).encode()[:60000])
    finally:
        os._exit(0)


def _report(child: int, reader: int, deadline: float) -> list[str]:
    """What ``_fork`` did; an OSError when it failed or is not done by ``deadline``."""
    text = b""
    try:
        while True:
            if not select.select([reader], [], [], max(0.0, deadline - time.monotonic()))[0]:
                raise TimeoutError("no answer")
            chunk = os.read(reader, 65536)
            if not chunk:
                break
            text += chunk
    finally:
        os.close(reader)
    os.waitpid(child, 0)
    report = json.loads(text.decode() or '{"error": "ended early"}')
    if "error" in report:
        raise OSError(report["error"])
    return list(report["changed"])


def spread(entries: list[dict[str, object]], *, pid: int = 0, share_root: str = "") -> list[str]:
    """``sync`` in the keeper ``pid`` (0: already there), each drive on its own.

    The folders are finished when this returns, or it raises. A drive that does not answer
    costs ``DRIVE_WAIT``, whatever else is given, and turns up in the application if it
    answers later. A folder of the home folder a drive is mounted on counts as a drive."""
    mounted = {mount.point for mount in drives.mounts()}

    def part(some: list[dict[str, object]], share: str = ""):
        def work() -> list[str]:
            if pid:
                _enter(pid)
            return sync(some, share_root=share)
        return _fork(work)

    slow = [entry for entry in entries
            if entry.get("granted") and (entry.get("kind") == "place" or str(entry["real"]) in mounted)]
    rest = [entry for entry in entries if not any(entry is other for other in slow)]
    changed = _report(*part(rest, share_root), time.monotonic() + VIEW_WAIT) if rest or share_root else []
    waiting = [(entry, part([entry])) for entry in slow]
    deadline = time.monotonic() + DRIVE_WAIT
    for entry, running_part in waiting:
        try:
            changed.extend(_report(*running_part, deadline))
        except OSError as error:
            print(f"luma: {entry['real']} not given: {error}", file=sys.stderr)
    return changed


def _cover(view: str, real: str, person: str) -> list[str]:
    """Put the closed stub over every mount in a view that shows the system's own files,
    and take it away where that mount has gone."""
    changed = []
    table = drives.mounts()
    covered = {os.path.normpath(view + "/" + os.path.relpath(point, real)) for point in drives.closed_below(real, table, person)}
    covered.discard(view)
    for target in sorted(covered):
        if not _same(target, str(CLOSED_STUB)):
            bind(str(CLOSED_STUB), target)
            changed.append(f"close {target}")
    # Only what can be the stub is looked at: ``stat`` on a drive that stopped answering never returns.
    for target in sorted({mount.point for mount in table if mount.point != view and drives.within(mount.point, view)
                          and os.path.basename(mount.root) == CLOSED_STUB.name} - covered):
        if _same(target, str(CLOSED_STUB)):
            unmount(target)
            changed.append(f"open {target}")
    return changed


def _escaped(path: str) -> str:
    return quote(os.fsencode(path), safe="")


def _view_path(path: str) -> str:
    """A path below ``$XDG_RUNTIME_DIR/luma-permissions/views``, relative to the runtime directory."""
    relative = _under(path, runtime_dir())
    if not relative.startswith("luma-permissions/views/"):
        raise OSError(1, f"{path} is not a view")
    return relative


def _open_stub(path: str, name: str) -> int:
    """The stub for ``name``: the image's closed one, or the labelled one in the runtime directory."""
    if path == str(CLOSED_STUB):
        return os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    refused = runtime_dir() / "luma-refused"
    if path != str(refused / name):
        raise OSError(1, f"refused stub {path}")
    return open_beneath(runtime_dir(), f"luma-refused/{name}")


def _same_fd(one: int, other: int) -> bool:
    a, b = os.fstat(one), os.fstat(other)
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _enter(pid: int) -> None:
    """Join a keeper's user and mount namespaces (a process with one thread only, such as a fork)."""
    for kind, flag in (("user", os.CLONE_NEWUSER), ("mnt", os.CLONE_NEWNS)):
        descriptor = os.open(f"/proc/{pid}/ns/{kind}", os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.setns(descriptor, flag)
        finally:
            os.close(descriptor)


# -- keepers -----------------------------------------------------------------

def keeper_pid(start: bool = True) -> int:
    """The bubblewrap keeper's process, started if needed; 0 when there is none."""
    if not shutil.which("systemctl") or not os.environ.get("XDG_RUNTIME_DIR"):
        return 0
    for attempt in range(2):
        try:
            shown = subprocess.run(["systemctl", "--user", "show", "-P", "MainPID", KEEPER_UNIT],
                                   capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return 0
        pid = int(shown.stdout.strip() or 0) if shown.stdout.strip().isdigit() else 0
        if pid and _is_keeper(pid):
            return pid
        if not start or attempt:
            return 0
        subprocess.run(["systemctl", "--user", "start", KEEPER_UNIT], capture_output=True, timeout=20)
    return 0


def _is_keeper(pid: int) -> bool:
    try:
        info = os.stat(f"/proc/{pid}")
        return info.st_uid == os.getuid() and os.readlink(f"/proc/{pid}/ns/mnt") != os.readlink("/proc/self/ns/mnt")
    except OSError:
        return False


def run_in_keeper(pid: int, entries: list[dict[str, object]]) -> list[str]:
    """Apply ``entries`` inside the bubblewrap keeper. A start forks, which costs a few
    milliseconds; a process with threads of its own (the permission service) starts a helper."""
    if threading.active_count() == 1:
        return spread(entries, pid=pid)
    return _helper(["--pid", str(pid)], entries)


def release_in_keeper(pid: int, entries: list[dict[str, object]]) -> None:
    """Take the views of ``entries`` out of the keeper."""
    if threading.active_count() > 1:
        _helper(["--pid", str(pid), "--release"], entries)
        return

    def work() -> None:
        _enter(pid)
        _release(entries)
    _report(*_fork(work), time.monotonic() + VIEW_WAIT)


def run_in_podman(entries: list[dict[str, object]], share_root: str) -> list[str]:
    """Apply ``entries`` inside podman's rootless namespace, where capsules start."""
    return _helper([], entries, prefix=["podman", "unshare"], share_root=share_root)


def _helper(arguments: list[str], entries: list[dict[str, object]], prefix: list[str] | None = None,
            share_root: str = "") -> list[str]:
    command = [*(prefix or []), sys.executable, "-I", "-m", "luma_installer.permission_views", "apply", *arguments]
    if share_root:
        command.extend(("--share", share_root))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    try:
        done = subprocess.run(command, input=json.dumps(entries), capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError(f"the folder view could not be changed: {error}") from error
    if done.returncode:
        raise OSError(f"the folder view could not be changed: {done.stderr.strip()[-400:]}")
    sys.stderr.write(done.stderr)
    return [line for line in done.stdout.splitlines() if line]


# -- one start -----------------------------------------------------------------

class View:
    """One start's folders: what the launcher binds, and how grants reach it."""

    def __init__(self, app: str, instance: str, granted: set[str], *, backend: str = "bwrap",
                 root: Path | None = None) -> None:
        self.app, self.instance, self.backend = app, instance, backend
        self.home = root or home()  # ``root`` only in tests; never from a record (from_record)
        self.granted = set(granted)
        self.folders = folders(self.home)
        self.root = view_root(app, instance)
        self.keeper = 0
        self.places = self._places()

    def _places(self) -> list[str]:
        """Every place, or, for an application given single drives or folders on one, those."""
        listed = drives.places(str(self.home))
        table = drives.mounts()
        named = sorted(path for path in self.granted if path.startswith("/") and path not in listed
                       and drives.allowed(path, str(self.home), table, listed, look=False))
        named = [path for path in named if not any(drives.within(path, other) for other in self.granted if other != path)]
        found = [place for place in listed if place in self.granted or not any(drives.within(path, place) for path in named)]
        # podman reads ":" in a path as its own separator.
        return [path for path in [*found, *named] if self.backend != "podman" or ":" not in path]

    def entries(self, granted: set[str] | None = None) -> list[dict[str, object]]:
        granted = self.granted if granted is None else granted
        return [*({"view": str(self.root / name), "stub": str(stub(name)), "real": str(self.home / name),
                   "granted": name in granted} for name in self.folders),
                *({"kind": "place", "view": self._place_view(path), "stub": str(CLOSED_STUB), "real": path,
                   "granted": path in granted} for path in self.places)]

    def _place_view(self, path: str) -> str:
        return str(self.root / PLACES / _escaped(path))

    def _destinations(self, path: str) -> list[str]:
        return [path, *drives.aliases(path)]

    def prepare(self) -> bool:
        """Lay the stubs out in the keeper. False: no keeper, use ``static_binds``."""
        self._sweep()
        stubs_only = self.entries(set() if self.backend == "bwrap" else self.granted)
        try:
            for entry in stubs_only:
                os.close(open_beneath(runtime_dir(), _view_path(str(entry["view"])), create=True))
            if self.backend == "podman":
                run_in_podman(stubs_only, str(self.root))
                return True
            self.keeper = keeper_pid()
            if not self.keeper:
                return False
            run_in_keeper(self.keeper, stubs_only)
            return True
        except OSError:
            self.keeper = 0
            return False

    def _sweep(self) -> None:
        """Views of starts that ended without closing them (a killed launcher)."""
        parent = self.root.parent
        for state_path in sorted(parent.glob("*.json")) if parent.is_dir() else []:
            state = read_record(state_path)
            if state is None:
                continue
            try:
                os.kill(int(state["pid"]), 0)
                continue
            except (OSError, ValueError, KeyError, TypeError):
                pass
            stale = from_record(self.app, state_path.stem, set(), state)
            if stale is not None:
                stale.close()

    def static_binds(self) -> list[tuple[str, str]]:
        return [(str(self.home / name) if name in self.granted else str(stub(name)), str(self.home / name))
                for name in self.folders] + self._static_places()

    def _static_places(self) -> list[tuple[str, str]]:
        found, table = [], drives.mounts()
        for path in self.places:
            for destination in self._destinations(path):
                if path not in self.granted or not drives.allowed(path, str(self.home)):
                    found.append((str(CLOSED_STUB), destination))
                    continue
                found.append((path, destination))
                found.extend((str(CLOSED_STUB), os.path.normpath(destination + "/" + os.path.relpath(point, path)))
                             for point in drives.closed_below(path, table, str(self.home)))
        return found

    def binds(self) -> list[tuple[str, str]]:
        return [(str(self.root / name), str(self.home / name)) for name in self.folders] \
            + [(self._place_view(path), destination) for path in self.places for destination in self._destinations(path)]

    def gate_prefix(self) -> list[str]:
        """Put in front of the command (outside every other wrapper) when a keeper holds the view."""
        if not self.keeper:
            return []
        state = {"app": self.app, "instance": self.instance, "granted": sorted(self.granted), "home": str(self.home),
                 "folders": self.folders, "places": self.places, "keeper": self.keeper}
        return [sys.executable, "-I", "-m", "luma_installer.permission_views", "gate", json.dumps(state), "--"]

    def nsenter(self) -> list[str]:
        return ["nsenter", f"--target={self.keeper}", "--user", "--mount", "--preserve-credentials"] if self.keeper else []

    def grant_now(self, sandbox_pid: int = 0, timeout: float = 5.0, bound: set[str] | None = None) -> None:
        """Put the grants on top once the sandbox has bound its stubs (``bound``: what it binds)."""
        if sandbox_pid:
            wanted = {str(self.home / name) for name in self.folders} | set(self.places)
            wanted &= wanted if bound is None else bound
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    with open(f"/proc/{sandbox_pid}/mountinfo", encoding="utf-8", errors="replace") as stream:
                        points = {drives.unescape(line.split()[4]) for line in stream if len(line.split()) > 4}
                except OSError:
                    break
                if wanted <= points:
                    break
                time.sleep(0.005)
        self.apply(self.granted)

    def apply(self, granted: set[str]) -> list[str]:
        self.granted = set(granted)
        entries = [entry for entry in self.entries() if Path(str(entry["view"])).is_dir()]
        if entries and self.backend == "podman":
            return run_in_podman(entries, str(self.root))
        if entries and self.keeper:
            return run_in_keeper(self.keeper, entries)
        return []

    def record(self) -> None:
        """What a running start is, for the permission service to find (which takes from it
        only the start, its kind and its folders: ``from_record``)."""
        state = {"app": self.app, "instance": self.instance, "backend": self.backend, "keeper": self.keeper,
                 "pid": os.getpid(), "home": str(self.home), "folders": self.folders, "places": self.places}
        descriptor = open_beneath(runtime_dir(), _view_path(str(self.root.parent)), create=True)
        try:
            name = f"{_component(self.instance)}.json"
            try:
                os.unlink(name, dir_fd=descriptor)
            except FileNotFoundError:
                pass
            # A fresh, private file: never written through a link left there.
            handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                             dir_fd=descriptor)
            with os.fdopen(handle, "w") as stream:
                stream.write(json.dumps(state))
        finally:
            os.close(descriptor)

    def close(self) -> None:
        try:
            (self.root.parent / f"{_component(self.instance)}.json").unlink()
        except OSError:
            pass
        entries = [{**entry, "granted": False} for entry in self.entries()]
        try:
            if self.backend == "podman":
                _helper(["--release"], entries, prefix=["podman", "unshare"])
            elif self.keeper:
                release_in_keeper(self.keeper, entries)
        except OSError:
            pass
        shutil.rmtree(self.root, ignore_errors=True)
        try:
            self.root.parent.rmdir()
        except OSError:
            pass


# -- the gate: bubblewrap waits until the folders are right -----------------------

def gate(view: View, command: list[str]) -> int:
    """Run ``command`` (which contains ``bwrap``) so that the application starts only
    after its sandbox has bound the stubs and the grants are on top of them."""
    if "bwrap" not in command:
        return subprocess.call(command)
    position = command.index("bwrap") + 1
    block_read, block_write = os.pipe()
    info_read, info_write = os.pipe()
    command = [*command[:position], "--block-fd", str(block_read), "--info-fd", str(info_write), *command[position:]]
    process = subprocess.Popen(command, pass_fds=(block_read, info_write))
    os.close(block_read)
    os.close(info_write)
    forward = lambda number, _frame: process.send_signal(number)  # noqa: E731
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, forward)
    child = 0
    with os.fdopen(info_read, "rb") as stream:
        try:
            text = b""
            while b"child-pid" not in text or b"}" not in text:
                chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
                if not chunk:
                    break
                text += chunk
            child = int(json.loads(text.decode().split("}")[0] + "}").get("child-pid") or 0)
        except (ValueError, OSError):
            child = 0
    try:
        view.grant_now(child, bound=set(command))
    except OSError as error:
        print(f"luma: folders not granted for this start: {error}", file=sys.stderr)
    try:
        os.write(block_write, b"1")
    except OSError:
        pass
    os.close(block_write)
    return process.wait()


def gate_main(arguments: list[str]) -> int:
    split = arguments.index("--")
    state = json.loads(arguments[split - 1])
    granted = state.get("granted") if isinstance(state.get("granted"), list) else []
    view = from_record(str(state["app"]), str(state["instance"]), {name for name in granted if plain(name) or drives.valid(name)},
                       {**state, "backend": "bwrap"})
    assert view is not None
    return gate(view, arguments[split + 1:])


def read_record(path: Path) -> dict[str, object] | None:
    """A start's record, read without following a link; None when it is not one."""
    try:
        handle = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 65536:
            return None
        state = json.loads(os.read(handle, 65536).decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        os.close(handle)
    return state if isinstance(state, dict) else None


def from_record(app: str, instance: str, granted: set[str], state: dict[str, object]) -> "View | None":
    """A running start as this side knows it.

    A record lives in the runtime directory, where an application given that
    folder could rewrite it. So only which start it is, its kind (bubblewrap
    or podman) and which folders it showed are taken from it, and of those
    only visible folders of this person's home folder. The home folder and the
    keeper are found here."""
    backend = str(state.get("backend") or "bwrap")
    if backend not in _BACKENDS:
        return None
    view = View(app, instance, {name for name in granted if plain(name) or drives.valid(name)}, backend=backend)
    present = set(view.folders)
    listed = state.get("folders")
    view.folders = [name for name in (listed if isinstance(listed, list) else []) if plain(name) and name in present]
    shown = state.get("places")
    # ``sync`` checks each again against what is mounted before it gives it.
    view.places = [path for path in (shown if isinstance(shown, list) else []) if drives.valid(path)]
    view.keeper = keeper_pid(start=False) if backend == "bwrap" else 0
    return view


def running(app: str) -> list[dict[str, object]]:
    """The starts of ``app`` that are running now."""
    root = runtime_dir() / "luma-permissions" / "views" / _component(app)
    found = []
    for path in sorted(root.glob("*.json")) if root.is_dir() else []:
        state = read_record(path)
        try:
            os.kill(int(state["pid"]), 0)  # type: ignore[index]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        found.append({**state, "instance": path.stem})  # type: ignore[dict-item]
    return found


def apply_running(app: str, granted: set[str]) -> list[str]:
    """Make every running start of ``app`` match ``granted`` now."""
    changed: list[str] = []
    for state in running(app):
        view = from_record(app, str(state["instance"]), granted, state)
        if view is None or (view.backend == "bwrap" and not view.keeper):
            continue
        try:
            changed.extend(view.apply(view.granted))
        except OSError:
            continue
    return changed


def running_apps() -> list[str]:
    root = runtime_dir() / "luma-permissions" / "views"
    return sorted(path.name for path in root.iterdir() if path.is_dir()) if root.is_dir() else []


def link_folders(data: Path, places: list[str], root: Path | None = None) -> None:
    """Links at the top of the home folder that lead to a drive or a visible folder, in the private
    home too: ``~/Games`` linked to a drive is the person's Games folder to every application."""
    root = root or home()
    try:
        entries = [entry for entry in os.scandir(root) if plain(entry.name)]
        if not any(entry.is_symlink() or (data / entry.name).is_symlink() for entry in entries):
            return
        # On its own: a link to a drive that does not answer must not hold the start.
        _report(*_fork(lambda: _link_folders(entries, data, places, root)), time.monotonic() + DRIVE_WAIT)
    except OSError:
        return


def _link_folders(entries: list[os.DirEntry], data: Path, places: list[str], root: Path) -> None:
    for entry in entries:
        inside = data / entry.name
        try:
            if not entry.is_symlink():
                if inside.is_symlink() and entry.is_dir():
                    inside.unlink()  # a folder now: its mount must not land where an old link points
                continue
            target = os.path.realpath(entry.path)
            own = drives.within(target, str(root)) and target != str(root)
            if not os.path.isdir(target) or not (own and not drives._hidden(os.path.relpath(target, root))
                                                 or any(drives.within(target, place) for place in places)):
                continue
            if inside.is_symlink():
                if os.readlink(inside) == target:
                    continue
                inside.unlink()
            elif inside.exists():
                continue
            os.symlink(target, inside)
        except OSError:
            continue


def _release(entries: list[dict[str, object]]) -> None:
    for entry in entries:
        view = str(entry["view"])
        try:
            os.close(open_beneath(runtime_dir(), _view_path(view)))
        except OSError:
            continue  # not a view reached without links: never unmount it
        for _ in range(8):
            if mount_points().get(view, 0) == 0:
                break
            try:
                unmount(view)
            except OSError:
                break


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["gate"]:
        return gate_main(arguments[1:])
    if not arguments or arguments[0] != "apply":
        print("usage: permission_views apply [--pid PID] [--share PATH] [--release] < entries.json", file=sys.stderr)
        return 2
    pid = int(arguments[arguments.index("--pid") + 1]) if "--pid" in arguments else 0
    share = arguments[arguments.index("--share") + 1] if "--share" in arguments else ""
    entries = json.loads(sys.stdin.read() or "[]")
    if "--release" in arguments:
        if pid:
            _enter(pid)
        _release(entries)
        return 0
    for line in spread(entries, pid=pid, share_root=share):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
