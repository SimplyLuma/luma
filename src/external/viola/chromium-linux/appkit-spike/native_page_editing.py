# SPDX-License-Identifier: GPL-3.0-only
"""The page asks for text input (the on-screen keyboard) only while it edits text.

The host gives the page an input method whenever the page widget has focus,
and a touch shell raises its keyboard for any focused text input: tapping a
video's controls opened the keyboard. An isolated-world listener reports
whether the page's focused element takes text, and the host enables its input
method only then.

A text field inside a web component is found through open shadow roots. Focus
inside a cross-origin frame is not visible from the top document; such a frame
counts as editable, so a sign-in form embedded from another site still gets
its keyboard.
"""
from __future__ import annotations

BINDING = 'violaPageEditing'
WORLD = 'viola-page-editing'
LISTENER = """(() => {
  if (window.__violaPageEditing) return;
  window.__violaPageEditing = true;
  const noText = new Set(['button', 'checkbox', 'color', 'file', 'hidden', 'image',
                          'radio', 'range', 'reset', 'submit']);
  const editable = doc => {
    for (let depth = 0; doc && depth < 8; depth++) {
      if (doc.designMode === 'on') return true;
      let el = doc.activeElement;
      // activeElement stops at a web component's shadow host; an open shadow
      // root names its own focused element.
      while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
      if (!el) return false;
      if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
        let inner = null;
        try { inner = el.contentDocument; } catch (e) {}
        if (!inner) return true;          // another site's frame: assume text
        doc = inner;
        continue;
      }
      if (el.isContentEditable || el.tagName === 'TEXTAREA') return true;
      if (el.tagName === 'INPUT') return !noText.has((el.type || 'text').toLowerCase());
      return false;
    }
    return false;
  };
  let top = null;
  try { top = window.top.document; } catch (e) {}
  if (!top) return;                       // a cross-origin frame cannot judge the page
  let queued = false;
  const report = () => {
    if (queued) return;
    queued = true;
    setTimeout(() => { queued = false; %s(editable(top) ? 'text' : 'none'); }, 0);
  };
  for (const name of ['focusin', 'focusout'])
    document.addEventListener(name, report, true);
  // A frame from another site takes and gives back focus without a focusin
  // here: only the window's own blur and focus say so.
  for (const name of ['blur', 'focus'])
    window.addEventListener(name, report);
  if (window === window.top) report();
})()""" % BINDING


def editing_report(event, session):
    """True, False or None for one engine event and the page's session."""
    if (event.get('method') != 'Runtime.bindingCalled' or not session
            or event.get('sessionId') != session):
        return None
    params = event.get('params') or {}
    if params.get('name') != BINDING:
        return None
    return {'text': True, 'none': False}.get(params.get('payload'))


class NativePageEditing:
    def __init__(self, window):
        self.window = window

    @property
    def page_input(self):
        return self.window.page_input

    def attached(self, session):
        requests = self.page_input.page_requests
        requests.call('Runtime.addBinding', {'name': BINDING, 'executionContextName': WORLD},
                      session, lambda _result: None)
        requests.call('Runtime.enable', {}, session, lambda _result: None)
        requests.call('Page.addScriptToEvaluateOnNewDocument', {
            'source': LISTENER, 'worldName': WORLD, 'runImmediately': True},
            session, lambda _result: None)

    def session_changed(self):
        # Until the new page reports, keep the old behaviour: text input on.
        self.page_input.set_page_editing(True)

    def event(self, event):
        report = editing_report(event, self.page_input.session)
        if report is not None:
            self.page_input.set_page_editing(report)
        return False
