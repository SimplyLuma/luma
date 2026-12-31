# SPDX-License-Identifier: GPL-3.0-only
"""A start that takes its time shows itself, and lasts as long as its engine.

An ordinary start is over before SHOW_AFTER and shows nothing of this. A slower
one opens the window with one line in it. It has no deadline: it ends when the
browser is ready, when the engine is gone or when the person closes the window.
"""
from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from luma_appkit import EmptyState

SHOW_AFTER = 2500           # ms
BAR = 76                    # the page bar's height and its distance

STARTING = ('Viola is starting', 'This device needs a little longer for it.')
STOPPED = ('Viola could not start', 'Your tabs and saved data are kept. '
           'Close this window and open Viola again.')
SIGN_INS = ('Waiting for your saved sign-ins',
            'Pages load as soon as they are unlocked. If Luma asks for your password, type it.')


class WaitCover(Adw.Bin):
    """What is being waited for, in place of an empty window or page."""

    def __init__(self, text, action=None):
        super().__init__(hexpand=True, vexpand=True)
        self.add_css_class('viola-wait')
        self.state = EmptyState(*text, 'lumaui-globe-symbolic', primary=action)
        self.spinner = Adw.Spinner(width_request=28, height_request=28,
                                   halign=Gtk.Align.CENTER, margin_top=8)
        content = self.state.heading.get_parent()
        content.insert_child_after(self.spinner, self.state.description)
        # A low window scrolls it: an overlay is never smaller than its content.
        self.set_child(Gtk.ScrolledWindow(child=self.state, hscrollbar_policy=Gtk.PolicyType.NEVER))

    def stop(self, text):
        self.state.set_text(*text)
        self.spinner.set_visible(False)


def finish(future, context=None):
    """Keep the window alive until another thread's work is done; its result."""
    context = context or GLib.MainContext.default()
    future.add_done_callback(lambda _future: context.wakeup())
    while not future.done():
        context.iteration(True)
    return future.result()


def give_back_name(application, taken=None):
    """What the person opens from now on is a start of its own.

    The unique instance gets every icon and link. One that is ending or could
    not start does nothing with them, and nobody would hear of it. `taken` is
    called when another start has the name.
    """
    connection = application.get_dbus_connection()
    if connection is None:
        return
    name = application.get_application_id()
    try:
        connection.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                             'ReleaseName', GLib.Variant('(s)', (name,)), None,
                             Gio.DBusCallFlags.NONE, 5000, None)
        if taken is not None:
            Gio.bus_watch_name_on_connection(connection, name, Gio.BusNameWatcherFlags.NONE,
                                             lambda *_: taken(), None)
    except GLib.Error:
        pass    # The bus is gone, and with it every other start.


def take_name(application):
    """The name again after all. False when another start has it."""
    connection = application.get_dbus_connection()
    if connection is None:
        return True
    try:
        do_not_queue = 4
        answer, = connection.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
            GLib.Variant('(su)', (application.get_application_id(), do_not_queue)), None,
            Gio.DBusCallFlags.NONE, 5000, None).unpack()
        return answer in (1, 4)     # the owner, now or already
    except GLib.Error:
        return True


class StartNotice:
    """The first window's own picture until `ready`."""

    def __init__(self, window, layers, leave, *, given_up=lambda: None, delay=SHOW_AFTER):
        self.window, self.layers, self.leave, self.given_up = window, layers, leave, given_up
        self.cover = None
        self.over = self.stopped = self.left = False
        self.keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        self.keys.connect('key-pressed', self.key)
        self.timer = GLib.timeout_add(delay, self.due)

    def due(self):
        self.timer = 0
        self.show()
        return GLib.SOURCE_REMOVE

    def show(self):
        """Also at once, when the person opens Viola a second time meanwhile."""
        if self.over or self.left:
            return
        if self.cover is None:
            self.cover = WaitCover(STARTING)
            self.layers.add_overlay(self.cover)
            # Nothing of the browser answers yet, its shortcuts neither.
            self.layers.get_child().set_visible(False)
            self.window.add_controller(self.keys)
        self.window.present()

    def key(self, _controller, key, _code, state):
        if key in (Gdk.KEY_w, Gdk.KEY_W) and state & Gdk.ModifierType.CONTROL_MASK:
            self.window.close()
        # The stopped notice has a button to reach with the keyboard.
        return not self.stopped

    def ready(self):
        self.end_timer()
        self.over = True
        if self.cover is not None:
            self.layers.remove_overlay(self.cover)
            self.layers.get_child().set_visible(True)
            self.window.remove_controller(self.keys)
            self.cover = None

    def failed(self):
        """The engine is gone. True while the window says so and waits to be closed."""
        if self.over or self.left:
            return False
        if self.stopped:
            return True
        self.end_timer()
        self.show()
        self.stopped = True
        self.cover.stop(STOPPED)
        self.given_up()
        return True

    def close(self):
        """The window's own close. True when it ended the start."""
        if self.over:
            return False
        self.end_timer()
        if not self.left:
            self.left = True
            self.window.set_visible(False)
            self.leave()
        return True

    def end_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0


class SignInsNotice:
    """Why no page appears while the saved passwords are locked.

    A profile's cookies are sealed with a key from the saved passwords, and the
    engine sends no request of that profile before it has read them. A page
    without them would be signed out, so it waits; the window says for what. A
    private window has no saved cookies and loads.
    """

    def __init__(self, windows, *, delay=SHOW_AFTER):
        self.windows, self.delay = windows, delay
        self.covered = []
        self.shown = self.over = False
        self.timer = 0

    def start(self):
        self.timer = GLib.timeout_add(self.delay, self.due)
        self.ask()

    def ask(self):
        """The cookies of an address nobody has: answered when they can be read."""
        services = next((context['services'] for context in self.open()
                         if context['services'].sessions.get('sidebar')), None)
        if services is None:
            return self.end()
        try:
            future = self.windows.engine.request('Network.getCookies', {'urls': ['https://viola.invalid/']},
                                                 services.sessions['sidebar'])
        except (OSError, RuntimeError):
            return self.end()
        future.add_done_callback(lambda done: GLib.idle_add(self.answered, services, done))

    def answered(self, services, future):
        # Asked through a window that was closed meanwhile: ask through another.
        if future.exception() is not None and all(
                context['services'] is not services for context in self.open()):
            self.ask()
        else:
            self.end()
        return GLib.SOURCE_REMOVE

    def open(self):
        """The windows whose pages wait: all but the private ones."""
        return [context for context in self.windows.contexts.values()
                if not context['closed'] and context['services'].state is not None
                and not context['services'].state.get('incognito')]

    def due(self):
        self.timer = 0
        self.shown = True
        self.sync()
        return GLib.SOURCE_REMOVE

    def sync(self):
        """Also after each new window."""
        if self.over or not self.shown:
            return
        for context in self.open():
            window = context['window']
            if window.page_notice.get_child() is None:
                self.covered.append(window)
                cover = WaitCover(SIGN_INS, ('Open a private window', window._new_private_window))
                cover.state.set_margin_bottom(BAR)
                window.page_notice.set_child(cover)
                window.page_notice.set_visible(True)

    def end(self):
        self.over = True
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        for window in self.covered:
            window.page_notice.set_visible(False)
            window.page_notice.set_child(None)
        self.covered.clear()
