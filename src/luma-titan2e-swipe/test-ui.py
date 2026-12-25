# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Real GTK/GLib with a private simulated socket and temporary preferences."""

import json
import os
import runpy
import socket
import sys
import tempfile
import time
from pathlib import Path

import glide as g
import session
from bench import stroke

tmp = tempfile.TemporaryDirectory()
g.CONFIG = Path(tmp.name) / "settings"
os.environ["XDG_RUNTIME_DIR"] = tmp.name
if "write" in sys.argv:
    sys.argv.append("--write")
env = runpy.run_path("titan-swipe")
Gtk = env["Gtk"]
GLib = env["GLib"]
Viewer = env["Viewer"]
write = env["WRITE"]
Gtk.Window.is_active = lambda _: True
Viewer.start.__globals__["system"] = lambda *args: False
app = Gtk.Application(application_id=env["APP_ID"])
app.register(None)
session.watch = lambda callback: None
v = Viewer(app)
real = socket.socket
client, server = socket.socketpair()


class Fake:
    def __init__(self, *_):
        pass

    def __getattr__(self, attr):
        return getattr(client, attr)

    def connect(self, path):
        assert path == "/run/titan-pad.sock"


def spin(ms=16):
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.0008)


def send(payload):
    data = (json.dumps(payload) + "\n").encode()
    server.sendall(data[:5])
    spin(3)
    server.sendall(data[5:])
    spin()


clock = 100


def move(points):
    global clock
    out = []
    for i, p in enumerate(points):
        clock += 15
        out.append(json.dumps(dict(t=clock, p=[[0, *p, 55]])))
    clock += 40
    out.append(json.dumps(dict(t=clock, p=[])))
    server.sendall(("\n".join(out) + "\n").encode())
    spin(30)


socket.socket = Fake
try:
    v.start()
finally:
    socket.socket = real
send({"ready": [1080, 600]})
assert v.state.get_text() == g.tr("●  Live")
v.calibrate()
for k in g.TARGETS:
    x, y = g.KEYS[k]
    move([(round((x + 0.5) * 108), round((y + 0.5) * 150))] * 4)
assert v.cal is None and v.model and g.load_model()
print("Calibration OK", flush=True)
for k in "qwertyuiopasdfghjklzxcvbnm":
    x, y = g.KEYS[k]
    move([(round((x + 0.5) * 108), round((y + 0.5) * 150))] * 3)
    assert v.trail.get_text().endswith(k.upper()), (k, v.trail.get_text())
assert v.win.get_size().width <= 435 and v.win.get_size().height <= 433, (
    v.win.get_size()
)
print("26 keys, frame size", v.win.get_size(), flush=True)
v.win.resize(840, 600)
spin(150)
assert v.win.get_size().width >= 800 and v.area.get_allocated_width() >= 760
v.win.resize(400, 416)
spin(150)
if os.environ.get("LANGUAGE") == "tr":
    assert g.tr("Space") == "Boşluk"
else:
    assert g.tr("Space") == "Space"
if write:
    move(stroke("hello", 0))
    assert v.pending[0] == "Hello"
    move(stroke("world", 0))
    assert v.entry.get_text() == "Hello"
    spin(1650)
    assert v.entry.get_text() == "Hello world", v.entry.get_text()
    move(stroke("swipe", 0))
    other = v.pending[1]
    v.word_buttons[1].clicked()
    assert v.entry.get_text() == "Hello world " + other
    v.language.clicked()
    move(stroke("dünya", 0))
    assert v.pending[0] == "dünya"
    v.word_buttons[0].clicked()
    assert v.entry.get_text().endswith(" dünya")
    move(stroke("merhaba", 0))
    v.pause()
    assert not v.pending and not v.tick_commit
    print("EN continuous output, timer, correction, TR, cancel OK")
else:
    for x, y, k in [
        (100, 0, g.tr("Right →")),
        (-100, 0, g.tr("Left ←")),
        (0, 100, g.tr("Down ↓")),
        (0, -100, g.tr("Up ↑")),
        (100, -100, g.tr("Up right ↗")),
        (100, 100, g.tr("Down right ↘")),
        (-100, 100, g.tr("Down left ↙")),
        (-100, -100, g.tr("Up left ↖")),
        (1, 1, g.tr("Tap")),
    ]:
        move([(300, 300), (300 + x, 300 + y)])
        assert v.trace.motion.startswith(k)
    send({"t": clock + 100, "p": [[0, 80, 500, 45], [1, 650, 380, 42]]})
    assert v.contact.get_text() == g.tr("Touches · %d") % 2
    send({"t": clock + 130, "p": [[1, 820, 420, 42]]})
    assert v.trace.last == (820, 420)
    send({"t": clock + 160, "p": []})
    v.clear()
    assert v.trace.last is None
    send({"done": True})
    print("Eight directions, tap, multi-touch, clear, timeout OK")
assert not v.sock and not v.watch
v.win.destroy()
spin()
server.close()
