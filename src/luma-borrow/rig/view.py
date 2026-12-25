#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A luma-borrow-view without a screen, for the rig: decodes pictures with the pixel lane's library, confirms them at
60 Hz, keeps the newest as a PNG, and does what lines in /tmp/state/view.in say (JSON). What it saw is in /tmp/state/view.json."""
import ctypes, json, os, select, socket, struct, time, zlib
from pathlib import Path

S = Path("/tmp/state")
lib = ctypes.CDLL("/w/bin/liblbp.so")
lib.lbp_decoder_new.restype = ctypes.c_void_p


class Target(ctypes.Structure):
    _fields_ = [("pixels", ctypes.c_void_p), ("width", ctypes.c_int), ("height", ctypes.c_int), ("stride", ctypes.c_int)]


lib.lbp_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(Target), ctypes.POINTER(Target), ctypes.c_void_p]
decoder = lib.lbp_decoder_new(1)
sock = socket.socket(fileno=3)
pics, states, windows, log = {}, {}, {}, {"frames": 0, "bytes": 0, "errors": 0, "late": 0, "why": [], "waiting": 0, "input": 0, "windows": {}, "at": {}}
size_said, newest = set(), {}


def text(b, at):
    n, = struct.unpack_from("<I", b, at)
    return b[at + 4:at + 4 + n].decode(), at + 4 + n


def control(kind, body=b""):
    sock.send(b"c" + struct.pack("<H", kind) + body)


def event(kind, body=b""):
    sock.send(b"e" + struct.pack("<IB", int(time.monotonic() * 1000) & 0xffffffff, kind) + body)


def picture(b, fds):
    surface, frame, base, inp, w, h, codec, length = struct.unpack_from("<6IBI", b, 1)
    data = os.pread(fds[0], length, 0) if fds else b[30:30 + length]
    [os.close(f) for f in fds]
    log["bytes"] += length
    out = ctypes.create_string_buffer(w * h * 4)
    old = pics.get(surface, {}).get(base)
    if base and not old:
        # Streams overtake each other when packets are lost. A frame on a base older than the newest one named is
        # late: a newer state replaces it. Any other missing base is an error of the host.
        late = base < newest.get(surface, 0)
        log["late" if late else "errors"] += 1
        log["why"].append(["late" if late else "no base", surface, frame, base, newest.get(surface, 0), sorted(pics.get(surface, {}))])
        return
    newest[surface] = max(newest.get(surface, 0), base)
    t = Target(ctypes.addressof(old[2]), old[0], old[1], old[0] * 4) if old else None
    if len(data) != length or lib.lbp_decode(decoder, data, length, t, Target(ctypes.addressof(out), w, h, w * 4), None):
        log["errors"] += 1
        log["why"].append(["bytes", surface, frame, base, len(data), length])
        return
    pics.setdefault(surface, {})[frame] = (w, h, out, inp)
    for f in [f for f in pics[surface] if base and f < base]:
        del pics[surface][f]


def show():
    for w, q in states.items():
        done = [s for s in q if all(f in pics.get(i, {}) for i, _, f, *_ in s["surfaces"])]
        if not done:
            continue
        s = done[-1]
        states[w] = [x for x in q if x["frame"] > s["frame"]]
        control(0x0208, struct.pack("<2I", w, s["frame"]))
        log["frames"] += 1
        inp = max([pics[i][f][3] for i, _, f, *_ in s["surfaces"]] or [0])
        log["windows"][str(w)] = {**windows.get(w, {}), "size": [s["w"], s["h"]], "surfaces": len(s["surfaces"]), "changed": time.time()}
        if inp > log["input"]:
            log["input"] = inp
            log["at"][str(inp)] = time.time()
        windows.setdefault(w, {})["last"] = [(i, f) for i, _, f, *_ in s["surfaces"]]


def png(w, path):
    i, f = max(windows[w]["last"], key=lambda x: pics[x[0]][x[1]][0])
    pw, ph, data, _ = pics[i][f]
    raw = bytearray(data.raw)
    raw[0::4], raw[2::4] = raw[2::4], raw[0::4]
    rows = b"".join(b"\0" + raw[y * pw * 4:(y + 1) * pw * 4] for y in range(ph))
    part = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">2I5B", pw, ph, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows, 1)) + part(b"IEND", b""))


def command(c):
    k = c["do"]
    if k == "motion": sock.send(b"m" + struct.pack("<I2i", c["window"], int(c["x"] * 256), int(c["y"] * 256)))
    elif k == "button": event(2, struct.pack("<I?", 0x110, c["down"]))
    elif k == "focus": event(4, struct.pack("<I", c["window"]))
    elif k == "key": event(5, struct.pack("<I?", c["key"], c["down"]))
    elif k == "size": control(0x0205, struct.pack("<6I", c["window"], c["w"], c["h"], 1, 120, 60000))
    elif k == "png": png(c["window"], c["path"])
    elif k == "bad": control(0x0201)
    log.setdefault("sent", []).append(time.time()) if k == "key" and c["down"] else None


(S / "view.in").write_text("")
commands = open(S / "view.in")
last = 0
while True:
    r, _, _ = select.select([sock], [], [], 0.004)
    if r:
        b, fds, *_ = socket.recv_fds(sock, 1 << 17, 1)
        if not b:
            break
        kind = struct.unpack_from("<H", b, 1)[0] if b[:1] == b"c" else 0
        if b[:1] == b"p": picture(b, fds)
        elif kind == 0x0305:
            w, k, parent = struct.unpack_from("<IBI", b, 3 + 18)
            app, at = text(b, 3 + 27)
            windows[w] = {"kind": k, "parent": parent, "app": app, "title": text(b, at)[0]}
            states.pop(w, None)
            if k == 0 and w not in size_said:
                size_said.add(w); command({"do": "size", "window": w, "w": 900, "h": 600}); control(0x0206, struct.pack("<I2i2I", w, -100, -50, 1440, 900))
        elif kind == 0x030a:
            w, f, x, y, ww, hh, gx, gy, n = struct.unpack_from("<2I2i2I2iI", b, 3)
            rows = [struct.unpack_from("<IBI2i2I", b, 3 + 36 + i * 25) for i in range(n)]
            states.setdefault(w, []).append({"frame": f, "w": ww, "h": hh, "surfaces": rows})
        elif kind == 0x0309:
            w, = struct.unpack_from("<I", b, 3)
            windows.pop(w, None); states.pop(w, None); log["windows"].pop(str(w), None)
        elif kind == 0x030d:
            log["waiting"] += 1; pics.clear(); states.clear(); newest.clear(); log["input"] = 0
    for l in commands:
        command(json.loads(l))
    if time.monotonic() - last > 1 / 60:
        last = time.monotonic()
        show()
        (S / "view.new").write_text(json.dumps(log)); os.replace(S / "view.new", S / "view.json")
