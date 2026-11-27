"""Connect signed in from a TV: a device code approved on a phone (RFC 8628)."""
import importlib.util
import threading
import unittest
from luma_continuity.account import AccountConfig, AccountError, AccountModel

AVAILABLE = importlib.util.find_spec('authlib') is not None
ISSUER = 'https://id.example.test/realms/luma-connect'
SETTINGS = {'issuer': ISSUER, 'api_origin': 'https://hub.example.test',
            'client_id': 'luma-device', 'browser_client_id': 'luma-connect-app'}


@unittest.skipUnless(AVAILABLE, 'Authlib/joserfc protocol-test environment required')
class DeviceLoginTests(unittest.TestCase):
    def setUp(self):
        from mock_device_idp import MockDeviceIdP
        self.config = AccountConfig.from_settings(SETTINGS)
        self.idp = MockDeviceIdP(ISSUER, 'luma-device')
        test = self
        self.stored = None
        class Tokens:
            def get(self): return dict(test.stored) if test.stored else None
            def set(self, token): test.stored = dict(token)
            def clear(self): test.stored = None
        class API:
            config = self.config
            subject = None
            def request(self, method, path, token, body=None):
                held = test.idp.access.get(token)
                if held is None: raise AccountError('signed_out', 401)
                if path == '/v1/me':
                    return {'issuer': ISSUER, 'subject': self.subject or held['sub'],
                            'account_id': 'account-1', 'session_id': held['sid']}
                if path.endswith('/sync'): return {'items': []}
                return {}
        self.tokens, self.api = Tokens(), API()
        self.clock = [0.0]

    def login(self):
        from luma_continuity.login import DeviceLogin
        return DeviceLogin(self.config, self.api, self.tokens, http_transport=self.idp.transport, now=lambda: self.clock[0])

    def no_wait(self, approve=None):
        """A cancel event whose wait() never sleeps; it approves (or not) at the first poll."""
        idp = self.idp
        class Now(threading.Event):
            def wait(self, timeout=None):
                if approve: approve()
                return self.is_set()
        return Now()

    def test_code_approved_on_the_phone_signs_in(self):
        login = self.login()
        code = login.start()
        self.assertTrue(set(code['user_code'].replace('-', '')) <= set('BCDFGHJKLMNPQRSTVWXZ'))
        self.assertTrue(code['verification_uri_complete'].startswith('https://id.example.test/device'))
        answer = login.wait(self.no_wait(lambda: self.idp.approve(code['user_code'])))
        binding = login.adopt(answer)
        self.assertEqual(binding, {'issuer': ISSUER, 'subject': 'fixture-subject', 'session_id': 'fixture-session'})
        self.assertEqual(self.stored['_client_id'], 'luma-device')
        self.assertNotIn('_pending_verification', self.stored)
        self.assertIsInstance(self.stored.get('expires_at'), int)
        # Only the device client asked, and with the configured scope.
        asked = [form for path, form in self.idp.requests if path.endswith('/auth/device')]
        self.assertEqual(asked, [{'client_id': 'luma-device', 'scope': self.config.scope}])
        state = AccountModel(self.api, self.tokens).refresh()
        self.assertEqual(state['account_status'], 'signed_in')

    def test_pending_until_cancelled(self):
        login = self.login()
        login.start()
        polls = []
        class Cancel(threading.Event):
            def wait(self, timeout=None):
                polls.append(timeout)
                if len(polls) == 3: self.set()
                return self.is_set()
        with self.assertRaises(AccountError) as raised: login.wait(Cancel())
        self.assertEqual(raised.exception.code, 'login_cancelled')
        self.assertIsNone(self.stored)
        self.assertGreaterEqual(min(polls), 5)  # never faster than RFC 8628's five seconds
        login.close()

    def test_code_runs_out(self):
        login = self.login()
        login.start()
        self.clock[0] = 601
        with self.assertRaises(AccountError) as raised: login.wait(self.no_wait())
        self.assertEqual(raised.exception.code, 'login_expired')
        login.close()

    def test_id_token_for_another_client_is_refused(self):
        login = self.login()
        code = login.start()
        self.idp.audience = 'luma-connect-app'
        answer = login.wait(self.no_wait(lambda: self.idp.approve(code['user_code'])))
        with self.assertRaises(AccountError): login.adopt(answer)
        self.assertIsNone(self.stored)

    def test_another_account_on_the_api_is_refused(self):
        login = self.login()
        code = login.start()
        answer = login.wait(self.no_wait(lambda: self.idp.approve(code['user_code'])))
        self.api.subject = 'someone-else'
        with self.assertRaises(AccountError) as raised: login.adopt(answer)
        self.assertEqual(raised.exception.code, 'identity_mismatch')
        # The unverified record is kept pending, never trusted.
        self.assertTrue(self.stored['_pending_verification'])

    def test_verification_address_off_the_issuer_is_refused(self):
        from luma_continuity.login import DeviceLogin
        login = DeviceLogin(self.config, self.api, self.tokens)
        for bad in ('http://id.example.test/device', 'https://evil.example/device', 'https://u:p@id.example.test/x',
                    'https://id.example.test/device#x'):
            with self.subTest(bad), self.assertRaises(AccountError): login._address(bad)
        self.assertEqual(login._address('https://id.example.test/device?user_code=ABCD'), 'https://id.example.test/device?user_code=ABCD')


class LockProbeTests(unittest.TestCase):
    """Connect shown as locked looks again when asked, and refreshes once the keyring is open."""
    def daemon(self, locked):
        from types import SimpleNamespace
        from luma_continuity.daemon import Daemon
        d = Daemon.__new__(Daemon)
        d.closed = False; d.busy = False; d.credentials_pending = False; d.credential_locked = True; d.locked_probe = 0
        d.latest = {'account_status': 'locked'}
        refreshed = []
        d.model = SimpleNamespace(tokens=SimpleNamespace(locked=lambda: locked[0]), refresh=lambda: refreshed.append(1))
        d._schedule = lambda work: (work(), True)[1]
        return d, refreshed

    def test_unlocked_since_refreshes(self):
        d, refreshed = self.daemon([False])
        d._probe_lock()
        self.assertEqual(refreshed, [1]); self.assertFalse(d.credential_locked)

    def test_still_locked_waits_and_is_rate_limited(self):
        locked = [True]
        d, refreshed = self.daemon(locked)
        d._probe_lock(); locked[0] = False; d._probe_lock()
        self.assertEqual(refreshed, [])      # the second look came within ten seconds
        d._probe_lock(force=True)             # the Secret Service changed: look now
        self.assertEqual(refreshed, [1])

    def test_signed_in_is_left_alone(self):
        d, refreshed = self.daemon([False])
        d.latest['account_status'] = 'signed_in'
        d._probe_lock(force=True)
        self.assertEqual(refreshed, [])


if __name__ == '__main__':
    unittest.main()


class DaemonDeviceLoginTests(unittest.TestCase):
    """Connect1.BeginDeviceLogin: the code reaches GetState, the approval is adopted on the worker."""
    def daemon(self, status='signed_out'):
        from types import SimpleNamespace
        from luma_continuity.daemon import Daemon
        d = Daemon.__new__(Daemon)
        d.closed = False; d.busy = False
        d.latest = {'account_status': status}
        d.config = SimpleNamespace(device_client_id='luma-device')
        refreshed = []
        d.model = SimpleNamespace(tokens=object(), api=object(), refresh=lambda: refreshed.append(1))
        signals = []
        d._signal = lambda: signals.append(dict(d.device_login) if d.device_login else None)
        class GLib:
            @staticmethod
            def idle_add(f, *a): f(*a); return 1
            @staticmethod
            def timeout_add(ms, f, *a):
                while f(*a): pass
                return 1
            @staticmethod
            def Variant(kind, value): return (kind, value)
        d.GLib = GLib
        d._schedule = lambda work: (work(), True)[1]
        return d, signals, refreshed

    def call(self, d, method):
        from types import SimpleNamespace
        out = {}
        invocation = SimpleNamespace(return_value=lambda v: out.setdefault('ok', v),
                                     return_dbus_error=lambda name, text: out.setdefault('error', name))
        d._device_login_call(method, invocation)
        return out

    def test_code_then_approval(self):
        from unittest import mock
        import luma_continuity.login as login
        adopted = []
        class Fake:
            def __init__(self, *a, **k): pass
            def start(self): return {'user_code': 'WDJB-MJHT', 'verification_uri': 'https://id.example.test/device',
                                     'verification_uri_complete': 'https://id.example.test/device?user_code=WDJB-MJHT', 'expires_in': 600}
            def wait(self, cancelled): return {'access_token': 'a'}
            def adopt(self, answer): adopted.append(answer)
            def close(self): pass
        d, signals, refreshed = self.daemon()
        with mock.patch.object(login, 'DeviceLogin', Fake), mock.patch('threading.Thread') as thread:
            self.assertIn('ok', self.call(d, 'BeginDeviceLogin'))
            run = thread.call_args.kwargs['target']
            run()
        waiting = next(s for s in signals if s and s['state'] == 'waiting')
        self.assertEqual(waiting['user_code'], 'WDJB-MJHT')
        self.assertNotIn('expires_in', waiting)
        self.assertEqual(adopted, [{'access_token': 'a'}])
        self.assertEqual(refreshed, [1])
        self.assertIsNone(d.device_login)                    # signed in: the code is gone

    def test_refused_when_signed_in_or_locked(self):
        for status in ('signed_in', 'locked'):
            d, _, _ = self.daemon(status)
            self.assertIn('error', self.call(d, 'BeginDeviceLogin'))

    def test_cancel_clears_the_code(self):
        import threading
        d, signals, _ = self.daemon()
        d.device_login = {'state': 'waiting'}; d.device_cancel = threading.Event(); cancel = d.device_cancel
        self.assertIn('ok', self.call(d, 'CancelDeviceLogin'))
        self.assertTrue(cancel.is_set()); self.assertIsNone(d.device_login)
