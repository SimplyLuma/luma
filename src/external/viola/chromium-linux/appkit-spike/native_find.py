# SPDX-License-Identifier: GPL-3.0-only
"""Find in page in the page bar, over Chromium's own find (FindTabHelper).

Ctrl+F, or Find on page… in the browser menu, turns the bar's row into the
find row (design: handoffs viola-find-20261124): the field with the match
count at its end, Previous, Next and ✕. It is the action center's search row,
so it stays open while the page is clicked or scrolled, and on a desktop the
bar keeps its resting width. Typing searches live; Return and Shift+Return,
F3 and Shift+F3, Ctrl+G and Shift+Ctrl+G, or Down and Up (a TV remote) step
through matches. Esc or ✕ closes it, clears the highlights and gives focus
back to the page. Switching tab, navigating or reloading closes it; the query
is kept for the window's next find.

The engine (patch 0001, HandleNativeFind) accepts `find:query` only from the
window's own overlay surface, only for its active page's DevTools target, and
reports `find:result` there; the services adapter forwards that result here.
"""
from urllib.parse import urlsplit

from gi.repository import Gdk, GLib, Gtk
from luma_appkit import BarAction, BarSearch
from luma_appkit.action_center import make_control
from luma_appkit import lumaui_tokens

# Matches the engine overlay's own find field: one query per pause in typing.
QUERY_DELAY_MS = 120
# HandleNativeFind rejects longer text.
MAX_QUERY_BYTES = 4096


def count_text(active, matches):
    if not matches:
        return 'No matches'
    return f'{active} of {matches}'


def page_identity(state):
    """A tab and its document; a change of fragment only is the same page."""
    state = state or {}
    url = state.get('activeUrl') or ''
    try:
        url = urlsplit(url)._replace(fragment='').geturl()
    except ValueError:
        pass
    return state.get('activeTabId'), url


def step_key(keyval, state):
    """+1 or -1 for a key that steps through matches anywhere in the window."""
    shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
    meaningful = state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK |
                          Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK)
    if keyval == Gdk.KEY_F3 and not meaningful:
        return -1 if shift else 1
    if keyval in (Gdk.KEY_g, Gdk.KEY_G) and meaningful == Gdk.ModifierType.CONTROL_MASK:
        return -1 if shift else 1
    return None


def field_key(keyval, state):
    """What a key does inside the find field: 'close', +1, -1 or None."""
    shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
    plain = not state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK |
                         Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK)
    if keyval == Gdk.KEY_Escape:
        return 'close'
    if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter) and plain:
        return -1 if shift else 1
    if keyval == Gdk.KEY_Down and plain and not shift:
        return 1
    if keyval == Gdk.KEY_Up and plain and not shift:
        return -1
    return None


class NativeFind:
    def __init__(self, host):
        self.host = host
        self.query = ''
        self.active = False
        self.result = None
        self.item = None
        self.count = None
        self.keys = ()
        self.field = None
        self.page = None
        self.loading = False
        self.width = 0
        self.timer = None
        self.composing = False
        # Every request and result is checked against this page and query.
        self.generation = 0
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.window_key)
        host.add_controller(keys)
        self.window_keys = keys

    # ── the bar ────────────────────────────────────────────────────────────

    @property
    def center(self):
        return self.host.responsive.center

    def open(self):
        """Ctrl+F: show the field (or focus it again) with the last query selected."""
        responsive = self.host.responsive
        if not self.host.services or not (self.host.state or {}).get('activeTabId'):
            return
        if self.host.open_popover:
            self.host.open_popover.popdown()
        self.host.address_suggestions.close()
        responsive.reveal_bar()
        if self.active and self.center.searching and self.field is not None:
            self.focus_field(select=True)
            return
        # The bar's resting width, before its row is swapped (desktop keeps it).
        center = self.center
        self.width = max(center.get_width() if center.get_mapped() else 0,
                         center.measure(Gtk.Orientation.HORIZONTAL, -1)[1])
        responsive.center.close_search()
        responsive.panel = None
        self.page = page_identity(self.host.state)
        self.loading = bool((self.host.state or {}).get('loading'))
        self.active = True
        self.result = None
        self.show()
        if self.query:
            self.search(forward=True)

    def show(self, *, focus=True):
        """Put the find row in the bar (again, after the bar is rebuilt)."""
        self.item = BarSearch('Find on page', label='Find on page', text=self.query,
                              on_change=self.changed, on_close=self.closed_by_bar)
        self.center.open_search(self.item)
        live = getattr(self.center, '_search', None)
        if live is not None:
            # Clicking into the page leaves find open, even with an empty field.
            live[1].on_empty_leave = None
        row = self.center.entry_row
        well = row.get_first_child()
        self.field = _descendant_text(well)
        # The count is the field's own end: after the query, in place of its clear key.
        self.count = Gtk.Label(visible=False, accessible_role=Gtk.AccessibleRole.STATUS)
        self.count.add_css_class('viola-find-count')
        self.count.add_css_class('numeric')
        clear = live[1].clear_button if live is not None else None
        if clear is not None:
            clear.set_visible(False)
            clear.set_child_visible(False)
            self.count.insert_before(well, clear)
        else:
            well.append(self.count)
        # Previous and Next go between the field and ✕ (the row's last key).
        close = row.get_last_child()
        self.keys = []
        for icon, tooltip, name, direction in (
                ('chevron-up', 'Previous (Shift+Enter)', 'Previous match', -1),
                ('chevron-down', 'Next (Enter)', 'Next match', 1)):
            key = make_control(BarAction(icon, tooltip=tooltip,
                                         on_activate=lambda d=direction: self.step(d)))
            key.update_property([Gtk.AccessibleProperty.LABEL], [name])
            key.insert_before(row, close)
            self.keys.append(key)
        close.set_tooltip_text('Close (Esc)')
        close.update_property([Gtk.AccessibleProperty.LABEL], ['Close find'])
        self.fit()
        if self.field is not None:
            keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            keys.connect('key-pressed', self.field_key)
            self.field.add_controller(keys)
            # Return belongs to an input method while it composes.
            self.field.connect('preedit-changed', self.preedit)
        self.render_count()
        if focus:
            GLib.idle_add(lambda: (self.active and self.focus_field(select=True), False)[1])

    def focus_field(self, *, select):
        if self.field is None or not self.field.get_mapped():
            return False
        self.field.grab_focus()
        if select:
            self.field.select_region(0, -1)
        return True

    def preedit(self, _text, preedit):
        self.composing = bool(preedit)

    def render_count(self):
        if self.count is None:
            return
        found = self.result if self.result and self.result.get('text') == self.query else None
        matches = int(found.get('matches') or 0) if found else 0
        text = count_text(int(found.get('active') or 0), matches) if self.query and found else ''
        if self.count.get_label() != text:
            self.count.set_label(text)
            self.count.update_property([Gtk.AccessibleProperty.LABEL], [text])
        self.count.set_visible(bool(text))
        (self.count.add_css_class if found and not matches else self.count.remove_css_class)('none')
        for key in self.keys:
            key.set_sensitive(matches > 0)

    def fit(self):
        """A desktop bar keeps its resting width while it finds; a phone bar spans the window."""
        if not self.active or not self.center.searching:
            return
        phone = getattr(self.host.responsive, 'phone', False)
        width = -1
        if not phone and self.width:
            host = self.center.get_parent()
            room = host.get_width() - lumaui_tokens.ACTION_CENTER['bar_inset'] if host else 0
            width = min(self.width, room) if room > 0 else self.width
        if self.center.get_size_request()[0] != width:
            self.center.set_size_request(width, -1)

    def close(self, *, refocus=True):
        if not self.active:
            return
        self.active = False
        self.finish()
        if self.center.searching and self.item is not None:
            item, self.item = self.item, None
            item.on_close = None
            self.center.close_search()
        self.item = self.count = self.field = None
        self.keys = ()
        self.center.set_size_request(-1, -1)
        if refocus:
            self.host.page.grab_focus()

    def closed_by_bar(self):
        # ✕: the bar has already given its row back.
        if self.active:
            self.active = False
            self.item = self.count = self.field = None
            self.keys = ()
            self.center.set_size_request(-1, -1)
            self.finish()
            self.host.page.grab_focus()

    def finish(self):
        self.generation += 1
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self.result = None
        services = self.host.services
        if services:
            self.host.submit(lambda: services.send('overlay', 'find:close'))

    def hold(self):
        """The bar is about to give its row back for a rebuild; that is not a close."""
        if self.item is not None:
            self.item.on_close = None

    def rebuilt(self):
        """The bar's row was rebuilt (layout, extensions): bring the find row back."""
        if self.active and not self.center.searching:
            focus = self.host.get_focus()
            # Focus returns to the field only if the rebuild took it from there.
            self.show(focus=focus is None or not focus.get_mapped()
                      or focus is self.field or focus.is_ancestor(self.center))

    def state_changed(self, state):
        if not self.active:
            return
        loading = bool((state or {}).get('loading'))
        started, self.loading = loading and not self.loading, loading
        # Another tab, another document, or a load (a reload too) ends the find.
        if page_identity(state) != self.page or started:
            self.close(refocus=False)

    def diagnostics(self):
        """The find row's geometry in window pixels, for conform and QA."""
        def rect(widget):
            if widget is None or not widget.get_mapped():
                return None
            valid, bounds = widget.compute_bounds(self.host)
            return [round(bounds.get_x(), 1), round(bounds.get_y(), 1),
                    round(bounds.get_width(), 1), round(bounds.get_height(), 1)] if valid else None
        row = self.center.entry_row if self.active else None
        children = []
        child = row.get_first_child() if row is not None else None
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        return {'active': self.active, 'query': self.query,
                'count': self.count.get_label() if self.count is not None and self.count.get_visible() else '',
                'bar': rect(self.center.bar) if self.active else None,
                'field': rect(children[0]) if children else None,
                'buttons': [rect(button) for button in children[1:]],
                'focus_in_field': bool(self.field is not None and self.field.has_focus()),
                'scale': self.host.get_scale_factor()}

    # ── searching ──────────────────────────────────────────────────────────

    def changed(self, text):
        self.query = text
        self.generation += 1
        if self.timer is not None:
            GLib.source_remove(self.timer)
        def run():
            self.timer = None
            if self.active:
                self.search(forward=True)
            return GLib.SOURCE_REMOVE
        self.timer = GLib.timeout_add(QUERY_DELAY_MS, run)
        self.render_count()

    def step(self, direction):
        if not self.active:
            self.open()
            return
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self.search(forward=direction > 0)

    def search(self, *, forward):
        """One find request; the same text again steps to the next match (Chromium)."""
        services = self.host.services
        target = getattr(self.host.page_input, 'target', None)
        text = self.query if len(self.query.encode('utf-8')) <= MAX_QUERY_BYTES else ''
        if not services or not target:
            return
        self.generation += 1
        payload = {'text': text, 'targetId': target, 'forward': bool(forward)}
        self.host.submit(lambda: services.send('overlay', 'find:query', payload))
        if not text:
            self.result = None
            self.render_count()

    def receive(self, result):
        """find:result from the engine, on the GTK thread."""
        if (not self.active or not isinstance(result, dict)
                or result.get('targetId') != getattr(self.host.page_input, 'target', None)
                or result.get('text') != self.query):
            return GLib.SOURCE_REMOVE
        self.result = result
        self.render_count()
        return GLib.SOURCE_REMOVE

    # ── keys ───────────────────────────────────────────────────────────────

    def field_key(self, _controller, keyval, _code, state):
        if self.composing:
            return False
        action = field_key(keyval, state)
        if action == 'close':
            self.close()
            return True
        if action is not None:
            if self.query:
                self.step(action)
            return True
        return False

    def window_key(self, _controller, keyval, _code, state):
        direction = step_key(keyval, state)
        if direction is None:
            return False
        if self.active and self.query:
            self.step(direction)
        else:
            self.open()
        return True


def _descendant_text(widget):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Text):
            return child
        found = _descendant_text(child)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None
