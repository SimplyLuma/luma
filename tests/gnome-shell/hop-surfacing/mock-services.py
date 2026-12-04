#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stand-ins for the session services the Shell's Hop surfaces read.

org.projectluma.ConnectSync1  ListDevices, GlidePeers, GetState (+ StateChanged, GlidePeersChanged); MockSyncPaused plays
                              the Hub pausing this device (the reads fail with RateLimited)
org.projectluma.Glide1        Peers, Status, GetOptions, Start, Stop (+ StateChanged, Crossed)
org.projectluma.Hop1          docs/hop/api.md (Authenticate, session target/error/attempts_left/retry_after, PeersChanged), and Mock* methods
                              the test driver uses to play the host side
Every call is appended to $HOP_MOCK_LOG as one JSON line (passwords redacted to their length).
"""
import json, os, sys, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

LOG = os.environ.get("HOP_MOCK_LOG", "/tmp/hop-mock.log")
NOW = int(time.time())
MEMBERS = [
    {"device": "dell", "name": "Dell XPS 14", "class": "computer", "state": "member", "this_device": True, "last_sync": NOW},
    {"device": "surface", "name": "Surface Pro 11", "class": "tablet", "state": "member", "this_device": False, "last_sync": NOW - 60},
    {"device": "tv", "name": "Living room TV", "class": "tv", "state": "member", "this_device": False, "last_sync": NOW - 300},
    {"device": "fold", "name": "Pixel 9 Pro Fold", "class": "handheld", "state": "member", "this_device": False, "last_sync": NOW - 900},
    {"device": "thinkpad", "name": "ThinkPad", "class": "computer", "state": "member", "this_device": False, "last_sync": NOW - 86400 - 3600},
    {"device": "old", "name": "Old phone", "class": "handheld", "state": "revoked", "this_device": False, "last_sync": 0},
]
GLIDE_PEERS = [
    {"device": "surface", "name": "Surface Pro 11", "class": "tablet", "same_network": True},
    {"device": "tv", "name": "Living room TV", "class": "tv", "same_network": True},
]
# luma-hop's Peers (docs/hop/api.md): the devices that offer Hop now. The target's
# state is not in Peers; it arrives as the outgoing session's "target".
HOP_PEERS = [
    {"device": "surface", "name": "Surface Pro 11", "class": "computer", "same_network": True},
    {"device": "tv", "name": "Living room TV", "class": "tv", "same_network": True},
    {"device": "fold", "name": "Pixel 9 Pro Fold", "class": "handheld", "same_network": False},
]
TARGETS = {"surface": "unlocked", "tv": "unlocked", "fold": "locked"}
# A phone (hop.js PHONE): the Dell is one of your devices, nearby; no TV in the list.
if os.environ.get("HOP_POSTURE") == "phone":
    MEMBERS = [{"device": "pixel", "name": "Pixel 9 Pro", "class": "handheld", "state": "member", "this_device": True,
                "last_sync": NOW},
               {**MEMBERS[0], "this_device": False, "last_sync": NOW - 30}] + [m for m in MEMBERS[1:] if m["device"] != "tv"]
    DELL = {"device": "dell", "name": "Dell XPS 14", "class": "computer", "same_network": True}
    GLIDE_PEERS = [DELL] + [p for p in GLIDE_PEERS if p["device"] != "tv"]
    HOP_PEERS = [DELL] + [p for p in HOP_PEERS if p["device"] != "tv"]
    TARGETS["dell"] = "unlocked"
# Someone is at these: the right password is followed by awaiting-approval (A-1).
ATTENDED = {"tv"}
# luma-hop-auth locks a device out after this many wrong passwords (L-1, mocked).
LOCKOUT_AFTER = 3

class DBusError(Exception):
    def __init__(self, name, message):
        super().__init__(message)
        self.name = name

def log(**entry):
    with open(LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")

SYNC_XML = """<node><interface name="org.projectluma.ConnectSync1">
<method name="ListDevices"><arg type="s" direction="out"/></method>
<method name="GlidePeers"><arg type="s" direction="out"/></method>
<method name="GetState"><arg type="s" direction="out"/></method>
<method name="MockSyncPaused"><arg type="b" direction="in"/></method>
<signal name="StateChanged"/><signal name="GlidePeersChanged"/>
</interface></node>"""
GLIDE_XML = """<node><interface name="org.projectluma.Glide1">
<method name="Start"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="Stop"/>
<method name="Status"><arg type="s" direction="out"/></method>
<method name="Peers"><arg type="a(sss)" direction="out"/></method>
<method name="GetOptions"><arg type="s" direction="out"/></method>
<signal name="StateChanged"><arg type="s"/><arg type="s"/><arg type="s"/><arg type="s"/></signal>
<signal name="Crossed"><arg type="s"/><arg type="d"/><arg type="d"/></signal>
</interface></node>"""
# Beam1's screens (docs/beam/api.md 5.1): the nearby devices of yours are Beam screens too.
BEAM_SCREENS = [
    {"id": "scr-0000000000000001", "name": "Surface Pro 11", "kind": "tablet", "trust": "mine", "verified": True,
     "available": True, "default_mode": "mirror"},
    {"id": "scr-0000000000000002", "name": "Living room TV", "kind": "tv", "trust": "mine", "verified": True,
     "available": True, "default_mode": "mirror"},
]
# A phone: the Dell is a Beam screen too (hop.js PHONE: the open Dell row has Hop in and Beam to).
if os.environ.get("HOP_POSTURE") == "phone":
    BEAM_SCREENS = [{"id": "scr-0000000000000003", "name": "Dell XPS 14", "kind": "computer", "trust": "mine",
                     "verified": True, "available": True, "default_mode": "mirror"}] + BEAM_SCREENS
BEAM_XML = """<node><interface name="org.projectluma.Beam1">
<method name="GetScreens"><arg name="screens" type="aa{sv}" direction="out"/></method>
<method name="Cast"><arg name="screen_id" type="s" direction="in"/><arg name="mode" type="s" direction="in"/>
<arg name="options" type="a{sv}" direction="in"/><arg name="session" type="o" direction="out"/></method>
<signal name="ScreensChanged"><arg name="changed" type="aa{sv}"/><arg name="removed" type="as"/></signal>
</interface></node>"""
HOP_XML = """<node><interface name="org.projectluma.Hop1">
<property name="Allowed" type="b" access="read"/>
<property name="Listening" type="b" access="read"/>
<property name="Sessions" type="aa{sv}" access="read"/>
<method name="Stop"><arg type="s" direction="in"/></method>
<method name="StopAll"/>
<method name="Approve"><arg type="s" direction="in"/><arg type="b" direction="in"/></method>
<method name="Peers"><arg type="aa{sv}" direction="out"/></method>
<method name="Connect"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="Authenticate"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="MockSetHosting"><arg type="s" direction="in"/></method>
<method name="MockSession"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="MockEnd"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="MockApproval"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<signal name="SessionChanged"><arg type="a{sv}"/></signal>
<signal name="SessionEnded"><arg type="s"/><arg type="s"/></signal>
<signal name="PeersChanged"/>
<signal name="ApprovalRequested"><arg type="s"/><arg type="a{sv}"/></signal>
<signal name="ApprovalWithdrawn"><arg type="s"/></signal>
</interface></node>"""

class Mock:
    def __init__(self, bus):
        self.bus = bus
        self.sessions = {}
        self.hosting = []
        self.serial = 0
        self.tries = {}
        self.devices = {}
        self.targets = {}
        self.failures = {}
        self.glide_state = {"state": "idle", "device": "", "name": "", "edge": ""}

    def emit(self, path, iface, name, sig=None, args=None):
        self.bus.emit_signal(None, path, iface, name, GLib.Variant(sig, args) if sig else None)

    def session_changed(self, sid, info):
        session = self.sessions.setdefault(sid, {"id": sid})
        session.update(info)
        self.emit("/org/projectluma/Hop1", "org.projectluma.Hop1", "SessionChanged", "(a{sv})", (vardict(session),))
        return False

    def session_ended(self, sid, reason):
        self.sessions.pop(sid, None)
        self.emit("/org/projectluma/Hop1", "org.projectluma.Hop1", "SessionEnded", "(ss)", (sid, reason))

    def sessions_changed(self):
        self.bus.emit_signal(None, "/org/projectluma/Hop1", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                             GLib.Variant("(sa{sv}as)", ("org.projectluma.Hop1",
                                          {"Sessions": GLib.Variant("aa{sv}", [vardict(h) for h in self.hosting])}, [])))

    def later(self, ms, fn, *a):
        GLib.timeout_add(ms, lambda: (fn(*a), False)[1])

    def sync(self, inv, method, params):
        log(service="sync", method=method)
        paused = getattr(self, "sync_paused", False)
        if method == "MockSyncPaused":
            self.sync_paused = params.unpack()[0]
            self.emit("/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1", "StateChanged")
            return None
        if method == "GetState":
            state = {"state": "syncing", "detail": "Sync paused until 14:29.", "reason": "rate_limited"} if paused \
                else {"state": "up_to_date", "detail": "", "reason": None}
            return GLib.Variant("(s)", (json.dumps(state),))
        if paused and method in ("ListDevices", "GlidePeers"):
            raise DBusError("org.projectluma.ConnectSync1.Error.RateLimited", "Sync paused until 14:29.")
        if method == "ListDevices":
            return GLib.Variant("(s)", (json.dumps(MEMBERS),))
        if method == "GlidePeers":
            return GLib.Variant("(s)", (json.dumps(GLIDE_PEERS),))

    def glide(self, inv, method, params):
        log(service="glide", method=method, args=list(params.unpack()) if params else [])
        if method == "Peers":
            return GLib.Variant("(a(sss))", ([(p["device"], p["name"], p["class"]) for p in GLIDE_PEERS],))
        if method == "Status":
            return GLib.Variant("(s)", (json.dumps(self.glide_state),))
        if method == "GetOptions":
            return GLib.Variant("(s)", (json.dumps({"use_others": True, "allow_control": True}),))
        if method == "Start":
            device, edge = params.unpack()
            name = next(p["name"] for p in GLIDE_PEERS if p["device"] == device)
            self.glide_state = {"state": "armed", "device": device, "name": name, "edge": edge}
            self.emit("/org/projectluma/Glide1", "org.projectluma.Glide1", "StateChanged", "(ssss)",
                      ("armed", device, name, edge))
            return None
        if method == "Stop":
            self.glide_state = {"state": "idle", "device": "", "name": "", "edge": ""}
            self.emit("/org/projectluma/Glide1", "org.projectluma.Glide1", "StateChanged", "(ssss)", ("idle", "", "", ""))
            return None

    def beam(self, inv, method, params):
        log(service="beam", method=method, args=list(params.unpack()) if params else [])
        if method == "GetScreens":
            return GLib.Variant("(aa{sv})", ([vardict(s) for s in BEAM_SCREENS],))
        if method == "Cast":
            return GLib.Variant("(o)", ("/org/projectluma/Beam1/sessions/1",))
        raise ValueError(method)

    def hop_property(self, name):
        if name == "Sessions":
            return GLib.Variant("aa{sv}", [vardict(h) for h in self.hosting])
        return GLib.Variant("b", True)

    def hop(self, inv, method, params):
        args = list(params.unpack()) if params else []
        if method == "Authenticate":
            log(service="hop", method=method, args=[args[0], f"<{len(args[1])} chars>"])
        else:
            log(service="hop", method=method, args=args)
        if method == "Peers":
            return GLib.Variant("(aa{sv})", ([vardict(p) for p in HOP_PEERS],))
        if method == "Connect":
            device = args[0]
            self.serial += 1
            sid = f"s{self.serial}"
            peer = next(p for p in HOP_PEERS if p["device"] == device)
            self.tries[sid] = 3
            self.devices[sid] = device
            self.targets[sid] = TARGETS[device]
            locked = self.failures.get(device, 0) >= LOCKOUT_AFTER
            self.later(200, self.session_changed, sid, {"direction": "outgoing", "device": device, "name": peer["name"],
                       "state": "authenticating", "route": "local", "rtt_ms": 3.0, "started": int(time.time() * 1e6),
                       "target": TARGETS[device], "error": "", "attempts_left": 3,
                       "retry_after": 300 if locked else 0})
            return GLib.Variant("(s)", (sid,))
        if method == "Authenticate":
            sid, password = args
            device = self.devices.get(sid, "")
            if self.failures.get(device, 0) >= LOCKOUT_AFTER:
                self.later(250, self.session_changed, sid, {"state": "authenticating", "retry_after": 300})
                self.later(300, self.session_ended, sid, "locked-out")
            elif password == "correct horse":
                attended = device in ATTENDED and self.targets.get(sid) == "unlocked"
                self.later(300, self.session_changed, sid, {"state": "awaiting-approval" if attended else "active",
                           "error": ""})
            else:
                self.failures[device] = self.failures.get(device, 0) + 1
                self.tries[sid] = self.tries.get(sid, 3) - 1
                if self.tries[sid] <= 0:
                    self.later(300, self.session_ended, sid, "auth-failed")
                else:
                    self.later(300, self.session_changed, sid, {"state": "authenticating",
                               "error": "wrong-password", "attempts_left": self.tries[sid]})
            return None
        if method == "Stop":
            sid = args[0]
            if any(h["id"] == sid for h in self.hosting):
                self.hosting = [h for h in self.hosting if h["id"] != sid]
                self.sessions_changed()
            self.session_ended(sid, "stopped")
            return None
        if method == "StopAll":
            self.hosting = []
            self.sessions_changed()
            return None
        if method == "Approve":
            return None
        if method == "MockSetHosting":
            self.hosting = json.loads(args[0])
            self.sessions_changed()
            return None
        if method == "MockSession":
            info = json.loads(args[1])
            if "target" in info:
                self.targets[args[0]] = info["target"]
            self.session_changed(args[0], info)
            return None
        if method == "MockEnd":
            self.session_ended(args[0], args[1])
            return None
        if method == "MockApproval":
            self.emit("/org/projectluma/Hop1", "org.projectluma.Hop1", "ApprovalRequested", "(sa{sv})",
                      (args[0], {"device": GLib.Variant("s", "dell"), "name": GLib.Variant("s", args[1])}))
            return None

def vardict(d):
    out = {}
    for k, v in d.items():
        if isinstance(v, bool):
            out[k] = GLib.Variant("b", v)
        elif isinstance(v, int):
            out[k] = GLib.Variant("x", v) if k == "started" else GLib.Variant("i", v)
        elif isinstance(v, float):
            out[k] = GLib.Variant("d", v)
        else:
            out[k] = GLib.Variant("s", str(v))
    return out

def serve(bus, xml, path, handler, prop=None):
    info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
    def call(conn, sender, obj, iface, method, params, inv):
        try:
            inv.return_value(handler(inv, method, params))
        except Exception as e:  # noqa: BLE001 - surface every failure to the caller
            log(error=str(e), method=method)
            inv.return_dbus_error(getattr(e, "name", "org.projectluma.Mock.Error"), str(e))
    get = (lambda conn, sender, obj, iface, name: prop(name)) if prop else None
    bus.register_object(path, info, call, get, None)

def main():
    services = sys.argv[1:] or ["sync", "glide", "hop"]
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    mock = Mock(bus)
    table = {
        "sync": (SYNC_XML, "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1", mock.sync),
        "glide": (GLIDE_XML, "/org/projectluma/Glide1", "org.projectluma.Glide1", mock.glide),
        "hop": (HOP_XML, "/org/projectluma/Hop1", "org.projectluma.Hop1", mock.hop),
        "beam": (BEAM_XML, "/org/projectluma/Beam1", "org.projectluma.Beam1", mock.beam),
    }
    for name in services:
        xml, path, bus_name, handler = table[name]
        serve(bus, xml, path, handler, mock.hop_property if name == "hop" else None)
        Gio.bus_own_name_on_connection(bus, bus_name, Gio.BusNameOwnerFlags.NONE, None, None)
    log(started=services)
    GLib.MainLoop().run()

if __name__ == "__main__":
    main()
