# SPDX-License-Identifier: Apache-2.0
"""Token-free sandbox transport through the actual host Connect service."""
import json
import threading
import time
from urllib.parse import urlsplit
from .connect_sync import ConnectError, DeviceIdentity, HubResponseError

BUS = 'org.projectluma.Connect1'
PATH = '/org/projectluma/Connect'


def call(method, values=(), *, quick=False):
    from gi.repository import Gio, GLib
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = connection.call_sync(BUS, PATH, BUS, method,
            GLib.Variant('(sss)', values) if values else None,
            GLib.VariantType.new('(s)'),
            Gio.DBusCallFlags.NO_AUTO_START if quick else Gio.DBusCallFlags.NONE, 1500 if quick else 20000, None)
        result = json.loads(reply.unpack()[0])
        if not isinstance(result, dict): raise ValueError('Invalid Connect response.')
        return result
    except (GLib.Error, ValueError):
        raise ConnectError('Connect collaboration is unavailable. Open Luma Connect and check your sign-in.') from None


class _MetadataCache:
    """Coalesce token-free display context; never cache operation authority.

    All BrokerHTTP operations still traverse the signed-caller broker and the
    Hub's current account/permission checks. Connect state and owner changes
    invalidate this short-lived metadata immediately.
    """
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.value = self.error = None
        self.until = 0.0

    def invalidate(self):
        with self.lock:
            self.value = self.error = None
            self.until = 0.0

    def get(self, fetch):
        with self.lock:
            now = self.clock()
            if now < self.until:
                if self.error is not None:
                    raise self.error
                return self.value
            try:
                value = fetch()
            except ConnectError as error:
                # Preserve the Hub's requested backoff; a failed refresh must
                # never retain the earlier identity as an authorized success.
                self.value = None
                self.error = error
                self.until = self.clock() + max(2.0, float(getattr(error, 'retry_after', 0) or 0))
                raise
            self.value, self.error = value, None
            self.until = self.clock() + 30.0
            return value


_metadata = _MetadataCache()
_invalidation_connection = None
_invalidation_subscriptions = []
_invalidation_lock = threading.Lock()
_invalidation_listeners = []


def add_invalidation_listener(callback):
    """Call back (on the main loop) whenever Connect's state or owner changes."""
    _invalidation_listeners.append(callback)


def remove_invalidation_listener(callback):
    try: _invalidation_listeners.remove(callback)
    except ValueError: pass


def _invalidated(*_args):
    _metadata.invalidate()
    _notice.forget()
    for callback in list(_invalidation_listeners):
        callback()


def _subscribe_invalidations():
    global _invalidation_connection
    from gi.repository import Gio
    with _invalidation_lock:
        if _invalidation_connection is not None:
            return
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        callback = _invalidated
        subscriptions = []
        try:
            subscriptions.append(connection.signal_subscribe(BUS, BUS,
                'StateChanged', PATH, None, Gio.DBusSignalFlags.NONE, callback))
            subscriptions.append(connection.signal_subscribe('org.freedesktop.DBus',
                'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus',
                BUS, Gio.DBusSignalFlags.NONE, callback))
        except Exception:
            for subscription in subscriptions:
                connection.signal_unsubscribe(subscription)
            raise
        _invalidation_subscriptions.extend(subscriptions)
        _invalidation_connection = connection


def _fresh_identity():
    value = call('GetCollaborationContext')
    if 'error' in value:
        error = value['error']
        if not isinstance(error, dict) or not isinstance(error.get('status'), int):
            raise ConnectError('Connect returned an invalid collaboration error.')
        raise HubResponseError(error['status'], 'Connect collaboration refused the request',
            error.get('detail', ''), error.get('retry_after') or 0, error.get('code', ''))
    if set(value) != {'device_id', 'hub', 'name', 'registered_at'}:
        raise ConnectError('Connect returned an invalid collaboration context.')
    return DeviceIdentity(str(value['device_id']), '', str(value['hub']), str(value['name']), str(value['registered_at']))


def identity():
    # If real lifecycle invalidation cannot be installed, use fresh metadata;
    # never silently retain a cache without its sign-out/owner-change hooks.
    try:
        _subscribe_invalidations()
    except Exception:
        _metadata.invalidate()
        return _fresh_identity()
    return _metadata.get(_fresh_identity)


def library_notice():
    """Why this app's library isn't syncing (connect_library.why_held, on the host), or "": also when the
    host doesn't run or is older and doesn't know the question. Waits for the host: an app's window uses
    ask_library_notice."""
    try:
        value = call('GetLibraryNotice', quick=True)
    except ConnectError:
        return ''
    return value['held'] if isinstance(value.get('held'), str) else ''


class _Notice:
    """The last answer of library_notice, for an app's main loop, which never waits for it. Used on that loop only,
    but for ``forget`` and the request itself."""
    def __init__(self):
        self.value, self.until, self.generation = None, 0.0, 0
        self.asking, self.waiting = False, []

    def forget(self):
        self.generation += 1
        self.value = None

    def ask(self, answer):
        if self.value is not None and time.monotonic() < self.until:
            answer(self.value)
            return
        if answer not in self.waiting:
            self.waiting.append(answer)
        if not self.asking:
            self._request()

    def _request(self):
        from gi.repository import GLib
        self.asking, generation = True, self.generation

        def fetch():
            value, kept = '', 0.0
            try:
                try:
                    _subscribe_invalidations()
                    kept = 30.0
                except Exception:
                    pass        # nothing would say that it changed: asked each time
                value = library_notice()
            finally:
                GLib.idle_add(self._arrived, generation, value, kept)
        threading.Thread(target=fetch, daemon=True, name='connect-library-notice').start()

    def _arrived(self, generation, value, kept):
        if generation != self.generation:
            self._request()     # signed in or out meanwhile
            return False
        self.asking, self.value, self.until = False, value, time.monotonic() + kept
        waiting, self.waiting = self.waiting, []
        for answer in waiting:
            answer(value)
        return False


_notice = _Notice()


def ask_library_notice(answer):
    """``answer(library_notice())``: at once when it is known, else from the main loop when the host has said."""
    _notice.ask(answer)


class BrokerHTTP:
    def request(self, method, url, payload):
        target = urlsplit(url)
        if target.query or target.fragment:
            raise ConnectError('Unsupported collaboration request.')
        result = call('CollaborationRequest', (method, target.path, json.dumps(payload, allow_nan=False)))
        if 'error' in result:
            error = result['error']
            raise HubResponseError(error['status'], 'Connect collaboration refused the request',
                                   error.get('detail', ''), error.get('retry_after'), error.get('code', ''))
        value = result.get('result')
        if not isinstance(value, dict): raise ConnectError('Connect returned an invalid response.')
        return value

    def get_json(self, url, *, token='', timeout=None): return self.request('GET', url, {})
    def post_json(self, url, payload, *, token=''): return self.request('POST', url, payload)
