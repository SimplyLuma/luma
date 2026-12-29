# SPDX-License-Identifier: GPL-3.0-only
"""The folder of reports that every start of the browser adds to its state."""
from pathlib import Path
import shutil

KEPT_SESSIONS = 5


def forget_old_sessions(root, *, keep):
    """Every start adds a folder of reports; the last few are enough."""
    sessions = []
    for path in Path(root).glob('native-window-*'):
        try:
            if path != keep and path.is_dir() and not path.is_symlink():
                sessions.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _when, path in sorted(sessions, reverse=True)[KEPT_SESSIONS - 1:]:
        shutil.rmtree(path, ignore_errors=True)
