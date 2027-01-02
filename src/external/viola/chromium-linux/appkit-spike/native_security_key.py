# SPDX-License-Identifier: GPL-3.0-only
"""Creating a passkey or signing in with a security key, grown from the bar.

The engine sends each step of Chromium's passkey dialog (engine patch 0016) on
the permission channel: {id, request, type: 'security-key', step, site, create,
present, ...}. The steps of one `request` change this panel in place. It
answers `permission:respond`: "shown" for every step it draws (the engine ends
a request nobody can see), then "pin", "account", "accept" or "dismiss".
Nothing here keeps the PIN once it is sent.
"""

from gi.repository import Gdk, Gtk, Pango
from luma_appkit.bar_panel import PanelField, PanelRow, panel_list
from viola_i18n import _, N_, ngettext

PIN_STEPS = ('pin', 'pin-new', 'pin-change')
TOUCH_STEPS = ('touch', 'touch-again', 'finger')
PIN_LIMIT = 63      # bytes, CTAP 2
# How a request failed: a title and one line.
FAILURES = {
    'timeout': (N_('That took too long'), N_('The request has ended. Try again on the site.')),
    'not-registered': (N_('This key is not set up here'), N_('Use the security key you added to this site.')),
    'already-registered': (N_('You already added this key'), N_('Use a different security key, or sign in with this one.')),
    'unsupported': (N_('This key cannot be used here'), N_('The site needs something this security key does not offer.')),
    'no-passkeys': (N_('No passkey found'), N_('This security key has no passkey for the site.')),
    'full': (N_('This key is full'), N_('Remove a passkey you no longer need from the security key, or use another one.')),
    'pin-wait': (N_('Too many wrong PINs'), N_('Take the security key out, put it back in and try again.')),
    'pin-locked': (N_('This key is locked'), N_('The PIN was wrong too many times. The security key has to be reset before it can be used again.')),
    'removed': (N_('The key was removed'), N_('Put the security key back in and try again.')),
    'failed': (N_('That did not work'), N_('The security key could not finish. Try again.')),
}


def is_security_key(prompt):
    return (isinstance(prompt, dict) and prompt.get('type') == 'security-key'
            and isinstance(prompt.get('id'), str) and isinstance(prompt.get('request'), str))


def _label(text, css):
    label = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    label.add_css_class(css)
    return label


def _tries(count):
    return ngettext('{n} try left.', '{n} tries left.', count).format(n=count)


def describe(prompt):
    """The title and the lines under it."""
    step, site = prompt.get('step'), str(prompt.get('site') or '')
    tries = prompt.get('tries')
    if step in FAILURES:
        title, body = FAILURES[step]
        return _(title), [_(body)]
    if step == 'touch':
        lines = [(_('Touch your security key to continue on {site}.') if prompt.get('present')
                  else _('Insert your security key, then touch it to continue on {site}.')).format(site=site)]
        if prompt.get('create') and prompt.get('identify'):
            lines.append(_('{site} will see the make and model of your key.').format(site=site))
        return _('Create a passkey') if prompt.get('create') else _('Use your security key'), lines
    if step == 'touch-again':
        return _('Now touch your key'), [_('To finish on {site}.').format(site=site)]
    if step == 'finger':
        lines = [_('Touch the fingerprint sensor again.')]
        if isinstance(tries, int):
            lines.append(_tries(tries))
        return _('Fingerprint not recognized'), lines
    if step == 'pin':
        error = prompt.get('error')
        lines = []
        if error == 'wrong':
            lines.append(_('Wrong PIN.') + (' ' + _tries(tries) if isinstance(tries, int) else ''))
        elif error == 'finger-locked':
            lines.append(_('Your fingerprint was not recognized. Use the PIN instead.'))
        elif error:
            lines.append(_('That PIN cannot be used.'))
        else:
            lines.append(_('To continue on {site}.').format(site=site))
            if isinstance(tries, int) and tries <= 3:
                lines.append(_tries(tries))
        return _('Enter the PIN of your key'), lines
    if step in ('pin-new', 'pin-change'):
        minimum = _minimum(prompt)
        errors = {'same': _('Choose a PIN that is different from the old one.'),
                  'characters': _('That PIN has characters the key cannot use.')}
        lines = [errors[prompt['error']]] if prompt.get('error') in errors else []
        lines.append(ngettext('Use at least {n} character. You need it each time you use this key.',
                              'Use at least {n} characters. You need it each time you use this key.',
                              minimum).format(n=minimum))
        return (_('Create a PIN for your key') if step == 'pin-new' else _('Your key needs a new PIN')), lines
    if step == 'account':
        return _('Choose an account'), [_('Sign in to {site} as:').format(site=site)]
    if step == 'enroll':
        left = prompt.get('left')
        if left == 0:
            return _('Fingerprint added'), [_('You can use it instead of the PIN from now on.')]
        lines = [_('Touch the sensor on your key until your fingerprint is saved.')]
        if isinstance(left, int):
            lines.append(ngettext('{n} more touch.', '{n} more touches.', left).format(n=left))
        return _('Add your fingerprint'), lines
    return _('Use your security key'), []


def _minimum(prompt):
    value = prompt.get('minimum')
    return value if isinstance(value, int) and 4 <= value <= PIN_LIMIT else 4


class SecurityKeyPanel(Gtk.Box):
    """One request, from "Insert your key" to the last step."""

    def __init__(self, prompt, on_answer):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.DIALOG)
        self.add_css_class('lumaui-panel-confirm')
        self.add_css_class('viola-signin')
        self.request = prompt['request']
        self.on_answer = on_answer
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._key)
        self.add_controller(keys)
        self.prompt_id = None
        self.update(prompt)

    def update(self, prompt):
        """Draw a step of this request; the same step again changes nothing."""
        if prompt['id'] == self.prompt_id:
            return
        step = prompt.get('step')
        self.prompt_id, self.step = prompt['id'], step
        self.answered = self.cancelled = False
        self.minimum = _minimum(prompt)
        self.pin = self.repeat = self.accept_button = None
        self.rows = []
        self._forget()
        title, lines = describe(prompt)
        # While the key is waited for, the title has the focus: a key that types
        # a code and Return when it is touched cannot press Cancel then. A label
        # itself refuses the focus.
        self.heading = Gtk.Overlay(child=_label(title, 'lumaui-panel-confirm-title'), focusable=step in TOUCH_STEPS)
        self.heading.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.append(self.heading)
        self.lines = [_label(line, 'lumaui-panel-confirm-body') for line in lines]
        for line in self.lines:
            self.append(line)
        self.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                             [title, '\n'.join(lines)])
        accept = None
        if step in PIN_STEPS:
            accept = _('Continue')
            self.pin = self._pin_field(_('PIN') if step == 'pin' else _('New PIN'))
            if step != 'pin':
                self.repeat = self._pin_field(_('New PIN again'))
        elif step == 'account':
            self._accounts(prompt.get('accounts'))
        elif step == 'enroll':
            accept = _('Done') if prompt.get('left') == 0 else _('Skip')
        elif prompt.get('again'):
            accept = _('Try again')
        buttons = Gtk.Box(homogeneous=True)
        buttons.add_css_class('lumaui-panel-confirm-buttons')
        self.cancel_button = Gtk.Button(label=_('Close') if prompt.get('failed') else _('Cancel'), hexpand=True)
        self.cancel_button.add_css_class('lumaui-panel-confirm-cancel')
        self.cancel_button.connect('clicked', lambda _b: self.cancel())
        buttons.append(self.cancel_button)
        if accept:
            self.accept_button = Gtk.Button(label=accept, hexpand=True)
            self.accept_button.add_css_class('viola-signin-action')
            self.accept_button.connect('clicked', lambda _b: self.submit())
            buttons.append(self.accept_button)
        self.append(buttons)
        self.on_answer({'id': self.prompt_id, 'decision': 'shown'})

    def _forget(self):
        while (child := self.get_first_child()) is not None:
            if isinstance(child, PanelField):
                child.set_text('')
            self.remove(child)

    def _pin_field(self, name):
        field = PanelField('lock', name, on_submit=lambda _text: self.submit())
        field.entry.set_visibility(False)
        field.entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.append(field)
        return field

    def _accounts(self, accounts):
        for index, account in enumerate(accounts if isinstance(accounts, list) else []):
            display, name = str(account.get('display') or ''), str(account.get('name') or '')
            self.rows.append(PanelRow(display or name or _('Passkey {n}').format(n=index + 1), icon='user',
                                      subtitle=name if display and name != display else None, closes=False,
                                      on_activate=lambda index=index: self._answer('account', index=index)))
        rows = panel_list(self.rows, label=_('Accounts'))
        if len(self.rows) > 5:
            scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                          max_content_height=280)
            scroller.set_child(rows)
            rows = scroller
        self.append(rows)

    def _key(self, _controller, keyval, _code, _state):
        if keyval == Gdk.KEY_Escape:
            self.cancel()
            return True
        return False

    def _answer(self, decision, **values):
        # One answer to a step; the panel stays for the next one.
        if self.answered or self.cancelled:
            return
        self.answered = True
        # What was pressed goes grey, which would drop the focus.
        self.heading.set_focusable(True)
        if self.get_state_flags() & Gtk.StateFlags.FOCUS_WITHIN:
            self.heading.grab_focus()
        for widget in (self.pin, self.repeat, self.accept_button, *self.rows):
            if widget is not None:
                widget.set_sensitive(False)
        self.on_answer({'id': self.prompt_id, 'decision': decision, **values})

    def _problem(self, pin):
        if len(pin) < self.minimum and self.step != 'pin':
            return ngettext('The PIN needs at least {n} character.', 'The PIN needs at least {n} characters.',
                            self.minimum).format(n=self.minimum)
        if len(pin.encode()) > PIN_LIMIT:
            return _('That PIN is too long.')
        if self.repeat is not None and self.repeat.text != pin:
            return _('The two PINs are not the same.')
        return None

    def submit(self):
        if self.pin is None:
            self._answer('accept')
            return
        pin = self.pin.text
        if not pin or self.answered:
            self.pin.grab_focus()
            return
        if self.repeat is not None and not self.repeat.text:
            self.repeat.grab_focus()
            return
        problem = self._problem(pin)
        if problem:
            self.lines[0].set_label(problem)
            return
        self.pin.set_text('')
        if self.repeat is not None:
            self.repeat.set_text('')
        self._answer('pin', pin=pin)

    def cancel(self):
        """Also while the key works on an answer."""
        if self.cancelled:
            return
        self.cancelled = True
        for field in (self.pin, self.repeat):
            if field is not None:
                field.set_text('')
        self.on_answer({'id': self.prompt_id, 'decision': 'dismiss'})

    def grab_focus(self):
        if self.pin is not None:
            return self.pin.grab_focus()
        if self.step in TOUCH_STEPS:
            return self.heading.grab_focus()
        return (self.rows[0] if self.rows else self.cancel_button).grab_focus()
