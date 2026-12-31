#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Host mailbox isolation, descriptor imports and once-only delivery requests.

These are storage/protocol tests. Carrier hardware and signed application
process admission have separate installed gates; a fake carrier proves only
the once-only dispatch contract here.
"""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from gi.repository import GLib
from prairie_apps.messages_app_rpc import ApplicationMailbox, arguments, payload, request
from prairie_apps.messages_native_mailbox import NativeMailbox, import_mms
from prairie_apps.messages_backend import MessageStore


class MailboxTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.agent = SimpleNamespace(accounts=SimpleNamespace(root=self.root/'accounts'), services={},
            _native_store_path=lambda: self.root/'messages.db', _schedule_count=lambda: None, agent=None)
        self.mailbox = ApplicationMailbox(self.agent)
        self.addCleanup(self.cleanup_owner)

    def cleanup_owner(self):
        # Tests invoke owner methods on this one thread; production executors
        # create and close their own independent SQLite connections.
        for store in (*self.mailbox.stores.values(), *self.mailbox.delivery_stores.values()): store.close()
        self.mailbox.stores.clear(); self.mailbox.delivery_stores.clear()
        self.mailbox.worker.shutdown(wait=True)
        self.mailbox.transport_worker.shutdown(wait=True)

    def execute(self, operation, *args, **kwargs):
        return self.mailbox.execute('native', operation, json.dumps({'args': args, 'kwargs': kwargs}))

    def test_native_mailbox_uses_existing_data_and_phone_identity(self):
        original = MessageStore(self.root/'messages.db')
        record = original.add('2025550123', 'existing conversation', direction='incoming')
        original.close()
        read = self.execute('message', record.uid)
        self.assertEqual(read.body, 'existing conversation')
        self.assertEqual(self.execute('canonical_address', '+12025550123'), '+12025550123')
        self.assertEqual(self.execute('thread', '+12025550123')[0].uid, record.uid)
        self.assertEqual(self.mailbox.store('native').path, self.root/'messages.db')

    def test_store_api_refuses_sql_arbitrary_paths_and_credentials(self):
        for operation in ('_connection', 'execute', 'attach_file', 'claim_send', 'authorized_token', 'complete_media'):
            with self.subTest(operation=operation), self.assertRaises(ValueError): self.execute(operation, '/etc/passwd')
        for account in ('../accounts', '/tmp/other.db', 'not-an-account'):
            with self.subTest(account=account), self.assertRaises((ValueError, KeyError)): self.mailbox.store(account)

    def batch(self, writes, reads):
        return self.execute('batch', [[name, request(*args)] for name, *args in writes],
                            [[name, request(*args)] for name, *args in reads])

    def test_batch_writes_in_order_then_answers_as_single_requests_do(self):
        first = self.execute('add', '+12025550123', 'one', direction='outgoing')
        self.execute('set_reaction', first.uid, 'self', '♥', state='sent')
        reply = self.batch([('set_draft', '+12025550123', 'half'), ('set_draft', '+12025550123', 'whole')],
                           [('threads',), ('thread', '+12025550123'), ('draft', '+12025550123')])
        self.assertEqual(reply['writes'], ['null', 'null'])
        answers = {(name, text): answer for name, text, answer in reply['reads']}
        self.assertEqual(json.loads(answers['draft', request('+12025550123')]), 'whole')
        self.assertIn(('reactions', request(first.uid)), answers, 'a message brings what is read for it')
        for (name, text), answer in answers.items():
            self.assertEqual(answer, payload(self.mailbox.execute('native', name, text)), name)

    def test_batch_holds_each_request_to_its_own_rules(self):
        for writes, reads in (([('_connection',)], []), ([('threads',)], []), ([], [('add', '+12025550123', 'x')]),
                              ([], [('authorize_send', 'x')]), ([], [('batch', [], [])]), ([('batch', [], [])], [])):
            with self.subTest(writes=writes, reads=reads), self.assertRaises(ValueError): self.batch(writes, reads)
        received = self.execute('add', '+12025550123', 'received', direction='incoming')
        with self.assertRaises(ValueError): self.batch([('authorize_send', received.uid)], [])

    def test_batch_stops_at_a_failed_write_and_leaves_a_failed_read_out(self):
        with self.assertRaises(KeyError):
            self.batch([('update_state', 'unknown', 'sent'), ('set_draft', '+12025550123', 'later')], [])
        self.assertEqual(self.execute('draft', '+12025550123'), '')
        self.assertEqual([name for name, *_ in self.batch([], [('message', 'unknown'), ('draft', '+12025550123')])['reads']], ['draft'])

    def test_batch_stops_reading_before_the_reply_limit(self):
        store = self.mailbox.store('native')
        for n in range(40): store.add(f'+1202555{n:04}', 'x' * 60000, direction='incoming')
        reply = self.batch([], [('thread', f'+1202555{n:04}') for n in range(40)])
        self.assertLess(len(payload(reply).encode()), 3 * 1024 * 1024)
        self.assertTrue(0 < sum(name == 'thread' for name, *_ in reply['reads']) < 40)

    def test_a_write_is_answered_whatever_the_reads_come_to(self):
        """A thread just within the limit is over it once it is quoted in the reply."""
        from prairie_apps.messages_app_rpc import MAX_OUTPUT
        long, short = '+12025550123', '+12025550124'
        store = self.mailbox.store('native')
        for n in range(3): store.add(long, '"' * 600_000, direction='incoming')
        self.assertLess(len(payload(store.thread(long)).encode()), MAX_OUTPUT)
        reply = self.batch([('set_draft', short, 'written')], [('thread', long), ('draft', short), ('thread', short)])
        self.assertLessEqual(len(payload(reply).encode()), MAX_OUTPUT)
        self.assertEqual((len(reply['writes']), store.draft(short)), (1, 'written'))
        self.assertEqual([name for name, *_ in reply['reads']], ['draft', 'thread'], 'the window asks for the long one alone')

    def test_descriptor_import_preserves_shared_offset_and_roundtrips(self):
        source = self.root/'chosen.txt'; data = b'attachment bytes selected by the person'
        source.write_bytes(data)
        fd = os.open(source, os.O_RDONLY)
        try:
            os.lseek(fd, 7, os.SEEK_SET)
            attachment = self.mailbox.import_attachment('native', '+12025550123', '../chosen.txt', fd)
            self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 7)
            self.assertEqual(attachment.name, 'chosen.txt')
            result = self.mailbox.attachment('native', attachment.uid, '')
            try: self.assertEqual(os.pread(result, 1000, 0), data)
            finally: os.close(result)
            self.assertNotIn(str(self.root), payload(attachment))
        finally: os.close(fd)
        with self.assertRaises(KeyError): self.mailbox.attachment('native', source.name, '')

    def test_nonregular_descriptor_and_unknown_preview_are_refused(self):
        read, write = os.pipe()
        try:
            with self.assertRaises(ValueError): self.mailbox.import_attachment('native', '+12025550123', 'pipe', read)
        finally: os.close(read); os.close(write)
        with self.assertRaises(KeyError): self.mailbox.attachment('native', 'unknown', '0')

    def test_changed_descriptor_does_not_publish_a_draft_attachment(self):
        source = self.root/'changed.txt'; source.write_bytes(b'original')
        fd = os.open(source, os.O_RDONLY); original_read = os.pread
        def changed(descriptor, size, offset):
            data = original_read(descriptor, size, offset)
            if offset == 0: source.write_bytes(b'changed!')
            return data
        try:
            with patch('prairie_apps.messages_app_rpc.os.pread', side_effect=changed):
                with self.assertRaises(ValueError): self.mailbox.import_attachment('native', '+12025550123', 'changed.txt', fd)
            self.assertEqual(self.execute('draft_attachments', '+12025550123'), ())
        finally: os.close(fd)

    def test_native_delivery_claim_is_used_once_and_explicit_retry_is_required(self):
        sent = []
        self.mailbox.modem = SimpleNamespace(send=lambda address, body: sent.append((address, body)))
        record = self.execute('add', '+12025550123', 'one press', direction='outgoing')
        token = self.execute('authorize_send', record.uid)
        self.assertEqual(self.mailbox.native_send(record.uid, token)['state'], 'sent')
        self.assertEqual(self.mailbox.native_send(record.uid, token)['state'], 'sent')
        self.assertEqual(sent, [('+12025550123', 'one press')])
        with self.assertRaises(ValueError): self.execute('authorize_send', record.uid)
        with self.assertRaises(ValueError): self.execute('authorize_send', record.uid, retry=True)
        self.assertEqual(len(sent), 1)

    def test_uncertain_native_failure_does_not_resend_or_recover_automatically(self):
        attempts = []
        def ambiguous(address, body): attempts.append(body); raise OSError('lost carrier reply')
        self.mailbox.modem = SimpleNamespace(send=ambiguous)
        record = self.execute('add', '+12025550123', 'possibly accepted', direction='outgoing')
        token = self.execute('authorize_send', record.uid)
        self.assertEqual(self.mailbox.native_send(record.uid, token)['state'], 'failed')
        self.execute('recover_interrupted')
        self.mailbox.native_send(record.uid, token)
        self.assertEqual(attempts, ['possibly accepted'])
        retry = self.execute('authorize_send', record.uid, retry=True)
        self.mailbox.native_send(record.uid, retry)
        self.assertEqual(attempts, ['possibly accepted', 'possibly accepted'])

    def sent_while_the_store_is_busy(self, refused, take=None):
        """native_send of one message; the first `refused` changes after the carrier took it find the store busy."""
        carrier = []
        def gone(address, body):
            carrier.append(body)
            (take or (lambda: None))()
            writing, left = type(store).writing, [refused]
            def busy():
                if left[0]:
                    left[0] -= 1
                    raise sqlite3.OperationalError('database is locked')
                return writing(store)
            store.writing = busy
        record = self.execute('add', '+12025550123', 'one press', direction='outgoing')
        self.execute('update_state', record.uid, 'sending')
        token = self.execute('authorize_send', record.uid)
        store = self.mailbox.store('native', delivery=True)
        self.mailbox.modem = SimpleNamespace(send=gone)
        try: answer = self.mailbox.native_send(record.uid, token)
        finally: store.__dict__.pop('writing', None)
        return carrier, answer['state'], record.uid

    def test_a_text_that_went_out_is_never_a_failed_one(self):
        for refused, said, kept in ((1, 'sent', ('sent', '')), (2, 'uncertain', ('sending', 'uncertain')), (99, 'uncertain', ('sending', ''))):
            with self.subTest(refused=refused), self.assertLogs('luma.messages.store', 'WARNING') as log:
                carrier, answer, uid = self.sent_while_the_store_is_busy(refused)
                record = self.execute('message', uid)
                self.assertEqual((carrier, answer, (record.state, record.send_status)), (['one press'], said, kept))
                self.assertNotIn('one press', ''.join(log.output)); self.assertNotIn('5550123', ''.join(log.output))
        # Deleted while it was on its way: it went out all the same.
        with self.assertLogs('luma.messages.store', 'WARNING'):
            def delete():
                other = MessageStore(self.root/'messages.db')
                other._connection.execute('PRAGMA foreign_keys=ON'); other.delete_message(self.execute('thread', '+12025550123')[-1].uid); other.close()
            self.assertEqual(self.sent_while_the_store_is_busy(1, delete)[:2], (['one press'], 'sent'))

    def test_a_text_a_phone_may_have_queued_is_not_a_failed_one(self):
        def queued(_uid): raise sqlite3.OperationalError('database is locked')
        for problem, said in ((queued, 'uncertain'), (lambda _uid: (_ for _ in ()).throw(PermissionError()), 'failed')):
            self.mailbox.phones = {'phone:a': SimpleNamespace(store_path=self.root/f'{said}.db', send_message=problem)}
            store = self.mailbox.store('phone:a', delivery=True)
            record = store.add('+12025550123', 'one press', direction='outgoing')
            answer = self.mailbox.native_send(record.uid, store.authorize_send(record.uid), account='phone:a')
            self.assertEqual(answer['state'], said)
            self.assertEqual(store.message(record.uid).state == 'failed', said == 'failed')

    def test_a_window_knows_an_answer_from_none(self):
        from prairie_apps.messages_app_rpc import unanswered
        for text, nobody_knows in (('Timeout was reached', True), ('The connection is closed', True),
                                   ('GDBus.Error:org.freedesktop.DBus.Error.NoReply: Message recipient disconnected', True),
                                   ('GDBus.Error:org.projectluma.Messages.Agent1.Error.Failed: The mailbox operation failed', False),
                                   ('GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown: The name is not activatable', False)):
            self.assertEqual(unanswered(GLib.Error(text)), nobody_knows, text)

    def test_incoming_record_cannot_authorize_native_send(self):
        record = self.execute('add', '+12025550123', 'received', direction='incoming')
        with self.assertRaises(ValueError): self.execute('authorize_send', record.uid)

    def test_native_import_does_not_manufacture_an_outgoing_carrier_event(self):
        store = self.mailbox.store('native')
        import_mms(store, '/org/ofono/mms/one/message', {'Status': 'sent', 'Sender': '+12025550123'})
        self.assertEqual(store.threads(), ())
        import_mms(store, '/org/ofono/mms/one/message', {'Status': 'received', 'Sender': '+12025550123',
            'Subject': 'received once', 'Recipients': []})
        import_mms(store, '/org/ofono/mms/one/message', {'Status': 'received', 'Sender': '+12025550123',
            'Subject': 'received once', 'Recipients': []})
        self.assertEqual(len(store.thread('+12025550123')), 1)

    def test_native_remote_api_has_no_arbitrary_carrier_command(self):
        for operation in ('send_command', 'send_file', 'mms_send', 'open', 'mms_delete'):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                self.mailbox.native(operation, json.dumps({'args': ['/etc/passwd'], 'kwargs': {}}))

    def test_carrier_event_overflow_rescans_without_unbounded_futures_or_loss(self):
        other = ApplicationMailbox(SimpleNamespace(accounts=self.agent.accounts, services={}, agent=None,
            _native_store_path=lambda: self.root/'overflow.db', _schedule_count=lambda: None))
        cache = {f'/org/ofono/mms/one/{n:04}': {'Status': 'received', 'Sender': '+12025550123',
                 'Subject': f'message {n}', 'Recipients': []} for n in range(180)}
        other.mms = SimpleNamespace(_messages=cache, cached_message=lambda path: cache.get(path))
        gate = threading.Event(); started = threading.Event()
        other.worker.submit(lambda: (started.set(), gate.wait(5)))
        self.assertTrue(started.wait(2))
        for path, properties in cache.items(): other.native_arrived(path, properties)
        self.assertLessEqual(len(other.native_pending), 64)
        self.assertIsNotNone(other.native_scan)
        # Exactly the initial blocker and one importer are queued/running;
        # 180 events do not manufacture 180 worker futures.
        self.assertEqual(other.worker._work_queue.qsize(), 1)
        gate.set()
        deadline = time.monotonic() + 10
        while other.native_import_running and time.monotonic() < deadline: time.sleep(.01)
        self.assertFalse(other.native_import_running)
        count = other.worker.submit(lambda: len(other.store('native').thread('+12025550123'))).result(timeout=5)
        self.assertEqual(count, 180)
        other.worker.submit(lambda: [store.close() for store in other.stores.values()]).result(timeout=5)
        other.stores.clear()
        other.worker.shutdown(wait=True); other.transport_worker.shutdown(wait=True)

    def test_legacy_async_api_admits_at_most_four_calls(self):
        from prairie_apps.messages_agent import MessagesAgent
        owner = MessagesAgent.__new__(MessagesAgent)
        from concurrent.futures import ThreadPoolExecutor
        owner.worker = ThreadPoolExecutor(max_workers=2)
        owner._call_slots = threading.BoundedSemaphore(4)
        gate = threading.Event(); refused = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, message: refused.append(name))
        try:
            for _ in range(4): self.assertTrue(owner._submit_call(invocation, lambda: gate.wait(5)))
            self.assertFalse(owner._submit_call(invocation, lambda: None))
            self.assertEqual(refused, ['org.projectluma.Messages.Agent1.Error.Busy'])
            self.assertLessEqual(owner.worker._work_queue.qsize(), 4)
        finally: gate.set(); owner.worker.shutdown(wait=True)


class ProtocolTest(unittest.TestCase):
    def test_legacy_luma_input_is_bounded_before_decode_or_provider_access(self):
        from prairie_apps.messages_agent import MessagesAgent
        from gi.repository import GLib
        owner = MessagesAgent.__new__(MessagesAgent)
        refused = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, message: refused.append(name))
        # Authentication is covered separately by signed installed-process tests.
        with patch('prairie_apps.messages_app_rpc.authenticate_caller'), \
             patch.object(owner, '_provider', side_effect=AssertionError('oversized input reached provider')), \
             patch('prairie_apps.messages_agent.json.loads', side_effect=AssertionError('oversized input reached decoder')):
            owner._call(None, ':1.2', None, None, 'Luma',
                        GLib.Variant('(sss)', ('account', 'command', '\u00e9'*65537)), invocation)
        self.assertEqual(refused, ['org.projectluma.Messages.Agent1.Error.InvalidInput'])

    def test_account_removal_preparation_failure_preserves_provider_and_capacity(self):
        from prairie_apps.messages_agent import MessagesAgent
        owner = MessagesAgent.__new__(MessagesAgent)
        owner._call_slots = threading.BoundedSemaphore(4)
        provider = object(); owner.services = {'account': provider}
        owner.accounts = SimpleNamespace(list=lambda **_: (_ for _ in ()).throw(OSError('private path')))
        refused = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, message: refused.append((name, message)))
        for _ in range(6): owner._remove(invocation, 'account', True)
        self.assertIs(owner.services['account'], provider)
        self.assertEqual(len(refused), 6)
        self.assertTrue(all(name.endswith('.Unavailable') and 'private' not in message for name, message in refused))
        for _ in range(4): self.assertTrue(owner._call_slots.acquire(blocking=False))
        self.assertFalse(owner._call_slots.acquire(blocking=False))
        for _ in range(4): owner._call_slots.release()

    def test_legacy_deep_json_is_refused_without_dispatching_to_provider(self):
        from prairie_apps.messages_agent import MessagesAgent
        from gi.repository import GLib
        owner = MessagesAgent.__new__(MessagesAgent)
        refused = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, message: refused.append(name))
        nested = '[' * 3000 + '0' + ']' * 3000
        with patch('prairie_apps.messages_app_rpc.authenticate_caller'), \
             patch.object(owner, '_provider', return_value=object()), \
             patch.object(owner, '_luma', side_effect=AssertionError('invalid JSON dispatched')):
            owner._call(None, ':1.2', None, None, 'Luma',
                GLib.Variant('(sss)', ('account', 'command', nested)), invocation)
        self.assertEqual(refused, ['org.projectluma.Messages.Agent1.Error.InvalidInput'])

    def test_invalid_input_bounds_are_enforced(self):
        invalid = [json.dumps({'args': [], 'kwargs': {}, 'sql': 'delete'}),
                   json.dumps({'args': [list(range(257))], 'kwargs': {}}),
                   '{"args":[NaN],"kwargs":{}}',
                   json.dumps({'args': ['x'*131073], 'kwargs': {}})]
        for text in invalid:
            with self.subTest(length=len(text)), self.assertRaises(ValueError): arguments(text)
        deep = None
        for _ in range(12): deep = [deep]
        with self.assertRaises(ValueError): arguments(json.dumps({'args': [deep], 'kwargs': {}}))
        self.assertEqual(arguments('{"args":[1,true,null],"kwargs":{}}'), ([1, True, None], {}))

    def test_preview_record_does_not_disclose_host_path(self):
        encoded = payload({'preview': Path('/private/host/path'), 'result': 'ready'})
        self.assertNotIn('/private/host', encoded)
        self.assertIn('$preview', encoded)


class SignInStepTest(unittest.TestCase):
    def test_a_refusal_reaches_the_window_with_its_code(self):
        import uuid
        from gi.repository import Gio
        steps, owner = {}, SimpleNamespace(start=lambda _method: None, cancel=lambda: None)
        def account_login(_network, _accounts, *, on_step, **_options):
            steps['say'] = on_step
            return owner
        said, session = [], str(uuid.uuid4())
        connection = SimpleNamespace(emit_signal=lambda *signal: said.append(signal[-1].unpack()))
        agent = SimpleNamespace(accounts=SimpleNamespace(list=lambda: []), secrets=None, helper_dir=Path('/nonexistent'))
        mailbox = SimpleNamespace(agent=agent, logins={}, login_watches={})
        mailbox.cancel_login = lambda sender: ApplicationMailbox.cancel_login(mailbox, sender)
        from prairie_apps.messages_accounts import network
        with patch('prairie_apps.messages_accounts.AccountLogin', account_login), \
             patch('prairie_apps.messages_accounts.available_networks', lambda _directory: (network('gmessages'),)), \
             patch.object(Gio, 'bus_watch_name_on_connection', lambda *_args: 0):
            ApplicationMailbox.login(mailbox, connection, ':1.1', 'start', 'gmessages',
                                     json.dumps({'method': 'cookies', 'account': '', 'session': session}))
            steps['say']('login.error', {'code': 'refused_check', 'message': 'Google refused.', 'other': 'x'})
        self.assertEqual([(said[0][0], said[0][1], json.loads(said[0][2]))],
                         [(session, 'login.error', {'code': 'refused_check', 'message': 'Google refused.'})])
        self.assertEqual(mailbox.logins, {})


class ReadsTogetherTest(unittest.TestCase):
    """What the window's client does with an agent that is busy, and with one that doesn't know the batch."""

    def client(self, refusal):
        from gi.repository import GLib
        from prairie_apps.messages_agent import AgentClient
        asked = []
        class Client(AgentClient):
            def __init__(self):
                self._reads, self._reads_lock, self._reads_generation, self._mailbox_generations = {}, threading.Lock(), 0, {}
                self._start_batches()
            def _request(self, method, parameters=None, timeout=10_000):
                operation = parameters.unpack()[1]; asked.append(operation)
                if operation == 'batch' and refusal: raise GLib.Error(refusal[0])
                if operation == 'batch': return (json.dumps({'writes': [], 'reads': [['draft', request('a'), '"kept"']]}),)
                return ('"alone"',)
        return Client(), asked, lambda: GLib.Variant('(sss)', ('native', 'draft', request('a')))

    def test_an_older_agent_is_asked_one_by_one(self):
        client, asked, draft = self.client(['GDBus.Error:org.projectluma.Messages.Agent1.Error.Failed: The mailbox operation failed: ValueError'])
        self.assertEqual(client.call('ApplicationStore', draft()), ('"alone"',))
        client.forget_reads(); client.call('ApplicationStore', draft())
        self.assertEqual(asked, ['batch', 'draft', 'draft'])

    def test_a_busy_agent_is_asked_together_again(self):
        refusal = ['GDBus.Error:org.projectluma.Messages.Agent1.Error.Refused: The mailbox request was refused']
        client, asked, draft = self.client(refusal)
        client.call('ApplicationStore', draft()); refusal.clear(); client.forget_reads()
        self.assertEqual(client.call('ApplicationStore', draft()), ('"kept"',))
        self.assertEqual(asked, ['batch', 'draft', 'batch'])


class BusyTest(unittest.TestCase):
    """The agent takes four requests at a time. One it turns away for that is asked again, any other isn't."""

    def ask(self, *answers):
        from gi.repository import GLib
        from prairie_apps.messages_app_rpc import when_free
        answers = list(answers); self.waits = []
        def once():
            answer = answers.pop(0)
            if isinstance(answer, str): raise GLib.Error('GDBus.Error:org.projectluma.Messages.Agent1.Error.' + answer)
            return answer
        with patch('prairie_apps.messages_app_rpc.time.sleep', self.waits.append):
            try: return when_free(once)
            except GLib.Error as error: return str(error)

    def test_busy_is_asked_again_for_a_while(self):
        self.assertEqual(self.ask('Busy: Messages is busy. Try again.', 'Refused: The mailbox request was refused', 7), 7)
        self.assertEqual(len(self.waits), 2)
        self.assertIn('Error.Busy', self.ask(*['Busy: Messages is busy. Try again.'] * 20))
        self.assertTrue(1 < sum(self.waits) < 2)

    def test_what_may_have_been_done_is_never_asked_again(self):
        for name in ('Failed: The mailbox operation failed', 'Refused: The Messages request was refused', 'InvalidInput: Busy'):
            with self.subTest(name=name):
                self.assertIn(name, self.ask(name, 7)); self.assertEqual(self.waits, [])

    def test_a_send_is_authorized_last(self):
        """One by one, as an older agent wants it, a send may stop on the way: it must not go out by itself later."""
        from prairie_apps.messages_app_client import ApplicationStore
        asked = []
        def write(_account, writes):
            asked.extend(name for name, _text in writes)
            return [json.dumps(name) for name in asked]
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', XDG_CACHE_HOME=folder):
            answer = ApplicationStore(SimpleNamespace(write=write), 'native').add_and_authorize('+12025550123', 'hello')
        self.assertEqual((asked[0], asked[-1], len(asked)), ('add', 'authorize_send', 5))
        self.assertEqual(answer, ('add', 'authorize_send'))

    def test_the_background_leaves_one_request_to_the_person(self):
        from prairie_apps.messages_app_rpc import when_free
        begun, go = [], threading.Event()
        def photo(): begun.append(1); go.wait(10)
        threads = [threading.Thread(target=when_free, args=(photo,), daemon=True) for _ in range(6)]
        for thread in threads: thread.start()
        until = time.monotonic() + 5
        while len(begun) < 3 and time.monotonic() < until: time.sleep(.01)
        time.sleep(.1)
        self.assertEqual((len(begun), when_free(lambda: 7)), (3, 7))
        go.set()
        for thread in threads: thread.join(5)
        self.assertEqual(len(begun), 6)

    def test_the_fifth_request_is_told_that_it_is_busy(self):
        mailbox = ApplicationMailbox(SimpleNamespace(accounts=SimpleNamespace(list=lambda **_: []), services={}, _schedule_idle_exit=lambda: None))
        self.addCleanup(mailbox.worker.shutdown); self.addCleanup(mailbox.transport_worker.shutdown)
        for _ in range(4): mailbox.slots.acquire()
        replies = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, _message: replies.append(name))
        mailbox.call(None, ':1.2', 'ApplicationAccounts', None, invocation, verified=mailbox.APP)
        self.assertEqual(replies, ['org.projectluma.Messages.Agent1.Error.Busy'])


class CallerVerificationTest(unittest.TestCase):
    """The agent verifies a sandboxed caller once before the mailbox takes a
    request, and the mailbox worker checks it again once the request runs."""

    def setUp(self):
        from gi.repository import GLib
        self.GLib = GLib
        self.passes = []
        self.app = 'org.projectluma.Messages'
        # The same (non-root) user as the agent, whichever user runs this test.
        uid, pid = 4242, os.getpid()
        identity = patch('prairie_apps.messages_app_rpc.os.getuid', return_value=uid)
        identity.start(); self.addCleanup(identity.stop)
        self.connection = SimpleNamespace(call_sync=lambda _d, _p, _i, method, *_: GLib.Variant(
            '(u)', (uid if method == 'GetConnectionUnixUser' else pid,)))

    def authenticate(self, _connection, _sender):
        self.passes.append(threading.current_thread() is threading.main_thread())
        if self.app is None:
            raise FileNotFoundError('/proc/pid/root/.flatpak-info')  # a native caller has no sandbox
        return self.app

    def sandboxed(self, present=True):
        class Sandbox(type(Path())):
            def stat(self, **kwargs):
                if self.name == '.flatpak-info' and self.parts[:2] == ('/', 'proc'):
                    if present: return None
                    raise FileNotFoundError(self)
                return super().stat(**kwargs)
        return patch('prairie_apps.messages_app_rpc.Path', Sandbox)

    def test_authenticate_caller_names_only_the_verified_sandbox(self):
        from prairie_apps.messages_app_rpc import authenticate_caller
        with patch('luma_installer.app_data_broker.authenticate', self.authenticate):
            with self.sandboxed():
                self.assertEqual(authenticate_caller(self.connection, ':1.2'), 'org.projectluma.Messages')
                self.app = 'org.example.Other'
                with self.assertRaises(PermissionError): authenticate_caller(self.connection, ':1.2')
            with self.sandboxed(False):
                self.assertIsNone(authenticate_caller(self.connection, ':1.2'))
        self.assertEqual(len(self.passes), 2, 'a native caller needs no signed-deployment check')

    def request(self, method='ApplicationAccounts'):
        from prairie_apps.messages_agent import MessagesAgent
        owner = MessagesAgent.__new__(MessagesAgent)
        owner.services, owner.accounts = {}, SimpleNamespace(list=lambda **_: [])
        owner._schedule_idle_exit = lambda: None
        owner._application_mailbox = None
        replies = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, _message: replies.append(name),
                                     return_value=lambda value: replies.append(value))
        with patch('luma_installer.app_data_broker.authenticate', self.authenticate):
            owner._call(self.connection, ':1.2', None, None, method, self.GLib.Variant('()', ()), invocation)
            deadline = time.monotonic() + 5
            while not replies and time.monotonic() < deadline:
                self.GLib.MainContext.default().iteration(False); time.sleep(0.005)
        if owner._application_mailbox is not None:
            owner._application_mailbox.worker.shutdown(wait=True)
            owner._application_mailbox.transport_worker.shutdown(wait=True)
        return replies

    def test_sandboxed_request_is_verified_once_then_once_more_when_it_runs(self):
        with self.sandboxed():
            replies = self.request()
        self.assertEqual(len(replies), 1)
        self.assertNotIsInstance(replies[0], str, f'refused: {replies}')
        self.assertEqual(self.passes, [True, False], 'once before the mailbox takes it, once in its worker')

    def test_native_and_foreign_callers_are_still_refused(self):
        self.app = None
        with self.sandboxed(False):
            replies = self.request()
        self.assertEqual(replies, ['org.projectluma.Messages.Agent1.Error.Refused'])
        self.app = 'org.example.Other'
        with self.sandboxed():
            self.assertEqual(self.request(), ['org.projectluma.Messages.Agent1.Error.Refused'])
        self.app = 'org.projectluma.Messages'
        with self.sandboxed():
            replies = self.request()
        self.assertNotIsInstance(replies[0], str)
        # The mailbox called directly (not through the agent) verifies the caller itself.
        mailbox = ApplicationMailbox(SimpleNamespace(accounts=SimpleNamespace(list=lambda **_: []), services={},
                                                     _schedule_idle_exit=lambda: None))
        self.passes.clear(); replies = []
        invocation = SimpleNamespace(return_dbus_error=lambda name, _message: replies.append(name),
                                     return_value=lambda value: replies.append(value))
        with patch('luma_installer.app_data_broker.authenticate', self.authenticate):
            mailbox.call(self.connection, ':1.2', 'ApplicationAccounts', self.GLib.Variant('()', ()), invocation)
            deadline = time.monotonic() + 5
            while not replies and time.monotonic() < deadline:
                self.GLib.MainContext.default().iteration(False); time.sleep(0.005)
        mailbox.worker.shutdown(wait=True); mailbox.transport_worker.shutdown(wait=True)
        self.assertEqual(self.passes, [True, False])


if __name__ == '__main__': unittest.main()
