#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.Borrow1 without anything behind it, for Shell, Hop, Glide, Settings and Depot.

  dbus-run-session -- sh -c 'python3 fakes/borrow-service.py & sleep 1; gdbus call --session \
    -d org.projectluma.Borrow1 -o /org/projectluma/Borrow1 -m org.projectluma.Borrow1.Borrow dev-pc "" 42 "{}"'

A device "dev-locked" asks for a password ("wrong" is wrong, "lock" locks out), "dev-off" cannot be reached. While
the file $BORROW_FAKE_LOST exists a session is "waiting", asleep if it says "asleep"; if it says "slow" the line
is slow. Wake takes the file away. $BORROW_FAKE_APP is the app's id,
$BORROW_FAKE_VIEWER a file with the pid that shows it. No user content.

The drag: $BORROW_FAKE_HOST is a command that runs its arguments on the other computer (ssh, or nothing for this
one), where another fake holds the name; `... --ask METHOD ARGS` there asks its Shell, or it (Lend, Return). $BORROW_FAKE_VIEW is a
command that plays luma-borrow-view: it gets TAG, PICTURE, WIDTH and HEIGHT.
"""
import os
import pathlib
import shlex
import subprocess
import sys
import threading
import time

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

NAME, PATH = "org.projectluma.Borrow1", "/org/projectluma/Borrow1"
XML = (pathlib.Path(__file__).resolve().parent.parent / "dbus" / f"{NAME}.xml").read_text()
NAMES = {"dev-pc": "Gaming PC", "dev-surface": "Surface Pro", "dev-locked": "Studio PC", "dev-off": "Old laptop"}
SHELL = ("org.gnome.Shell", "/org/projectluma/BorrowShell", "org.projectluma.BorrowShell1")
SOCKET = "/tmp/borrow-fake-host"
CLASSES = {"dev-surface": "tablet", "dev-off": "laptop"}


class Fake:
    def __init__(self):
        self.sessions, self.granted, self.asked, self.requests, self.bus = {}, {"dev-pc", "dev-surface"}, {}, 0, None
        self.allowed, self.pictures, self.views = True, {}, {}

    def dictionary(self, **values):
        types = {"windows": "at", "granted": "b", "reachable": "b", "window": "t", "pid": "u", "request": "u"}
        return {k: GLib.Variant(types.get(k, "s"), v) for k, v in values.items()}

    def devices(self):
        return [self.dictionary(id=i, name=n, **{"class": CLASSES.get(i, "computer")}, reachable=i != "dev-off", granted=i in self.granted)
                for i, n in NAMES.items()]

    def emit(self, signal, value):
        self.bus.emit_signal(None, PATH, NAME, signal, value)

    def changed(self, session):
        self.emit("SessionChanged", GLib.Variant("(a{sv})", (self.dictionary(**session),)))
        self.bus.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                             GLib.Variant("(sa{sv}as)", (NAME, {"Sessions": self.property("Sessions"), "Devices": self.property("Devices")}, [])))

    def property(self, name):
        return {"Available": lambda: GLib.Variant("b", True),
                "Allowed": lambda: GLib.Variant("b", self.allowed),
                "Devices": lambda: GLib.Variant("aa{sv}", self.devices()),
                "Sessions": lambda: GLib.Variant("aa{sv}", [self.dictionary(**s) for s in self.sessions.values()])}[name]()

    # What the other computer's Shell answers, printed as a GVariant.
    def host(self, method, signature, *args):
        text = GLib.Variant(f"({signature})", args).print_(True)
        run = subprocess.run([*shlex.split(os.environ.get("BORROW_FAKE_HOST", "")), sys.executable, os.path.abspath(__file__), "--ask", method, shlex.quote(text)
                              if os.environ.get("BORROW_FAKE_HOST") else text], capture_output=True, text=True, timeout=20)
        if run.returncode:
            print(run.stderr, flush=True)
        return GLib.Variant.parse(None, run.stdout) if run.returncode == 0 else None

    def drag(self, method, device, args, invocation):
        try:
            if method == "DragOut":
                got = self.host("DragOut", "s", "dev-surface")
                reply = GLib.Variant("(a{sv})", (got.get_child_value(0).unpack() and {k: v for k, v in self.raw(got)} or {},)) if got else None
                threading.Thread(target=self.fetch, args=(got,), daemon=True).start()
            elif method == "Held":
                reply = self.host("Held", "s", "dev-surface")
            elif method == "DragPicture":
                for _ in range(200):
                    if args[1] in self.pictures:
                        break
                    time.sleep(.01)
                p = self.pictures[args[1]]
                n, row = p.get_n_channels(), p.get_rowstride()
                data = p.add_alpha(False, 0, 0, 0) if n == 3 else p
                pixels, row, w = data.get_pixels(), data.get_rowstride(), data.get_width() * 4
                reply = GLib.Variant.new_tuple(GLib.Variant("u", p.get_width()), GLib.Variant("u", p.get_height()), GLib.Variant.new_from_bytes(
                    GLib.VariantType("ay"), GLib.Bytes.new(b"".join(pixels[y * row:y * row + w] for y in range(p.get_height()))), True))
            else:
                self.host("DragBack", "tb", args[1], args[2])
                reply = GLib.Variant("()", ())
            GLib.idle_add(lambda: invocation.return_value(reply) and False)
        except Exception as e:
            GLib.idle_add(lambda e=e: invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(e)) and False)

    def raw(self, got):
        d = got.get_child_value(0)
        for i in range(d.n_children()):
            e = d.get_child_value(i)
            yield e.get_child_value(0).get_string(), e.get_child_value(1).get_variant()

    def fetch(self, got):
        window = dict(self.raw(got)).get("window") if got else None
        if window:
            window = window.unpack()
            self.pictures.pop(window, None)
            png = self.host("DragPicture", "t", window)
            stream = Gio.MemoryInputStream.new_from_bytes(png.get_child_value(0).get_data_as_bytes())
            self.pictures[window] = GdkPixbuf.Pixbuf.new_from_stream(stream, None)

    def show(self, s, window, options):
        command = os.environ.get("BORROW_FAKE_VIEW")
        if not command or s["direction"] != "borrowed":
            return
        for _ in range(500):  # the drag's picture is on its way
            if window in self.pictures:
                break
            time.sleep(.01)
        else:
            return
        path = f"/tmp/borrow-fake-{s['session']}.png"
        self.pictures[window].savev(path, "png", [], [])
        view = subprocess.Popen([*shlex.split(command), f"borrow:{s['session']}:1", path, str(options.get("width", 800)), str(options.get("height", 600))])
        self.views[s["session"]], s["pid"], s["windows"] = view, view.pid, []

    # The other end of a session that began over there.
    def lend(self, method, session, window):
        if method == "Lend":
            s = {"session": session, "device": "dev-surface", "name": NAMES["dev-surface"], "direction": "lent", "app_id": os.environ.get("BORROW_FAKE_APP", "org.projectluma.Notes"),
                 "title": "Groceries", "state": "shown", "windows": [window], "line": "good", "engine": "luma", "request": 0}
            self.sessions[session] = s
            self.changed(s)
        else:
            self.end(session, "here")

    def tell(self, method, s, window=0):
        if s["direction"] == "borrowed" and os.environ.get("BORROW_FAKE_HOST"):
            threading.Thread(target=self.host, args=(method, "st", s["session"], window), daemon=True).start()

    def start(self, request, device, window, direction, options={}):
        if device == "dev-off" or device not in NAMES:
            return self.emit("Failed", GLib.Variant("(us)", (request, "unreachable")))
        if device not in self.granted:
            self.asked[request] = (device, window, direction)
            return self.emit("Failed", GLib.Variant("(us)", (request, "need-password")))
        s = {"session": f"fake-{request}", "device": device, "name": NAMES[device], "direction": direction, "app_id": os.environ.get("BORROW_FAKE_APP", "org.projectluma.Notes"),
             "title": "Groceries", "state": "shown", "windows": [window or request], "line": "good", "engine": "luma", "request": request}
        # The process whose tagged windows count, as luma-borrow-view's would.
        viewer = pathlib.Path(os.environ.get("BORROW_FAKE_VIEWER", "/nonexistent"))
        s["pid"] = int(viewer.read_text()) if viewer.exists() and direction == "borrowed" else 0
        self.show(s, window, options)
        self.tell("Lend", s, window)
        self.sessions[s["session"]] = s
        self.changed(s)

    def end(self, session, state):
        s = self.sessions.get(session)
        if s:
            s["state"] = state
            if state == "waiting":
                s["why"], s["windows"] = "put-away", []
            if state == "here":
                if s["session"] in self.views:
                    self.views.pop(s["session"]).terminate()
                self.tell("Return", s)
                del self.sessions[session]
            self.changed(s)

    def call(self, bus, sender, path, interface, method, parameters, invocation):
        a, reply = parameters.unpack(), None
        if method in ("Borrow", "ShowOn"):
            self.requests += 1
            device, window = a[0], a[2] if method == "Borrow" else a[1]
            reply = GLib.Variant("(u)", (self.requests,))
            GLib.timeout_add(int(os.environ.get("BORROW_FAKE_DELAY", 0)), lambda *a: self.start(*a) and False, self.requests, device, window,
                             "borrowed" if method == "Borrow" else "lent", a[-1])
        elif method in ("DragOut", "Held", "DragPicture", "DragBack"):
            threading.Thread(target=self.drag, args=(method, a[0], a, invocation), daemon=True).start()
            return
        elif method == "SetAllowed":
            self.allowed = a[0]
            self.bus.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged", GLib.Variant("(sa{sv}as)", (NAME, {"Allowed": self.property("Allowed")}, [])))
        elif method == "Authenticate" and a[0] in self.asked:
            if a[1] in ("wrong", "lock"):
                self.emit("Failed", GLib.Variant("(us)", (a[0], "wrong-password" if a[1] == "wrong" else "locked-out")))
            else:
                pending = self.asked.pop(a[0])
                self.granted.add(pending[0])
                self.start(a[0], *pending)
        elif method == "Cancel":
            self.asked.pop(a[0], None)
        elif method == "Revoke":
            self.granted.discard(a[0])
            for s in [s for s, v in self.sessions.items() if v["device"] == a[0]]:
                self.end(s, "here")
        elif method == "Placed":
            print(method, *a, flush=True)
        elif method == "GiveBack":
            self.end(a[0], "here")
        elif method == "Wake":
            pathlib.Path(os.environ.get("BORROW_FAKE_LOST", "/nonexistent")).unlink(missing_ok=True)
        elif method == "PutAway":
            self.end(a[0], "waiting")
        elif method == "WindowsOn":
            reply = GLib.Variant("(aa{sv})", ([self.dictionary(window=42, app_id="org.projectluma.Notes", title="Groceries", session="")],))
        invocation.return_value(reply)

    def poll(self):
        lost = pathlib.Path(os.environ.get("BORROW_FAKE_LOST", "/nonexistent"))
        says = lost.read_text().strip() if lost.exists() else "good"
        state, line, why = {"good": ("shown", "good", ""), "slow": ("shown", "slow", "")}.get(
            says, ("waiting", "lost", "asleep" if says == "asleep" else "line"))
        for s in list(self.sessions.values()):
            if s.get("why") != "put-away" and (s["state"], s["line"], s.get("why", "")) != (state, line, why):
                s["state"], s["line"], s["why"] = state, line, why
                self.changed(s)
        return True


# The service that holds the name is the one the Shell answers, so it does the asking.
def ask(method, text):
    import socket
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(SOCKET)
        s.sendall(f"{method} {text}\n".encode())
        s.shutdown(socket.SHUT_WR)
        sys.stdout.write(b"".join(iter(lambda: s.recv(65536), b"")).decode())


def answers(fake, bus):
    import socket
    pathlib.Path(SOCKET).unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(SOCKET)
    listener.listen()
    while True:
        s, _ = listener.accept()
        with s:
            method, _, text = b"".join(iter(lambda: s.recv(65536), b"")).decode().partition(" ")
            if method in ("Lend", "Return"):
                GLib.idle_add(lambda a=(method, *GLib.Variant.parse(None, text).unpack()): fake.lend(*a) and False)
                s.sendall(b"()")
                continue
            try:
                s.sendall(bus.call_sync(*SHELL, method, GLib.Variant.parse(None, text), None, Gio.DBusCallFlags.NONE, 10000, None).print_(True).encode())
            except GLib.Error as e:
                print(method, e.message, flush=True)


def main():
    if len(sys.argv) > 3 and sys.argv[1] == "--ask":
        return ask(sys.argv[2], sys.argv[3])
    fake, loop = Fake(), GLib.MainLoop()

    def acquired(bus, _name):
        fake.bus = bus
        threading.Thread(target=answers, args=(fake, bus), daemon=True).start()
        bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], fake.call,
                            lambda _b, _s, _p, _i, name: fake.property(name), None)

    Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, acquired, None, lambda *_: loop.quit())
    GLib.timeout_add(500, fake.poll)
    loop.run()


if __name__ == "__main__":
    main()
