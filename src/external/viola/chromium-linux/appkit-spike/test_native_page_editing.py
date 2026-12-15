# SPDX-License-Identifier: GPL-3.0-only
import json
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from native_page_editing import BINDING, LISTENER, WORLD, NativePageEditing, editing_report
from page_input import PageInput


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name,) + args)


def page_input(focused=True, attached=True):
    ime = Recorder()
    keys = SimpleNamespace(context=ime if attached else None)
    keys.get_im_context = lambda: keys.context
    keys.set_im_context = lambda context: setattr(keys, 'context', context)
    requests = []
    return SimpleNamespace(ime=ime, text_keys=keys, page=SimpleNamespace(has_focus=lambda: focused),
                           session='active', requests=requests,
                           page_requests=SimpleNamespace(call=lambda *args: requests.append(args[:3])))


def bound(stub):
    for name in ('wants_text', 'apply_text_input', 'set_page_editing'):
        setattr(stub, name, getattr(PageInput, name).__get__(stub))
    return stub



# The listener against a minimal top document whose focused element is
# FOCUSED (a JavaScript expression); prints what it reports.
LISTENER_HARNESS = """
const doc = {designMode: 'off', addEventListener() {}};
globalThis.window = globalThis;
window.top = window;
window.addEventListener = (name, listener) => { (window.heard ??= {})[name] = listener; };
window.document = doc;
globalThis.document = doc;
globalThis.%s = payload => console.log(JSON.stringify(payload));
doc.activeElement = %s;
%s;
"""


def listener_reports(focused):
    script = LISTENER_HARNESS % (BINDING, focused, LISTENER)
    out = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class PageEditingTest(unittest.TestCase):
    def report(self, payload, session='active', name=BINDING):
        return {'method': 'Runtime.bindingCalled', 'sessionId': session,
                'params': {'name': name, 'payload': payload}}

    def test_reports_are_this_pages_binding_only(self):
        self.assertIs(editing_report(self.report('text'), 'active'), True)
        self.assertIs(editing_report(self.report('none'), 'active'), False)
        self.assertIsNone(editing_report(self.report('text', session='other'), 'active'))
        self.assertIsNone(editing_report(self.report('text', name='violaNativeStateProbe'), 'active'))
        self.assertIsNone(editing_report(self.report('maybe'), 'active'))
        self.assertIsNone(editing_report(self.report('text'), None))

    def test_listener_is_installed_in_an_isolated_world(self):
        stub = bound(page_input())
        NativePageEditing(SimpleNamespace(page_input=stub)).attached('active')
        self.assertEqual([call[0] for call in stub.requests],
                         ['Runtime.addBinding', 'Runtime.enable', 'Page.addScriptToEvaluateOnNewDocument'])
        self.assertEqual(stub.requests[0][1], {'name': BINDING, 'executionContextName': WORLD})
        script = stub.requests[2][1]
        self.assertEqual((script['worldName'], script['runImmediately']), (WORLD, True))

    def test_no_text_detaches_the_input_method_so_gtk_cannot_enable_it(self):
        stub = bound(page_input())
        editing = NativePageEditing(SimpleNamespace(page_input=stub))
        editing.event(self.report('none'))
        self.assertIsNone(stub.text_keys.context)
        self.assertEqual(stub.ime.calls, [('focus_out',), ('reset',)])
        editing.event(self.report('text'))
        self.assertIs(stub.text_keys.context, stub.ime)
        self.assertEqual(stub.ime.calls[-1], ('focus_in',))

    def test_unfocused_page_gets_its_method_back_without_focusing_it(self):
        stub = bound(page_input(focused=False))
        stub.set_page_editing(False)
        stub.ime.calls.clear()
        stub.set_page_editing(True)
        self.assertIs(stub.text_keys.context, stub.ime)
        self.assertEqual(stub.ime.calls, [])

    def test_a_new_page_starts_with_text_input_until_it_reports(self):
        stub = bound(page_input())
        editing = NativePageEditing(SimpleNamespace(page_input=stub))
        editing.event(self.report('none'))
        editing.session_changed()
        self.assertTrue(stub.wants_text())
        self.assertIs(stub.text_keys.context, stub.ime)


    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_listener_finds_text_fields_inside_open_shadow_roots(self):
        field = "{tagName: 'INPUT', type: 'search'}"
        button = "{tagName: 'BUTTON'}"
        self.assertEqual(listener_reports(field), 'text')
        self.assertEqual(listener_reports(button), 'none')
        # activeElement stops at the web component's host.
        host = "{tagName: 'SEARCH-BOX', shadowRoot: {activeElement: %s}}"
        self.assertEqual(listener_reports(host % field), 'text')
        self.assertEqual(listener_reports(host % (host % field)), 'text')
        self.assertEqual(listener_reports(host % button), 'none')
        self.assertEqual(listener_reports("{tagName: 'SEARCH-BOX', shadowRoot: {activeElement: null}}"),
                         'none')

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_another_sites_frame_taking_focus_is_reported(self):
        # No focusin reaches the top document then, only the window's blur.
        script = LISTENER_HARNESS % (BINDING, "{tagName: 'BODY'}", LISTENER) + """
setTimeout(() => {
  doc.activeElement = {tagName: 'IFRAME', get contentDocument() { throw new Error('cross-origin'); }};
  window.heard.blur();
  setTimeout(() => { doc.activeElement = {tagName: 'BODY'}; window.heard.focus(); }, 5);
}, 5);
"""
        out = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
        self.assertEqual([json.loads(line) for line in out.stdout.split()], ['none', 'text', 'none'])


if __name__ == '__main__':
    unittest.main()
