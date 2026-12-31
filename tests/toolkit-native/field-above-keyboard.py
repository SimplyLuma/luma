#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A page that gets shorter keeps its focused text field in view (patch 0021).

An on-screen keyboard shrinks the window after the field has the focus.
"""
import time

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk  # noqa: E402

TALL, SHORT = 740, 430
Gtk.init()
page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
fields = []
for _ in range(12):
    label = Gtk.Label(label='Name')
    label.set_size_request(-1, 60)
    page.append(label)
    fields.append(Gtk.Entry())
    fields[-1].set_size_request(-1, 40)
    page.append(fields[-1])
button = Gtk.Button(label='Join')
page.append(button)
editor = Gtk.TextView()
editor.set_size_request(-1, 200)
page.append(editor)
viewport = Gtk.Viewport()
viewport.set_child(page)
scroller = Gtk.ScrolledWindow()
scroller.set_child(viewport)
window = Gtk.Window(decorated=False, default_width=360, default_height=TALL)
window.set_child(scroller)
window.present()
position = scroller.get_vadjustment()


def wait(ready, what):
    end = time.monotonic() + 10
    while not ready():
        assert time.monotonic() < end, what
        GLib.MainContext.default().iteration(False)
        time.sleep(0.002)


def settle():
    end = time.monotonic() + 0.3
    wait(lambda: time.monotonic() > end, '')


def height(value):
    window.set_default_size(360, value)
    wait(lambda: viewport.get_height() == value, f'the page never got {value} high')
    settle()


def visible(field):
    _, box = field.compute_bounds(viewport)
    return box.get_y() >= 0 and box.get_y() + box.get_height() <= viewport.get_height()


def start(widget, scrolled=0):
    height(TALL)
    widget.grab_focus()
    settle()
    position.set_value(scrolled)
    settle()


wait(lambda: viewport.get_height() > 0, 'no page')

start(fields[5])
assert visible(fields[5])
height(SHORT)
assert visible(fields[5]), 'the keyboard covers the field'
height(SHORT - 30)
assert visible(fields[5]), 'a higher keyboard covers the field'

start(fields[3])
height(380)  # the edge goes through the field
assert visible(fields[3]), 'the keyboard covers half of the field'

start(fields[0])
height(SHORT)
assert position.get_value() == 0, 'the page moved for a field that was clear'

start(fields[1], 700)
height(SHORT)
assert not visible(fields[1]), 'the page went back to a field scrolled away'

# By hand, on a desktop: nothing moves while the field is clear, then the page
# follows the edge by what is missing.
start(fields[5])
last = position.get_value()
for size in range(TALL, SHORT, -9):
    height(size)
    now = position.get_value()
    _, box = fields[5].compute_bounds(viewport)
    assert 0 <= now - last <= 9, f'the page jumped by {now - last}'
    assert now == last or abs(box.get_y() + box.get_height() - size) <= 1, 'the page moved too early'
    last = now
assert visible(fields[5])
height(TALL)
assert position.get_value() == last, 'the page jumped back'

start(editor, 600)
before = position.get_value()
height(SHORT)
assert position.get_value() == before, 'the page moved for a text view'

viewport.set_property('scroll-to-focus', False)
start(fields[5])
height(SHORT)
assert position.get_value() == 0, 'the page moved although it scrolls itself'
viewport.set_property('scroll-to-focus', True)

start(button)
wait(lambda: button.compute_bounds(viewport)[0], 'no button')
before = position.get_value()
height(SHORT)
assert position.get_value() == before, 'the page moved for a button'
print('PASS viewport: the focused text field stays above the keyboard')
