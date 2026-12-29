# SPDX-License-Identifier: Apache-2.0
"""GRUB's hidden menu for the release just staged, and its kernel paths where
/boot is a folder of the root file system.

bootupd writes /boot/grub2/grub.cfg only when it installs a bootloader, so a
release that changes the bootupd pieces it ships (luma-boot-theme's
``09_luma_hidden_menu.cfg``) never reaches a computer that updates. The
release carries its own helper for that, ``luma-boot-hidden-menu``, which a
boot unit runs from the booted release; running the staged release's helper
right after staging means the very next start already uses the new menu
setting. The helper touches only its own piece of a bootupd-generated
grub.cfg and leaves an administrator's menu timing alone.

It runs as a transient unit in a private mount namespace (``MountFlags=slave``),
the way bootupd's own ``bootloader-update.service`` does, so it can remount a
read-only /boot without changing the host's mounts. A failure never stops an update:
the boot unit retries at every start.

Its output goes to the journal, not through ``systemd-run --pipe``: SELinux
does not let the message bus take a pipe from this agent, so with ``--pipe``
the unit never started.

Where /boot is a folder of the root file system, OSTree writes boot entries
GRUB can follow only with ``sysroot.bootprefix`` set. Each boot sets it
(``luma-boot-hidden-menu.service``). ``unprepared`` tells when it is still
missing: a deployment finalized then starts nothing, not even the release
before it, so the engine stages none.
"""

from __future__ import annotations

import configparser
from pathlib import Path
import re
import subprocess

__all__ = ("HELPER", "PIECE", "command", "prepare", "refresh", "unprepared")

HELPER = Path("usr/libexec/luma-boot-hidden-menu")
PIECE = Path("usr/lib/bootupd/grub2-static/configs.d/09_luma_hidden_menu.cfg")
TIMEOUT_SECONDS = 60
UNIT = "luma-boot-hidden-menu.service"
IDENTIFIER = "luma-boot-hidden-menu"
STARTED_FROM_FOLDER = re.compile(r"(?:^|\s)BOOT_IMAGE=(?:\([^)\s]+\))?/boot/ostree/")


def command(root: Path) -> list[str] | None:
    """The command that brings grub.cfg up to date from the release at ``root``,
    or None when that release carries no hidden-menu helper."""
    helper, piece = Path(root) / HELPER, Path(root) / PIECE
    if not helper.is_file() or not piece.is_file():
        return None
    return ["systemd-run", "--wait", "--quiet", "--collect",
            "--description=Luma: GRUB hidden menu for the staged release",
            "-p", f"SyslogIdentifier={IDENTIFIER}", "-p", "MountFlags=slave", "-p", "PrivateNetwork=yes",
            "-p", "ProtectHome=yes",
            "/usr/bin/python3", "-sP", str(helper), "--remount", "--source", str(piece)]


def refresh(root: Path, run=subprocess.run) -> str | None:
    """Run the staged release's helper. Returns what to log, None when the
    release has no helper; raises RuntimeError when the helper failed."""
    argv = command(root)
    if argv is None:
        return None
    _run(argv, run)
    return f"brought up to date by that release ({IDENTIFIER} in the journal)"


def prepare(run=subprocess.run) -> None:
    """Run the booted release's helper again. Raises RuntimeError when it failed."""
    _run(["systemctl", "start", UNIT], run)


def _run(argv: list[str], run) -> None:
    try:
        result = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                     check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"luma-boot-hidden-menu could not run: {error}") from None
    if result.returncode != 0:
        output = " ".join(line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip())
        raise RuntimeError(f"luma-boot-hidden-menu exited {result.returncode}: "
                           f"{output or f'see {IDENTIFIER} in the journal'}")


def unprepared(boot: Path = Path("/boot"), sysroot: Path = Path("/sysroot"),
               cmdline: Path = Path("/proc/cmdline")) -> bool:
    """Whether GRUB could not follow the boot entries OSTree would write now.
    The conditions are luma-boot-hidden-menu's own."""
    config = sysroot / "ostree/repo/config"
    if not ((boot / "grub2/grub.cfg").is_file() and (boot / "loader/entries").is_dir() and config.is_file()):
        return False  # not started by GRUB from OSTree's entries
    if boot.stat().st_dev != sysroot.stat().st_dev:
        return False  # a /boot of its own
    if not STARTED_FROM_FOLDER.search(cmdline.read_text(encoding="utf-8", errors="replace")):
        return False  # a phone, or another boot loader: these paths start nothing there
    settings = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        settings.read_string(config.read_text(encoding="utf-8"))
    except configparser.Error:
        return True
    return settings.get("sysroot", "bootprefix", fallback="").strip() != "true"
