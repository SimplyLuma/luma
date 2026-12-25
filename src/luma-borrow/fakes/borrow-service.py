#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.Borrow1 without anything behind it, for Shell, Hop, Glide, Settings and Depot.

  dbus-run-session -- sh -c 'python3 fakes/borrow-service.py & sleep 1; gdbus call --session \
    -d org.projectluma.Borrow1 -o /org/projectluma/Borrow1 -m org.projectluma.Borrow1.Borrow dev-pc "" 42 "{}"'

A device "dev-locked" asks for a password ("wrong" is wrong, "lock" locks out), "dev-off" cannot be reached. While
the file $BORROW_FAKE_LOST exists a session is "waiting", asleep if it says "asleep"; if it says "slow" the line
is slow. Wake takes the file away. $BORROW_FAKE_APP is the app's id,
$BORROW_FAKE_VIEWER a file with the pid that shows it. No user content.
"""
import os
import pathlib

from gi.repository import Gio, GLib

NAME, PATH = "org.projectluma.Borrow1", "/org/projectluma/Borrow1"
XML = (pathlib.Path(__file__).resolve().parent.parent / "dbus" / f"{NAME}.xml").read_text()
NAMES = {"dev-pc": "Gaming PC", "dev-surface": "Surface Pro", "dev-locked": "Studio PC", "dev-off": "Old laptop"}
CLASSES = {"dev-surface": "tablet", "dev-off": "laptop"}


class Fake:
    def __init__(self):
        self.sessions, self.granted, self.asked, self.requests, self.bus = {}, {"dev-pc", "dev-surface"}, {}, 0, None

    def dictionary(self, **values):
        types = {"windows": "at", "granted": "b", "reachable": "b", "window": "t", "pid": "u"}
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
                "Devices": lambda: GLib.Variant("aa{sv}", self.devices()),
                "Sessions": lambda: GLib.Variant("aa{sv}", [self.dictionary(**s) for s in self.sessions.values()])}[name]()

    def start(self, request, device, window, direction):
        if device == "dev-off" or device not in NAMES:
            return self.emit("Failed", GLib.Variant("(us)", (request, "unreachable")))
        if device not in self.granted:
            self.asked[request] = (device, window, direction)
            return self.emit("Failed", GLib.Variant("(us)", (request, "need-password")))
        s = {"session": f"fake-{request}", "device": device, "name": NAMES[device], "direction": direction, "app_id": os.environ.get("BORROW_FAKE_APP", "org.projectluma.Notes"),
             "title": "Groceries", "state": "shown", "windows": [window or request], "line": "good", "engine": "luma"}
        # The process whose tagged windows count, as luma-borrow-view's would.
        viewer = pathlib.Path(os.environ.get("BORROW_FAKE_VIEWER", "/nonexistent"))
        s["pid"] = int(viewer.read_text()) if viewer.exists() and direction == "borrowed" else 0
        self.sessions[s["session"]] = s
        self.changed(s)

    def end(self, session, state):
        s = self.sessions.get(session)
        if s:
            s["state"] = state
            if state == "waiting":
                s["why"], s["windows"] = "put-away", []
            if state == "here":
                del self.sessions[session]
            self.changed(s)

    def call(self, bus, sender, path, interface, method, parameters, invocation):
        a, reply = parameters.unpack(), None
        if method in ("Borrow", "ShowOn"):
            self.requests += 1
            device, window = a[0], a[2] if method == "Borrow" else a[1]
            reply = GLib.Variant("(u)", (self.requests,))
            GLib.idle_add(self.start, self.requests, device, window, "borrowed" if method == "Borrow" else "lent")
        elif method == "Authenticate" and a[0] in self.asked:
            if a[1] in ("wrong", "lock"):
                self.emit("Failed", GLib.Variant("(us)", (a[0], "wrong-password" if a[1] == "wrong" else "locked-out")))
            else:
                pending = self.asked.pop(a[0])
                self.granted.add(pending[0])
                self.start(a[0], *pending)
        elif method == "Revoke":
            self.granted.discard(a[0])
            for s in [s for s, v in self.sessions.items() if v["device"] == a[0]]:
                self.end(s, "here")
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


def main():
    fake, loop = Fake(), GLib.MainLoop()

    def acquired(bus, _name):
        fake.bus = bus
        bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], fake.call,
                            lambda _b, _s, _p, _i, name: fake.property(name), None)

    Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, acquired, None, lambda *_: loop.quit())
    GLib.timeout_add(500, fake.poll)
    loop.run()


if __name__ == "__main__":
    main()
