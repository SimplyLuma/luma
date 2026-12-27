# SPDX-License-Identifier: Apache-2.0
"""Close an application before it is removed, the way a person closes it.

Removing the files of an open application leaves it running: a Flatpak from its
deleted deployment, a .deb or .rpm without its tree, until something it reads is
gone. So Valet asks it to close first and waits. The Shell passes the request on
(GetMonitorApplications and RequestMonitorQuit, as Monitor's Quit does): the
application's own quit action, or a close request to each of its windows. It can
offer to save, and it can stay open; then nothing is removed.

What stays without a window afterwards (an application that hides in the
background) gets SIGTERM, as at sign-out. Nothing is ever killed. When such an
application is busy (it asked the session to stay, says what it is doing, or
records) the question says so before anything is pressed.
"""
from __future__ import annotations

import json
from pathlib import Path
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

#: UNSEEN: it runs, and no Shell here says whether it has a window or passes a request on
#: (phosh, another desktop). The person is told; removal goes on as it did before there was a question.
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


#: SessionManager's flags for work that must not be cut off: signing out (1), sleeping (4).
HOLDS = 1 | 4
RECORDING, WORKING = 'recording', 'working'


class Session:
    """What applications tell the session about their work. A part that does not answer says nothing."""

    def __init__(self, runner=subprocess.run):
        self.runner = runner

    @staticmethod
    def _call(kind, name, path, interface, method, arguments=None):
        import gi
        gi.require_version('Gio', '2.0')
        from gi.repository import Gio, GLib
        try:
            return Gio.bus_get_sync(kind, None).call_sync(
                name, path, interface, method, arguments and GLib.Variant(*arguments), None,
                Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()
        except GLib.Error:
            return None

    def holds(self) -> list[tuple[str, str]]:
        """(application id, reason) of each request to stay signed in or awake; the Inhibit portal ends here too."""
        from gi.repository import Gio
        name = 'org.gnome.SessionManager'
        found = []
        for path in (self._call(Gio.BusType.SESSION, name, '/org/gnome/SessionManager', name, 'GetInhibitors') or [()])[0]:
            flags, app, reason = ((self._call(Gio.BusType.SESSION, name, path, name + '.Inhibitor', method) or [''])[0]
                                  for method in ('GetFlags', 'GetAppId', 'GetReason'))
            if isinstance(flags, int) and flags & HOLDS:
                found.append((app, reason))
        return found

    def system_holds(self) -> list[tuple[int, str]]:
        """(process, reason) of each block on sleep or shutdown taken from the system directly."""
        from gi.repository import Gio
        rows = (self._call(Gio.BusType.SYSTEM, 'org.freedesktop.login1', '/org/freedesktop/login1',
                           'org.freedesktop.login1.Manager', 'ListInhibitors') or [()])[0]
        return [(pid, why) for what, _who, why, mode, _uid, pid in rows
                if mode.startswith('block') and {'sleep', 'shutdown'} & set(what.split(':'))]

    def messages(self) -> list[tuple[str, str]]:
        """(application id, what it is doing) for the sandboxed applications without a window (Background portal)."""
        from gi.repository import Gio
        name = 'org.freedesktop.background.Monitor'
        rows = (self._call(Gio.BusType.SESSION, name, '/org/freedesktop/background/monitor', 'org.freedesktop.DBus.Properties',
                           'Get', ('(ss)', (name, 'BackgroundApps'))) or [()])[0]
        return [(str(row.get('app_id') or ''), str(row.get('message') or '')) for row in rows]

    def recorders(self) -> list[tuple[str, int]]:
        """(application id, process) of each stream that is recording the microphone, the camera or the screen."""
        try:
            objects = json.loads(self.runner(['pw-dump', '-N'], capture_output=True, text=True, timeout=3).stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
        info = {item.get('id'): item.get('info') or {} for item in objects if isinstance(item, dict)}
        found = []
        for node in info.values():
            props = node.get('props') or {}
            if (not str(props.get('media.class', '')).startswith('Stream/Input/') or node.get('state') != 'running'
                    or str(props.get('stream.monitor', '')).lower() == 'true'):  # a level meter
                continue
            client = (info.get(props.get('client.id')) or {}).get('props') or {}
            both = {**props, **client}
            pid = next((both[key] for key in ('application.process.id', 'pipewire.sec.pid') if str(both.get(key, '')).isdigit()), 0)
            found.append((str(both.get('pipewire.access.portal.app_id') or both.get('application.id') or ''), int(pid)))
        return found


def _in_units(pid, units) -> bool:
    try:
        path = Path(f'/proc/{pid}/cgroup').read_text()
    except (OSError, ValueError):
        return False
    return any(unit in path.strip().split('/') for unit in units)


def busy(record, session=None, units=scopes, inside=_in_units) -> str:
    """What a running application would leave unfinished: its own words, RECORDING, WORKING (it gives no words) or ''.

    Only what it told the session counts; Valet guesses nothing from its traffic."""
    session, running = session or Session(), units(record)
    names = {desktop_id(record).removesuffix('.desktop'), str(record.get('flatpak_id') or ''),
             str(record.get('application_id') or '')} - {''}
    if any(app in names or (pid and inside(pid, running)) for app, pid in session.recorders()):
        return RECORDING
    said = ([reason for app, reason in session.holds() if app.removesuffix('.desktop') in names]
            + [reason for pid, reason in session.system_holds() if inside(pid, running)]
            + [message for app, message in session.messages() if app in names and message.strip()])
    # The application's words, as one short line inside Valet's sentence.
    lines = [' '.join(re.sub(r'[\x00-\x1f\x7f“”"]', ' ', line).split()).rstrip('.… ') for line in said]
    line = next((line for line in lines if line), WORKING if said else '')
    return line if len(line) <= 60 else line[:59].rstrip() + '…'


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


def notice(where, name, doing='') -> str:
    """The line under the question, before anything is removed. ``doing`` is what ``busy`` found."""
    if where == UNSEEN:
        return f'{name} is running. Save your work and close it first.'
    if where and doing == RECORDING:
        return f'{name} is recording. Uninstalling stops the recording.'
    if where and doing == WORKING:
        return f'{name} is still busy. Uninstalling stops what it’s doing.'
    if where and doing:
        return f'{name} is still busy: “{doing}”. Uninstalling stops that.'
    return {OPEN: f'{name} is open and will close.',
            BACKGROUND: f'{name} is running in the background and will close.'}.get(where, '')


def question(record, name, *, shell=None, units=scopes, session=None) -> str:
    """``notice`` for the application as it is now: what Valet and Depot show before Uninstall is pressed."""
    where = state(record, shell, units)
    return notice(where, name, busy(record, session, units) if where in (OPEN, BACKGROUND) else '')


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
    if where in ('', UNSEEN):
        return
    transaction, title = current.get(), None
    if transaction is not None:
        title, transaction.title = transaction.title, f'Waiting for {name} to close…'
    try:
        start, alone, asked, ended = clock(), None, False, False
        refused, again = 0, 0.0
        while where:
            if where == UNSEEN:
                raise InstallerError(f'{name} is still open, so it wasn’t uninstalled. Close it, then try again.')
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
