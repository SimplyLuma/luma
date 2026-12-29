"""A new sign-in puts this computer into the person's own list, once; an old one changes nothing."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from luma_continuity.account import AccountError
from luma_continuity.new_sign_in import FIRST_RETRY, LAST_RETRY, SOON, NewSignIn
from prairie_apps import connect_sync
from prairie_apps.connect_sync import AuthorisationError, ConnectError, HubResponseError, load_identity

HUB = 'https://hub.example.test'
MAYA = {'issuer': 'https://id.example.test/realms/x', 'subject': 'maya', 'session_id': 's1'}
OMAR = {**MAYA, 'subject': 'omar'}


class Hub:
    """The two routes this uses. Everything it was asked, with the body, is kept."""
    def __init__(self):
        self.asked, self.down, self.devices, self.lose, self.answer, self.off = [], False, {}, False, None, []

    def post_json(self, url, payload, *, token=''):
        if '/sync/services/' in url:
            self.off.append((url.rsplit('/', 1)[1], payload['enabled'])); return {}
        self.asked.append((url, payload, token))
        if self.down: raise ConnectError('no route')
        if self.answer: raise HubResponseError(self.answer, 'no')
        assert url == HUB + '/api/hub/connect/devices/self', url
        key = f'device-{len(self.asked)}'
        self.devices[payload['device_id']] = key
        if self.lose: self.lose = False; raise ConnectError('the answer got lost')
        return {'token': key, 'device_id': payload['device_id']}

    def get_json(self, url, *, token='', timeout=None):
        if self.down: raise ConnectError('no route')
        if token not in self.devices.values(): raise HubResponseError(401, 'revoked')
        return {'account': {'id': 1}, 'overview': {'devices': []}}


class Person:
    """One home on a computer: its daemon can be started again."""
    def __init__(self, hub, clock, root):
        self.hub, self.clock, self.root, self.pages, self.notices, self.units = hub, clock, Path(root), 0, 0, 0
        self.env = {'HOME': str(root), 'XDG_DATA_HOME': str(self.root/'data'), 'XDG_STATE_HOME': str(self.root/'state')}
        self.start()

    def start(self):
        def register(**how):
            return connect_sync.register(environment=self.env, http=self.hub, start=lambda: setattr(self, 'units', self.units+1), **how)
        self.new = NewSignIn(HUB, path=self.root/'new-sign-in.json', register=register, name=lambda: 'Study',
                             ask=self.asked, monotonic=lambda: self.clock[0])

    def asked(self, soon):
        if soon: self.pages += 1
        else: self.notices += 1

    def settle(self, identity=MAYA): return self.new.settle(identity, lambda: 'access-'+identity['subject'])
    def device(self): return load_identity(self.env)


class NewSignInTest(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock = Hub(), [1000.0]

    def person(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        return Person(self.hub, self.clock, folder.name)

    def test_a_new_sign_in_registers_once_and_asks_once(self):
        one = self.person(); one.new.begin(MAYA)
        self.assertEqual(os.stat(one.new.path).st_mode & 0o777, 0o600)
        self.assertTrue(one.settle())
        (url, said, token), = self.hub.asked
        self.assertEqual((token, set(said), said['name']), ('access-maya', {'name', 'device_id'}, 'Study'))     # nothing else is told
        self.assertEqual((one.device().hub, one.device().token), (HUB, 'device-1'))
        for _ in range(3): self.assertFalse(one.settle())
        self.assertEqual((len(self.hub.asked), one.pages, one.units), (1, 1, 1))
        self.assertFalse(one.new.path.exists())
        self.assertTrue(self.hub.off); self.assertFalse(any(on for _name, on in self.hub.off))      # and what could be sent is off

    def test_a_sign_in_from_before_changes_nothing(self):
        one = self.person()
        self.assertFalse(one.settle()); one.start(); self.assertFalse(one.settle())
        self.assertEqual((self.hub.asked, one.device(), one.pages), ([], None, 0))

    def test_offline_it_is_tried_again_quietly_and_less_and_less(self):
        one = self.person(); one.new.begin(MAYA); self.hub.down = True
        self.assertFalse(one.settle()); self.assertFalse(one.settle())
        self.assertEqual(len(self.hub.asked), 1)
        self.clock[0] += FIRST_RETRY+1; one.settle(); self.clock[0] += FIRST_RETRY+1; one.settle()
        self.assertEqual(len(self.hub.asked), 2)
        one.new.tries = 12; self.clock[0] += 9999; one.settle(); self.assertLessEqual(one.new.next-self.clock[0], LAST_RETRY)
        one.start()                                     # and after a restart
        self.hub.down = False
        self.assertTrue(one.settle()); self.assertEqual(one.pages, 1)
        self.assertEqual(len({said['device_id'] for _u, said, _t in self.hub.asked if said}), 1)

    def test_much_later_no_page_opens_over_somebodys_work(self):
        one = self.person(); one.new.begin(MAYA); self.hub.down = True; one.settle()
        self.clock[0] += SOON+1; self.hub.down = False
        self.assertTrue(one.settle()); self.assertEqual((one.pages, one.notices), (0, 1))

    def test_a_lost_answer_makes_no_second_device(self):
        one = self.person(); one.new.begin(MAYA); self.hub.lose = True
        self.assertFalse(one.settle()); self.clock[0] += 60
        self.assertTrue(one.settle()); self.assertEqual(len(self.hub.devices), 1)

    def test_a_refusal_doesnt_end_the_sign_in_or_ask_all_the_time(self):
        for status in (401, 409, 429, 500):
            one = self.person(); one.new.begin(MAYA); self.hub.answer, self.hub.asked = status, []
            self.assertFalse(one.settle()); self.assertFalse(one.settle())
            self.assertEqual((len(self.hub.asked), one.device(), one.new.owed), (1, None, True))

    def test_removed_from_the_list_a_restart_doesnt_put_it_back_and_a_new_sign_in_does(self):
        one = self.person(); one.new.begin(MAYA); one.settle(); before = one.device().device_id
        self.hub.devices.clear(); self.hub.asked.clear()
        one.start(); self.assertFalse(one.settle())
        self.assertEqual(self.hub.asked, [])
        one.new.begin(MAYA); self.assertTrue(one.settle())
        self.assertNotEqual(one.device().device_id, before); self.assertEqual(one.pages, 2)

    def test_signed_in_again_while_it_is_there_makes_no_second_one(self):
        one = self.person(); one.new.begin(MAYA); one.settle(); before = one.device()
        one.new.begin(MAYA); self.assertFalse(one.settle())
        self.assertEqual((one.device(), len(self.hub.devices), one.pages), (before, 1, 1))

    def test_signed_out_before_it_was_told_nothing_is_told(self):
        one = self.person(); one.new.begin(MAYA); one.new.forget()
        self.assertFalse(one.settle()); one.start(); self.assertFalse(one.settle())
        self.assertEqual(self.hub.asked, [])

    def test_the_note_is_only_for_who_signed_in(self):
        one = self.person(); one.new.begin(MAYA)
        self.assertFalse(one.settle(OMAR)); self.assertFalse(one.settle(MAYA))
        self.assertEqual((self.hub.asked, one.new.path.exists()), ([], False))
        one.new.path.write_text('{"device_id": 3}'); one.start(); self.assertFalse(one.settle())
        self.assertFalse(one.new.path.exists())

    def test_two_people_on_one_computer_are_two_devices(self):
        maya, omar = self.person(), self.person()
        maya.new.begin(MAYA); omar.new.begin(OMAR)
        self.assertTrue(maya.settle(MAYA)); self.assertTrue(omar.settle(OMAR))
        self.assertNotEqual(maya.device().device_id, omar.device().device_id)
        self.assertEqual([t for _u, _s, t in self.hub.asked], ['access-maya', 'access-omar'])

    def test_no_account_token_no_device(self):
        one = self.person(); one.new.begin(MAYA)
        def gone(): raise AccountError('credential_unavailable')
        self.assertFalse(one.new.settle(MAYA, gone)); self.assertTrue(one.new.owed); self.assertEqual(self.hub.asked, [])

class AfterCoverTest(unittest.TestCase):
    """The page waits for setup's last frame to go, and a session without one doesn't wait."""
    def run_with(self, *states):
        from luma_continuity import new_sign_in
        class Failed(Exception): pass
        class GLib:
            Error, SOURCE_REMOVE = Failed, False
            Variant = staticmethod(lambda _kind, value: value); VariantType = staticmethod(lambda kind: kind)
            removed = []
            timeout_add_seconds = staticmethod(lambda _s, _then, *_a: 7)
            source_remove = staticmethod(lambda number: GLib.removed.append(number))
        class Gio:
            class DBusCallFlags: NONE = 0
            class DBusSignalFlags: NONE = 0
        states = list(states); self.asked = 0; test = self
        class Bus:
            signal = None
            def call_sync(self, _name, _path, _interface, method, *_a):
                if method == 'GetUnit' and not states: raise Failed()
                answer = {'GetUnit': '/unit', 'Get': states[0] if states else ''}.get(method)
                return type('V', (), {'unpack': lambda _s: (answer,)})()
            def signal_subscribe(self, *args): self.signal = args[-1]; return 3
            def signal_unsubscribe(self, _number): self.signal = None
        bus = Bus()
        def then(): test.asked += 1
        new_sign_in.after_cover(bus, then, Gio, GLib)
        return bus, states, GLib

    def test_no_first_desktop(self):
        self.run_with(); self.assertEqual(self.asked, 1)

    def test_gone_already(self):
        bus, _states, _glib = self.run_with('inactive'); self.assertEqual((self.asked, bus.signal), (1, None))

    def test_still_there(self):
        bus, states, glib = self.run_with('active'); self.assertEqual(self.asked, 0)
        bus.signal(); self.assertEqual(self.asked, 0)
        states[0] = 'inactive'; bus.signal()
        self.assertEqual((self.asked, bus.signal, glib.removed), (1, None, [7]))


if __name__ == '__main__': unittest.main()
