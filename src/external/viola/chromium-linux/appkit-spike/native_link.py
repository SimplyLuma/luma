# SPDX-License-Identifier: GPL-3.0-only
"""A page's link to an app: asked in Viola's own bar, opened by the desktop.

The engine (patch 0015) puts {type: 'link'} on the permission channel: {id,
url, scheme, site, around, ask, remember}. `site` is who asked and `around` the
page it sits in when a frame asked; both come from the engine, never from the
page. The answer is `permission:respond` with `allow`, `always` (for this site)
or `dismiss`. With `ask` false the person decided before (mail, `always`).
Without an app for it one sentence says so and the page goes on.
"""
import os
import threading
import time
from gi.repository import Gdk, Gio, GLib, Gtk, Pango
from luma_appkit import icons
from luma_appkit.content_checkbox import Checkbox
from link_handler import clean_name, find, valid_scheme

# Nothing here may open one, whoever asks; the engine refuses most of them itself.
NEVER = frozenset(('about', 'blob', 'chrome', 'chrome-extension', 'chrome-untrusted', 'data', 'devtools',
                   'file', 'filesystem', 'ftp', 'http', 'https', 'javascript', 'vbscript', 'view-source',
                   'viola', 'vela', 'ws', 'wss'))
# A click meant for the page must not answer a question that just came up, moved
# or came to the front. Every such click starts the time again.
SETTLE = .5
# A note survives the bar's own rebuilding, then goes with the next click elsewhere.
NOTE_STAYS = 1.5
HOST_NAME, HOST_PATH = 'org.projectluma.ViolaHost1', '/org/projectluma/ViolaHost1'
PORTAL, PORTAL_PATH = 'org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop'


def is_link_prompt(prompt):
    return (isinstance(prompt, dict) and prompt.get('type') in ('link', 'link-note')
            and isinstance(prompt.get('id'), str))


def allowed(prompt):
    scheme, url = prompt.get('scheme'), prompt.get('url')
    return (valid_scheme(scheme) and scheme not in NEVER and isinstance(url, str)
            and url[:len(scheme) + 1].lower() == scheme + ':' and url.isprintable())


def _host_find(scheme):
    """Asked by the sandboxed browser; its host is older than the question or gone: the portal knows less."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        found, name, icon = bus.call_sync(HOST_NAME, HOST_PATH, HOST_NAME, 'LinkHandler',
            GLib.Variant('(s)', (scheme,)), GLib.VariantType.new('(bsay)'),
            Gio.DBusCallFlags.NONE, 5000, None).unpack()
        return found, clean_name(name), bytes(icon)
    except GLib.Error:
        pass
    try:
        found, = bus.call_sync(PORTAL, PORTAL_PATH, 'org.freedesktop.portal.OpenURI', 'SchemeSupported',
            GLib.Variant('(sa{sv})', (scheme, {})), GLib.VariantType.new('(b)'),
            Gio.DBusCallFlags.NONE, 5000, None).unpack()
        return found, '', b''
    except GLib.Error:
        return True, '', b''        # unknown: opening it will tell


def apart(text):
    """A name in letters that run right to left keeps the sentence around it in order."""
    return text if text.isascii() else f'\u2068{text}\u2069'


def words(prompt, name):
    """Title, sentence and the check's label of a question."""
    site, around, scheme = (apart(str(prompt.get(key) or '')) for key in ('site', 'around', 'scheme'))
    name = apart(name)
    who = f'{site}, inside {around},' if site and around else site or 'This page'
    if name:
        return (f'Open {name}?', f'{who} wants to open a link in {name}.', f'Always open {name} from {site}')
    return ('Open this link in its app?', f'{who} wants to open a “{scheme}” link in the app for it.',
            f'Always open “{scheme}” links from {site}')


def _label(text, css):
    label = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, hexpand=True)
    label.add_css_class(css)
    return label


def picture(png):
    """The app's own icon; without one the kit's glyph for a way out."""
    if png:
        try:
            return Gtk.Image(paintable=Gdk.Texture.new_from_bytes(GLib.Bytes.new(png)), pixel_size=40)
        except GLib.Error:
            pass
    image = icons.image('square-arrow-out-up-right', pixel_size=22)
    image.set_size_request(40, 40)
    image.add_css_class('viola-link-glyph')
    return image


class LinkPanel(Gtk.Box):
    """The question, or with a note's one sentence only a way to close it."""

    def __init__(self, prompt, on_answer, *, name='', icon=b'', clock=time.monotonic):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.DIALOG)
        self.add_css_class('lumaui-panel-confirm')
        self.add_css_class('viola-signin')
        self.prompt_id, self.on_answer, self.clock = prompt['id'], on_answer, clock
        self.answered = False
        self.window = self.place = None
        self.watching = 0
        self.unsettle()
        self.connect('map', self.mapped)
        self.connect('unmap', self.unmapped)
        self.check = self.accept_button = None
        note = prompt['type'] == 'link-note'
        title, body, always = (prompt['text'], '', '') if note else words(prompt, name)
        head = Gtk.Box(spacing=12)
        self.icon = picture(icon)
        self.icon.set_valign(Gtk.Align.START)
        self.icon.update_state([Gtk.AccessibleState.HIDDEN], [True])
        head.append(self.icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        text.append(_label(title, 'lumaui-panel-confirm-title'))
        if body:
            text.append(_label(body, 'lumaui-panel-confirm-body'))
        head.append(text)
        self.append(head)
        if not note and prompt.get('remember') is True and prompt.get('site'):
            self.check = Checkbox(label=always, on_toggle=self.checked)
            row = Gtk.Box(spacing=10)
            row.add_css_class('viola-link-always')
            row.append(self.check)
            label = _label(always, 'lumaui-panel-confirm-body')
            click = Gtk.GestureClick()
            click.connect('released', lambda *_: self.check.toggle())
            label.add_controller(click)
            row.append(label)
            self.append(row)
        buttons = Gtk.Box(homogeneous=True)
        buttons.add_css_class('lumaui-panel-confirm-buttons')
        self.cancel_button = Gtk.Button(label='OK' if note else 'Cancel', hexpand=True)
        self.cancel_button.add_css_class('lumaui-panel-confirm-cancel')
        self.cancel_button.connect('clicked', lambda _b: self.cancel())
        buttons.append(self.cancel_button)
        if not note:
            self.accept_button = Gtk.Button(label='Open', hexpand=True)
            self.accept_button.add_css_class('viola-signin-action')
            self.accept_button.connect('clicked', lambda _b: self.accept())
            buttons.append(self.accept_button)
        self.append(buttons)
        self.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, body])
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._key)
        self.add_controller(keys)

    def _key(self, _controller, keyval, _code, _state):
        if keyval == Gdk.KEY_Escape:
            self.cancel()
            return True
        return False

    def unsettle(self):
        self.settled = self.clock() + SETTLE

    def hit(self):
        """Whether this click was meant for the question; one that was not starts the time again."""
        if self.clock() >= self.settled:
            return True
        self.unsettle()
        return False

    def mapped(self, *_):
        self.unsettle()
        self.window = self.get_root()
        self.active = self.window.connect('notify::is-active', self.fronted)
        self.watch()

    def unmapped(self, *_):
        if self.window is not None:
            self.window.disconnect(self.active)
            self.window = None
        if self.watching:
            self.remove_tick_callback(self.watching)
            self.watching = 0

    def fronted(self, *_):
        self.unsettle()
        self.watch()

    def watch(self):
        if not self.watching:
            self.watching = self.add_tick_callback(self.moved)

    def moved(self, *_):
        """The bar still grows under the pointer: not before it stands still."""
        known, bounds = self.compute_bounds(self.window)
        place = (round(bounds.get_y()), round(bounds.get_height())) if known else None
        if place != self.place:
            self.place = place
            self.unsettle()
        elif self.clock() >= self.settled:
            self.watching = 0
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def checked(self, on):
        if not self.hit():
            self.check.set_checked(not on)

    def _answer(self, decision):
        if not self.answered:
            self.answered = True
            self.on_answer(self.prompt_id, decision)

    def accept(self):
        if self.accept_button is not None and not self.answered and self.hit():
            self._answer('always' if self.check is not None and self.check.checked else 'allow')

    def cancel(self):
        self._answer('dismiss')

    def grab_focus(self):
        # Cancel takes the focus so Enter never opens an app by accident.
        return self.cancel_button.grab_focus()


class NativeLinks:
    """One window's links to apps: looks the app up, opens the address, says what did not work."""

    def __init__(self, host, changed, *, lookup=None):
        self.host, self.changed = host, changed
        self.lookup = lookup or (_host_find if os.environ.get('FLATPAK_ID') else find)
        self.current = None         # the engine's prompt being handled
        self.found = None           # (found, name, icon) of it
        self.note = None            # {type: 'link-note'}: one sentence of ours
        self.count = 0
        self.answered = set()

    def prompt(self, prompt):
        """What the bar shows for the engine's prompt: that, a note, or nothing yet."""
        if not is_link_prompt(prompt):
            self.current = self.found = None
            # A site waits for an answer to its own question: ours is only a note.
            return prompt or self.note
        if prompt['id'] in self.answered:
            return self.note
        if self.current is None or self.current['id'] != prompt['id']:
            self.current, self.found, self.note = prompt, None, None
            if not allowed(prompt):
                self.respond(prompt['id'], 'dismiss')
            elif prompt.get('ask') is False:
                self.open(prompt, 'allow')
            else:
                self.look(prompt)
            return self.note
        return self.note or (prompt if self.found is not None else None)

    def look(self, prompt):
        def work():
            try:
                found = self.lookup(prompt['scheme'])
            except Exception as error:
                print('Viola: the app for a link is unknown: ' + str(error)[:200], flush=True)
                found = (True, '', b'')
            GLib.idle_add(self.known, prompt, found)
        threading.Thread(target=work, name='viola-link', daemon=True).start()

    def known(self, prompt, found):
        if self.current is not None and self.current['id'] == prompt['id']:
            self.found = found
            if not found[0]:
                self.respond(prompt['id'], 'dismiss')
                self.say(f'No app on this device opens “{prompt["scheme"]}” links.')
            self.changed()
        return GLib.SOURCE_REMOVE

    def panel(self, prompt):
        name, icon = self.found[1:] if self.found and prompt['type'] == 'link' else ('', b'')
        return LinkPanel(prompt, self.answer, name=name, icon=icon)

    def answer(self, key, decision):
        if self.note is not None and key == self.note['id']:
            self.note = None
        elif self.current is not None and key == self.current['id']:
            if decision == 'dismiss':
                self.respond(key, decision)
            else:
                self.open(self.current, decision, (self.found or (True, ''))[1])
        self.changed()

    def open(self, prompt, decision, name=''):
        # From the person's own click, so the desktop lets the app come forward.
        launcher = Gtk.UriLauncher.new(prompt['url'])
        def opened(source, result):
            try:
                source.launch_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    print('Viola: a link did not open: ' + error.message[:200], flush=True)
                    self.say(f'{name} could not open this link.' if name else
                             f'No app on this device could open this “{prompt["scheme"]}” link.')
                    self.changed()
        launcher.launch(self.host if isinstance(self.host, Gtk.Window) else None, None, opened)
        self.respond(prompt['id'], decision)

    def respond(self, key, decision):
        self.answered.add(key)
        self.current = self.found = None
        self.host.send('permission:respond', {'id': key, 'decision': decision})

    def say(self, text):
        self.count += 1
        self.note = {'id': f'link-note-{self.count}', 'type': 'link-note', 'text': text}
        self.said = time.monotonic()

    def folded(self, key):
        """The bar folded without an answer: a question comes back, a note is over."""
        if self.note is not None and key == self.note['id'] and time.monotonic() - self.said > NOTE_STAYS:
            self.note = None
