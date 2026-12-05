"""App-format handlers: how a Mod teaches the installer a kind of app.

A Mod that runs apps of another platform (Android, Windows) ships one
drop-in in /usr/share/luma/app-format-handlers/<kind>.json:

    {"kind": "android", "name": "Android", "mod": "Android on Luma",
     "module": "luma_android.app_format", "desktop_prefix": "waydroid."}

The module implements the handler functions the installer calls (inspect,
install, adopt, remove, launch_args, desktop_id, removal_details). With no
drop-in the kind is inert: its files are recognized, nothing runs, and the
person is told which Mod opens them.

A built-in Mod that is turned off still lies in its available layer
(/usr/lib/luma/mods/available/sysext/<mod>/...). Its drop-in there names the
Mod for messages and marks the person's kept launchers as needing it.
"""
from __future__ import annotations

from dataclasses import dataclass
import importlib
import json
import os
from pathlib import Path
import re

from .errors import InstallerError

HANDLER_DIRS = (Path("/usr/share/luma/app-format-handlers"),)
#: Drop-ins of built-in Mods that are present but not merged into /usr.
AVAILABLE_GLOB = "/usr/lib/luma/mods/available/sysext/*/usr/share/luma/app-format-handlers"
KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")
MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
MOD_NAMES = {"android": "Android on Luma", "windows": "Windows on Luma"}


@dataclass(frozen=True)
class FormatHandler:
    kind: str
    name: str
    mod: str
    module_name: str
    desktop_prefix: str = ""

    def module(self):
        try:
            return importlib.import_module(self.module_name)
        except ImportError as error:
            raise InstallerError(f"{self.mod} is not installed completely. Reinstall it in Depot → Mods. "
                                 "This package has not been run or installed.") from error

    def owns_desktop_id(self, identity: str) -> bool:
        return bool(self.desktop_prefix and identity.startswith(self.desktop_prefix)
                    and identity.endswith(".desktop"))


def _directories():
    configured = os.environ.get("LUMA_APP_FORMAT_HANDLERS")
    return tuple(Path(item) for item in configured.split(":") if item) if configured else HANDLER_DIRS


def _available_directories():
    configured = os.environ.get("LUMA_APP_FORMAT_HANDLERS_AVAILABLE")
    if configured is not None:
        return tuple(Path(item) for item in configured.split(":") if item)
    return tuple(sorted(Path("/").glob(AVAILABLE_GLOB.lstrip("/"))))


def _load(path: Path) -> FormatHandler | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        handler = FormatHandler(str(data["kind"]), str(data["name"]), str(data.get("mod") or data["name"]),
                                str(data["module"]), str(data.get("desktop_prefix") or ""))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (not KIND.fullmatch(handler.kind) or path.stem != handler.kind
            or not MODULE.fullmatch(handler.module_name)
            or (handler.desktop_prefix and not re.fullmatch(r"[a-z][a-z0-9-]*\.", handler.desktop_prefix))):
        return None
    return handler


def _scan(directories) -> dict[str, FormatHandler]:
    found: dict[str, FormatHandler] = {}
    for directory in directories:
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            continue
        for path in paths:
            handler = _load(path)
            if handler is not None:
                found.setdefault(handler.kind, handler)
    return found


def handlers() -> dict[str, FormatHandler]:
    return _scan(_directories())


def inactive_handlers() -> dict[str, FormatHandler]:
    """Handlers of built-in Mods that are present on the system but turned off."""
    active = handlers()
    return {kind: handler for kind, handler in _scan(_available_directories()).items() if kind not in active}


def handler_for(kind: str | None) -> FormatHandler | None:
    return handlers().get(kind or "")


def require(kind: str) -> FormatHandler:
    handler = handler_for(kind)
    if handler is None:
        inactive = inactive_handlers().get(kind)
        mod = inactive.mod if inactive is not None else MOD_NAMES.get(kind)
        what = f"{mod} isn't installed. Get it in Depot → Mods." if mod else \
            "No installed Mod opens this kind of app. Find one in Depot → Mods."
        raise InstallerError(f"{what} This package has not been run or installed.")
    return handler


def owner_of_desktop_id(identity: str) -> FormatHandler | None:
    return next((handler for handler in handlers().values() if handler.owns_desktop_id(identity)), None)


def kept_launchers(applications: Path | None = None) -> list[tuple[FormatHandler, Path]]:
    """The person's launchers that belong to a turned-off built-in Mod.

    A Mod's launchers carry TryExec on its own program, so the desktop hides
    them while the Mod is off; they are listed here so Depot can show the apps
    as needing the Mod. Nothing is changed or deleted."""
    inactive = [handler for handler in inactive_handlers().values() if handler.desktop_prefix]
    if not inactive:
        return []
    if applications is None:
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local/share")
        applications = Path(data) / "applications"
    found = []
    for handler in inactive:
        try:
            paths = sorted(applications.glob(handler.desktop_prefix + "*.desktop"))
        except OSError:
            continue
        found.extend((handler, path) for path in paths if path.is_file() and not path.is_symlink())
    return found
