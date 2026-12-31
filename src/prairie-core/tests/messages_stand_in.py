# SPDX-License-Identifier: Apache-2.0
"""The real Messages window over invented accounts, for the messages_*_runtime tests that import it.

The agent's own mailbox answers the window; only the connection is replaced, by one that takes COST seconds for each
request. Every request is kept in `requests` as (on the main thread, method, operation).
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import gi
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from gi.repository import Gio, GLib

COST = float(os.environ.get('COST', '0.02'))
ROOT = Path(tempfile.mkdtemp(prefix='messages-stand-in-'))
os.environ.update(HOME=str(ROOT), XDG_DATA_HOME=str(ROOT / 'data'), XDG_CONFIG_HOME=str(ROOT / 'config'),
                  XDG_CACHE_HOME=str(ROOT / 'cache'), XDG_STATE_HOME=str(ROOT / 'state'))

from prairie_apps.messages_accounts import Account, AccountProvider, AccountStore  # noqa: E402
from prairie_apps.messages_agent import AgentClient  # noqa: E402
from prairie_apps.messages_app_rpc import BUSY, ApplicationMailbox, payload  # noqa: E402
from prairie_apps.messages_backend import MessagingCapability  # noqa: E402
from prairie_apps.messages_mms import MmsCapability  # noqa: E402
from prairie_apps.messages import MessagesApplication, MessagesWindow  # noqa: E402

MAIN = threading.main_thread()
PHONE, OTHER = 'gmessages-' + 'b' * 16, 'signal-' + 'c' * 16
NETWORKS = {PHONE: 'gmessages', OTHER: 'signal'}
CAN = {'reaction_emoji': ['❤️', '😂', '👍', '🏳️‍🌈'], 'create_conversations': True}
WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='stand-in-agent')  # owns the stores, as the agent's does
requests, stores, reacted, delivered = [], {}, [], []
SLOTS, turned_away = threading.BoundedSemaphore(4), []


def store_path(identity): return ROOT / f'{NETWORKS[identity]}.db'


def on_worker(action, *args): return WORKER.submit(action, *args).result()


def in_store(action, identity=PHONE):
    """Runs action(store) where the stores live."""
    return on_worker(lambda: action(stores[identity]))


def deliver(store, uid, token):
    """A message leaves, if nobody took this request for it before; `delivered` counts them."""
    if store.claim_send(uid, token) is not None: delivered.append(store.message(uid).body)


def connect(identity=PHONE):
    """The account connects again: what its provider sends by itself then."""
    provider = SimpleNamespace(_fetch_conversation=lambda _conversation: None, account=SimpleNamespace(network=NETWORKS[identity]))

    def flush(store):
        provider._db, provider._send = lambda: store, lambda uid, token: deliver(store, uid, token)
        AccountProvider._flush_queued(provider)
    in_store(flush, identity)


@contextmanager
def slot():
    """One of the four requests the agent takes at a time; it turns the fifth away."""
    if not SLOTS.acquire(blocking=False):
        turned_away.append(threading.current_thread() is MAIN)
        raise GLib.Error(f'GDBus.Error:{BUSY}: Messages is busy. Try again.')
    try: yield
    finally: SLOTS.release()


class Connection:
    """Hands over an attachment's file, as the agent does."""

    def call_with_unix_fd_list_sync(self, _name, _path, _interface, method, parameters, *_more):
        account, uid, _part = parameters.unpack()
        with slot():
            requests.append((threading.current_thread() is MAIN, method, ''))
            time.sleep(COST)

        def opened():
            store = stores[account]
            row = store._connection.execute('SELECT storage_key FROM message_attachments WHERE uid=?', (uid,)).fetchone()
            return os.open(store.path.parent / 'attachments' / row[0], os.O_RDONLY) if row else os.open(os.devnull, os.O_RDONLY)
        fd = on_worker(opened)
        fds = Gio.UnixFDList.new(); index = fds.append(fd); os.close(fd)
        return GLib.Variant('(h)', (index,)), fds


class StandInAgent(AgentClient):
    def __init__(self, mailbox):
        self.connection, self.mailbox = Connection(), mailbox
        self._listeners = {}
        self._reads, self._reads_lock, self._reads_generation, self._mailbox_generations = {}, threading.Lock(), 0, {}
        self._start_batches()
        self.on_vanished = self.on_store_changed = lambda: None
        self.on_mailbox_error = lambda _message: None

    def answer(self, method, values):
        if method == 'ApplicationAccounts':
            return payload([Account(identity, NETWORKS[identity], 'Me', '+15550100', 1, False) for identity in stores])
        if method == 'ApplicationInfo': return payload({'networks': list(NETWORKS.values()), 'luma_problem': ''})
        if method == 'ApplicationStore': return payload(self.mailbox.execute(*values))
        if method == 'ApplicationNative':
            return payload(MmsCapability() if values[0] == 'mms_inspect' else
                           MessagingCapability(False, '') if values[0] == 'inspect' else ())
        if method == 'Accounts':
            return json.dumps([{'id': identity, 'state': 'ready', 'network_state': 'connected', 'detail': '', 'capabilities': CAN}
                               for identity in stores])
        if method == 'Send':
            deliver(stores[values[0]], *values[1:])
            return json.dumps({'state': 'sent'})
        if method == 'React':
            reacted.append(values)
            stores[values[0]].set_own_reaction(values[1], values[2] or None, state='sent')
            return json.dumps({'state': 'sent'})
        return payload([])

    def _ask(self, method, parameters=None, timeout=10_000):
        values = parameters.unpack() if parameters is not None else ()
        with slot():
            requests.append((threading.current_thread() is MAIN, method, values[1] if method == 'ApplicationStore' else ''))
            time.sleep(COST)
            try: return (WORKER.submit(self.answer, method, values).result(),)
            except Exception as error: raise GLib.Error(f'The mailbox operation failed: {type(error).__name__}')

    def call_async(self, method, parameters=None): pass
    def close(self): pass


def settle(seconds=.3):
    """Runs the window; returns the longest it was held up."""
    longest, until = 0.0, time.monotonic() + seconds
    while time.monotonic() < until:
        start = time.monotonic()
        while GLib.MainContext.default().pending() and time.monotonic() < until: GLib.MainContext.default().iteration(False)
        longest = max(longest, time.monotonic() - start)
        time.sleep(0.002)
    return longest


def wait(what, ready, seconds=20):
    until = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < until, f'never happened: {what}'
        settle(.02)


def widgets(root, found=None):
    """Every widget below one, itself included."""
    found = [] if found is None else found
    found.append(root)
    child = root.get_first_child()
    while child is not None:
        widgets(child, found)
        child = child.get_next_sibling()
    return found


def named(root, name): return next((w for w in widgets(root) if w.get_name() == name), None)


def labels(root):
    from gi.repository import Gtk
    return [w.get_label() for w in widgets(root) if isinstance(w, Gtk.Label) and w.get_label()]


@contextmanager
def window(seed, *, accounts=(PHONE,), contacts=()):
    """seed({account: store}) fills the stores; gives the window's MessagesSurface once its list is there."""
    def make():
        for identity in accounts:
            stores[identity] = AccountStore(store_path(identity))
        seed(stores)
        agent = SimpleNamespace(services={identity: SimpleNamespace(store_path=store_path(identity)) for identity in accounts},
                                _native_store_path=lambda: ROOT / 'native.db')
        return ApplicationMailbox(agent)
    client = StandInAgent(on_worker(make))
    with patch('prairie_apps.messages_app_client.sandboxed', return_value=True), \
         patch.object(MessagesWindow, '_connect_agent', side_effect=lambda _app: client), \
         patch('prairie_apps.messages.load_contacts', return_value=tuple(contacts)):
        app = MessagesApplication(); assert app.register(None)
        app.activate()
        view = app._window().surface
        view.client = client
        wait('the list and the first conversation', lambda: view._rows and view.current is not None)
        settle()
        try:
            yield view
        finally:
            app._window().close()
            settle(.1)
