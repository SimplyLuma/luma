# SPDX-License-Identifier: GPL-3.0-only
import unittest
from types import SimpleNamespace
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk
from engine_pipe import security_key_flags
from native_footer import BAR_PROMPTS
from native_security_key import FAILURES, SecurityKeyPanel, describe, is_security_key
from responsive_chrome import ResponsiveChrome


def step(name, number=1, **values):
    return {'id': f'r.{number}', 'request': 'r', 'type': 'security-key', 'step': name, 'site': 'example.test',
            'create': False, 'identify': False, 'present': False, 'failed': name in FAILURES, 'again': False, **values}


class SecurityKeyPanelTest(unittest.TestCase):
    def panel(self, prompt):
        self.answers = []
        panel = SecurityKeyPanel(prompt, self.answers.append)
        self.assertEqual(self.answers.pop(), {'id': prompt['id'], 'decision': 'shown'})
        return panel

    def test_insert_then_touch(self):
        panel = self.panel(step('touch'))
        self.assertIn('Insert', panel.lines[0].get_label())
        panel.update(step('touch', 2, present=True))
        self.assertNotIn('Insert', panel.lines[0].get_label())
        self.assertEqual(self.answers, [{'id': 'r.2', 'decision': 'shown'}])
        self.assertIsNone(panel.accept_button)

    def test_a_site_that_asks_for_the_model_is_named(self):
        self.assertEqual(len(describe(step('touch', create=True))[1]), 1)
        self.assertIn('example.test', describe(step('touch', create=True, identify=True))[1][1])

    def test_a_pin_is_sent_once_and_forgotten(self):
        panel = self.panel(step('pin', tries=8))
        self.assertFalse(panel.pin.entry.get_visibility())
        panel.submit()
        self.assertEqual(self.answers, [])
        panel.pin.set_text('1234')
        panel.submit()
        panel.submit()
        self.assertEqual(self.answers, [{'id': 'r.1', 'decision': 'pin', 'pin': '1234'}])
        self.assertEqual(panel.pin.text, '')
        panel.cancel()
        self.assertEqual(self.answers[1:], [{'id': 'r.1', 'decision': 'dismiss'}])

    def test_a_wrong_pin_says_how_many_tries_are_left(self):
        panel = self.panel(step('pin', tries=8))
        panel.pin.set_text('9999')
        panel.submit()
        panel.update(step('pin', 2, error='wrong', tries=7))
        self.assertIn('7 tries', panel.lines[0].get_label())
        self.assertTrue(panel.pin.get_sensitive())
        self.assertIn('1 try', describe(step('pin', error='wrong', tries=1))[1][0])

    def test_a_new_pin_is_checked_before_it_is_sent(self):
        panel = self.panel(step('pin-new', minimum=6))
        for first, second in (('12345', '12345'), ('123456', '123457'), ('1' * 64, '1' * 64)):
            panel.pin.set_text(first)
            panel.repeat.set_text(second)
            panel.submit()
        self.assertEqual(self.answers, [])
        panel.pin.set_text('123456')
        panel.repeat.set_text('123456')
        panel.submit()
        self.assertEqual(self.answers, [{'id': 'r.1', 'decision': 'pin', 'pin': '123456'}])

    def test_an_account_is_chosen_by_its_place(self):
        accounts = [{'name': 'a@example.test', 'display': 'A'}, {'name': 'b@example.test', 'display': ''}]
        panel = self.panel(step('account', accounts=accounts))
        panel.rows[1].emit('clicked')
        panel.rows[0].emit('clicked')
        self.assertEqual(self.answers, [{'id': 'r.1', 'decision': 'account', 'index': 1}])

    def test_return_does_not_cancel_while_the_key_is_waited_for(self):
        panel = self.panel(step('touch'))
        window = Gtk.Window(child=panel)
        window.present()
        self.addCleanup(window.destroy)
        self.assertTrue(panel.grab_focus())
        self.assertIs(window.get_focus(), panel.heading)
        self.assertTrue(panel.get_state_flags() & Gtk.StateFlags.FOCUS_WITHIN)
        panel.update(step('pin', 2))
        panel.grab_focus()
        self.assertTrue(window.get_focus().is_ancestor(panel.pin))
        panel.pin.set_text('1234')
        panel.submit()
        self.assertIs(window.get_focus(), panel.heading)

    def test_escape_cancels_once(self):
        panel = self.panel(step('touch'))
        self.assertTrue(panel._key(None, Gdk.KEY_Escape, 0, 0))
        panel.cancel()
        self.assertEqual(self.answers, [{'id': 'r.1', 'decision': 'dismiss'}])

    def test_every_failure_has_words_and_an_end(self):
        for name in FAILURES:
            title, lines = describe(step(name))
            self.assertTrue(title and lines[0])
            panel = self.panel(step(name, again=name == 'not-registered'))
            self.assertEqual(panel.cancel_button.get_label(), 'Close')
            self.assertEqual(panel.accept_button is not None, name == 'not-registered')

    def test_only_this_notice(self):
        self.assertTrue(is_security_key(step('touch')))
        self.assertFalse(is_security_key({'id': 'x', 'type': 'login'}))
        self.assertFalse(is_security_key({'id': 'x', 'type': 'security-key'}))
        self.assertFalse(is_security_key(None))
        self.assertIn('security-key', BAR_PROMPTS)


class SecurityKeyFlowTest(unittest.TestCase):
    """The bar keeps one panel for the steps of a request."""

    def setUp(self):
        self.sent, self.grown = [], []
        center = SimpleNamespace(grown=None)

        def grow(name, panel, on_fold=None):
            center.grown = name
            self.grown.append(panel)
        center.grow, center.fold = grow, lambda: setattr(center, 'grown', None)
        chrome = SimpleNamespace(host=SimpleNamespace(state={}, send=lambda *message: self.sent.append(message)),
                                 center=center, signin=None, signin_answered=None, panel=None,
                                 reveal_bar=lambda: None, signin_folded=lambda: None,
                                 links=SimpleNamespace(prompt=lambda prompt: prompt))
        chrome.end_security_key = lambda panel: ResponsiveChrome.end_security_key(chrome, panel)
        chrome.answer_security_key = lambda answer: ResponsiveChrome.answer_security_key(chrome, answer)
        self.chrome = chrome

    def show(self, prompt):
        self.chrome.host.state = {'permissionPrompt': prompt}
        ResponsiveChrome.sync_signin(self.chrome)

    def test_steps_change_one_panel_until_the_engine_ends_it(self):
        self.show(step('touch'))
        self.show(step('pin', 2, tries=8))
        self.chrome.signin.pin.set_text('1234')
        self.chrome.signin.submit()
        self.assertEqual(self.chrome.center.grown, 'signin')
        self.show(step('touch-again', 3))
        self.show(None)
        self.assertEqual(len(self.grown), 1)
        self.assertIsNone(self.chrome.center.grown)
        self.assertEqual([message[1]['decision'] for message in self.sent], ['shown', 'shown', 'pin', 'shown'])

    def test_cancel_folds_and_stays_folded(self):
        self.show(step('touch'))
        self.chrome.signin.cancel()
        self.assertIsNone(self.chrome.center.grown)
        ResponsiveChrome.sync_signin(self.chrome)
        self.assertEqual(len(self.grown), 1)
        self.assertEqual(self.sent[-1], ('permission:respond', {'id': 'r.1', 'decision': 'dismiss'}))


class SecurityKeyFlagsTest(unittest.TestCase):
    def test_webauthn_needs_a_host_that_hands_over_keys(self):
        self.assertEqual(security_key_flags(False), ['--disable-blink-features=AutomationControlled,WebAuth'])
        self.assertEqual(security_key_flags(True),
                         ['--disable-blink-features=AutomationControlled', '--viola-host-security-keys'])


if __name__ == '__main__':
    unittest.main()
