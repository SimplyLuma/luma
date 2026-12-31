#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Opening a conversation, sending and an arriving message each cost the window at most one request.

The window is the real one, over an invented account of 50 conversations with 30 messages each. The agent's
mailbox answers them itself; only the connection is replaced, by one that takes COST per request, as the
agent's check of its caller does (60 ms on a laptop with an SD-class ARM processor, more on slower ones).

    COST=0.06 VERBOSE=1 messages_ask_together_runtime.py    the times, and each request made on the main thread
    MEASURE=1 ...                                           the times only: for a source tree without this change
    OLD_AGENT=1 ...                                         with an agent that doesn't know the batch request
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import gi
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from gi.repository import GLib

COST = float(os.environ.get('COST', '0.02'))
MEASURE, OLD_AGENT, VERBOSE = (bool(os.environ.get(name)) for name in ('MEASURE', 'OLD_AGENT', 'VERBOSE'))
ROOT = Path(tempfile.mkdtemp(prefix='messages-ask-together-'))
os.environ.update(HOME=str(ROOT), XDG_DATA_HOME=str(ROOT / 'data'), XDG_CONFIG_HOME=str(ROOT / 'config'),
                  XDG_CACHE_HOME=str(ROOT / 'cache'))

from prairie_apps.messages_accounts import Account, AccountStore  # noqa: E402
from prairie_apps.messages_agent import AgentClient  # noqa: E402
from prairie_apps.messages_app_rpc import ApplicationMailbox, payload  # noqa: E402
from prairie_apps.messages_backend import MessagingCapability  # noqa: E402
from prairie_apps.messages_mms import MmsCapability  # noqa: E402
from prairie_apps.messages import MessagesApplication, MessagesWindow  # noqa: E402

MAIN = threading.main_thread()
GOOGLE = 'gmessages-' + 'b' * 16
STORE = ROOT / 'messages.db'
WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='stand-in-agent')  # owns the stores, as the agent's does


def seed():
    store = AccountStore(STORE)
    for c in range(50):
        store.remember_conversation({'id': f'chat.{c}', 'kind': 'direct',
                                     'participants': [{'id': f'p{c}', 'name': f'Person {c}', 'phone': f'+1202555{c:04}'}]})
        store.set_display_name(f'chat.{c}', f'Person {c}')
        for m in range(30):
            incoming = bool(m % 2)
            store.add(f'chat.{c}', f'message {m}', direction='incoming' if incoming else 'outgoing',
                      state=('received' if m == 29 and c == 2 else 'read') if incoming else 'sent',
                      timestamp=1_700_000_000 - c * 4000 + m * 60)
    agent = SimpleNamespace(services={GOOGLE: SimpleNamespace(store_path=STORE)}, _native_store_path=lambda: ROOT / 'native.db')
    return store, ApplicationMailbox(agent)


store, mailbox = WORKER.submit(seed).result()
requests = []


def answer(method, values):
    if method == 'ApplicationAccounts': return payload([Account(GOOGLE, 'gmessages', 'Me', '+15550100', 1, False)])
    if method == 'ApplicationInfo': return payload({'networks': ['gmessages'], 'luma_problem': ''})
    if method == 'ApplicationStore':
        if values[1] == 'batch' and OLD_AGENT: raise ValueError('Unsupported mailbox operation')
        return payload(mailbox.execute(*values))
    if method == 'ApplicationNative':
        return payload(MmsCapability() if values[0] == 'mms_inspect' else
                       MessagingCapability(False, '') if values[0] == 'inspect' else ())
    if method == 'Accounts':
        return json.dumps([{'id': GOOGLE, 'state': 'ready', 'network_state': 'connected', 'detail': ''}])
    if method == 'Send': return json.dumps({'state': 'sent'})
    return payload([])


class StandInAgent(AgentClient):
    def __init__(self):
        self.connection = None
        self._listeners = {}
        self._reads, self._reads_lock, self._reads_generation, self._mailbox_generations = {}, threading.Lock(), 0, {}
        if hasattr(self, '_start_batches'): self._start_batches()
        self.on_vanished = self.on_store_changed = lambda: None
        self.on_mailbox_error = lambda _message: None

    def _request(self, method, parameters=None, timeout=10_000):
        values = parameters.unpack() if parameters is not None else ()
        requests.append((threading.current_thread() is MAIN, method, values[1] if method == 'ApplicationStore' else ''))
        time.sleep(COST)
        try: return (WORKER.submit(answer, method, values).result(),)
        except Exception as error: raise GLib.Error(f'The mailbox operation failed: {type(error).__name__}')

    def call_async(self, method, parameters=None): pass
    def close(self): pass


def settle(seconds):
    """Run the window; returns the longest it was held up."""
    longest, until = 0.0, time.monotonic() + seconds
    while time.monotonic() < until:
        start = time.monotonic()
        while GLib.MainContext.default().pending() and time.monotonic() < until: GLib.MainContext.default().iteration(False)
        longest = max(longest, time.monotonic() - start)
        time.sleep(0.002)
    return longest


def step(what, action, *, most=1):
    """At most `most` requests on the main thread, counting what the window does about it afterwards."""
    quiet = time.monotonic() + 60
    while time.monotonic() < quiet:  # nothing of the step before is left
        seen = len(requests); settle(max(0.5, 5 * COST))
        if len(requests) == seen: break
    requests.clear()
    start = time.monotonic(); action(); took = time.monotonic() - start
    stall = settle(max(1.0, 10 * COST))
    asked = [(method, operation) for main, method, operation in requests if main]
    print(f'{what}: {took * 1000:.0f} ms, {len(asked)} requests; longest hold-up afterwards {stall * 1000:.0f} ms')
    if VERBOSE: print('   ', asked)
    if not (MEASURE or OLD_AGENT):
        assert len(asked) <= most, f'{what} asked the agent {len(asked)} times on the main thread: {asked}'


def on_worker(action, *args): return WORKER.submit(action, *args).result()


def main():
    client = StandInAgent()
    with patch('prairie_apps.messages_app_client.sandboxed', return_value=True), \
         patch.object(MessagesWindow, '_connect_agent', side_effect=lambda _app: client), \
         patch('prairie_apps.messages.load_contacts', return_value=()):
        app = MessagesApplication(); assert app.register(None)
        app.activate()
        view = app._window().surface
        until = time.monotonic() + 60
        while (len(view._rows) < 50 or view.current is None) and time.monotonic() < until: settle(0.05)
        assert len(view._rows) == 50 and view.current is not None
        rows = list(view._rows)
        texts = lambda: [message['text'] for message in view._messages()]

        step('open a conversation', lambda: view.open(rows[3]))
        assert view.current['address'] == 'chat.3' and texts() == [f'message {m}' for m in range(30)]
        step('open an unread one', lambda: view.open(rows[2]))
        assert on_worker(lambda: store.thread('chat.2')[-1].state) == 'read'
        assert not view._entry_by_id[rows[2]]['unread']
        prepare = getattr(view.current['service'].store, 'prepare', None)
        if not MEASURE and not OLD_AGENT: prepare('chat.5')  # the pointer reached its row (MessagesSurface._prepare)
        step('open one the pointer was on', lambda: view.open(rows[5]), most=0)
        assert view.current['address'] == 'chat.5' and len(texts()) == 30

        def send():
            view.bar_entry.set_text('sent once'); view._send()
        kept = view._rows[rows[20]]
        step('send', send)
        assert texts()[-1] == 'sent once' and view.bar_entry.text == ''
        assert on_worker(lambda: [m.body for m in store.thread('chat.5')].count('sent once')) == 1
        assert on_worker(store.draft, 'chat.5') == ''
        assert sum(method == 'Send' for _main, method, _operation in requests) == 1

        def arrive():
            def add():
                helper = AccountStore(STORE)  # another connection, as the helper's
                helper.add('chat.5', 'an answer', direction='incoming'); helper.close()
            on_worker(add)
            client.forget_reads(); client.on_store_changed()  # StoreChanged
        step('a message arrives', arrive, most=0)
        assert texts()[-1] == 'an answer'
        assert view.sidebar.list.get_selected_row() is view._rows[view.current['id']] and len(view._rows) == 50
        if not MEASURE:
            kept = view._rows[rows[20]]
            view.render_sidebar(); assert view._rows[rows[20]] is kept, 'an unchanged list keeps its rows'
        # What was kept is what each request answers alone.
        with client._reads_lock: reads = {key: value for key, value in client._reads.items() if key[0] == 'ApplicationStore' and key[1] == GOOGLE}
        assert reads
        for (_method, account, operation, text), kept in reads.items():
            if operation != 'external_revision':
                assert on_worker(lambda: payload(mailbox.execute(account, operation, text))) == kept[0], operation
        app._window().close()
    print('PASS the window asks for a conversation, a send and an arrival in one request at most' if not (MEASURE or OLD_AGENT)
          else 'PASS the same conversations either way')


if __name__ == '__main__':
    main()
    sys.stdout.flush()
    os._exit(0)  # the window's daemon threads need no orderly exit
