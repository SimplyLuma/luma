#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""A stand-in for luma-nearbyd's org.projectluma.Beam1 (docs/beam/api.md) for Shell tests.

    mock_beam1.py [--xml src/luma-nearbyd/data/dbus/org.projectluma.Beam1.xml] [--log FILE]

Owns org.projectluma.Beam1 on the session bus and serves Beam1, Beam1.Receiver and
Beam1.Session from the contract's own introspection XML, so a method or property the XML
does not have cannot be served. Scenes are driven through a test object,
/org/projectluma/Beam1/Test (org.projectluma.Beam1.Test): Scene(s), Calls() -> s (JSON list
of [interface, method, args] the Shell made), Reset().

Screens (design-center mockups/beam): Living room TV and Surface Pro 11 (yours), Bedroom TV
(asks for its code, 4817), Office projector (Mirror only), Den TV (media only).
Scenes: idle, hold (Cast stays in connecting), peer-stop (the receiver ends the sender's
session), approve (a verified request), approve-unverified, room (room mode with code 4817),
receiving (a receiver session from Priya's Pixel), receiver-off.
"""
import argparse
import json
import os
import sys
import time

from gi.repository import Gio, GLib

BUS = "org.projectluma.Beam1"
PATH = "/org/projectluma/Beam1"
TEST_XML = """<node><interface name="org.projectluma.Beam1.Test">
  <method name="Scene"><arg name="name" type="s" direction="in"/></method>
  <method name="Calls"><arg name="calls" type="s" direction="out"/></method>
  <method name="Reset"/>
</interface></node>"""

SCREENS = [
    dict(id="scr-0000000000000001", name="Living room TV", kind="tv", trust="mine", verified=True,
         modes=["mirror", "extend", "window"], route="beam"),
    dict(id="scr-0000000000000002", name="Surface Pro 11", kind="tablet", trust="mine", verified=True,
         modes=["mirror", "extend", "window"], route="beam", via="internet"),
    dict(id="scr-0000000000000003", name="Bedroom TV", kind="tv", trust="known", verified=True,
         modes=["mirror", "window"], route="beam", needs_code=True),
    dict(id="scr-0000000000000004", name="Office projector", kind="projector", trust="everyone", verified=False,
         modes=["mirror"], route="miracast"),
    dict(id="scr-0000000000000005", name="Den TV", kind="tv", trust="other", verified=False,
         modes=["media"], route="dlna", media_only=True),
]
CODE = "4817"
SENDER = dict(name="Priya’s Pixel", verified=True, trust="contact", kind="handheld", device_id="nd-00000000000000aa")

TYPES = {"b": bool, "s": str, "as": list, "u": int, "x": int}


def screen_variant(s):
    d = {"id": GLib.Variant("s", s["id"]), "name": GLib.Variant("s", s["name"]),
         "kind": GLib.Variant("s", s["kind"]), "trust": GLib.Variant("s", s["trust"]),
         "verified": GLib.Variant("b", s["verified"]), "modes": GLib.Variant("as", s["modes"]),
         "route": GLib.Variant("s", s["route"]),
         "routes": GLib.Variant("a{ss}", {m: s["route"] for m in s["modes"]}),
         "default_mode": GLib.Variant("s", "mirror" if "mirror" in s["modes"] else s["modes"][0]),
         "media_only": GLib.Variant("b", s.get("media_only", False)),
         "needs_code": GLib.Variant("b", s.get("needs_code", False)),
         "audio": GLib.Variant("b", True), "input": GLib.Variant("as", []),
         "available": GLib.Variant("b", True), "probing": GLib.Variant("b", False),
         "pinned": GLib.Variant("b", False), "last_seen": GLib.Variant("x", int(time.time())),
         "protocols": GLib.Variant("as", [s["route"]])}
    if "via" in s:   # not in api.md yet: a device of yours reached over the internet
        d["via"] = GLib.Variant("s", s["via"])
    return d


class Obj:
    """One exported object: its interfaces' properties, emitting PropertiesChanged."""

    def __init__(self, mock, path, ifaces):
        self.mock, self.path, self.props = mock, path, {i: {} for i in ifaces}
        self.ids = []
        for iface in ifaces:
            info = mock.node.lookup_interface(iface) or mock.test_node.lookup_interface(iface)
            self.ids.append(mock.conn.register_object(path, info, self.call, self.get, None))

    def call(self, conn, sender, path, iface, method, params, inv):
        args = params.unpack()
        if iface != "org.projectluma.Beam1.Test":
            self.mock.calls.append([iface.rsplit(".", 1)[-1], method, args])
            self.mock.flush()
        try:
            out = getattr(self.mock, f"{iface.rsplit('.', 1)[-1]}_{method}")(self, *args)
        except Exception as e:   # noqa: BLE001
            name = getattr(e, "dbus_name", "org.projectluma.Beam1.Error.Failed")
            inv.return_dbus_error(name, str(e))
            return
        inv.return_value(out)

    def get(self, conn, sender, path, iface, prop):
        return self.props[iface][prop]

    def set(self, iface, **values):
        changed = {}
        for k, v in values.items():
            sig = self.mock.node.lookup_interface(iface).lookup_property(k).signature
            var = GLib.Variant(sig, v)
            if k not in self.props[iface] or not self.props[iface][k].equal(var):
                self.props[iface][k] = var
                changed[k] = var
        if changed and self.ids:
            self.mock.conn.emit_signal(None, self.path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                       GLib.Variant("(sa{sv}as)", (iface, changed, [])))

    def emit(self, iface, signal, sig, args):
        self.mock.conn.emit_signal(None, self.path, iface, signal, GLib.Variant(sig, args))

    def unexport(self):
        for i in self.ids:
            self.mock.conn.unregister_object(i)
        self.ids = []


class Failure(Exception):
    def __init__(self, name, message):
        super().__init__(message)
        self.dbus_name = f"org.projectluma.Beam1.Error.{name}"


class Mock:
    def __init__(self, xml, log):
        self.node = Gio.DBusNodeInfo.new_for_xml(open(xml).read())
        self.test_node = Gio.DBusNodeInfo.new_for_xml(TEST_XML)
        self.log = log
        self.calls = []
        self.sessions = {}
        self.n = 0
        self.holds = 0
        self.hold_connecting = False
        self.req = 0

    def flush(self):
        if self.log:
            with open(self.log, "w") as f:
                json.dump(self.calls, f, default=str)

    def start(self, conn):
        self.conn = conn
        self.mgr = Obj(self, PATH, ["org.projectluma.Beam1", "org.projectluma.Beam1.Receiver"])
        self.mgr.set("org.projectluma.Beam1", Version=1, Discovering=False,
                     SenderModes=["mirror", "extend", "window", "media"], Sessions=[])
        self.receiver_off()
        self.test = Obj(self, PATH + "/Test", ["org.projectluma.Beam1.Test"])

    def receiver_off(self):
        self.mgr.set("org.projectluma.Beam1.Receiver", Enabled=False, Name="Dell XPS 14", Reach="contacts",
                     RoomMode=False, RoomCodeRequired=False, RoomCode="", ReceiverModes=["mirror", "extend"])

    def later(self, ms, fn):
        GLib.timeout_add(ms, lambda: (fn(), False)[1])

    # ── Beam1 ──
    def Beam1_StartDiscovery(self, obj, options):
        self.holds += 1
        self.mgr.set("org.projectluma.Beam1", Discovering=True)

    def Beam1_StopDiscovery(self, obj):
        self.holds = max(0, self.holds - 1)
        self.mgr.set("org.projectluma.Beam1", Discovering=self.holds > 0)

    def Beam1_GetScreens(self, obj):
        return GLib.Variant("(aa{sv})", ([screen_variant(s) for s in SCREENS],))

    def Beam1_ProbeScreen(self, obj, sid, refresh):
        s = next((s for s in SCREENS if s["id"] == sid), None)
        if not s:
            raise Failure("NotFound", "no such screen")
        return GLib.Variant("(a{sv})", (screen_variant(s),))

    def Beam1_SetScreenPreferences(self, obj, sid, prefs):
        pass

    def Beam1_ForgetScreen(self, obj, sid):
        pass

    def Beam1_Cast(self, obj, sid, mode, options):
        s = next((s for s in SCREENS if s["id"] == sid), None)
        if not s:
            raise Failure("NotFound", "no such screen")
        if mode not in s["modes"]:
            raise Failure("Unsupported", f"{s['name']} has no {mode}")
        if any(x.role == "sender" and x.state not in ("ended",) for x in self.sessions.values()):
            raise Failure("Busy", "already beaming")
        sess = self.new_session("sender", s, mode, {"name": s["name"], "verified": s["verified"],
                                                    "trust": s["trust"], "kind": s["kind"], "device_id": ""})
        if s.get("needs_code"):
            self.later(150, lambda: sess.go("needs-code", ""))
        elif not self.hold_connecting:
            self.later(400, lambda: sess.go("starting", ""))
            self.later(700, lambda: sess.go("active", ""))
        return GLib.Variant("(o)", (sess.path,))

    def new_session(self, role, screen, mode, peer):
        self.n += 1
        sess = Session(self, f"{PATH}/sessions/{self.n}", role, screen, mode, peer)
        self.sessions[sess.path] = sess
        self.mgr.set("org.projectluma.Beam1", Sessions=list(self.sessions))
        return sess

    def drop(self, sess):
        self.sessions.pop(sess.path, None)
        self.mgr.set("org.projectluma.Beam1", Sessions=list(self.sessions))
        self.later(500, sess.unexport)

    # ── Receiver ──
    def Receiver_SetEnabled(self, obj, on):
        self.mgr.set("org.projectluma.Beam1.Receiver", Enabled=on)

    def Receiver_SetReach(self, obj, reach):
        self.mgr.set("org.projectluma.Beam1.Receiver", Reach=reach)

    def Receiver_SetRoomMode(self, obj, on):
        self.mgr.set("org.projectluma.Beam1.Receiver", RoomMode=on)

    def Receiver_SetRoomCodeRequired(self, obj, on):
        self.mgr.set("org.projectluma.Beam1.Receiver", RoomCodeRequired=on)

    def Receiver_NewRoomCode(self, obj):
        return GLib.Variant("(s)", (CODE,))

    def Receiver_GetPendingRequests(self, obj):
        return GLib.Variant("(aa{sv})", ([],))

    def Receiver_Respond(self, obj, rid, response, options):
        self.mgr.emit("org.projectluma.Beam1.Receiver", "ApprovalCancelled", "(ss)", (rid, "answered"))
        if response in ("allow", "allow-always"):
            self.receiving()

    def receiving(self):
        sess = self.new_session("receiver", {"id": "", "name": "Dell XPS 14"}, "mirror", SENDER)
        self.mgr.emit("org.projectluma.Beam1.Receiver", "IncomingSession", "(o)", (sess.path,))
        self.later(200, lambda: sess.go("active", ""))

    def request(self, verified):
        self.req += 1
        rid = f"req-{self.req}"
        r = {"sender_name": GLib.Variant("s", SENDER["name"]), "verified": GLib.Variant("b", verified),
             "trust": GLib.Variant("s", "contact" if verified else "everyone"),
             "device_id": GLib.Variant("s", SENDER["device_id"]), "kind": GLib.Variant("s", "handheld"),
             "mode": GLib.Variant("s", "mirror"), "route": GLib.Variant("s", "beam"),
             "audio": GLib.Variant("b", True), "wants_input": GLib.Variant("b", False),
             "expires": GLib.Variant("x", int(time.time()) + 30)}
        if verified:   # not in api.md yet: the contact's name for "Priya Shah · verified"
            r["person"] = GLib.Variant("s", "Priya Shah")
        self.mgr.emit("org.projectluma.Beam1.Receiver", "ApprovalRequested", "(sa{sv})", (rid, r))

    # ── Test ──
    def Test_Scene(self, obj, name):
        if name == "idle":
            self.hold_connecting = False
        elif name == "hold":
            self.hold_connecting = True
        elif name == "release":
            self.hold_connecting = False
            for s in self.sessions.values():
                if s.state == "connecting":
                    s.go("active", "")
        elif name == "peer-stop":
            for s in list(self.sessions.values()):
                if s.role == "sender" and s.state in ("active", "paused"):
                    s.end("stopped-by-peer", "Stopped on Living room TV")
        elif name == "approve":
            self.request(True)
        elif name == "approve-unverified":
            self.request(False)
        elif name == "room":
            self.mgr.set("org.projectluma.Beam1.Receiver", Enabled=True, Name="Living room TV", Reach="everyone",
                         RoomMode=True, RoomCodeRequired=True, RoomCode=CODE)
        elif name == "receiving":
            self.receiving()
        elif name == "receiver-off":
            self.receiver_off()
        else:
            raise Failure("InvalidArgs", f"no scene {name}")

    def Test_Calls(self, obj):
        return GLib.Variant("(s)", (json.dumps(self.calls, default=str),))

    def Test_Reset(self, obj):
        self.calls = []
        for s in list(self.sessions.values()):
            s.end("stopped", "")
        self.hold_connecting = False


class Session(Obj):
    IFACE = "org.projectluma.Beam1.Session"

    def __init__(self, mock, path, role, screen, mode, peer):
        super().__init__(mock, path, [self.IFACE])
        self.role, self.state = role, "connecting"
        self.set(self.IFACE, Role=role, Screen=screen["id"], ScreenName=screen["name"],
                 Peer={k: GLib.Variant("b" if isinstance(v, bool) else "s", v) for k, v in peer.items()},
                 Mode=mode, Route="beam", State="connecting", EndReason="", EndMessage="", Audio=True,
                 InputAllowed=False, InputActive=False, Started=0)
        self.handlers = {"Pause": self.pause, "Resume": self.resume, "Stop": self.stop,
                         "SubmitCode": self.submit, "Update": self.update,
                         "SetInputAllowed": lambda a: self.set(self.IFACE, InputAllowed=a),
                         "MediaControl": lambda a, b: None}

    def call(self, conn, sender, path, iface, method, params, inv):
        args = params.unpack()
        self.mock.calls.append(["Session", method, args])
        self.mock.flush()
        if self.state == "ended":
            inv.return_dbus_error("org.projectluma.Beam1.Error.NotFound", "session ended")
            return
        self.handlers[method](*args)
        inv.return_value(None)

    def go(self, state, reason):
        if self.state == "ended":
            return
        self.state = state
        self.set(self.IFACE, State=state)
        if state == "active":
            self.set(self.IFACE, Started=int(time.time()))
        self.emit(self.IFACE, "StateChanged", "(ss)", (state, reason))

    def end(self, reason, message):
        self.set(self.IFACE, EndReason=reason, EndMessage=message)
        self.go("stopping", reason)
        self.mock.later(150, lambda: (self.go("ended", reason), self.mock.drop(self)))

    def pause(self):
        self.go("paused", "")

    def resume(self):
        self.go("active", "")

    def stop(self):
        self.end("stopped", "")

    def submit(self, code):
        if code == CODE:
            self.go("connecting", "")
            self.mock.later(300, lambda: self.go("active", ""))
        else:
            self.go("needs-code", "wrong-code")

    def update(self, options):
        if "mode" in options:
            self.set(self.IFACE, Mode=options["mode"])
        if "audio" in options:
            self.set(self.IFACE, Audio=options["audio"])


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--xml", default=os.path.join(here, "../../src/luma-nearbyd/data/dbus/org.projectluma.Beam1.xml"))
    ap.add_argument("--log")
    a = ap.parse_args()
    mock = Mock(a.xml, a.log)
    loop = GLib.MainLoop()

    def acquired(conn, name):
        print("mock_beam1: ready", flush=True)

    def lost(conn, name):
        print("mock_beam1: name lost", file=sys.stderr, flush=True)
        loop.quit()

    Gio.bus_own_name(Gio.BusType.SESSION, BUS, Gio.BusNameOwnerFlags.NONE,
                     lambda conn, name: mock.start(conn), acquired, lost)
    loop.run()


if __name__ == "__main__":
    main()
