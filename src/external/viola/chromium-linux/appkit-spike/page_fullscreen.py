# SPDX-License-Identifier: GPL-3.0-only
"""Full screen for the native window: Viola's own and the page's.

The engine's window is on a private display, so Chromium's own full screen
never reaches the compositor. Viola's Full screen command makes this window
immersive and keeps its chrome. A page that enters full screen
(Element.requestFullscreen) makes the window immersive and hides all chrome,
so the page view, and with it the page's device metrics, is the whole window.
The page reports its state over a binding that only an isolated world sees.
"""

BINDING = 'violaHostFullscreen'
WORLD = 'violaHostFullscreen'
WATCH = '''(() => {
  if (window !== window.top || globalThis.__violaHostFullscreen) return;
  globalThis.__violaHostFullscreen = true;
  const send = () => { try { violaHostFullscreen(document.fullscreenElement ? '1' : '0'); } catch {} };
  document.addEventListener('fullscreenchange', send, true);
  if (document.fullscreenElement) send();
})()'''
EXIT = 'document.fullscreenElement ? (document.exitFullscreen().catch(() => {}), true) : false'


def set_window_immersive(window, enabled):
    """Immersive full screen through LumaUI 28, or the API 18 pair before it."""
    if hasattr(window, 'set_immersive'):
        window.set_immersive(enabled)
    elif enabled:
        window.set_immersive_fullscreen(True)
        window.fullscreen()
    else:
        window.unfullscreen()
        window.set_immersive_fullscreen(False)


class PageFullscreen:
    def __init__(self, window):
        self.window = window
        self.browser = False   # Viola's own Full screen
        self.page = False      # the active page's document is full screen
        self.page_session = None
        self.immersive = False
        self.chrome_hidden = False
        self.session = None
        window.connect('notify::fullscreened', self.fullscreened)

    def install_keys(self):
        from gi.repository import Gtk
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.key)
        self.window.add_controller(keys)
        return keys

    # Page attachment

    def attached(self, session):
        """A new page session: watch its documents, current and future."""
        self.session = session
        requests = self.window.page_input.page_requests
        ignore = lambda _result: None
        requests.call('Runtime.enable', {}, session, ignore)
        requests.call('Runtime.addBinding', {'name': BINDING, 'executionContextName': WORLD},
                      session, ignore)
        requests.call('Page.addScriptToEvaluateOnNewDocument', {
            'source': WATCH, 'worldName': WORLD, 'runImmediately': True}, session, ignore)

    def session_changed(self):
        """The page view shows another target: the old one leaves full screen."""
        self.session = None
        self.leave_page()

    def tab_changed(self):
        self.leave_page()

    def event(self, event):
        if not self.session or event.get('sessionId') != self.session:
            return False
        method, params = event.get('method'), event.get('params', {})
        if method == 'Runtime.bindingCalled' and params.get('name') == BINDING:
            if params.get('payload') == '1':
                self.page_session = self.session
                self.page = True
                self.apply()
            elif params.get('payload') == '0' and self.page:
                self.page = False
                self.apply()
        elif (method == 'Page.frameNavigated' and self.page
              and not params.get('frame', {}).get('parentId')):
            # A document that navigates away leaves full screen without an event.
            self.page = False
            self.apply()
        return False

    # Commands

    def toggle(self):
        """Viola's own Full screen (menu, F11)."""
        if self.page:
            self.leave_page()   # back to the window as it was before the page
            return
        self.browser = not self.browser
        self.apply()

    def key(self, _controller, keyval, _code, state):
        from gi.repository import Gdk
        modifiers = state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK |
                             Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK |
                             Gdk.ModifierType.META_MASK)
        if keyval == Gdk.KEY_F11 and not modifiers:
            self.toggle()
            return True
        if keyval == Gdk.KEY_Escape and self.page:
            self.leave_page()
            return True
        return False

    def leave_page(self):
        if not self.page:
            return
        self.page = False
        self.exit_document(self.page_session)
        self.apply()

    def fullscreened(self, *_):
        """The window left full screen another way (the shell, a gesture)."""
        if self.window.is_fullscreen() or not self.immersive:
            return
        self.browser = False
        if self.page:
            self.page = False
            self.exit_document(self.page_session)
        self.apply()

    def exit_document(self, session):
        if not session:
            return
        engine = self.window.page_input.engine
        def send():
            try:
                engine.request('Runtime.evaluate', {'expression': EXIT}, session)
            except Exception:
                pass   # the target closed; its full screen ended with it
        self.window.submit(send)

    def apply(self):
        immersive = self.browser or self.page
        hidden = self.page
        if hidden != self.chrome_hidden:
            self.chrome_hidden = hidden
            self.window.responsive.set_page_fullscreen(hidden)
        if immersive != self.immersive:
            self.immersive = immersive
            set_window_immersive(self.window, immersive)
