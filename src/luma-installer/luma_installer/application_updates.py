# SPDX-License-Identifier: Apache-2.0
"""Which installed apps have an update, and may be uninstalled: for the Dock, the app drawer and Filer.

``org.projectluma.ApplicationUpdates1``, a second name of Depot's host service
(depot_host), because that process owns every update already. Nothing here looks
for updates or decides about them: ``List`` tells what Depot's last check found
(kept on disk, so asking after a restart costs no network), and ``Update`` puts
the update into Depot's own queue.

``List() -> a{sa{sv}}``     one row per desktop id that has something to say:
    ``state``      s  'available', 'held', 'queued', 'updating' or 'failed'; absent without an update
    ``progress``   d  0 to 1, while updating
    ``message``    s  why it failed, in one sentence
    ``depot``      s  Depot's own name for an app of its catalogue, with a ``state``
    ``removable``  b  Valet uninstalls it (absent: it is a part of Luma, or something else owns it)
``Update(s id, s token) -> s``  'started', 'queued', 'running', 'current' (nothing to update any
    more) or 'review': the update asks for more, so Depot opened to show that. It is never
    approved here. ``token`` is the activation token for Depot's window, or ''.
``Changed``  something in ``List`` changed. It carries nothing, so it tells nothing to who may not ask.

Who may ask: programs of the session (the Shell), Filer and Depot. Any other
sandbox is refused, and its bus proxy hides the name to begin with.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import uuid

from gi.repository import Gio, GLib

BUS = 'org.projectluma.ApplicationUpdates1'
OBJECT = '/org/projectluma/ApplicationUpdates1'
XML = f'''<node><interface name="{BUS}">
<method name="List"><arg type="a{{sa{{sv}}}}" name="applications" direction="out"/></method>
<method name="Update"><arg type="s" name="id" direction="in"/><arg type="s" name="token" direction="in"/>
<arg type="s" name="outcome" direction="out"/></method>
<signal name="Changed"/>
</interface></node>'''
#: The sandboxes that show applications.
CLIENTS = frozenset({'org.gnome.Nautilus', 'org.projectluma.Depot'})
IDENTITY = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,246}\.desktop\Z')
DEPOT = 'org.projectluma.Depot'
#: Progress is told at most this often, and only when the ring moves.
PROGRESS_MS, PROGRESS_STEP = 500, .02
MAX_MEMORY = 1 << 20


# ── what the last check found, kept between runs of the service ─────────

def memory_path(environment=None) -> Path:
    from .depot_autoupdate import state_path
    return state_path(environment).with_name('known-updates.json')


def recall(environment=None) -> dict:
    from luma_depot.host_wire import loads
    try:
        with memory_path(environment).open('rb') as stream:
            found = loads(stream.read(MAX_MEMORY).decode('utf-8'))
        return {name: row for name, row in found.items()
                if isinstance(row, dict) and {'app_id', 'ref', 'commit', 'installed_commit', 'changes'} <= row.keys()}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {}


def remember(found: dict, environment=None) -> None:
    from luma_depot.host_wire import dumps
    path = memory_path(environment)
    try:
        text = dumps(found)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.known')
        with os.fdopen(handle, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.replace(temporary, path)
    except (OSError, ValueError):
        pass  # asked again at the next check


def stands(row: dict) -> bool:
    """The update is still one: the build it was compared with is the one installed. Reads one link."""
    from .system_app_updates import INSTALLATION, installed_commit
    base = INSTALLATION
    if row.get('user'):
        base = Path(os.environ.get('FLATPAK_USER_DIR') or Path.home() / '.local/share/flatpak')
    try:
        return installed_commit(row['ref'], base) == row['installed_commit']
    except ValueError:
        return False


def pending(row: dict):
    from .depot_autoupdate import Pending, widens
    return Pending(row['app_id'], '', row.get('version', ''), widens(row['changes']), row['commit'], row['installed_commit'])


# ── who may ask ────────────────────────────────────────────────────────

def permitted(connection, sender) -> bool:
    """A program of this session outside every sandbox, or a signed app that shows applications."""
    def credential(method):
        return connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', method,
                                    GLib.Variant('(s)', (sender,)), GLib.VariantType.new('(u)'),
                                    Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
    if credential('GetConnectionUnixUser') != os.getuid():
        return False
    pid = credential('GetConnectionUnixProcessID')
    # A sandbox (Flatpak, snap, a capsule) has a mount namespace of its own.
    if (not Path(f'/proc/{pid}/root/.flatpak-info').exists()
            and os.readlink(f'/proc/{pid}/ns/mnt') == os.readlink('/proc/self/ns/mnt')):
        return True
    from .app_data_broker import authenticate
    return authenticate(connection, sender) in CLIENTS


class ApplicationUpdates:
    """The interface on the broker's connection. ``broker`` owns the queue and the updates themselves."""

    def __init__(self, broker):
        self.broker, self.installer = broker, broker.installer
        self.bus = None
        self.allowed = {}      # sender -> its watch
        self.failures = {}     # app id -> (commit, why)
        self.applications = None
        self.timer = 0
        self.told = None
        self.progress = {}     # app id -> the share last told
        self.monitor = Gio.AppInfoMonitor.get()
        self.monitor.connect('changed', self._applications_changed)
        self.installer.found_updates = self._found
        self.owner = Gio.bus_own_name(Gio.BusType.SESSION, BUS, Gio.BusNameOwnerFlags.NONE, self._acquired, None, None)

    def close(self):
        for watch in self.allowed.values():
            Gio.bus_unwatch_name(watch)
        Gio.bus_unown_name(self.owner)

    def _acquired(self, connection, *_):
        self.bus = connection
        connection.register_object(OBJECT, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], self._call, None, None)

    # ── calls ──

    def _allowed(self, connection, sender) -> bool:
        if sender in self.allowed:
            return True
        if not permitted(connection, sender):
            return False

        def gone(*_):
            Gio.bus_unwatch_name(self.allowed.pop(sender))
        self.allowed[sender] = Gio.bus_watch_name_on_connection(connection, sender, Gio.BusNameWatcherFlags.NONE, None, gone)
        return True

    def _call(self, connection, sender, _path, _interface, method, arguments, invocation):
        from luma_depot.providers import run_async
        try:
            if not self._allowed(connection, sender):
                raise PermissionError('This application may not ask about other applications.')
            self.broker.touch()
            if method == 'Update':
                invocation.return_value(GLib.Variant('(s)', (self.update(*arguments.unpack()),)))
                return
        except Exception as error:  # noqa: BLE001 - the caller gets the reason
            invocation.return_dbus_error(BUS + '.Refused', str(error)[:512])
            return
        run_async(self.rows, lambda result: invocation.return_value(GLib.Variant('(a{sa{sv}})', (result.value,)))
                  if result.ok else invocation.return_dbus_error(BUS + '.Failed', str(result.error)[:512]))

    # ── List ──

    def rows(self) -> dict:
        """Everything `List` answers, from this process, the memory and the launchers here. No network."""
        found = {}
        for app in self._applications():
            row = {}
            known = self.installer.known_updates().get(app['source'])
            state, progress, message = self.state(known) if known else ('', 0, '')
            if state:
                row['state'] = GLib.Variant('s', state)
                if known['app_id'].startswith('catalog:'):
                    row['depot'] = GLib.Variant('s', known['app_id'])
            if state == 'updating':
                row['progress'] = GLib.Variant('d', progress)
            if message:
                row['message'] = GLib.Variant('s', message)
            if app['removable']:
                row['removable'] = GLib.Variant('b', True)
            if row:
                found[app['id']] = row
        return found

    def _applications(self) -> tuple:
        found = self.applications
        if found is None:
            from luma_depot.native import installed_flatpak_refs, installed_source, inventory
            from . import layered_apps
            from .removal import is_essential
            refs, here = installed_flatpak_refs(), inventory()
            system = layered_apps.added(app.desktop_id for app in here if not app.can_review_removal)
            found = self.applications = tuple(
                {'id': app.desktop_id, 'source': installed_source(app, refs) or '',
                 'removable': bool((app.can_review_removal or app.desktop_id in system)
                                   and not is_essential(identity=app.desktop_id))}
                for app in here)
        return found

    def state(self, row) -> tuple[str, float, str]:
        """(state, progress, why it failed) of a known update."""
        job = self.broker.updating(row['app_id'])
        if job is not None:
            progress = job['progress'].fraction if job['progress'] is not None else 0.0
            return ('queued', 0.0, '') if job['queued'] else ('updating', min(1.0, max(0.0, progress)), '')
        if not stands(row):
            return '', 0.0, ''
        from . import depot_autoupdate
        from .depot_app_history import holds, load
        if depot_autoupdate.is_held(pending(row), depot_autoupdate.load()):
            return 'held', 0.0, ''
        commit, why = self.failures.get(row['app_id'], ('', ''))
        if why and commit == row['commit']:
            return 'failed', 0.0, why
        if row.get('blocked') or holds(load(), row['app_id'], row.get('version', ''), row['commit']):
            return '', 0.0, ''  # it waits for a Luma update, or the person took this very release back
        return 'available', 0.0, ''

    # ── Update ──

    def update(self, identity: str, token: str) -> str:
        if not IDENTITY.fullmatch(identity) or len(token) > 4096:
            raise ValueError('Invalid application identity.')
        app = next((app for app in self._applications() if app['id'] == identity), None)
        row = self.installer.known_updates().get(app['source']) if app and app['source'] else None
        state = self.state(row)[0] if row else ''
        if state in ('queued', 'updating'):
            return 'running'
        if state == 'held':
            self.review(token)
            return 'review'
        if not state:
            self.changed()
            return 'current'
        app_id = row['app_id']
        if self.broker.full():
            raise ValueError('Too many changes are waiting in Depot. Try again when some finish.')
        self.failures.pop(app_id, None)

        def run(done, progress, cancel):
            """What is newest now, compared anew on the host: the row in the menu may be hours old."""
            from luma_depot.providers import Result, run_async
            from . import depot_autoupdate

            def checked(result):
                latest = result.value
                if not result.ok or latest is None:
                    done(result)
                elif depot_autoupdate.is_held(pending(latest), depot_autoupdate.load()):
                    self.review(token)
                    done(Result(value='review'))
                else:
                    self.installer.update(app_id, progress, done, cancel, expected_commit=latest['commit'],
                                          expected_installed_commit=latest['installed_commit'])
            checked._deliver_cancelled = True
            run_async(lambda: self.installer.latest_update(app['source'], cancel), checked, cancel)

        def finished(result):
            if not result.ok:
                why = getattr(result.error, 'hint', '') or str(result.error)
                self.failures[app_id] = (row['commit'], why.replace(', or see details', ''))  # those are in Depot
        waits = self.broker.submit(('', uuid.uuid4().hex), 'Update', {'app_id': app_id}, run, finished)
        return 'queued' if waits else 'started'

    def review(self, token: str) -> None:
        """Depot on its Updates page, where the changes stand and only the person approves."""
        data = {'activation-token': GLib.Variant('s', token), 'desktop-startup-id': GLib.Variant('s', token)} if token else {}
        self.bus.call(DEPOT, '/' + DEPOT.replace('.', '/'), 'org.freedesktop.Application', 'ActivateAction',
                      GLib.Variant('(sava{sv})', ('show-view', [GLib.Variant('s', 'updates')], data)), None,
                      Gio.DBusCallFlags.NONE, 30000, None, None)

    # ── Changed ──

    def _applications_changed(self, *_):
        self.applications = None

    def _found(self, found):
        remember(found)
        GLib.idle_add(self._compare, tuple(sorted((name, row['commit'], row['installed_commit']) for name, row in found.items())))

    def _compare(self, now):
        before, self.told = self.told, now
        if before != now:
            self.changed()
        return GLib.SOURCE_REMOVE

    def job_changed(self, app_id: str, share: float | None) -> None:
        """A job of the queue started, moved on (``share``) or ended (None)."""
        if share is not None and abs(share - self.progress.get(app_id, -1.0)) < PROGRESS_STEP:
            return
        if share is None:
            self.progress.pop(app_id, None)
            self.applications = None
        else:
            self.progress[app_id] = share
        self.changed(PROGRESS_MS if share else 0)

    def changed(self, wait: int = 0) -> None:
        if self.timer and wait:
            return
        if self.timer:
            GLib.source_remove(self.timer)

        def tell():
            self.timer = 0
            if self.bus is not None:
                try:
                    self.bus.emit_signal(None, OBJECT, BUS, 'Changed', None)
                except GLib.Error:
                    pass
            return GLib.SOURCE_REMOVE
        self.timer = GLib.timeout_add(wait, tell) if wait else GLib.idle_add(tell)
