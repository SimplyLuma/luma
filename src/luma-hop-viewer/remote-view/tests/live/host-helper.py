#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Runs inside the RDP host's session: records what arrives (typed text, pointer, buttons, scroll, clipboard) into
# files under argv[1], sets its clipboard from <dir>/clip-in when that file changes, animates while <dir>/animate exists.
import os, sys
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, GLib

d = sys.argv[1]

def put(name, text):
    tmp = os.path.join(d, name + '.tmp')
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, os.path.join(d, name))

def activate(app):
    win = Gtk.ApplicationWindow(application=app, decorated=False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    entry = Gtk.Text(hexpand=True)
    entry.connect('changed', lambda e: put('typed', e.get_text()))
    area = Gtk.DrawingArea(vexpand=True, hexpand=True)
    pos = [0]
    def draw(a, cr, w, h):
        cr.set_source_rgb(0.1, 0.1, 0.1); cr.paint()
        cr.set_source_rgb(0.9, 0.5, 0.1); cr.rectangle(pos[0] % max(w, 1), 0, 40, h); cr.fill()
    area.set_draw_func(draw)
    def tick(w, clock):
        if os.path.exists(os.path.join(d, 'animate')):
            pos[0] += 8
            w.queue_draw()
        return True
    area.add_tick_callback(tick)
    box.append(entry); box.append(area)
    win.set_child(box)

    motion = Gtk.EventControllerMotion()
    def moved(c, x, y):
        # window-relative logical pixels; the window is fullscreen on the only monitor, so times the monitor scale
        # these are remote desktop pixels
        s = win.get_surface().get_scale() if win.get_surface() else 1
        put('pointer', '%.2f %.2f' % (x * s, y * s))
    motion.connect('motion', moved)
    motion.connect('enter', moved)  # a pointer that arrives by one jump enters rather than moves
    win.add_controller(motion)
    click = Gtk.GestureClick(button=0)
    click.connect('pressed', lambda g, n, x, y: put('button', str(g.get_current_button())))
    win.add_controller(click)
    scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
    acc = [0.0, 0.0]
    def scrolled(c, dx, dy):
        acc[0] += dx; acc[1] += dy
        put('scroll', '%.3f %.3f %s' % (acc[0], acc[1], c.get_unit().value_nick))
        return True
    scroll.connect('scroll', scrolled)
    win.add_controller(scroll)

    clip = win.get_clipboard()
    def got(cb, res):
        try:
            put('clip-out', cb.read_text_finish(res) or '')
        except GLib.Error as e:
            put('clip-out-error', e.message)
    clip.connect('changed', lambda cb: None if cb.is_local() else cb.read_text_async(None, got))
    seen = [0]
    def check_clip_in():
        p = os.path.join(d, 'clip-in')
        if os.path.exists(p) and os.stat(p).st_mtime_ns != seen[0]:
            seen[0] = os.stat(p).st_mtime_ns
            clip.set(open(p).read())
        return True
    GLib.timeout_add(100, check_clip_in)
    win.fullscreen()
    win.present()
    entry.grab_focus()
    put('ready', '1')

app = Gtk.Application(application_id='org.projectluma.HopTestHost')
app.connect('activate', activate)
app.run([])
