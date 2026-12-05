"""Dispatch optional compatibility reviews without executing package contents."""
from pathlib import Path
import subprocess

from .errors import InstallerError
from .format_handlers import require
from .model import kind_for_path

# Kinds that run inside another platform's runtime, provided by a Mod.
COMPATIBILITY_KINDS = frozenset({"android", "windows"})


def dispatch_compatibility(path: Path) -> bool:
    kind = kind_for_path(path)
    if kind not in COMPATIBILITY_KINDS:
        return False
    target = {"windows": "/usr/bin/luma-relay-installer"}.get(kind)
    if kind != "windows":
        target = getattr(require(kind).module(), "REVIEW_PROGRAM", None)
    if not target or not Path(target).is_file():
        raise InstallerError(f"The {kind.title()} compatibility service is not installed. "
                             "This package has not been run or installed.")
    try:
        subprocess.Popen([target, str(path)], start_new_session=True, close_fds=True)
    except OSError as error:
        raise InstallerError(f"The {kind.title()} compatibility service could not start: {error}. "
                             "This package has not been run or installed.") from error
    return True
