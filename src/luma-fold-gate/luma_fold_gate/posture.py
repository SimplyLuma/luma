# SPDX-License-Identifier: Apache-2.0
"""The posture word: one line in /run/luma/posture, written by the gate."""
from __future__ import annotations

import os

POSTURE_PATH = "/run/luma/posture"
FOLDED, UNFOLDED = "folded", "unfolded"


def posture_word(folded: bool) -> str:
    return FOLDED if folded else UNFOLDED


def write_posture(folded: bool, path: str = POSTURE_PATH) -> None:
    """Replace the posture file atomically; readable by everyone (0644)."""
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o644)
    try:
        os.write(fd, (posture_word(folded) + "\n").encode())
        os.fchmod(fd, 0o644)  # the service runs with UMask=0077
    finally:
        os.close(fd)
    os.replace(tmp, path)


def clear_posture(path: str = POSTURE_PATH) -> None:
    """The posture is unknown: no file."""
    for name in (path, path + ".new"):
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
