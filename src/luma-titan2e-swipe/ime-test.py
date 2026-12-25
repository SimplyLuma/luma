# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
# Runs as a temporary user service, with the real panel and a private blank GTK field.
import os
import sys
import traceback

os.environ["GSK_RENDERER"] = "cairo"
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glide as g
import panel as p
from panel import GLib, Gtk

Gtk.init()
p.load_model = lambda: g.DEFAULT
kbd = p.Keyboard()
w = Gtk.Window(title="Titan · Temporary input test")
w.set_default_size(380, 380)
v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
w.set_child(v)
v.append(Gtk.Label(label="Temporary input test"))
e = Gtk.Entry()
v.append(e)
secret = Gtk.PasswordEntry()
v.append(secret)
w.present()
e.grab_focus()
passed = False


def log(*a):
    print("CHECK", *a, flush=True)


def state(label):
    log(
        label,
        w.is_active(),
        e.has_focus(),
        kbd.active,
        kbd.ready,
        kbd.generation,
        kbd.changes,
        kbd.ime.prefix(),
    )


def swipe(word):
    assert (
        w.is_active()
        and w.get_focus()
        and (w.get_focus() == e or w.get_focus().is_ancestor(e))
        and kbd.active
        and kbd.ready
    )
    pts = []
    for k in g.fold(word):
        x, y = g.KEYS[k]
        end = (round((x + 0.5) * 108), round((y + 0.5) * 150))
        if pts:
            a, b = pts[-1]
            for i in range(1, 9):
                pts.append(
                    (round(a + (end[0] - a) * i / 8), round(b + (end[1] - b) * i / 8))
                )
        else:
            pts.append(end)
    for j, (x, y) in enumerate(pts):
        kbd.packet(j * 14, [[0, x, y, 80]])
    kbd.packet(len(pts) * 14, [])
    log("prediction", bool(kbd.words), kbd.auto)
    assert kbd.words[0].lower() == word


def test():
    yield 1350
    state("text")
    swipe("hello")
    yield 2000
    log("first", e.get_text() == "Hello")
    assert e.get_text() == "Hello"
    swipe("world")
    kbd.buttons[0].emit("clicked")
    yield 400
    log("phrase", e.get_text() == "Hello world")
    assert e.get_text() == "Hello world"
    swipe("test")
    yield 250
    swipe("swipe")
    yield 1850
    log("continuous", e.get_text() == "Hello world test swipe")
    assert e.get_text() == "Hello world test swipe"
    swipe("keyboard")
    alt = kbd.words[1]
    kbd.buttons[1].emit("clicked")
    yield 300
    assert e.get_text() == "Hello world test swipe " + alt
    log("alternative", True)
    kbd.switch()
    if kbd.dec.lang != "tr":
        kbd.switch()
    swipe("türkçe")
    kbd.pick(0)
    yield 350
    log("utf8", e.get_text().endswith(" türkçe"))
    assert e.get_text().endswith(" türkçe")
    swipe("dünya")
    kbd.cancel()
    assert not kbd.words
    secret.grab_focus()
    yield 500
    state("password")
    assert not kbd.active and not kbd.sock
    log("PASS")


steps = test()


def go():
    global passed
    try:
        GLib.timeout_add(next(steps), go)
    except StopIteration:
        passed = True
        kbd.quit()
    except BaseException:
        traceback.print_exc()
        kbd.quit()
    return False


go()
kbd.loop.run()
raise SystemExit(0 if passed else 1)
