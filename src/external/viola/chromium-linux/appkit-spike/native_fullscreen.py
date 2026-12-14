# SPDX-License-Identifier: GPL-3.0-only
"""A page's own fullscreen (the Fullscreen API: a video, a game) fills Viola's window.

The engine keeps a page's fullscreen request to itself, so the host listens
for the page's ``fullscreenchange`` and follows it: the native window goes
fullscreen and the browser chrome steps aside, so the page has the screen;
leaving fullscreen in the page puts both back. Leaving it from outside (the
window unfullscreened by the compositor, Esc) asks the page to exit too.

The listener and its binding live in an isolated world: they share the page's
DOM, so they see its real fullscreen state, but page scripts cannot call the
binding to put the window in fullscreen without the page's own user gesture.
"""
from __future__ import annotations

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk

BINDING = 'violaPageFullscreen'
WORLD = 'viola-page-fullscreen'
# Runs in every frame of the isolated world; only the top document reports:
# an iframe's fullscreen (an embedded player) also changes the top document's
# fullscreenElement and fires fullscreenchange there. Every new top document
# reports its state once: a page left while fullscreen (back, a link, a
# redirect) never fires fullscreenchange, and the new page's "leave" puts the
# window and the chrome back.
LISTENER = """(() => {
  if (window !== window.top || window.__violaPageFullscreen) return;
  window.__violaPageFullscreen = true;
  const report = () => %s(document.fullscreenElement ? 'enter' : 'leave');
  document.addEventListener('fullscreenchange', report, true);
  report();
})()""" % BINDING
EXIT = 'document.fullscreenElement ? document.exitFullscreen().then(() => true, () => false) : false'


def fullscreen_report(event, session):
    """'enter', 'leave' or None for one engine event and the page's session."""
    if (event.get('method') != 'Runtime.bindingCalled' or not session
            or event.get('sessionId') != session):
        return None
    params = event.get('params') or {}
    if params.get('name') != BINDING:
        return None
    payload = params.get('payload')
    return payload if payload in ('enter', 'leave') else None


class NativeFullscreen:
    def __init__(self, window):
        self.window = window
        self.active = False
        self.leaving = False
        # Desktop: no title row, gutter, corners or shadow around the page
        # while it is fullscreen (Luma AppKit, API level 18).
        window.set_immersive_fullscreen(True)
        window.connect('notify::fullscreened', self.window_fullscreened)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.key_pressed)
        window.add_controller(keys)

    @property
    def page_input(self):
        return self.window.page_input

    def attached(self, session):
        """A page session is attached: install the isolated listener in it."""
        requests = self.page_input.page_requests
        requests.call('Runtime.addBinding', {'name': BINDING, 'executionContextName': WORLD},
                      session, lambda _result: None)
        # Chromium installs bindings, and reports their calls, only while the
        # session has Runtime enabled.
        requests.call('Runtime.enable', {}, session, lambda _result: None)
        requests.call('Page.addScriptToEvaluateOnNewDocument', {
            'source': LISTENER, 'worldName': WORLD, 'runImmediately': True},
            session, lambda _result: None)

    def session_changed(self):
        """Another tab or a replaced page: its fullscreen ended with it."""
        self.follow(False)

    def event(self, event):
        report = fullscreen_report(event, self.page_input.session)
        if report is not None:
            self.follow(report == 'enter')
        return False

    def follow(self, active):
        if active == self.active:
            return
        self.active = active
        page_input = self.page_input
        page_input.ime_suppressed = active
        page_input.apply_text_input()
        self.window.responsive.page_fullscreen(active)
        if active:
            self.window.fullscreen()
        else:
            self.leaving = True
            self.window.unfullscreen()
            self.leaving = False

    def exit_page(self):
        session = self.page_input.session
        if session:
            self.page_input.page_requests.call('Runtime.evaluate', {
                'expression': EXIT, 'awaitPromise': True}, session, lambda _result: None)

    def window_fullscreened(self, *_):
        # The compositor or the user took the window out of fullscreen while
        # the page still holds it: the page leaves too, and the chrome returns.
        if self.active and not self.leaving and not self.window.is_fullscreen():
            self.exit_page()
            self.follow(False)

    def key_pressed(self, _controller, keyval, _keycode, _state):
        if self.active and keyval == Gdk.KEY_Escape:
            self.exit_page()
            self.follow(False)
            return True
        return False
