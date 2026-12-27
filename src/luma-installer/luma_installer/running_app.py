# SPDX-License-Identifier: Apache-2.0
"""Close an application before it is removed, the way a person closes it.

Removing the files of an open application leaves it running: a Flatpak from its
deleted deployment, a .deb or .rpm without its tree, until something it reads is
gone. So Valet asks it to close first and waits. The Shell passes the request on
(GetMonitorApplications and RequestMonitorQuit, as Monitor's Quit does): the
application's own quit action, or a close request to each of its windows. It can
offer to save, and it can stay open; then nothing is removed.

What stays without a window afterwards (an application that hides in the
background) gets SIGTERM, as at sign-out. Nothing is ever killed.
"""
from __future__ import annotations

import re
import subprocess
import time

from .desktop import LAUNCHER_PREFIX, safe_id
from .errors import InstallerError
from .progress import current, phase

#: How long an application has for closing. A question it asks about unsaved
#: work is the person's to answer; Uninstall is one click away afterwards.
PATIENCE = 30
#: How long an application without windows may take to end by itself.
SETTLE = 3
STEP = 0.25
#: Requests the Shell may turn down (the processes behind an application change).
TRIES = 3

#: UNSEEN: it runs, and no Shell here says whether it has a window or passes a request on.
OPEN, BACKGROUND, UNSEEN = 'open', 'background', 'unseen'


def desktop_id(record) -> str:
    if record.get('format') == 'flatpak':
        return f"{record.get('flatpak_id')}.desktop"
    return f"{LAUNCHER_PREFIX}{safe_id(str(record.get('application_id') or ''))}.desktop"


def closes_first(record) -> bool:
    """Whether removal takes the application away while it runs.

    A package of the system stays until the restart, snapd and Android close
    their own applications."""
    return record.get('format') in {'flatpak', 'deb', 'rpm', 'appimage', 'portable'} and not (
        record.get('external_layered') or 'system_receipt' in record)


def scopes(record, runner=subprocess.run) -> list[str]:
    """The application's systemd scopes: Flatpak and Valet's launchers start each instance in its own."""
    if record.get('format') == 'flatpak':
        prefix, name = 'app-flatpak-', str(record.get('flatpak_id') or '')
    else:  # closure_launcher.enter_scope
        prefix, name = 'app-luma-', ''.join(
            letter if letter.isalnum() else '_' for letter in str(record.get('application_id') or ''))
    if not name:
        return []
    try:
        listed = runner(['systemctl', '--user', 'list-units', '--type=scope', '--state=active', '--plain', '--no-legend',
                         '--full', prefix + '*'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in listed.splitlines():
        unit = line.split(' ', 1)[0]
        instance = re.fullmatch(re.escape(prefix) + r'(.+)-\d+\.scope', unit)
        if instance and re.sub(r'\\x([0-9a-f]{2})', lambda code: chr(int(code[1], 16)), instance[1]) == name:
            found.append(unit)
    return found


class Shell:
    """What the Shell knows and does; on another desktop, or an older Shell, nothing."""

    def call(self, method, arguments=None):
        import gi
        gi.require_version('Gio', '2.0')
        from gi.repository import Gio, GLib
        try:
            # The Shell answers Valet by its bus name, so this is the application's own connection.
            return Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
                'org.gnome.Shell.Introspect', '/org/gnome/Shell/Introspect', 'org.gnome.Shell.Introspect',
                method, arguments and GLib.Variant(*arguments), None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None).unpack()[0]
        except GLib.Error:
            return None

    def pids(self, identity) -> list[int] | None:
        """The processes behind the application's windows; [] when it has none, None when unknown."""
        running = self.call('GetMonitorApplications')
        return None if running is None else list(running.get(identity, ()))

    def quit(self, identity, pids) -> bool:
        return bool(self.call('RequestMonitorQuit', ('(sau)', (identity, pids))))


def state(record, shell=None, units=scopes) -> str:
    """OPEN, BACKGROUND (it runs without a window), UNSEEN or '' for an application that is not running."""
    if not closes_first(record):
        return ''
    shown = (shell or Shell()).pids(desktop_id(record))
    if shown:
        return OPEN
    if not units(record):
        return ''
    return UNSEEN if shown is None else BACKGROUND


def notice(where, name) -> str:
    """The line under the question, before anything is removed."""
    return {OPEN: f'{name} is open and will close.',
            BACKGROUND: f'{name} is running in the background and will close.',
            UNSEEN: f'{name} is open. Close it first.'}.get(where, '')


def end(units, runner=subprocess.run) -> None:
    for unit in units:
        try:
            runner(['systemctl', '--user', 'kill', '--signal=SIGTERM', unit], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


def close(record, name, *, shell=None, units=scopes, end=end, clock=time.monotonic, sleep=time.sleep) -> None:
    """Return once the application has closed; InstallerError when it stays open."""
    shell = shell or Shell()
    where = state(record, shell, units)
    if not where:
        return
    transaction, title = current.get(), None
    if transaction is not None:
        title, transaction.title = transaction.title, f'Waiting for {name} to close…'
    try:
        start, alone, asked, ended = clock(), None, False, False
        refused, again = 0, 0.0
        while where:
            if where == UNSEEN:
                raise InstallerError(f'{name} is open, so it wasn’t uninstalled. Close it, then try again.')
            phase('Close the application', 0, cancellable=True)  # Cancel is noticed here
            now = clock()
            if where == OPEN and not asked and now >= again and refused < TRIES:
                pids = shell.pids(desktop_id(record))
                asked = shell.quit(desktop_id(record), pids or [])
                # Known to the Shell by its bus name only, and without a quit
                # action: there is no window to ask.
                refused, again = refused + (bool(pids) and not asked), now + 1
            if where == OPEN and refused < TRIES:
                alone = None
            else:
                alone = now if alone is None else alone
                if not ended and now - alone >= SETTLE:
                    end(units(record))
                    ended = True
            if now - start >= PATIENCE:
                raise InstallerError(f'{name} is still open, so it wasn’t uninstalled. Save your work and close it, then try again.'
                                     if where == OPEN else
                                     f'{name} is still running in the background, so it wasn’t uninstalled. Quit it, then try again.')
            sleep(STEP)
            where = state(record, shell, units)
    finally:
        if transaction is not None:
            transaction.title = title
