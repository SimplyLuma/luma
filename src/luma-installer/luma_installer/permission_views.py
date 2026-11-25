# SPDX-License-Identifier: Apache-2.0
"""The person's folders as an application sees them (ADR-052, Permissions 1-3).

Every folder at the top of the home folder is at its real path in the
application's sandbox. A folder it may use is the real folder; one it may not
use is a refusal stub: an empty folder the application can see (``stat``) and
not read, enter or write. With SELinux the stub is a folder of type
``luma_application.refused`` (``luma_application.cil``), and every refusal is an
AVC naming the folder, which ``refusal_watch`` turns into one offer. Stubs live
only inside a keeper, on a tmpfs mounted in the keeper's namespace alone
(``ensure_stub``): no path of the host leads to one, so nothing the person runs
(a search, a backup, the file manager) is ever refused there. A stub is a
mount over the real folder, so nothing in the sandbox can look past it, and a
nested user namespace (a browser's sandbox) inherits it locked.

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

* Flatpaks: like store trees (``flatpak_view``, started by Luma's flatpak).

Without a keeper (no user namespaces) the view is static: the image's closed
stub (root-owned, mode 0000: refused, not reported) and real folders are
bound at start, and a change applies at the next start.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

REFUSED_TYPE = "luma_application.refused"
CLOSED_STUB = Path("/usr/share/luma-installer/refused")
KEEPER_UNIT = "luma-app-views.service"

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

_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8
_MS_RDONLY = 1
_MS_REMOUNT = 32
_MS_BIND = 4096
_MS_REC = 16384
_MS_SHARED = 1 << 20
_MNT_DETACH = 2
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
    """The refusal stub a start without a keeper binds: root-owned, mode 0000, from the image.

    A refusal there is a permission error that is not reported. Reported stubs
    exist only inside a keeper (``stub_path``), never on a path of the host
    that a search, a backup or the file manager could walk into."""
    return CLOSED_STUB


def stub_root() -> Path:
    """Where a keeper keeps its stubs: a tmpfs mounted over this folder in the keeper only."""
    return runtime_dir() / "luma-permissions" / "stubs"


def stub_path(folder: str, app: str) -> Path:
    """One application's stub for one folder: by the folder's own name (the AVC names it so),
    under the application's own directory (no stub is shared between applications)."""
    return stub_root() / _component(app) / folder


def ensure_stub(path: str) -> None:
    """Make one stub inside the current (keeper) mount namespace.

    The folder above is a tmpfs of this namespace alone, mounted through a
    descriptor reached without links. With SELinux the stub is labelled
    ``luma_application.refused`` and every refused use is an AVC; without, it
    is mode 0000: still refused, only not reported. Applications see it only
    through a read-only bind (``sync``), so none can change it."""
    runtime = runtime_dir()
    root = _under(str(stub_root()), runtime)
    if mount_points().get(str(stub_root()), 0) == 0:
        holder = open_beneath(runtime, root, create=True)
        try:
            _check(_libc().mount(b"luma-stubs", _fd_path(holder).encode(), b"tmpfs",
                                 _MS_NOSUID | _MS_NODEV | _MS_NOEXEC, b"mode=0755,size=1m,nr_inodes=4096"),
                   "stubs")
        finally:
            os.close(holder)
    relative = _under(path, runtime)
    parent = open_beneath(runtime, os.path.dirname(relative), create=True)
    try:
        name = os.path.basename(relative)
        try:
            os.mkdir(name, 0o755, dir_fd=parent)
        except FileExistsError:
            return
        target = openat2(parent, name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
                         _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS | _RESOLVE_NO_MAGICLINKS)
        try:
            if not selinux_refusals():
                raise OSError("no SELinux")
            os.setxattr(target, "security.selinux", f"unconfined_u:object_r:{REFUSED_TYPE}:s0".encode())
        except OSError:
            os.fchmod(target, 0)
        finally:
            os.close(target)
    finally:
        os.close(parent)


def _refused_label(path: Path) -> bool:
    """Whether ``path`` itself carries the stub type (asked with getattr, never a read of it)."""
    try:
        label = os.getxattr(path, "security.selinux", follow_symlinks=False)
    except (OSError, AttributeError):
        return False
    return f":{REFUSED_TYPE}:".encode() in label


def remove_host_stubs() -> None:
    """Stubs earlier versions kept on the host ($XDG_RUNTIME_DIR/luma-refused): removed where
    that is still possible; the rest go with the runtime directory at sign-out."""
    root = runtime_dir() / "luma-refused"
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            return
    except OSError:
        return
    if _refused_label(root):
        # Labelled as a stub itself: reading, relabelling or removing it is a refused use (an AVC the
        # watcher would take for the starting app). It goes with the runtime directory at sign-out.
        return
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for entry in entries:
        if _refused_label(Path(entry.path)):
            continue  # the same: never touched, gone at sign-out
        try:
            os.rmdir(entry.path)
        except OSError:
            continue
    try:
        root.rmdir()
    except OSError:
        pass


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
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            fields = line.split()
            if len(fields) > 4:
                point = fields[4].encode().decode("unicode_escape")
                counts[point] = counts.get(point, 0) + 1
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
        name = os.path.basename(real)
        if not plain(name) or real != str(person / name) or os.path.basename(view) != name:
            raise OSError(1, f"refused view entry for {name!r}")
        app = str(entry.get("app") or "")
        if entry.get("stub_in_keeper"):
            ensure_stub(_stub_in_keeper(stub_path, name, app))
        relative = _view_path(view)
        for _ in range(8):
            target = open_beneath(runtime, relative, create=True)
            try:
                stacked = mount_points().get(view, 0)
                real_fd = open_beneath(person, name)
                try:
                    top_real = stacked > 0 and _same_fd(target, real_fd)
                    if stacked == 0:
                        source = _open_stub(stub_path, name, app)
                        try:
                            bind(_fd_path(source), _fd_path(target))
                        finally:
                            os.close(source)
                        stubbed = open_beneath(runtime, relative)
                        try:
                            _read_only(stubbed)
                        finally:
                            os.close(stubbed)
                        changed.append(f"stub {view}")
                    elif granted and not top_real:
                        bind(_fd_path(real_fd), _fd_path(target))
                        changed.append(f"grant {view}")
                    elif not granted and top_real:
                        unmount(view)
                        changed.append(f"revoke {view}")
                    else:
                        break
                finally:
                    os.close(real_fd)
            finally:
                os.close(target)
    return changed


def _view_path(path: str) -> str:
    """A path below ``$XDG_RUNTIME_DIR/luma-permissions/views``, relative to the runtime directory."""
    relative = _under(path, runtime_dir())
    if not relative.startswith("luma-permissions/views/"):
        raise OSError(1, f"{path} is not a view")
    return relative


def _stub_in_keeper(path: str, name: str, app: str = "") -> str:
    if not app or path != str(stub_path(name, app)):
        raise OSError(1, f"refused stub {path}")
    return path


def _open_stub(path: str, name: str, app: str = "") -> int:
    """The stub for ``name``: the image's closed one, or the application's labelled one in the keeper."""
    if path == str(CLOSED_STUB):
        return os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    _stub_in_keeper(path, name, app)
    return open_beneath(runtime_dir(), _under(path, runtime_dir()))


# statvfs f_flag -> mount flag, for the flags a bind remount must keep (a user namespace may not
# clear a flag its mount was locked with: EPERM).
# (ST_NOSUID 2, ST_NODEV 4, ST_NOEXEC 8, ST_NOATIME 1024, ST_NODIRATIME 2048, ST_RELATIME 4096)
_KEPT_FLAGS = ((2, _MS_NOSUID), (4, _MS_NODEV), (8, _MS_NOEXEC), (1024, 1024), (2048, 2048), (4096, 1 << 21))


def _read_only(target: int) -> None:
    """The mount on ``target`` read-only: an application cannot change, label or fill its stub. Its
    other flags are kept (the image's closed stub comes from a mount a keeper may not loosen)."""
    path = _fd_path(target)
    kept = os.statvfs(path).f_flag
    flags = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    for found, flag in _KEPT_FLAGS:
        if kept & found:
            flags |= flag
    _check(_libc().mount(None, path.encode(), None, flags, None), "read-only stub")


def _same_fd(one: int, other: int) -> bool:
    a, b = os.fstat(one), os.fstat(other)
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _enter(pid: int) -> None:
    """Join a keeper's user and mount namespaces (a fresh, single-threaded process only).

    Through a pidfd taken before the process is checked to be the keeper (its
    systemd unit, its owner): a pid the keeper left and another process took is
    never joined."""
    descriptor = os.pidfd_open(pid)
    try:
        if not _is_keeper(pid):
            raise OSError(1, f"{pid} is not the keeper")
        os.setns(descriptor, os.CLONE_NEWUSER | os.CLONE_NEWNS)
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
    """The person's keeper: in luma-app-views.service, the person's, in a mount namespace of its own."""
    try:
        info = os.stat(f"/proc/{pid}")
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
        return (info.st_uid == os.getuid() and os.readlink(f"/proc/{pid}/ns/mnt") != os.readlink("/proc/self/ns/mnt")
                and any(line.rstrip("/").endswith("/" + KEEPER_UNIT) for line in cgroup.splitlines()))
    except OSError:
        return False


def run_in_keeper(pid: int, entries: list[dict[str, object]]) -> list[str]:
    """Apply ``entries`` inside the bubblewrap keeper (a helper process joins it)."""
    return _helper(["--pid", str(pid)], entries)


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

    def entries(self, granted: set[str] | None = None) -> list[dict[str, object]]:
        granted = self.granted if granted is None else granted
        return [{"view": str(self.root / name), "stub": str(stub_path(name, self.app)), "stub_in_keeper": True,
                 "app": self.app,
                 "real": str(self.home / name), "granted": name in granted} for name in self.folders]

    def prepare(self) -> bool:
        """Lay the stubs out in the keeper. False: no keeper, use ``static_binds``."""
        self._sweep()
        remove_host_stubs()
        os.close(open_beneath(runtime_dir(), "luma-permissions/stubs", create=True))
        stubs_only = self.entries(set() if self.backend == "bwrap" else self.granted)
        try:
            for name in self.folders:
                os.close(open_beneath(runtime_dir(), _view_path(str(self.root / name)), create=True))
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
                for name in self.folders]

    def binds(self) -> list[tuple[str, str]]:
        return [(str(self.root / name), str(self.home / name)) for name in self.folders]

    def gate_prefix(self) -> list[str]:
        """Put in front of the command (outside every other wrapper) when a keeper holds the view."""
        if not self.keeper:
            return []
        state = {"app": self.app, "instance": self.instance, "granted": sorted(self.granted), "home": str(self.home),
                 "folders": self.folders, "keeper": self.keeper}
        return [sys.executable, "-I", "-m", "luma_installer.permission_views", "gate", json.dumps(state), "--"]

    def nsenter(self) -> list[str]:
        return ["nsenter", f"--target={self.keeper}", "--user", "--mount", "--preserve-credentials"] if self.keeper else []

    def grant_now(self, sandbox_pid: int = 0, timeout: float = 5.0) -> None:
        """Put the grants on top once the sandbox has bound its stubs."""
        if sandbox_pid:
            wanted = {str(self.home / name) for name in self.folders}
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    with open(f"/proc/{sandbox_pid}/mountinfo", encoding="utf-8", errors="replace") as stream:
                        points = {line.split()[4] for line in stream if len(line.split()) > 4}
                except OSError:
                    break
                if wanted <= points:
                    break
                time.sleep(0.02)
        self.apply(self.granted)

    def apply(self, granted: set[str]) -> list[str]:
        self.granted = set(granted)
        entries = [entry for entry in self.entries() if Path(str(entry["view"])).is_dir()]
        if self.backend == "podman":
            return run_in_podman(entries, str(self.root))
        if self.keeper:
            return run_in_keeper(self.keeper, entries)
        return []

    def record(self) -> None:
        """What a running start is, for the permission service to find (which takes from it
        only the start, its kind and its folders: ``from_record``)."""
        state = {"app": self.app, "instance": self.instance, "backend": self.backend, "keeper": self.keeper,
                 "pid": os.getpid(), "home": str(self.home), "folders": self.folders}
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
                _helper(["--pid", str(self.keeper), "--release"], entries)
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
    import signal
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
        view.grant_now(child)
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
    view = from_record(str(state["app"]), str(state["instance"]), {name for name in granted if plain(name)},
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
    view = View(app, instance, {name for name in granted if plain(name)}, backend=backend)
    present = set(view.folders)
    listed = state.get("folders")
    view.folders = [name for name in (listed if isinstance(listed, list) else []) if plain(name) and name in present]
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
        if view.backend == "bwrap" and state.get("keeper") != view.keeper:
            # The keeper was restarted: this start's folders hang on the one that ended,
            # and change only at its next start. Said, not swallowed.
            print(f"luma-app-permissions: {app} start {state['instance']}: the folder keeper restarted; "
                  "its folders change at its next start", file=sys.stderr)
            changed.append(f"stale {state['instance']}")
            continue
        try:
            changed.extend(view.apply(view.granted))
        except OSError:
            continue
    return changed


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
    if pid:
        _enter(pid)
    if "--release" in arguments:
        _release(entries)
        return 0
    for line in sync(entries, share_root=share):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
