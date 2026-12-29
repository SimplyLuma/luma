# SPDX-License-Identifier: GPL-3.0-only
"""A window whose surfaces are still loading waits for them; it never closes the browser."""
from types import SimpleNamespace
import unittest
from browser_services import BrowserServices


class ServiceStartupTest(unittest.TestCase):
    def services(self, answers):
        self.answers = list(answers)
        def call(method, params=None, session=None, timeout=15):
            answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if isinstance(answer, Exception):
                raise answer
            return {'result': {'value': answer}}
        services = BrowserServices(SimpleNamespace(on_event=None, call=call), lambda _state: None)
        services.sessions = {'sidebar': 'S'}
        return services

    def test_waits_for_the_host_bridge(self):
        services = self.services([False, False, True])
        services.wait_ready('sidebar', 'chrome://viola/', float('inf'))
        self.assertEqual(self.answers, [True])

    def test_survives_the_first_document_being_replaced(self):
        services = self.services([RuntimeError("{'code': -32000, 'message': 'Execution context was destroyed.'}"), True])
        services.wait_ready('sidebar', 'chrome://viola/', float('inf'))

    def test_another_failure_and_the_deadline_are_still_reported(self):
        with self.assertRaisesRegex(RuntimeError, 'Session'):
            self.services([RuntimeError('Session with given id not found')]).wait_ready(
                'sidebar', 'chrome://viola/', float('inf'))
        with self.assertRaisesRegex(RuntimeError, 'surfaces are unavailable'):
            self.services([False]).wait_ready('sidebar', 'chrome://viola/', 0)


class FirstFrameTest(unittest.TestCase):
    """A new window's first picture may come before its tab has an id."""
    def window(self, state, frame=None):
        from integrated_window import IntegratedWindow
        shown = []
        page = SimpleNamespace(frame=frame)
        def set_frame(texture, metadata):
            page.frame = metadata
            shown.append((texture, metadata['tab_id']))
        page.set_frame, page.clear = set_frame, lambda: setattr(page, 'frame', None)
        window = SimpleNamespace(state=state, page=page, pending_page_frame=None)
        window.present_selected_frame = lambda: IntegratedWindow.present_selected_frame(window)
        window.receive = lambda tab: IntegratedWindow.receive_page_frame(window, 'picture', {'tab_id': tab})
        return window, shown

    def test_is_shown_when_the_state_names_the_tab(self):
        window, shown = self.window(None)
        window.receive('')
        self.assertEqual(shown, [])
        window.state = {'activeTabId': 'tab-1'}
        window.present_selected_frame()
        self.assertEqual(shown, [('picture', 'tab-1')])

    def test_never_replaces_another_tab(self):
        window, shown = self.window({'activeTabId': 'tab-1'}, {'tab_id': 'tab-1'})
        window.receive('')
        window.receive('tab-2')
        self.assertEqual(shown, [])


if __name__ == '__main__':
    unittest.main()
