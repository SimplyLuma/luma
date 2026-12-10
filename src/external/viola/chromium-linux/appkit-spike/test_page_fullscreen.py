# SPDX-License-Identifier: GPL-3.0-only
import unittest
from unittest.mock import Mock
import gi
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk
from page_fullscreen import BINDING, WORLD, PageFullscreen


class FullscreenTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.window.is_fullscreen.return_value = False
        self.window.submit.side_effect = lambda work: work()
        self.engine = self.window.page_input.engine
        self.state = PageFullscreen(self.window)
        self.state.attached('page-1')

    def binding(self, payload, session='page-1'):
        self.state.event({'method': 'Runtime.bindingCalled', 'sessionId': session,
                          'params': {'name': BINDING, 'payload': payload}})

    def hidden(self):
        return [call.args[0] for call in self.window.responsive.set_page_fullscreen.call_args_list]

    def immersive(self):
        return [call.args[0] for call in self.window.set_immersive.call_args_list]

    def exits(self):
        return [call.args[2] for call in self.engine.request.call_args_list]

    def test_attach_watches_documents_in_an_isolated_world(self):
        methods = [(call.args[0], call.args[1], call.args[2])
                   for call in self.window.page_input.page_requests.call.call_args_list]
        self.assertIn(('Runtime.addBinding', {'name': BINDING, 'executionContextName': WORLD}, 'page-1'),
                      methods)
        script = next(params for method, params, _ in methods
                      if method == 'Page.addScriptToEvaluateOnNewDocument')
        self.assertEqual((script['worldName'], script['runImmediately']), (WORLD, True))
        self.assertIn('fullscreenchange', script['source'])

    def test_page_enter_hides_chrome_and_page_exit_restores_without_exiting_twice(self):
        self.binding('1')
        self.assertEqual((self.hidden(), self.immersive()), ([True], [True]))
        self.binding('1')
        self.binding('0')
        self.assertEqual((self.hidden(), self.immersive()), ([True, False], [True, False]))
        self.assertEqual(self.exits(), [])

    def test_other_sessions_and_bindings_are_ignored(self):
        self.binding('1', session='page-2')
        self.state.event({'method': 'Runtime.bindingCalled', 'sessionId': 'page-1',
                          'params': {'name': 'other', 'payload': '1'}})
        self.assertEqual((self.hidden(), self.immersive()), ([], []))

    def test_escape_exits_page_and_document_other_keys_pass(self):
        self.assertFalse(self.state.key(None, Gdk.KEY_Escape, 0, 0))
        self.binding('1')
        self.assertFalse(self.state.key(None, Gdk.KEY_a, 0, 0))
        self.assertTrue(self.state.key(None, Gdk.KEY_Escape, 0, 0))
        self.assertEqual((self.hidden(), self.immersive(), self.exits()),
                         ([True, False], [True, False], ['page-1']))

    def test_window_leaving_full_screen_restores_chrome_and_exits_document(self):
        self.binding('1')
        self.window.is_fullscreen.return_value = True
        self.state.fullscreened()
        self.assertEqual(self.hidden(), [True])
        self.window.is_fullscreen.return_value = False
        self.state.fullscreened()
        self.assertEqual((self.hidden(), self.exits()), ([True, False], ['page-1']))
        # The window already left: leaving immersive is still asked once.
        self.assertEqual(self.immersive(), [True, False])
        self.state.fullscreened()
        self.assertEqual(self.immersive(), [True, False])

    def test_tab_switch_exits_the_old_session(self):
        self.binding('1')
        self.state.session_changed()
        self.state.attached('page-2')
        self.assertEqual((self.hidden(), self.exits()), ([True, False], ['page-1']))
        self.state.tab_changed()
        self.assertEqual(self.exits(), ['page-1'])

    def test_main_frame_navigation_ends_page_full_screen(self):
        self.binding('1')
        self.state.event({'method': 'Page.frameNavigated', 'sessionId': 'page-1',
                          'params': {'frame': {'id': 'child', 'parentId': 'main'}}})
        self.assertEqual(self.hidden(), [True])
        self.state.event({'method': 'Page.frameNavigated', 'sessionId': 'page-1',
                          'params': {'frame': {'id': 'main'}}})
        self.assertEqual(self.hidden(), [True, False])

    def test_browser_full_screen_keeps_chrome_and_survives_a_page_round_trip(self):
        self.state.toggle()
        self.assertEqual((self.hidden(), self.immersive()), ([], [True]))
        self.binding('1')
        self.binding('0')
        self.assertEqual((self.hidden(), self.immersive()), ([True, False], [True]))
        self.state.toggle()
        self.assertEqual(self.immersive(), [True, False])

    def test_browser_command_during_page_full_screen_leaves_it(self):
        self.binding('1')
        self.state.toggle()
        self.assertEqual((self.hidden(), self.immersive(), self.exits()),
                         ([True, False], [True, False], ['page-1']))

    def test_f11_toggles_browser_full_screen(self):
        self.assertTrue(self.state.key(None, Gdk.KEY_F11, 0, 0))
        self.assertFalse(self.state.key(None, Gdk.KEY_F11, 0, Gdk.ModifierType.CONTROL_MASK))
        self.assertTrue(self.state.key(None, Gdk.KEY_F11, 0, 0))
        self.assertEqual(self.immersive(), [True, False])

    def test_older_kit_pairs_immersive_with_window_full_screen(self):
        window = Mock(spec=['connect', 'is_fullscreen', 'set_immersive_fullscreen', 'fullscreen',
                            'unfullscreen', 'responsive', 'page_input', 'submit'])
        window.is_fullscreen.return_value = False
        state = PageFullscreen(window)
        state.toggle()
        state.toggle()
        self.assertEqual([call[0] for call in window.method_calls if call[0] in (
            'set_immersive_fullscreen', 'fullscreen', 'unfullscreen')],
            ['set_immersive_fullscreen', 'fullscreen', 'unfullscreen', 'set_immersive_fullscreen'])
        self.assertEqual([call.args for call in window.set_immersive_fullscreen.call_args_list],
                         [(True,), (False,)])


if __name__ == '__main__':
    unittest.main()
