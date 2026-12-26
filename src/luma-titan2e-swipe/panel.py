# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Opt-in input method. Only use the touch surface in suitable Wayland fields."""

import ctypes as c
import json
import signal
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session
from glide import BASE, Decoder, Gesture, choices, language, load_model, tr

c.CDLL("libgtk4-layer-shell.so.0", mode=c.RTLD_GLOBAL)
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, Gio, GLib, GLibUnix, Gtk, Pango
from gi.repository import Gtk4LayerShell as Layer

try:
    from t3_context import Context
except (ImportError, ValueError):
    Context = None


class Keyboard:
    def __init__(self):
        self.loop = GLib.MainLoop()
        self.editor = None
        self.last_commit = 0
        self.model = load_model()
        if not self.model:
            raise RuntimeError("Calibration required")
        self.dec = Decoder(language())
        self.ime = c.CDLL(str(BASE / "libglide-ime.so"))
        self.ime.write_ime.argtypes = [c.c_uint, c.c_char_p, c.c_int]
        self.gesture = Gesture()
        self.deadline = self.activity = time.monotonic()
        self.contact_at = 0
        self.sock = None
        self.watch = 0
        self.active = False
        self.generation = -1
        self.changes = -1
        self.words = []
        self.buffer = b""
        self.auto = False
        self.retry = 0
        self.failures = 0
        self.sent = False
        self.ready = False
        self.win = w = Gtk.Window(title=tr("Swipe Typing"))
        Layer.init_for_window(w)
        Layer.set_namespace(w, "titan-glide")
        Layer.set_layer(w, Layer.Layer.TOP)
        Layer.set_keyboard_mode(w, Layer.KeyboardMode.NONE)
        for edge in [Layer.Edge.BOTTOM, Layer.Edge.LEFT, Layer.Edge.RIGHT]:
            Layer.set_anchor(w, edge, True)
        Layer.auto_exclusive_zone_enable(w)
        css = Gtk.CssProvider()
        css.load_from_data(b"""
        window {background:#101c28; color:#d2e2f2;}
        button {padding:4px; margin:2px; min-width:27px; min-height:33px; font-size:14px; font-weight:600; background:#1c3043; color:#d6e8fb; border-radius:9px; }
        button.main {color:#65f5ca; background:#17443c;}
        label {font-size:14px;}
        """)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, 600)
        box = Gtk.Box(spacing=2)
        box.set_margin_start(5)
        box.set_margin_end(5)
        w.set_child(box)
        self.lang = Gtk.Button(label=self.dec.lang.upper())
        self.lang.connect("clicked", self.switch)
        box.append(self.lang)
        self.message = Gtk.Label(label=tr("Tap a text field"))
        self.message.set_hexpand(True)
        self.message.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(self.message)
        self.buttons = []
        for i in range(3):
            b = Gtk.Button()
            b.set_hexpand(True)
            if not i:
                b.add_css_class("main")
            b.connect("clicked", lambda _, n=i: self.pick(n))
            b.set_visible(False)
            box.append(b)
            self.buttons.append(b)
        for txt, action in [("↶", self.cancel), ("×", self.quit)]:
            b = Gtk.Button(label=txt)
            b.connect("clicked", action)
            b.set_tooltip_text(
                tr("Dismiss suggestion") if txt == "↶" else tr("Restore keyboard")
            )
            box.append(b)
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.bus.signal_subscribe(
            "org.gnome.ScreenSaver",
            "org.gnome.ScreenSaver",
            "ActiveChanged",
            "/org/gnome/ScreenSaver",
            None,
            Gio.DBusSignalFlags.NONE,
            self.lock,
        )
        if self.bus.call_sync(
            "org.gnome.ScreenSaver",
            "/org/gnome/ScreenSaver",
            "org.gnome.ScreenSaver",
            "GetActive",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        ).unpack()[0]:
            raise RuntimeError("Locked")
        self.session = session.watch(self.quit)
        fd = self.ime.connect_ime()
        if fd < 0:
            raise RuntimeError("Input method unavailable")
        GLib.io_add_watch(
            fd,
            GLib.PRIORITY_HIGH,
            GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
            self.dispatch,
        )
        GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self.quit)
        GLib.timeout_add(75, self.tick)
        self.sync()
        w.set_visible(True)

    def lock(self, conn, sender, path, iface, sig, args):
        if args.unpack()[0]:
            self.quit()

    def quit(self, *_):
        self.close()
        self.loop.quit()
        return False

    def switch(self, *_):
        self.cancel()
        self.dec = Decoder("tr" if self.dec.lang == "en" else "en")
        self.lang.set_label(self.dec.lang.upper())

    def dispatch(self, fd, flags):
        if flags & (GLib.IO_HUP | GLib.IO_ERR) or self.ime.dispatch() < 0:
            return self.quit()
        self.sync()
        return True

    def sync(self):
        now = bool(self.ime.enabled())
        epoch = self.ime.session_id()
        changes = self.ime.changes()
        if epoch != self.generation or now != self.active:
            # Discard pending samples belonging to another field, even if the
            # compositor combines deactivation and activation into one batch.
            if self.sock and epoch != self.generation:
                self.close()
            self.generation = epoch
            self.active = now
            self.sent = False
            self.last_commit = 0
            self.editor = None
            self.cancel()
            if now:
                self.activity = time.monotonic()
                if not self.sock:
                    self.connect()
                if Context and self.ime.prefix() < 0:
                    GLib.idle_add(self.bind_editor, epoch)
            else:
                self.close()
        elif changes != self.changes:
            # Some apps report our own word as their change. By then the next
            # stroke may be under way.
            if time.monotonic() - self.last_commit > 0.3:
                self.cancel()
            else:
                self.reset_bar()
        self.changes = changes

    def bind_editor(self, epoch):
        # Some Electron clients omit the Wayland surrounding-text event on
        # activation. Resolve only the T3 composer while the sensor warms up.
        if self.active and self.generation == epoch and self.ime.prefix() < 0:
            ctx = Context()
            ctx.bind()
            if self.active and self.generation == epoch and ctx.entry is not None:
                self.editor = ctx
        return False

    def connect(self):
        self.buffer = b""
        try:
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(0.3)
            self.sock.connect("/run/titan-pad.sock")
            self.sock.setblocking(False)
            self.watch = GLib.io_add_watch(
                self.sock.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                self.read,
            )
            self.reset_bar()
        except OSError:
            self.failed()

    def failed(self):
        self.close()
        self.failures += 1
        self.retry = time.monotonic() + 1
        self.message.set_text(tr("Waiting for sensor"))
        if self.failures >= 3:
            self.quit()

    def close(self):
        if self.watch:
            GLib.source_remove(self.watch)
        self.watch = 0
        if self.sock:
            self.sock.close()
        self.sock = None
        self.ready = False
        self.cancel()
        self.gesture.reset()

    def reset_bar(self):
        self.auto = False
        self.words = []
        for b in self.buttons:
            b.set_visible(False)
        self.message.set_visible(True)
        self.message.set_text(
            (tr("Swipe on the keyboard") if self.ready else tr("Connecting…"))
            if self.active
            else tr("Tap a text field")
        )

    def cancel(self, *_):
        self.gesture.drop()
        self.reset_bar()

    def pick(self, n):
        if not self.words or n >= len(self.words) or not self.active:
            return
        value = self.space + self.words[n]
        if self.ime.write_ime(self.generation, value.encode(), 0):
            self.sent = True
            self.last_commit = time.monotonic()
        self.reset_bar()

    def packet(self, t, pts):
        if not self.active:
            return
        if pts and self.gesture.start is None:
            if self.auto:
                self.pick(0)
            self.reset_bar()
        self.activity = self.contact_at = time.monotonic()
        result = self.gesture.feed(t, pts)
        if not result:
            return
        line, elapsed = result
        ctx = self.ime.prefix()
        if self.editor and time.monotonic() - self.last_commit > 0.10:
            position = self.editor.read()
            if position is not None:
                ctx = position
        if ctx < 0:
            ctx = 1 if self.sent else 2
        self.space = " " if ctx & 1 else ""
        words, auto = choices(self.dec, line, self.model, elapsed, bool(ctx & 2))
        if not words:
            return
        self.words = words
        self.auto = auto
        self.deadline = time.monotonic() + 1.55
        self.message.set_visible(False)
        for b, s in zip(self.buttons, words):
            b.set_label(s)
            b.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            b.get_child().set_width_chars(1)
            b.set_visible(True)

    def read(self, fd, cond):
        try:
            chunk = self.sock.recv(32768)
            if not chunk:
                raise EOFError
            self.buffer += chunk
            while b"\n" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\n", 1)
                e = json.loads(raw)
                if e.get("ready") == [1080, 600]:
                    self.ready = True
                    self.failures = 0
                    self.reset_bar()
                elif "p" in e:
                    self.packet(e["t"], e["p"])
                elif "key" in e:
                    self.gesture.press(e["key"])
                    self.reset_bar()
                elif "invalid" in e:
                    self.gesture.invalid = True
                elif "done" in e:
                    self.watch = 0
                    self.close()
                    self.retry = time.monotonic() + 0.3
                    return False
                else:
                    raise ValueError
            return True
        except BlockingIOError:
            return True
        except (OSError, ValueError, EOFError, KeyError):
            self.watch = 0
            self.failed()
            return False

    def tick(self):
        now = time.monotonic()
        if now - self.activity > 300:
            return self.quit()
        if not self.sock and self.active and now >= self.retry:
            self.connect()
        if self.auto and now >= self.deadline:
            self.pick(0)
        if self.gesture.start is not None and now - self.contact_at > 1.0:
            self.gesture.reset()
        return True


if __name__ == "__main__":
    Gtk.init()
    keyboard = Keyboard()
    keyboard.loop.run()
