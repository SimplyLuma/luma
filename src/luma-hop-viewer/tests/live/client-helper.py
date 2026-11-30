#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# A second app next to the Hop viewer in the client session (app-live.py): a magenta window that
#  - on activation sets the clipboard from <dir>/set-text | set-html | set-png (then deletes it),
#  - otherwise, on activation, records the clipboard it sees (got-formats, got-text, got-html, got-image),
#  - is a drag source for the files listed in <dir>/drag-files (one path per line).
import os, sys
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gtk, Gdk, Gio, GLib

d = sys.argv[1]

def put(name, text):
    tmp = os.path.join(d, name + '.tmp')
    with open(tmp, 'w') as f:
        f.write(text)
    os.replace(tmp, os.path.join(d, name))

def activate(app):
    win = Gtk.ApplicationWindow(application=app, title='client-helper', decorated=False)
    # taller than the Hop window, so a strip shows above and below it (mutter centres both)
    win.set_default_size(200, int(sys.argv[2]) if len(sys.argv) > 2 else 400)
    area = Gtk.DrawingArea(hexpand=True, vexpand=True)
    area.set_draw_func(lambda a, cr, w, h: (cr.set_source_rgb(1, 0, 1), cr.paint()))
    win.set_child(area)
    clip = win.get_clipboard()

    def read_all():
        if clip.is_local():
            return False
        mimes = clip.get_formats().get_mime_types() or []
        put('got-formats', ' '.join(mimes))
        def text_done(cb, res):
            try:
                put('got-text', cb.read_text_finish(res) or '')
            except GLib.Error as e:
                put('got-text-error', e.message)
        def html_done(cb, res):
            try:
                stream, mime = cb.read_finish(res)
                data = b''
                while True:
                    chunk = stream.read_bytes(1 << 16, None).get_data()
                    if not chunk:
                        break
                    data += chunk
                put('got-html', data.decode(errors='replace'))
            except GLib.Error as e:
                put('got-html-error', e.message)
        def tex_done(cb, res):
            try:
                t = cb.read_texture_finish(res)
                put('got-image', '%dx%d' % (t.get_width(), t.get_height()))
            except GLib.Error as e:
                put('got-image-error', e.message)
        if 'text/html' in mimes:
            clip.read_async(['text/html'], GLib.PRIORITY_DEFAULT, None, html_done)
        if any(m.startswith('image/') for m in mimes):
            clip.read_texture_async(None, tex_done)
        clip.read_text_async(None, text_done)
        return False

    def on_active(w, pspec):
        print('active', w.is_active(), sorted(os.listdir(d)), flush=True)
        if not w.is_active():
            return
        for kind in ('text', 'html', 'png'):
            p = os.path.join(d, 'set-' + kind)
            if os.path.exists(p):
                data = open(p, 'rb').read()
                os.unlink(p)
                if kind == 'text':
                    clip.set(data.decode())
                elif kind == 'html':
                    clip.set_content(Gdk.ContentProvider.new_union([
                        Gdk.ContentProvider.new_for_bytes('text/html', GLib.Bytes.new(data)),
                        Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'html plain'))]))
                else:
                    clip.set_content(Gdk.ContentProvider.new_for_bytes('image/png', GLib.Bytes.new(data)))
                put('set-done', kind)
                return
        GLib.timeout_add(300, read_all)
    win.connect('notify::is-active', on_active)

    src = Gtk.DragSource(actions=Gdk.DragAction.COPY)
    def prepare(s, x, y):
        p = os.path.join(d, 'drag-files')
        if not os.path.exists(p):
            return None
        files = [Gio.File.new_for_path(l) for l in open(p).read().split('\n') if l]
        put('drag-started', str(len(files)))
        return Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list(files))
    src.connect('prepare', prepare)
    src.connect('drag-end', lambda s, drag, delete: put('drag-end', '1'))
    area.add_controller(src)
    win.present()
    put('ready', '1')

app = Gtk.Application(application_id='org.projectluma.HopTestClient')
app.connect('activate', activate)
app.run([])
