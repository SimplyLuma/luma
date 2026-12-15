# SPDX-License-Identifier: GPL-3.0-only
import json
import shutil
import subprocess
from types import SimpleNamespace
import unittest
import gi
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk
from native_fullscreen import BINDING, EXIT, LISTENER, WORLD, NativeFullscreen, fullscreen_report
from test_native_page_editing import bound, page_input



# The listener in a frame of a minimal document: TOP says whether it is the
# top frame, FULLSCREEN is the document's fullscreenElement. Prints every report.
LISTENER_HARNESS = """
const doc = {addEventListener() {}, fullscreenElement: %s};
globalThis.window = globalThis;
window.top = %s ? window : {};
globalThis.document = doc;
const reports = [];
globalThis.%s = payload => reports.push(payload);
%s;
console.log(JSON.stringify(reports));
"""


def listener_reports(top, fullscreen):
    script = LISTENER_HARNESS % ('{}' if fullscreen else 'null', 'true' if top else 'false',
                                 BINDING, LISTENER)
    out = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class Window(Gtk.Window):
    def __init__(self):
        super().__init__()
        self.states = []
        self.page_input = bound(page_input())
        self.page = self.page_input.page
        self.responsive = SimpleNamespace(page_fullscreen=lambda active: self.states.append(('chrome', active)))
        self.window_fullscreen = False
        self.immersive = False

    def set_immersive_fullscreen(self, enabled=True):
        self.immersive = enabled

    def fullscreen(self):
        self.window_fullscreen = True
        self.states.append(('window', True))

    def unfullscreen(self):
        self.window_fullscreen = False
        self.states.append(('window', False))
        self.notify('fullscreened')

    def is_fullscreen(self):
        return self.window_fullscreen


class FullscreenTest(unittest.TestCase):
    def setUp(self):
        self.window = Window()
        self.fullscreen = NativeFullscreen(self.window)

    def tearDown(self):
        self.window.destroy()

    def report(self, payload, session='active'):
        return {'method': 'Runtime.bindingCalled', 'sessionId': session,
                'params': {'name': BINDING, 'payload': payload}}

    def test_reports_are_this_pages_binding_only(self):
        self.assertEqual(fullscreen_report(self.report('enter'), 'active'), 'enter')
        self.assertEqual(fullscreen_report(self.report('leave'), 'active'), 'leave')
        self.assertIsNone(fullscreen_report(self.report('enter', session='other'), 'active'))
        self.assertIsNone(fullscreen_report(self.report('open'), 'active'))

    def test_listener_is_installed_in_an_isolated_world(self):
        self.fullscreen.attached('active')
        requests = self.window.page_input.requests
        self.assertEqual(requests[0][1], {'name': BINDING, 'executionContextName': WORLD})
        self.assertEqual(requests[-1][1]['worldName'], WORLD)

    def test_window_drops_its_frame_while_fullscreen(self):
        self.assertTrue(self.window.immersive)

    def test_page_fullscreen_fills_the_window_and_returns(self):
        self.fullscreen.event(self.report('enter'))
        self.assertEqual(self.window.states, [('chrome', True), ('window', True)])
        self.assertFalse(self.window.page_input.wants_text())   # no keyboard over the video
        self.fullscreen.event(self.report('enter'))
        self.fullscreen.event(self.report('leave'))
        self.assertEqual(self.window.states[2:], [('chrome', False), ('window', False)])
        self.assertTrue(self.window.page_input.wants_text())
        # Leaving at the page's request does not ask the page to leave again.
        self.assertNotIn('Runtime.evaluate', [call[0] for call in self.window.page_input.requests])

    def test_leaving_from_outside_asks_the_page_to_exit(self):
        self.fullscreen.event(self.report('enter'))
        self.window.window_fullscreen = False
        self.window.notify('fullscreened')
        self.assertEqual(self.window.page_input.requests[-1],
                         ('Runtime.evaluate', {'expression': EXIT, 'awaitPromise': True}, 'active'))
        self.assertEqual(self.window.states[-2:], [('chrome', False), ('window', False)])
        self.assertFalse(self.fullscreen.active)

    def test_escape_leaves_and_is_otherwise_the_pages(self):
        self.assertFalse(self.fullscreen.key_pressed(None, Gdk.KEY_Escape, 0, 0))
        self.fullscreen.event(self.report('enter'))
        self.assertTrue(self.fullscreen.key_pressed(None, Gdk.KEY_Escape, 0, 0))
        self.assertFalse(self.fullscreen.active)

    def test_another_page_ends_fullscreen(self):
        self.fullscreen.event(self.report('enter'))
        self.fullscreen.session_changed()
        self.assertEqual(self.window.states[-2:], [('chrome', False), ('window', False)])


    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_every_new_top_document_reports_its_state(self):
        self.assertEqual(listener_reports(top=True, fullscreen=False), ['leave'])
        self.assertEqual(listener_reports(top=True, fullscreen=True), ['enter'])
        self.assertEqual(listener_reports(top=False, fullscreen=False), [])

    def test_a_page_left_while_fullscreen_gives_the_chrome_back(self):
        # Back (Alt+Left) or a navigation keeps the session; the old page's
        # fullscreenchange never fires, the new page reports "leave" on load.
        self.fullscreen.event(self.report('enter'))
        self.fullscreen.event(self.report('leave'))
        self.assertEqual(self.window.states, [('chrome', True), ('window', True),
                                              ('chrome', False), ('window', False)])
        self.assertFalse(self.window.is_fullscreen())
        # An ordinary page load's "leave" changes nothing.
        self.fullscreen.event(self.report('leave'))
        self.assertEqual(len(self.window.states), 4)

if __name__ == '__main__':
    unittest.main()
