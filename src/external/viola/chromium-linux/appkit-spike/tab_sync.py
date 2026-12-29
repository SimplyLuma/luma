# SPDX-License-Identifier: GPL-3.0-only
"""Live tab sync between the person's own devices through Luma Connect.

The engine's organization (engine patch 0013: sync:export, sync:apply and the
render state's organizationRevision) is folded into a state CRDT
(tab_sync_model.py). What changed travels at once as a sealed frame on the
live channel of luma-coeditd (org.projectluma.Coedit1, room "tabs"), and
a durable copy is committed to the account a few seconds after the last
change, so a device that was off or offline catches up when it opens Viola
and its own offline edits merge in. The CRDT makes every path safe to repeat
or reorder: frames, durable copies, restarts.

Nothing to set up: it runs whenever this device is signed in to Luma Connect
and has joined Sync, and is silent otherwise. Private windows have no
organization in the engine, so their tabs never reach it.
"""
import json
import os
import secrets
import time
import zlib
from pathlib import Path

from gi.repository import Gio, GLib

from tab_sync_model import Model, extract

BUS = 'org.projectluma.Coedit1'
PATH = '/org/projectluma/Coedit1'
INTERFACE = 'org.projectluma.Coedit1'
DOCUMENT = 'tabs'
EXPORT_DELAY_MS = 60           # coalesces a burst of render states into one export
SETTLE_MS = 400                # after an apply: the engine finishes closing pages and loading titles first
COMMIT_QUIET_S = 5             # durable copy after this much quiet
COMMIT_MAX_S = 30              # and at least this often while changes keep coming
FRAME_BYTES = 30 * 1024        # under luma-coeditd's 48 KiB sealed frame
RETRY_S = (5, 30, 120, 600)    # joining again after the channel was unavailable
TELL_S = 6                     # a browser that starts has all its windows then: the question belongs on the one in front
STATE_FILE = 'luma-tab-sync-v1.json'


def pack(value):
    return zlib.compress(json.dumps(value, separators=(',', ':'), sort_keys=True).encode(), 6)


def unpack(data):
    inflater = zlib.decompressobj()
    text = inflater.decompress(bytes(data), 8 * 1024 * 1024)
    if inflater.unconsumed_tail:
        raise ValueError('frame too large')
    return json.loads(text)


TRACE = os.environ.get('VIOLA_TAB_SYNC_TRACE') == '1'
# A test document instead of the person's "tabs" (probes only; never the default).
if os.environ.get('VIOLA_TAB_SYNC_DOCUMENT', '').startswith('tabs-probe-'):
    DOCUMENT = os.environ['VIOLA_TAB_SYNC_DOCUMENT']


def log(message):
    print('VIOLA_TAB_SYNC ' + message, flush=True)


def trace(event, **fields):
    if TRACE:
        log(f'{event} t={time.time() * 1000:.0f} ' + ' '.join(f'{k}={v}' for k, v in fields.items()))


class TabSync:
    def __init__(self, profile, windows, bus=None):
        self.windows = windows
        name = STATE_FILE if DOCUMENT == 'tabs' else STATE_FILE.replace('.json', f'-{DOCUMENT}.json')
        self.path = Path(profile) / 'Default' / 'Viola' / name
        saved = self._load()
        self.model = Model(saved.get('device') or secrets.token_hex(6), state=saved.get('state'),
                           shadow=saved.get('shadow'))
        # The account these tabs are synced with, by its name for the tabs' room: the same on all its devices, another
        # account's is another one. While another account is signed in nothing of them goes to it and nothing of its
        # own comes here; edits are kept for the first account.
        self.account = saved.get('account') if isinstance(saved.get('account'), str) else ''
        self.held = False
        self.other = None         # (the other account's room, this sign-in's device) while held
        self.told = saved.get('told') or ''     # the sign-in the person was told about
        self.dialog = None
        self.durable_dirty = bool(saved.get('durable_dirty', True))
        self.unsent = set()
        # Entries changed here since the last durable copy (all of them when that is unknown).
        self.uncommitted = set(saved.get('uncommitted') and map(tuple, saved['uncommitted']) or ())
        if self.durable_dirty and not self.uncommitted:
            self.uncommitted = {(kind, key) for kind in ('t', 's', 'p') for key in self.model.state[kind]}
        self.seen_revision = None
        self.export_source = 0
        self.settle_until = 0.0
        self.cycle_running = False
        self.cycle_again = False
        self.save_source = 0
        self.commit_source = 0
        self.first_change = 0.0
        self.committing = False
        self.bus = bus
        self.joined = False
        self.joining = False
        self.channel = 'offline'
        self.retry_source = 0
        self.attempt = 0
        self.subscriptions = []
        self.available = None     # None until the engine says whether it has the bridge
        self.stats = {'exports': 0, 'applies': 0, 'sent': 0, 'received': 0, 'commits': 0}

    # ------------------------------------------------------------ persistence
    def _load(self):
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) and data.get('v') == 1 else {}
        except (OSError, ValueError):
            return {}

    def _save_soon(self):
        if not self.save_source:
            self.save_source = GLib.timeout_add(1000, self._save)

    def _save(self):
        self.save_source = 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.tmp')
            with open(temporary, 'w') as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump({'v': 1, 'account': self.account, 'told': self.told, 'device': self.model.device, 'state': self.model.state,
                           'shadow': self.model.shadow, 'durable_dirty': self.durable_dirty,
                           'uncommitted': sorted(self.uncommitted)}, stream,
                          separators=(',', ':'))
            temporary.replace(self.path)
        except OSError as error:
            log(f'state not saved: {error}')
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------ the engine
    def _bridge(self):
        """A connected window of the person's profile (never private, Mini or developer tools)."""
        for context in tuple(self.windows.contexts.values()):
            services = context.get('services')
            description = context.get('description') or {}
            if (context.get('closed') or services is None or not services.state
                    or services.state.get('incognito') or 'sidebar' not in services.sessions
                    or description.get('presentation') in ('mini', 'devtools')):
                continue
            return context
        return None

    def observe(self, state):
        """Any window published a render state (engine thread); export when the organization moved."""
        if not isinstance(state, dict) or state.get('incognito'):
            return
        revision = state.get('organizationRevision')
        if revision is None:
            if self.available is None:
                self.available = False
                log('this engine has no organization bridge; tab sync is off')
            return
        if self.available is not True:
            self.available = True
        if revision != self.seen_revision:
            GLib.idle_add(self._schedule)

    def _schedule(self):
        if not self.export_source:
            settle = max(0, int((self.settle_until - time.monotonic()) * 1000))
            self.export_source = GLib.timeout_add(max(EXPORT_DELAY_MS, settle), self._cycle)
        return GLib.SOURCE_REMOVE

    def _cycle(self):
        """Export, record local edits, send them, then apply the merged organization if it differs."""
        self.export_source = 0
        if self.cycle_running:
            self.cycle_again = True
            return GLib.SOURCE_REMOVE
        context = self._bridge()
        if context is None or self.available is False:
            return GLib.SOURCE_REMOVE
        self.cycle_running = True
        services = context['services']

        def work():
            try:
                return services.evaluate('sidebar', "vela.invoke('sync:export')"), None
            except Exception as error:      # never let tab sync stop the browser
                return None, error

        def done(result):
            exported, error = result
            if error is not None or not isinstance(exported, dict) or not isinstance(exported.get('organization'), dict):
                self._cycle_done(retry=True, reason=str(error or 'export not ready'))
                return
            self.stats['exports'] += 1
            organization, revision = exported['organization'], exported.get('revision')
            self.seen_revision = revision
            changed = self.model.local_update(organization)
            if changed:
                self._local_changes(changed)
            projected = self.model.project(organization)
            if _synced(extract(projected)) == _synced(extract(organization)):
                self.model.applied(organization)
                self._save_soon()
                self._cycle_done()
                return
            self._apply(context, projected, revision)
        context['window'].submit(work, done)
        return GLib.SOURCE_REMOVE

    def _apply(self, context, projected, revision):
        services = context['services']

        def work():
            try:
                payload = json.dumps({'organization': projected, 'baseRevision': revision})
                return services.evaluate('sidebar', "vela.invoke('sync:apply', " + payload + ")"), None
            except Exception as error:
                return None, error

        def done(result):
            answer, error = result
            if error is not None or not isinstance(answer, dict):
                self._cycle_done(retry=True, reason=str(error or 'apply refused'))
                return
            if answer.get('stale'):
                self._cycle_done(again=True)        # a local edit arrived in between: export again
                return
            if answer.get('applied'):
                self.stats['applies'] += 1
                trace('applied', tabs=len(extract(projected)['t']))
                self.model.applied(projected)
                self.seen_revision = answer.get('revision')
                # A closed page can linger a moment (unload) and get a new identity; read the engine again once
                # it has settled, so that transient never travels.
                self.settle_until = time.monotonic() + SETTLE_MS / 1000
                self._save_soon()
                self._cycle_done()
                return
            self._cycle_done(retry=True, reason='apply not accepted')
        context['window'].submit(work, done)

    def _cycle_done(self, again=False, retry=False, reason=''):
        self.cycle_running = False
        if retry:
            log(f'cycle deferred: {reason[:200]}')
            GLib.timeout_add(2000, self._schedule)
        if again or self.cycle_again:
            self.cycle_again = False
            self._schedule()

    # ------------------------------------------------------------ changes out
    def _local_changes(self, changed):
        trace('local', entries=len(changed), first=','.join(f'{k}:{v[:8]}' for k, v in sorted(changed)[:4]))
        self.unsent |= changed
        self.uncommitted |= changed
        self.durable_dirty = True
        self._save_soon()
        self._send()
        self._commit_soon()

    def _send(self):
        if not (self.joined and self.channel == 'available' and self.unsent):
            return
        entries = sorted(self.unsent)
        self.unsent = set()
        chunk, size = [], 0
        for entry in entries:
            piece = len(json.dumps(self.model.delta([entry])))
            if chunk and size + piece > FRAME_BYTES * 3:      # JSON compresses well; the frame check is below
                self._send_frame(chunk)
                chunk, size = [], 0
            chunk.append(entry)
            size += piece
        if chunk:
            self._send_frame(chunk)

    def _send_frame(self, entries):
        data = pack(self.model.delta(entries))
        if len(data) > FRAME_BYTES:
            if len(entries) == 1:
                return          # one entry this large can't go live; the durable copy carries it
            middle = len(entries) // 2
            self._send_frame(entries[:middle])
            self._send_frame(entries[middle:])
            return
        self._call('Send', GLib.Variant('(say)', (DOCUMENT, data)), None,
                   failed=lambda: self.unsent.update(entries))
        self.stats['sent'] += 1

    def _commit_soon(self):
        now = time.monotonic()
        if not self.first_change:
            self.first_change = now
        if self.commit_source:
            GLib.source_remove(self.commit_source)
        wait = max(0.0, min(COMMIT_QUIET_S, self.first_change + COMMIT_MAX_S - now))
        self.commit_source = GLib.timeout_add(int(wait * 1000), self._commit)

    def _commit(self):
        self.commit_source = 0
        if not self.joined or self.committing or not self.durable_dirty:
            return GLib.SOURCE_REMOVE
        self.committing = True
        self.first_change = 0.0
        self.model.gc()
        snapshot = self.model.snapshot()
        covered = set(self.uncommitted)
        self.durable_dirty = False

        def answered(answer):
            self.committing = False
            if answer is None:
                self.durable_dirty = True
                return
            self.stats['commits'] += 1
            if answer.get('saved'):
                self.uncommitted -= covered
            elif answer.get('state'):
                self._merge_remote(_b64(answer['state']))
                self.durable_dirty = True
                self._commit_soon()
            else:
                log(f'durable copy not written: {str(answer.get("error"))[:200]}')
                self.durable_dirty = True
                wait = min(600, max(5, int(answer.get('retry_after') or 30)))
                self.commit_source = GLib.timeout_add_seconds(wait, self._commit)
            self._save_soon()
        self._call('Commit', GLib.Variant('(say)', (DOCUMENT, pack(snapshot))), answered,
                   failed=lambda: (setattr(self, 'committing', False), setattr(self, 'durable_dirty', True)))
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------ changes in
    def _merge_remote(self, data):
        try:
            remote = unpack(data)
        except (ValueError, zlib.error, TypeError):
            return
        changed = self.model.merge(remote)
        if changed:
            trace('received', entries=len(changed))
            self.stats['received'] += 1
            self._save_soon()
            self._schedule()

    def _message(self, _connection, _sender, _path, _interface, signal, parameters):
        if signal != 'Channel' and not self.joined:
            return              # of a room this browser isn't in: another account's
        if signal == 'Message':
            document, data, _device = parameters.unpack()
            if document == DOCUMENT:
                self._merge_remote(bytes(data))
        elif signal == 'Peers':
            document, _peers = parameters.unpack()
            if document == DOCUMENT and self.uncommitted:
                # A device just opened Viola and read the durable copy; what isn't in it yet goes live now.
                self.unsent |= self.uncommitted
                self._send()
        elif signal == 'Channel':
            try:
                self.channel = json.loads(parameters.unpack()[0]).get('state', 'offline')
            except ValueError:
                self.channel = 'offline'
            if self.channel == 'available':
                self._send()
                if self.durable_dirty:
                    self._commit_soon()

    # ------------------------------------------------------------ luma-coeditd
    def start(self):
        if self.bus is None:
            try:
                self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error as error:
                log(f'no session bus: {error.message}')
                return
        for signal in ('Message', 'Peers', 'Channel'):
            self.subscriptions.append(self.bus.signal_subscribe(
                BUS, INTERFACE, signal, PATH, None, Gio.DBusSignalFlags.NONE, self._message))
        self._join()
        self._schedule()

    def _join(self):
        self.retry_source = 0
        if self.joined or self.joining:
            return GLib.SOURCE_REMOVE
        self.joining = True

        def answered(answer):
            self.joining = False
            if answer is None:
                self._retry()
                return
            if self._others(answer):
                self._call('Leave', GLib.Variant('(s)', (DOCUMENT,)), None)
                self._retry()
                return
            self.joined, self.attempt = True, 0
            self.channel = answer.get('channel', 'offline')
            if answer.get('state'):
                self._merge_remote(_b64(answer['state']))
            log(f'joined; channel {self.channel}, {len(answer.get("peers") or [])} peers')
            self.unsent |= self.uncommitted
            self._send()
            if self.durable_dirty:
                self._commit_soon()
        self._call('Join', GLib.Variant('(s)', (DOCUMENT,)), answered, failed=lambda: (
            setattr(self, 'joining', False), self._retry()))
        return GLib.SOURCE_REMOVE

    def _others(self, answer):
        """The signed-in account isn't the one these tabs belong to, or that can't be told yet."""
        room = answer.get('room')
        if not isinstance(room, str) or not room:
            return False
        if self.account:
            other = room != self.account
        else:
            # A state from before accounts were kept: what it already gave its account is in that account's copy.
            given = {key for key in self.model.state['t'] if ('t', key) not in self.uncommitted}
            if given and answer.get('fetched') is False:
                return True
            try:
                there = unpack(_b64(answer['state']))['t'] if answer.get('state') else {}
            except (ValueError, KeyError, TypeError, zlib.error):
                there = {}
            other = bool(given) and not given & set(there)
        if other:
            if not self.held:
                log('another Luma account is signed in; these tabs stay with the one they were synced with')
            self.held, self.attempt = True, len(RETRY_S)
            self.other = (room, str(answer.get('device') or room))
            GLib.timeout_add_seconds(TELL_S, self._tell)
            return True
        self.held, self.other = False, None
        if self.dialog is not None:
            self.dialog.close()
        if not self.account:
            self.account = room
            self._save_soon()
        return False

    def _tell(self):
        """Say once for each sign-in that tabs don't sync, and let the person give them to this account."""
        if not self.held or self.dialog is not None or self.told == self.other[1]:
            return GLib.SOURCE_REMOVE
        window = self.windows.active_window() if self.windows is not None else None
        if window is None:
            return GLib.SOURCE_REMOVE       # at the next look at the account
        from gi.repository import Adw
        room, device = self.other
        dialog = self.dialog = Adw.AlertDialog(
            heading='Tab Sync Is Paused',
            body='The tabs in this browser were synced with another Luma account. They stay here, and the account '
                 'signed in now does not get them.\n\nIf you sync with this account instead, your open tabs '
                 'are added to it.')
        dialog.add_response('keep', 'Keep Paused')
        dialog.add_response('take', 'Sync with This Account')
        dialog.set_default_response('keep')
        dialog.set_close_response('keep')

        def responded(_dialog, response):
            self.dialog = None
            if not self.held:
                return          # the first account is back
            self.told = device
            if response == 'take':
                self._take(room)
            self._save()
        dialog.connect('response', responded)
        dialog.present(window)
        return GLib.SOURCE_REMOVE

    def _take(self, room):
        """Begin again with the signed-in account, as a browser that never synced: open tabs are added to its own.
        The first account's copy stays as it was."""
        log('tabs sync with the account signed in now')
        self.model = Model(secrets.token_hex(6))
        self.unsent, self.uncommitted, self.durable_dirty = set(), set(), True
        self.account, self.held, self.other, self.attempt = room, False, None, 0
        if self.retry_source:
            GLib.source_remove(self.retry_source)
        self._join()
        self._schedule()

    def _retry(self):
        wait = RETRY_S[min(self.attempt, len(RETRY_S) - 1)]
        self.attempt += 1
        if not self.retry_source:
            self.retry_source = GLib.timeout_add_seconds(wait, self._join)

    def _call(self, method, parameters, answered, failed=None):
        def finish(bus, result):
            try:
                value = bus.call_finish(result)
            except GLib.Error as error:
                if method in ('Join', 'Commit'):
                    log(f'{method}: {error.message[:200]}')
                if method != 'Leave' and 'not joined' in error.message.lower():
                    self.joined = False
                    self._retry()
                if failed:
                    failed()
                return
            if answered:
                text = value.unpack()[0] if value is not None and value.n_children() else '{}'
                try:
                    answered(json.loads(text))
                except ValueError:
                    answered(None)
        if self.bus is None:
            if failed:
                failed()
            return
        self.bus.call(BUS, PATH, INTERFACE, method, parameters, None, Gio.DBusCallFlags.NONE,
                      30000, None, finish)

    def close(self):
        """The browser is quitting: write the durable copy if it's behind, then leave the room."""
        for source in (self.export_source, self.save_source, self.commit_source, self.retry_source):
            if source:
                GLib.source_remove(source)
        self._save()
        if self.bus is None or not self.joined:
            return
        try:
            if self.durable_dirty:
                self.model.gc()
                self.bus.call_sync(BUS, PATH, INTERFACE, 'Commit',
                                   GLib.Variant('(say)', (DOCUMENT, pack(self.model.snapshot()))),
                                   None, Gio.DBusCallFlags.NONE, 5000, None)
                self.durable_dirty = False
                self._save()
            self.bus.call_sync(BUS, PATH, INTERFACE, 'Leave', GLib.Variant('(s)', (DOCUMENT,)),
                               None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as error:
            log(f'leaving: {error.message[:200]}')
        for subscription in self.subscriptions:
            self.bus.signal_unsubscribe(subscription)


def _b64(text):
    import base64
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _synced(extracted):
    """What the account decides, of an extracted organization (ignores the engine's removal lists)."""
    return {kind: extracted[kind] for kind in ('t', 's', 'p', 'seq')}
