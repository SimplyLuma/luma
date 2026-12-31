#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""What people do in Messages all day, in the real window over invented accounts (messages_stand_in).

    messages_everyday_runtime.py [CASE ...]    all of them, or only those named
    PICTURES=folder ...                        keeps a picture of the window after each
"""
import os
import sys

from messages_stand_in import COST, MAIN, OTHER, PHONE, in_store, labels, named, reacted, requests, settle, wait, widgets, window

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


def texts(view): return [message['text'] for message in view._messages()]


def key(view, address): return next(k for k, entry in view._entry_by_id.items() if entry['address'] == address)


def write(view, text):
    view.bar_entry.set_text(text); view._send(); settle()


def replies(view):
    """A reply says what it answers, until it is sent or given up."""
    view.open(key(view, 'chat.sam'))
    asked = view._messages()[-1]
    view._reply_to(asked)
    assert in_store(lambda s: s.draft_reply('chat.sam')).message_uid == asked['id'], 'kept with the conversation'
    view.open(key(view, 'chat.alex')); assert view.reply is None
    view.open(key(view, 'chat.sam')); assert view.reply['id'] == asked['id'], 'still there on coming back'
    write(view, 'an answer')
    sent = view._messages()[-1]
    assert sent['text'] == 'an answer' and sent['reply'] == asked['id'], 'the answer carries it'
    assert view.reply is None and in_store(lambda s: s.draft_reply('chat.sam')) is None
    write(view, 'and more'); assert view._messages()[-1]['reply'] is None, 'only once'
    view._reply_to(asked); view._cancel_reply(); write(view, 'not an answer')
    assert view._messages()[-1]['reply'] is None, 'given up'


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


CASES = (replies, reactions)


def main(wanted):
    with window(seed) as view:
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
