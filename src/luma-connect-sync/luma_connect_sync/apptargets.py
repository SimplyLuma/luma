# SPDX-License-Identifier: Apache-2.0
"""Which apps' data travels, where it lies, and which files of it never do."""
from __future__ import annotations

import fnmatch
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("luma-connect-sync")

SQLITE_SUFFIXES = ("-wal", "-shm", "-journal")
DEFAULT_EXCLUDES = [
    "cache", ".cache", "tmp", "*.lock", "lock", "Singleton*", "*.pid", ".flatpak-info",
    "GPUCache", "ShaderCache", "GrShaderCache", "DawnCache", "shader-cache", "mesa_shader_cache*", "*.sock", ".luma-sync-*",
    # Locked with this device's portal secret; its items travel through the keychain zone instead (portal_secrets).
    "keyrings",
    # Flatpak's linker cache for this device's runtime and CPU (x86_64 and aarch64 devices share an account).
    ".ld.so",
    # Where this device's windows were (LumaUI restore, ADR-055): each device has its own screens; Continue carries
    # the session between devices. Synced, every LumaUI app closed on two devices became a conflict.
    ".local/state/luma/windows",
    # The audio server's cookie for this device (an app's own PulseAudio client config).
    "config/pulse/cookie", ".config/pulse/cookie",
]
DATA_DIRS = [Path("/usr/share/luma/sync"), Path(__file__).resolve().parent.parent / "data" / "sync"]


@dataclass
class Target:
    app: str
    kind: str                         # flatpak | store | native (Luma's own, from the OS image)
    folder: Path
    name: str = ""
    owner: str = ""                   # who publishes it, resolved on this device (review H4)
    dconf: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)      # never-sync globs of this app alone (native.d)

    @property
    def zone(self) -> str:
        return f"appstate:{self.owner}:{self.app}"

    @property
    def old_zone(self) -> str:
        """Where versions before 3 keep the app's data, merged file by file. Only read here, and emptied in the end."""
        return f"appdata:{self.owner}:{self.app}"

    @property
    def keychain_name(self) -> str:
        return f"portal:{self.owner}:{self.app}"

    @property
    def syncs(self) -> bool:
        """An app whose owner can't be told apart from an impostor stays on this device."""
        return bool(self.owner) and not self.owner.startswith("local:")


def _lines(kind: str) -> list[str]:
    out: list[str] = []
    for root in DATA_DIRS:
        folder = root / kind
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.suffix in {".conf", ".txt"} and not path.name.startswith(".") and path.is_file():
                    out += [line.strip() for line in path.read_text(errors="replace").splitlines() if line.strip() and not line.startswith("#")]
    return out


NATIVE_OWNER = "image:luma"      # Luma's own native apps: the OS image names them (native.d), on every Luma device
NATIVE_HOMES = {"data": ("XDG_DATA_HOME", ".local/share"), "config": ("XDG_CONFIG_HOME", ".config"),
                "state": ("XDG_STATE_HOME", ".local/state")}
APPLICATIONS = Path("/usr/share/applications")


def native_apps() -> list[dict]:
    """Luma's own native apps whose data folder syncs (``native.d/*.toml``), checked: a known XDG folder, a path
    that stays inside it, a valid app id. Later files can only add apps."""
    import tomllib
    out: dict[str, dict] = {}
    for root in DATA_DIRS:
        folder = root / "native.d"
        for path in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            if path.name.startswith("."):
                continue
            try:
                tables = tomllib.loads(path.read_text()).get("apps", [])
            except (OSError, ValueError) as error:
                log.warning("Native app list %s skipped: %s", path.name, error)
                continue
            for table in tables if isinstance(tables, list) else []:
                app, where = table.get("id") if isinstance(table, dict) else None, str((table or {}).get("folder") or "")
                kind, _, rel = where.partition(":")
                if not isinstance(app, str) or app.count(".") < 2 or app in out or kind not in NATIVE_HOMES or not safe_relative(rel):
                    continue
                out[app] = {"id": app, "name": str(table.get("name") or app), "home": kind, "folder": rel,
                            "process": [str(p) for p in table.get("process") or [] if isinstance(p, str) and p],
                            "exclude": [str(p) for p in table.get("exclude") or [] if isinstance(p, str) and p]}
        if out:
            break                         # the image's list when it has one, else the package's own copy
    return list(out.values())


def native_folder(spec: dict) -> Path:
    variable, default = NATIVE_HOMES[spec["home"]]
    return Path(os.environ.get(variable) or Path.home() / default) / spec["folder"]


def native_installed(spec: dict) -> bool:
    return (APPLICATIONS / f"{spec['id']}.desktop").is_file()


def excludes() -> list[str]:
    return DEFAULT_EXCLUDES + _lines("exclude.d")


def denied(app: str) -> bool:
    """Apps that sync themselves (mail, browsers, Steam, cloud drives) keep doing so."""
    return any(fnmatch.fnmatchcase(app, pattern) for pattern in _lines("deny.d"))


TOP_ONLY = ("cache", ".cache", "tmp")


class _Matcher:
    """The exclude patterns, compiled once: one expression for the patterns that match a single path component, and
    one per depth for those with "/" (matched against the path's first parts)."""

    def __init__(self, patterns: tuple[str, ...], top_only: tuple[str, ...]) -> None:
        self.top_only = frozenset(top_only)
        parts = [p for p in patterns if "/" not in p and p not in top_only]
        self.part = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in parts)) if parts else None
        deep: dict[int, list[str]] = {}
        for pattern in patterns:
            if "/" in pattern and pattern not in top_only:
                deep.setdefault(pattern.count("/") + 1, []).append(pattern)
        self.deep = {depth: re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in group)) for depth, group in deep.items()}

    def one(self, parts: list[str]) -> bool:
        """Whether the last part, or the path down to it, is excluded; what lies above it is not checked."""
        if len(parts) == 1 and parts[0] in self.top_only:
            return True
        if self.part is not None and self.part.match(parts[-1]):
            return True
        deep = self.deep.get(len(parts))
        return deep is not None and deep.match("/".join(parts)) is not None


_MATCHERS: dict[tuple, _Matcher] = {}


def _matcher(patterns: list[str], top_only: tuple[str, ...] = TOP_ONLY) -> _Matcher:
    key = (tuple(patterns), top_only)
    found = _MATCHERS.get(key)
    if found is None:
        if len(_MATCHERS) > 32:
            _MATCHERS.clear()
        found = _MATCHERS[key] = _Matcher(key[0], top_only)
    return found


def is_excluded(relative: str, patterns: list[str], top_only: tuple[str, ...] = TOP_ONLY) -> bool:
    """A pattern without "/" matches any one path component; with "/", the path from the folder's top and all
    beneath it."""
    matcher = _matcher(patterns, top_only)
    parts = relative.split("/")
    return any(matcher.one(parts[:depth]) for depth in range(1, len(parts) + 1))


# Settings no app may own: the desktop's, the shell's, the session's, terminals that run commands, accounts, crypto, Luma's.
RESERVED_DCONF = ("/org/gnome/desktop/", "/org/gnome/shell/", "/org/gnome/mutter/", "/org/gnome/settings-daemon/",
                  "/org/gnome/terminal/", "/org/gnome/ptyxis/", "/org/gnome/online-accounts/", "/org/gnome/crypto/",
                  "/org/gnome/system/", "/org/gnome/login-screen/", "/org/freedesktop/", "/org/projectluma/", "/ca/desrt/", "/system/")


def allowed_dconf(app: str) -> set[str]:
    """The dconf paths an app's state may carry: its own id as a path, and nothing that is or holds a reserved one."""
    if not app or any(not part.replace("_", "").replace("-", "").isalnum() for part in app.split(".")) or app.count(".") < 2:
        return set()
    paths = {"/" + app.replace(".", "/") + "/", "/" + app.lower().replace(".", "/") + "/"}
    # If either spelling touches a reserved path, the app gets none: dconf paths are case-sensitive but people's apps aren't.
    if any(path.lower().startswith(reserved) or reserved.startswith(path.lower()) for path in paths for reserved in RESERVED_DCONF):
        return set()
    return paths


# A Flatpak app's GSettings keyfile (and its dconf path) keep where and how big its windows were: that describes this
# device's screen, so it stays here while the rest of the app's settings sync.
SETTINGS_KEYFILES = ("config/glib-2.0/settings/keyfile",)
WINDOW_KEY = re.compile(r"^(window-[\w-]*|[\w-]*-maximized|[\w-]*-fullscreen|is-maximized|is-fullscreen|[\w-]*-width|[\w-]*-height)$")


def _window_line(line: str) -> bool:
    key = line.split("=", 1)[0].strip()
    return "=" in line and not line.lstrip().startswith(("#", "[")) and bool(WINDOW_KEY.match(key))


def strip_window_state(text: str) -> str:
    """The settings without window sizes and states (keyfile or dconf dump format). A group that held only those
    goes too, with the blank lines before it."""
    groups: list[list[str]] = [[]]
    for line in text.splitlines(keepends=True):
        if line.startswith("["):
            groups.append([])
        groups[-1].append(line)
    out: list[str] = []
    for lines in groups:
        kept = [line for line in lines if not _window_line(line)]
        if lines and lines[0].startswith("[") and len(kept) < len(lines) and not any(l.strip() for l in kept[1:]):
            while out and not out[-1].strip():
                out.pop()
            continue
        out.extend(kept)
    return "".join(out)


def carry_window_state(incoming: str, local: str) -> str:
    """``incoming`` settings with this device's own window sizes and states put back, group by group."""
    kept: dict[str, list[str]] = {}
    group = ""
    for line in local.splitlines(keepends=True):
        if line.startswith("["):
            group = line.strip()
        elif _window_line(line):
            kept.setdefault(group, []).append(line if line.endswith("\n") else line + "\n")
    if not kept:
        return incoming
    out: list[str] = []
    group, seen = "", set()

    def flush() -> None:
        if group in kept and group not in seen:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.extend(kept[group])
            seen.add(group)
    for line in incoming.splitlines(keepends=True):
        if line.startswith("["):
            flush()
            group = line.strip()
        out.append(line)
    flush()
    for missing, lines in kept.items():
        if missing not in seen and missing:
            out.append(missing + "\n")
            out.extend(lines)
    return "".join(out)


def safe_relative(rel: object) -> bool:
    """A manifest path: relative, normalised, no '..', no empty or '.' parts, no NUL."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\0" in rel:
        return False
    return all(part not in {"", ".", ".."} for part in rel.split("/"))


def safe_link(rel: str, target: object) -> bool:
    """A symlink target: relative, no '..' at all, no NUL. A chain of links can then never leave the folder."""
    if not isinstance(target, str) or not target or target.startswith("/") or "\0" in target:
        return False
    return all(part != ".." for part in target.split("/"))


def flatpak_name(app: str) -> str:
    """The app's name as its exported .desktop file gives it ("Depot"), else its ID."""
    try:
        import gi
        try:
            gi.require_version("GioUnix", "2.0")
            from gi.repository import GioUnix as desktop
        except (ImportError, ValueError):     # GLib before 2.86
            from gi.repository import Gio as desktop
        info = desktop.DesktopAppInfo.new(f"{app}.desktop")
        return (info.get_name() if info else "") or app
    except Exception:  # noqa: BLE001 - no GIO or no desktop file: the ID
        return app
