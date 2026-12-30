# SPDX-License-Identifier: GPL-3.0-only
"""A start that takes its time shows itself, and lasts as long as its engine.

An ordinary start is over before SHOW_AFTER and shows nothing of this. A slower
one opens the window with one line in it. It has no deadline: it ends when the
browser is ready, when the engine is gone or when the person closes the window.
"""
from gi.repository import Adw, Gdk, GLib, Gtk
from luma_appkit import EmptyState

SHOW_AFTER = 2500           # ms

STARTING = ('Viola is starting', 'This device needs a little longer for it.')
STOPPED = ('Viola could not start', 'Your tabs and saved data are kept. '
           'Close this window and open Viola again.')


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


class StartNotice:
    """The first window's own picture until `ready`."""

    def __init__(self, window, layers, leave, *, delay=SHOW_AFTER):
        self.window, self.layers, self.leave = window, layers, leave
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
        self.end_timer()
        self.show()
        self.stopped = True
        self.cover.stop(STOPPED)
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
