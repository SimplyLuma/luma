# SPDX-License-Identifier: Apache-2.0
"""A sign-in the network refuses, in the real Accounts dialog, with a made-up helper and no network.

The person reads whose refusal it is and goes on at the network's own page; any
other failure offers only another try. Wide and phone width.
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('PRAIRIE_EDS_MODE', 'disabled')
import gi  # noqa: E402
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); gi.require_version('Graphene', '1.0')
from gi.repository import Gio, GLib, Graphene, Gtk  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from messages_accounts_unit import FakeSecrets  # noqa: E402
from luma_appkit import Toast  # noqa: E402
from prairie_apps.messages import MessagesApplication, MessagesWindow  # noqa: E402
from prairie_apps.messages_accounts import Accounts, network  # noqa: E402

FAKE = Path(__file__).resolve().parent / 'fake_messages_bridge.py'
context = GLib.MainContext.default()


def pump(seconds=.1):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(.005)


def wait(predicate, what, timeout=20):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            seen = [w.get_text() for w in shown(dialog.login_page or dialog, Gtk.Label)] if 'dialog' in globals() else []
            raise AssertionError(f'timed out: {what}; on the screen: {seen}')
        pump(.03)


def shown(widget, kind):
    found, stack = [], [widget]
    while stack:
        item = stack.pop()
        if isinstance(item, kind):
            found.append(item)
        child = item.get_first_child()
        while child is not None:
            stack.append(child); child = child.get_next_sibling()
    return found


def picture(window, name):
    folder = os.environ.get('LUMA_MESSAGES_CONNECT_UI_OUTPUT')
    if not folder:
        return
    paint = Gtk.WidgetPaintable.new(window); snap = Gtk.Snapshot()
    paint.snapshot(snap, window.get_width(), window.get_height())
    window.get_renderer().render_texture(snap.to_node(), None).save_to_png(str(Path(folder) / f'{name}.png'))


def said(window, dialog, text):
    """The toast with these words, whole and on top of the dialog."""
    pump(.5)
    toasts = [t for t in shown(window, Toast) if t.message == text and t.get_mapped()]
    assert len(toasts) == 1, (text, [t.message for t in shown(window, Toast)], problems)
    toast, label = toasts[0], next(w for w in shown(toasts[0], Gtk.Label) if w.get_text() == text)
    assert not label.get_layout().is_ellipsized(), ('cut short', text, window.get_width())
    ok, area = toast.compute_bounds(window)
    assert ok and area.get_x() >= 0 and area.get_x() + area.get_width() <= window.get_width(), (area.get_x(), area.get_width())
    assert area.get_y() >= 0 and area.get_y() + area.get_height() <= window.get_height(), (area.get_y(), area.get_height())
    ok, middle = label.compute_point(window, Graphene.Point().init(label.get_width() / 2, label.get_height() / 2))
    there = window.pick(middle.x, middle.y, Gtk.PickFlags.INSENSITIVE | Gtk.PickFlags.NON_TARGETABLE)
    assert there is not None and (there is toast or there.is_ancestor(toast)), ('something lies over it', there)
    assert dialog.get_mapped(), 'the dialog is still there'
    toast.dismiss(); pump(.4)


class Launcher:
    """Stands for the desktop's launcher: what would open, and whether anything did."""
    asked, works = [], True

    def __init__(self, url): self.asked.append(url)

    @classmethod
    def new(cls, url): return cls(url)

    def launch(self, _window, _cancellable, done): done(self, None)

    def launch_finish(self, _result):
        if not Launcher.works:
            raise GLib.Error.new_literal(Gio.io_error_quark(), 'nothing opens this', Gio.IOErrorEnum.NOT_SUPPORTED)


problems = []


def failed(kind, value, trace):
    problems.append((kind.__name__, str(value)))  # an error in a callback isn't a pass
    sys.__excepthook__(kind, value, trace)


sys.excepthook = failed
app = MessagesApplication()
assert app.register(None)
for width in (920, 360):
    with tempfile.TemporaryDirectory(prefix='messages-refused-') as temporary:
        root = Path(temporary)
        os.environ['XDG_DATA_HOME'] = str(root / 'data')
        os.environ['LUMA_PRESENTATION_MODE'] = 'fullscreen-mobile' if width == 360 else 'windowed'
        helpers = root / 'libexec'; helpers.mkdir()
        (helpers / 'gmessages').write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
        (helpers / 'gmessages').chmod(0o755)
        app.accounts, app.helper_directory, app.account_secrets = Accounts(root / 'accounts'), helpers, FakeSecrets()
        answer = {}
        app.login_options = {'capture': lambda *_args, **_options: {'SID': answer['code']}}
        window = MessagesWindow(app); window.set_default_size(width, 760); window.present(); pump(.3)
        window._show_accounts(); pump(.3)
        dialog = window.accounts_dialog
        dialog._show_network(network('gmessages')); pump(.2)
        for code, open_page, again in (('refused_check', True, 'Use another Google account'),
                                       ('refused_account', True, 'Use another Google account'),
                                       ('refused', False, 'Try again')):
            answer['code'] = code
            dialog._start_login(network('gmessages'), 'cookies')
            wait(lambda: any(isinstance(b, Gtk.Button) and b.get_label() == again for b in shown(dialog.login_page, Gtk.Button)), code)
            pump(.4)
            labels = [label.get_text() for label in shown(dialog.login_page, Gtk.Label)]
            buttons = {b.get_label(): b for b in shown(dialog.login_page, Gtk.Button) if b.get_label()}
            assert ("Open Google's page" in buttons) == open_page, (code, list(buttons))
            assert any("don't appear in Luma Messages" in text for text in labels) == open_page, labels
            assert not any(code in text for text in labels), ('a code on the screen', labels)
            for button in buttons.values():
                assert 0 < button.get_width() <= width - 24, (width, button.get_label(), button.get_width())
            if open_page:
                picture(window, f'{code}-{width}')
                real, Gtk.UriLauncher = Gtk.UriLauncher, Launcher
                try:
                    for Launcher.works in (True, False):
                        Launcher.asked.clear()
                        buttons["Open Google's page"].emit('clicked'); pump(.1)
                        assert Launcher.asked == ['https://messages.google.com/web'], Launcher.asked
                        if not Launcher.works:
                            picture(window, f'no-browser-{width}')
                            said(window, dialog, 'Open messages.google.com in a browser.')
                finally:
                    Gtk.UriLauncher = real
            wait(lambda: not app.accounts.list(include_pending=True), 'nothing is left of the account')
            assert app.account_secrets.items == {}
            dialog.view.pop(); pump(.5)
        # Luma Connect that doesn't open is said the same way, and in the window once the dialog is closed.
        why = 'Luma Connect couldn’t be opened'
        with patch('luma_appkit.application_directory.launch', lambda _app, callback: callback(False, why)):
            dialog._open_connect(); said(window, dialog, why)
        dialog._say_problem(why); dialog.close()
        dialog._say_problem(why); pump(.3)
        assert any(t.message == why and t.get_mapped() for t in shown(window, Toast)), 'said in the window'
        window.close(); pump(.3)
assert not problems, problems
print('PASS a refused sign-in: whose refusal, the way on, no codes; wide and phone width')
