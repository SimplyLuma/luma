#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Runs inside the RDP host's session: records what arrives (typed text, pointer, buttons, scroll, keys, touches,
# clipboard: text, HTML, image, files) into files under argv[1], sets its clipboard from <dir>/clip-in (text),
# <dir>/clip-in-html (HTML + its text) or <dir>/clip-in-png (image) when one changes, animates while <dir>/animate
# exists. The window is fullscreen and marks the desktop's corners (red top-left, green top-right, blue bottom-left,
# yellow bottom-right, 24 px squares) so a client screenshot shows whether the whole desktop is visible.
import hashlib, os, sys, time
from urllib.parse import unquote, urlparse
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gtk, Gdk, GLib

d = sys.argv[1]
CORNERS = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0))

def put(name, text):
    tmp = os.path.join(d, name + '.tmp')
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, os.path.join(d, name))

def log(line):
    with open(os.path.join(d, 'events.log'), 'a') as f:
        f.write('%.3f %s\n' % (time.monotonic(), line))

def activate(app):
    win = Gtk.ApplicationWindow(application=app, decorated=False)
    overlay = Gtk.Overlay()
    entry = Gtk.Text(hexpand=True, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, width_chars=40)
    entry.connect('changed', lambda e: put('typed', e.get_text()))
    area = Gtk.DrawingArea(vexpand=True, hexpand=True)
    area.set_cursor_from_name('crosshair')
    pos = [0]
    def draw(a, cr, w, h):
        cr.set_source_rgb(0.1, 0.1, 0.1); cr.paint()
        cr.set_source_rgb(0.9, 0.5, 0.1); cr.rectangle(pos[0] % max(w, 1), 0, 40, h); cr.fill()
        for (x, y), rgb in zip(((0, 0), (w - 24, 0), (0, h - 24), (w - 24, h - 24)), CORNERS):
            cr.set_source_rgb(*rgb); cr.rectangle(x, y, 24, 24); cr.fill()
    area.set_draw_func(draw)
    def tick(w, clock):
        if os.path.exists(os.path.join(d, 'animate')):
            pos[0] += 8
            w.queue_draw()
        return True
    area.add_tick_callback(tick)
    overlay.set_child(area)
    overlay.add_overlay(entry)
    win.set_child(overlay)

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

    # every key, button and touch in order (events.log), for repeat / modifier / release / drag / touch checks
    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect('key-pressed', lambda c, kv, kc, st: log('kp %s %d' % (Gdk.keyval_name(kv), int(st))) and False)
    keys.connect('key-released', lambda c, kv, kc, st: log('kr %s %d' % (Gdk.keyval_name(kv), int(st))))
    win.add_controller(keys)
    def scale():
        return win.get_surface().get_scale() if win.get_surface() else 1
    def pointer_button(g, x, y, kind):
        if g.get_current_sequence() is None:  # pointer buttons; touches are logged below
            log('%s %d %.1f %.1f' % (kind, g.get_current_button(), x * scale(), y * scale()))
    click.connect('pressed', lambda g, n, x, y: pointer_button(g, x, y, 'bp'))
    click.connect('released', lambda g, n, x, y: pointer_button(g, x, y, 'br'))
    # Raw touch events, not a gesture: the Gtk.Text claims touch sequences that start on it, which ends a
    # window gesture at its first point and hides the motion.
    tkinds = {Gdk.EventType.TOUCH_BEGIN: 'tb', Gdk.EventType.TOUCH_UPDATE: 'tu',
              Gdk.EventType.TOUCH_END: 'te', Gdk.EventType.TOUCH_CANCEL: 'tc'}
    traw = Gtk.EventControllerLegacy()
    traw.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    def touched(c, _):
        e = c.get_current_event()
        kind = tkinds.get(e.get_event_type()) if e else None
        if kind:
            _, x, y = e.get_position()
            log('%s %.1f %.1f' % (kind, x * scale(), y * scale()))
        return False
    traw.connect('event', touched)
    win.add_controller(traw)

    clip = win.get_clipboard()
    def got(cb, res):
        try:
            put('clip-out', cb.read_text_finish(res) or '')
        except GLib.Error as e:
            put('clip-out-error', e.message)
    def got_stream(cb, res, name):
        try:
            stream, mime = cb.read_finish(res)
            data = b''
            while True:
                chunk = stream.read_bytes(1 << 16, None).get_data()
                if not chunk:
                    break
                data += chunk
            if name == 'clip-out-files':
                # what a file manager pastes: every path must be readable and carry the bytes the client sent
                out = []
                for line in data.decode().splitlines():
                    if line.startswith('file://'):
                        p = unquote(urlparse(line).path)
                        with open(p, 'rb') as f:
                            blob = f.read()
                        out.append('%s %d %s' % (os.path.basename(p), len(blob), hashlib.sha256(blob).hexdigest()))
                put(name, '\n'.join(out))
            else:
                put(name, data.decode(errors='replace'))
        except Exception as e:
            put(name + '-error', str(e))
    def got_texture(cb, res):
        try:
            t = cb.read_texture_finish(res)
            put('clip-out-image', '%dx%d' % (t.get_width(), t.get_height()))
        except GLib.Error as e:
            put('clip-out-image-error', e.message)
    def changed(cb):
        if cb.is_local():
            return
        mimes = cb.get_formats().get_mime_types() or []
        put('clip-formats', ' '.join(mimes))
        files = [m for m in ('x-special/gnome-copied-files', 'text/uri-list') if m in mimes]
        if files:
            cb.read_async(files[-1:], GLib.PRIORITY_DEFAULT, None, got_stream, 'clip-out-files')
            return
        if 'text/html' in mimes:
            cb.read_async(['text/html'], GLib.PRIORITY_DEFAULT, None, got_stream, 'clip-out-html')
        if any(m.startswith('image/') for m in mimes):
            cb.read_texture_async(None, got_texture)
        cb.read_text_async(None, got)
    clip.connect('changed', changed)
    seen = {}
    def fresh(name):
        p = os.path.join(d, name)
        if os.path.exists(p) and os.stat(p).st_mtime_ns != seen.get(name):
            seen[name] = os.stat(p).st_mtime_ns
            return p
        return None
    def check_clip_in():
        p = fresh('clip-in')
        if p:
            clip.set(open(p).read())
        p = fresh('clip-in-html')
        if p:
            clip.set_content(Gdk.ContentProvider.new_union([
                Gdk.ContentProvider.new_for_bytes('text/html', GLib.Bytes.new(open(p, 'rb').read())),
                Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'html plain'))]))
        p = fresh('clip-in-png')
        if p:
            clip.set_content(Gdk.ContentProvider.new_for_bytes('image/png', GLib.Bytes.new(open(p, 'rb').read())))
        return True
    GLib.timeout_add(100, check_clip_in)
    win.fullscreen()
    win.present()
    entry.grab_focus()
    put('ready', '1')

app = Gtk.Application(application_id='org.projectluma.HopTestHost')
app.connect('activate', activate)
app.run([])
