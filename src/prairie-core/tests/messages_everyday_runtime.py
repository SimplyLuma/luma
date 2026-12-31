#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""What people do in Messages all day, in the real window over invented accounts (messages_stand_in).

    messages_everyday_runtime.py [CASE ...]    all of them, or only those named
    PICTURES=folder ...                        keeps a picture of the window after each
"""
from contextlib import contextmanager, redirect_stderr, suppress
from io import StringIO
from itertools import chain, repeat
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

from messages_stand_in import (OTHER, ROOT, PHONE, SLOTS, connect, delivered, in_store, labels, named, reacted, requests,
                               settle, turned_away, wait, widgets, window)
import gi
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk
from prairie_apps.messages_app_rpc import BUSY

ME, SAM, ALEX = '+12025550100', '+12025550101', '+12025550102'


def person(address, name, phone): return {'id': address, 'kind': 'direct', 'participants': [{'id': phone, 'name': name, 'phone': phone}]}


def seed(stores):
    store = stores[PHONE]
    for address, name, phone in (('chat.sam', 'Sam Lee', SAM), ('chat.alex', 'Alex Roe', ALEX)):
        store.remember_conversation(person(address, name, phone))
        store.set_display_name(address, name)
        for m in range(30):
            store.add(address, f'{name} {m}', direction='incoming' if m % 2 else 'outgoing', state='read' if m % 2 else 'sent',
                      timestamp=1_798_000_000 + m * 60)
    store.remember_conversation({'id': 'chat.team', 'kind': 'group', 'participants': [
        {'id': 'p1', 'name': 'Sam Lee', 'phone': SAM}, {'id': 'p2', 'name': 'Sam Okafor', 'phone': '+12025550103'},
        {'id': 'p3', 'name': 'Alex Roe', 'phone': ALEX}, {'id': 'p4', 'name': '', 'phone': '+12025550104'},
        {'id': 'p5', 'name': '+1 (202) 555-0105', 'phone': '+12025550105'}]})
    store.set_display_name('chat.team', 'The team')
    for m, (who, name) in enumerate((('p1', 'Sam Lee'), ('p2', 'Sam Okafor'), ('p3', 'Alex Roe'), ('p4', '+12025550104'),
                                     ('p5', '+1 (202) 555-0105'), ('p9', 'Somebody Else'))):
        said = store.add('chat.team', f'from {who}', direction='incoming', state='read', timestamp=1_798_100_000 + m * 60)
        store.set_sender(said.uid, who, name)
    store._connection.commit()
    store.remember_conversation(person('chat.photos', 'Pat Moss', '+12025550106'))
    store.set_display_name('chat.photos', 'Pat Moss')
    for m in range(24):
        files = [photo(m)] if m % 2 else [ROOT / 'notes.txt'] if m == 22 else [broken()] if m == 2 else []
        added = [store.attach_file('chat.photos', path) for path in files]
        store.add('chat.photos', f'look {m}', direction='incoming', state='read', timestamp=1_797_900_000 + m * 60,
                  attachment_uids=tuple(item.uid for item in added))


    store.remember_conversation(person('chat.long', 'Lou Long', '+12025550108'))
    store.set_display_name('chat.long', 'Lou Long')
    for m in range(700):
        store.add('chat.long', f'long {m} ' + 'and more ' * (m % 17), direction='incoming' if m % 3 else 'outgoing',
                  state='read' if m % 3 else 'sent', timestamp=1_797_000_000 + m * 1800)


def photo(number):
    path = ROOT / f'photo{number}.png'
    pixels = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 900, 675)
    pixels.fill(0x2060a0ff + (number * 9 << 24)); pixels.savev(str(path), 'png', [], [])
    (ROOT / 'notes.txt').write_text('notes')
    return path


def broken():
    path = ROOT / 'broken.png'; path.write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(64))
    return path


def texts(view): return [message['text'] for message in view._messages()]


def key(view, address): return next(k for k, entry in view._entry_by_id.items() if entry['address'] == address)


def write(view, text):
    """Sends it and gives the message; two in one second may stand in either order, so it is found by its text."""
    view.bar_entry.set_text(text); view._send(); settle()
    return next(message for message in view._messages() if message['text'] == text)


def replies(view):
    """A reply says what it answers, until it is sent or given up."""
    view.open(key(view, 'chat.sam'))
    asked = view._messages()[-1]
    view._reply_to(asked)
    assert in_store(lambda s: s.draft_reply('chat.sam')).message_uid == asked['id'], 'kept with the conversation'
    view.open(key(view, 'chat.alex')); assert view.reply is None
    view.open(key(view, 'chat.sam')); assert view.reply['id'] == asked['id'], 'still there on coming back'
    assert write(view, 'an answer')['reply'] == asked['id'], 'the answer carries it'
    assert view.reply is None and in_store(lambda s: s.draft_reply('chat.sam')) is None
    assert write(view, 'and more')['reply'] is None, 'only once'
    view._reply_to(asked); view._cancel_reply()
    assert write(view, 'not an answer')['reply'] is None, 'given up'


def reactions(view):
    """One's own reaction is marked as one's own, a second press takes it back, and any emoji is one."""
    rainbow = '\U0001f3f3\ufe0f\u200d\U0001f308'
    view.open(key(view, 'chat.alex'))
    item = view._messages()[-1]
    assert in_store(lambda s: s.replace_reactions(item['id'], [{'sender': ALEX, 'emoji': rainbow}])), 'an emoji of several parts'
    view.client.forget_reads(); view.render_thread()

    def shown(): return view._messages()[-1]['reactions']
    assert shown() == {rainbow: [ALEX]}
    reacted.clear()
    view._react_selected(view._messages()[-1], '❤️')
    wait('the reaction', lambda: '❤️' in shown()); settle()
    assert shown()['❤️'] == ['me']
    pill = named(view.history, 'msg-reactions-' + item['id'])
    buttons = [w for w in widgets(pill) if w.has_css_class('messages-reaction')]
    assert {b.get_tooltip_text(): b.has_css_class('on') for b in buttons} == {'Alex Roe': False, 'You': True}
    view._react_selected(view._messages()[-1], '❤️')
    wait('taken back', lambda: '❤️' not in shown())
    assert [values[2] for values in reacted] == ['❤️', '']


def names(view):
    """In a group: first names, both names where two share one, a number whole, and each their own person."""
    view.open(key(view, 'chat.team'))
    people = labels(view.history)
    for name in ('Sam Lee', 'Sam Okafor', 'Alex', '+12025550104', '+1 (202) 555-0105', 'Somebody'):
        assert name in people, (name, people)
    assert 'Sam Lee, Sam Okafor, Alex, +12025550104, +1 (202) 555-0105' in people, people
    assert [m['from'] for m in view._messages()] == ['p1', 'p2', 'p3', 'p4', 'p5', 'Somebody Else']


def files(view):
    """Photos and files come behind the window, and only the photos near what is in view stay unpacked."""
    settle(1); requests.clear()
    view.open(key(view, 'chat.photos'))
    main = [method for on_main, method, _ in requests if on_main]
    assert 'ApplicationAttachment' not in main and len(main) <= 1, main

    def there(): return [isinstance(slot[0].get_paintable(), Gdk.Texture) for slot in view._photo_slots]
    assert len(there()) == 13 and view._photos[0].get_size_request() == (300, 225), 'their places are there at once'
    wait('the newest photos', lambda: there()[-2:] == [True] * 2)
    height = view.history.get_height(); settle(1)
    assert view.history.get_height() == height, 'nothing moved when they came'
    assert not there()[0], 'not those far above'
    assert not any(method == 'ApplicationAttachment' and on_main for on_main, method, _ in requests)
    view._reader_scrolled_at = 1e18; view.scroller.get_vadjustment().set_value(0)
    wait('the oldest photo', lambda: there()[0]); settle(.5)
    assert not there()[-1], 'the newest were let go'
    view._reader_scrolled_at = 0; view._scroll_to_end()
    wait('the newest again', lambda: there()[-1])
    def cards(root): return {card.name for card in widgets(root) if card.has_css_class('lumaui-file-card')}
    wait('a file and a photo that cannot be shown as cards', lambda: cards(view.history) == {'notes.txt', 'broken.png'})
    wait('the details', lambda: 'notes.txt' in cards(view.details))


def places(view):
    """A conversation opens at its last message in the first frame, and the bar never covers that message."""
    def covered():
        """How far the last message reaches under the bar, as drawn."""
        bar = view.center.bar.compute_bounds(view.owner)[1]
        last = view._message_rows[view._messages()[-1]['id']].compute_bounds(view.owner)[1]
        return round(last.get_y() + last.get_height() - bar.get_y())

    for address in ('chat.sam', 'chat.photos', 'chat.alex'):
        drawn, clock = [], view.history.get_frame_clock()
        view.open(key(view, address))
        watch = clock.connect('after-paint', lambda _clock: drawn.append(covered()))
        wait('a frame', lambda: drawn); settle(.6); clock.disconnect(watch)
        assert len(set(drawn)) == 1 and drawn[0] <= 0, (address, drawn)
    space, tall = covered(), view.center.bar.get_height()
    view._reply_to(view._messages()[-1]); settle(.6)
    assert view.center.bar.get_height() > tall and covered() == space, (tall, space, covered())
    view._cancel_reply(); settle(.6)
    assert covered() == space, (space, covered())


def search(view):
    """Search answers with the key, by name or number, and finds what was written without holding the window up."""
    every = dict(view._rows)
    def listed(): return {view._entry_by_id[k]['address'] for k, row in view._rows.items() if row.get_visible()}
    settle(1); requests.clear()
    for typed, found in (('sam l', {'chat.sam', 'chat.team'}), ('ROÉ', {'chat.alex', 'chat.team'}),
                         ('555-0106', {'chat.photos'}), ('the team', {'chat.team'})):
        view._search(typed)
        assert listed() == found, (typed, listed())  # before anything was asked
    view._search('look 17')  # said long before the last message
    assert listed() == set()
    assert named(view.sidebar, 'msg-no-results') is None, 'not before everything was looked at'
    wait('what was written', lambda: listed() == {'chat.photos'})
    view._search('nobody said this')
    wait('no results', lambda: named(view.sidebar, 'msg-no-results') is not None); assert not listed()
    assert not [request for request in requests if request[0]], 'nothing was asked on the main thread'
    view.render_sidebar(); assert not listed(), 'still searched after a refresh'
    view._search('')
    assert len(listed()) == len(every) and named(view.sidebar, 'msg-no-results') is None
    assert view._rows == every, 'the rows were kept'


def times(view):
    """The list says how long ago somebody last wrote."""
    from prairie_apps.messages_port import _ago
    now, day = 1_798_900_000, 86400
    said = [_ago(now - days * day, now) for days in (1, 2, 6.9, 7, 13, 14, 27)]
    assert said == ['1 day ago', '2 days ago', '6 days ago', '1 week ago', '1 week ago', '2 weeks ago', '3 weeks ago'], said
    assert _ago(now - 3600, now).endswith((' AM', ' PM')) and _ago(0) == ''
    assert [part.isdigit() for part in (_ago(now - 40 * day, now) + ' ' + _ago(now - 400 * day, now)).split()] == [False, True, False, True]
    entry = view._entry_by_id[key(view, 'chat.sam')]
    assert entry['when'] == _ago(entry['record'].updated)


def menus(view):
    """The emoji are a small menu; what one can do with a message stays beside it without blinking."""
    view.open(key(view, 'chat.sam')); settle()
    view._emoji_menu(); settle(.4)
    grid = view._emoji_pop.get_child()
    assert grid.get_width() <= 6 * 36 + 10 and view._emoji_pop.get_width() <= grid.get_width() + 40, \
        (grid.get_width(), view._emoji_pop.get_width())
    view._emoji_pop.popdown()
    item = view._messages()[-1]
    show, view._show_quick = view._show_quick, lambda *_: None  # the display's own pointer may rest on a message
    row, other = (view._message_rows[view._messages()[i]['id']] for i in (-1, -2))
    show(row, item, False); shown = view._quick_pop; settle(.1)
    settle(.4); size = shown.get_width(), shown.get_height()
    assert shown.get_mapped() and 0 < size[0] < 250 and 0 < size[1] < 80, ('it is on the screen, and small', shown.get_mapped(), size)
    view._hide_quick_soon(); settle(.25); assert view._quick_pop is shown, 'time to get there'
    show(row, item, False); assert view._quick_pop is shown, 'the same one'
    settle(.6); assert view._quick_pop is shown, 'and it stays'
    show(other, view._messages()[-2], False); assert view._quick_pop is not shown
    view._hide_quick_soon(); settle(.6); assert view._quick_pop is None


def new_message(view):
    """A new message says which account it goes out from; that can be changed, and has a setting."""
    from gi.repository import Adw, Gtk
    other = next(s for s in view.owner.services if s.id.endswith(OTHER))
    phone = next(s for s in view.owner.services if s.id.endswith(PHONE))
    assert [s.id for s, *_ in view.owner.send_services()] == [phone.id, other.id]
    view.owner.remember('start-from', ''); view.owner.remember('send-service', '')

    def listed(): return [c['name'] for c in view._new_candidates]
    view.new_message(); settle()
    pop = view._new_pop
    field, place = named(pop, 'msg-new-search'), named(pop, 'msg-new-from')
    assert 'From Google Messages' in labels(place) and view._new_sender()[0] is phone
    assert {'Sam Lee', 'Alex Roe', 'Pat Moss', 'Lou Long', 'Kim Contact'} <= set(listed()) and 'The team' not in listed()
    field.set_text('kim'); assert listed() == ['Kim Contact']
    field.set_text('(202) 555-0106'); assert listed() == ['Pat Moss'], 'who one writes with already, not a new one'
    field.set_text('+1 202 555 0177'); assert [c['subtitle'] for c in view._new_candidates] == ['New, from Google Messages']
    place.open(); settle(.1); assert {'Google Messages', 'Signal'} <= set(labels(place))
    place.choose(other.id)
    assert 'From Signal' in labels(place) and [c['subtitle'] for c in view._new_candidates] == ['New, from Signal']
    field.emit('activate')
    wait('the conversation', lambda: view.current['address'] == '+12025550177'); assert view.current['service'] is other
    assert view.owner._default_send_service() is other, 'the one used last'
    field = None
    view.owner.remember('start-from', phone.id); assert view.owner._default_send_service() is phone, 'the one always wanted'
    view.new_message(); settle()
    named(view._new_pop, 'msg-new-search').set_text('sam lee'); named(view._new_pop, 'msg-new-search').emit('activate')
    wait('the one there is', lambda: view.current['address'] == 'chat.sam')

    view.owner._show_accounts(); settle()
    row = named(view.owner.accounts_dialog, 'messages-start-from')
    assert isinstance(row, Adw.ComboRow) and row.get_model().get_string(row.get_selected()).startswith('Google Messages')
    row.set_selected(0); assert view.owner.recall('start-from') == '' and view.owner._default_send_service() is phone
    view.owner.accounts_dialog.close(); settle()


def busy(view):
    """A busy agent holds a send or a photo up; it never loses one."""
    def sent(text): return [r.uid for r in in_store(lambda s: s.thread('chat.sam')) if r.body == text]

    def draw(error):
        if error is not None: raise error

    @contextmanager
    def taken(seconds):
        for _ in range(4): SLOTS.acquire()
        threading.Timer(seconds, lambda: SLOTS.release(4)).start()
        yield
        time.sleep(seconds)
    view.open(key(view, 'chat.sam')); settle(.5); turned_away.clear()
    with taken(.4): write(view, 'while it was busy')
    assert True in turned_away and len(sent('while it was busy')) == 1 and not view.bar_entry.text, turned_away

    said = []
    with patch.object(view, '_notice', said.append):
        with taken(3):
            view.bar_entry.set_text('too busy'); view._send()
            assert said == ['Messages is busy. Try again.'] and view.bar_entry.text == 'too busy'
        assert not sent('too busy')
        settle(.5); write(view, 'too busy')
        assert len(said) == 1 and len(sent('too busy')) == 1

    # Without an answer nobody knows whether it was taken; that is said, not kept in the journal.
    said.clear()
    late = GLib.Error.new_literal(Gio.io_error_quark(), 'Timeout was reached', Gio.IOErrorEnum.TIMED_OUT)
    with patch.object(view, '_notice', said.append), patch.object(view.owner.agent, 'write', side_effect=late):
        view.bar_entry.set_text('no answer'); view._send()
    assert said == ['This may be on its way. Look before sending again.'] and view.bar_entry.text == 'no answer', said

    # It fills up just after it took the message: that is sent, and nobody is asked to send it again.
    said.clear(); requests.clear()
    full = chain([GLib.Error(f'GDBus.Error:{BUSY}: Messages is busy. Try again.')], repeat(None))
    with patch.object(view, '_notice', said.append), patch.object(view, 'render_thread', lambda **_: draw(next(full))):
        view.bar_entry.set_text('full right after'); view._send()
    settle(.5)
    assert not said and not view.bar_entry.text and len(sent('full right after')) == 1, (said, view.bar_entry.text)
    assert len([1 for _, method, _operation in requests if method == 'Send']) == 1, requests
    view.render_thread(); settle()

    # The pointer crosses the list: one conversation at a time is fetched, and the one it stays on.
    view.owner.agent.forget_reads(); settle(1); turned_away.clear(); requests.clear()
    rows = list(view._rows.values())
    for row in rows: view._prepare(row)
    view.bar_entry.set_text('after crossing'); view._send(); settle(1)
    assert not turned_away and len(sent('after crossing')) == 1
    assert len([1 for on_main, _, operation in requests if operation == 'batch' and not on_main]) <= 4, requests
    last = view._entry_by_id[rows[-1].entry_id]; requests.clear()
    last['service'].store.thread(last['address'])
    assert not requests and view._prepare_next is None, 'the one it stayed on is there'

    view.open(key(view, 'chat.alex')); settle(.5)
    for kept in Path(view._entry_by_id[key(view, 'chat.photos')]['service'].store.path).parent.glob('*'):
        if len(kept.name) == 64: kept.unlink()
    with taken(.5): view.open(key(view, 'chat.photos'))
    wait('the photos', lambda: [isinstance(slot[0].get_paintable(), Gdk.Texture) for slot in view._photo_slots][-2:] == [True] * 2)


def undrawn(view):
    """A fault while a sent message is drawn doesn't keep it here, nor make anybody send it twice."""
    view.open(key(view, 'chat.sam')); settle(.5)
    text, journal = 'nobody drew this', StringIO()

    def enter():
        with suppress(TypeError): view._send()
        settle(.5)
    with patch.object(view, 'render_thread', side_effect=TypeError(text)), redirect_stderr(journal):
        view.bar_entry.set_text(text); enter()
        at_once, field = delivered.count(text), view.bar_entry.text
        connect(); connected = delivered.count(text)
        enter(); connect()
    assert (at_once, connected, delivered.count(text), field) == (1, 1, 1, ''), (at_once, connected, delivered.count(text), field)
    assert len(in_store(lambda s: [r for r in s.thread('chat.sam') if r.body == text])) == 1
    said = [line for line in journal.getvalue().splitlines() if "wasn't drawn yet" in line]
    assert len(said) == 1 and 'TypeError in ' in said[0] and text not in said[0], said
    view.render_thread(); settle()
    assert [message['text'] for message in view._messages()].count(text) == 1


def typing(view):
    """The next message is typed where the last one was; the keyboard is given back there and taken from nowhere."""
    def has(): return (focus := view.owner.get_focus()) is not None and focus.is_ancestor(view.bar_entry.widget)
    def type_(text): view.bar_entry.widget.buffer.insert_at_cursor(text)
    def enter(): view.bar_entry._submit()
    alex = key(view, 'chat.alex'); view.open(alex); settle()
    view.bar_entry.focus(); type_('first'); enter()
    assert has(), 'the field lost the keyboard to ' + repr(view.owner.get_focus())
    type_('second'); enter(); settle(.5)
    assert has() and view.bar_entry.text == '' and {*texts(view)[-2:]} == {'first', 'second'}, (has(), texts(view)[-3:])
    wait('both, once each', lambda: [delivered.count(t) for t in ('first', 'second')] == [1, 1])
    type_('halfway'); buffer = view.bar_entry.widget.buffer; buffer.place_cursor(buffer.get_iter_at_offset(4))
    view._composer(); type_('-'); settle()
    assert has() and view.bar_entry.text == 'half-way', view.bar_entry.text
    view.bar_entry.set_text('')

    search = next(w for w in widgets(view.owner) if w.get_name() != 'msg-composer-entry' and isinstance(w, Gtk.Editable)
                  and not w.is_ancestor(view.bar_entry.widget) and w.get_mapped())
    search.grab_focus(); there = view.owner.get_focus(); assert there is not None and not has()
    view._send('from elsewhere'); settle(.5)
    assert view.owner.get_focus() is there, 'who searches goes on searching'
    view.bar_entry.focus(); view.open(key(view, 'chat.sam')); settle()
    assert not has(), 'another conversation was opened: nothing is typed into it unasked'

    # On a phone the keyboard on the screen comes with the field.
    view._phone_mode = True
    try:
        view.bar_entry.focus(); view._composer(); assert not has(), 'it changed over just now'
        view.bar_entry.focus(); view._composer(); assert not has(), 'it may have been put away'
        view.bar_entry.focus(); type_('from a phone'); enter(); assert has(), 'who sends goes on'
    finally:
        view._phone_mode = False; view._composer()
    settle()


def let_go(view):
    """What was drawn before is let go: a window that is open for days doesn't grow with every message."""
    import gc

    def kept():
        gc.collect(); gc.collect()
        return sum(type(thing).__name__ in ('MessageBubble', 'MessageRun', 'SidebarRow') for thing in gc.get_objects())
    for address in ('chat.photos', 'chat.team', 'chat.sam'):
        view.open(key(view, address)); settle(.5); view.render_thread(); settle(.5)
        before = kept()
        for _ in range(5):
            view.render_thread(); view._listed = None; view.render_sidebar(); settle(.1)
        assert kept() <= before, (address, before, kept())


def long(view):
    """A long conversation is drawn from its end; earlier messages come as one gets there, and nothing moves."""
    view.open(key(view, 'chat.long')); settle(.6)
    adjustment, every = view.scroller.get_vadjustment(), view._messages()
    assert len(every) == 700 and 120 <= len(view._message_rows) <= 160, len(view._message_rows)
    assert every[-1]['id'] in view._message_rows and named(view.history, 'msg-intro').get_visible() is False

    def top(message):
        return round(view._message_rows[message['id']].compute_bounds(view.owner)[1].get_y())
    view._reader_scrolled_at = 1e18
    for part in range(2, 8):
        asked = []
        view._draw_earlier = lambda: asked.append(1)  # to look at it before
        adjustment.set_value(50); wait('the reader there', lambda: asked); settle(.1)
        del view._draw_earlier; view._earlier_source = 0
        drawn = [message for message in every if message['id'] in view._message_rows]
        seen = next(message for message in drawn if top(message) > 200)
        before, places, clock = len(drawn), [], view.history.get_frame_clock()
        start = top(seen)
        watch = clock.connect('after-paint', lambda _clock: places.append(top(seen)))
        GLib.idle_add(view._draw_earlier)
        wait('earlier ones', lambda: len(view._message_rows) > before); settle(.5); clock.disconnect(watch)
        assert set(places) == {start}, (part, start, places)
        if not view._earlier: break
    assert len(view._message_rows) == 700 and named(view.history, 'msg-intro').get_visible()
    days = [text for text in labels(view.history) if text in {message['day'] for message in every}]
    dates = {time.localtime(1_797_000_000 + m * 1800)[:3] for m in range(700)}  # 15 or 16, by the time zone
    assert len(days) == len(set(days)) == len(dates), days

    where = adjustment.get_value(); view.render_thread(); settle(.5)
    assert len(view._message_rows) == 700 and adjustment.get_value() == where, 'a reader up there stays there'
    view._reader_scrolled_at = 0; view._scroll_to_end(); view.render_thread(); settle(.5)
    assert len(view._message_rows) <= 160, 'and back at the end it is short again'
    view._jump_to_message(every[100]['id'])
    wait('the quoted one', lambda: every[100]['id'] in view._message_rows and 0 < top(every[100]) < view.owner.get_height())
    settle(.5); assert 0 < top(every[100]) < view.owner.get_height(), top(every[100])
    view.open(key(view, 'chat.sam')); settle()


CASES = (replies, reactions, names, files, places, search, times, menus, new_message, busy, undrawn, typing, let_go, long)


def main(wanted):
    from prairie_apps.eds_backend import ContactRecord
    contact = ContactRecord('1', 'Kim Contact', phone='+12025550109')
    with window(seed, accounts=(PHONE, OTHER), contacts=(contact,)) as view:
        for case in CASES:
            if wanted and case.__name__ not in wanted: continue
            case(view)
            print('ok:', ' '.join(case.__doc__.split()))
            if os.environ.get('PICTURES'):
                settle(); picture(view.owner, os.path.join(os.environ['PICTURES'], case.__name__ + '.png'))
    print('PASS Messages, every day')


def picture(widget, path):
    from gi.repository import Graphene, Gtk
    paintable = Gtk.WidgetPaintable.new(widget)
    snapshot = Gtk.Snapshot(); paintable.snapshot(snapshot, widget.get_width(), widget.get_height())
    node = snapshot.to_node()
    if node is not None:
        area = Graphene.Rect().init(0, 0, widget.get_width(), widget.get_height())
        widget.get_native().get_renderer().render_texture(node, area).save_to_png(path)


if __name__ == '__main__':
    main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(0)  # the window's daemon threads need no orderly exit
