# SPDX-License-Identifier: Apache-2.0
"""Two `luma-nearby-hand daemon`s on private session buses, driven the way the Shell (gnome-shell 0418) and the
share sheet (luma_appkit.bar_nearby) drive org.projectluma.Nearby1.Hand, plus a fake bridge on the bridge/1 pipe."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

if not shutil.which("dbus-daemon"):
    pytest.skip("dbus-daemon not installed", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
NAME, PATH, IFACE = "org.projectluma.Nearby1.Hand", "/org/projectluma/Nearby1", "org.projectluma.Nearby1.Hand"

# What gnome-shell 0418 (js/ui/lumaNearby.js HandIface) and bar_nearby.py call.
SHELL = {
    "properties": {"Version": "u", "Reach": "s", "ReachRevertsAt": "x", "AskFirst": "b", "DeviceName": "s"},
    "methods": {"SetReach": ("s", ""), "SetAskFirst": ("b", ""), "Cancel": ("s", ""), "Answer": ("ss", ""),
                "ShowCode": ("", "s"), "StartDiscovery": ("", ""), "StopDiscovery": ("", ""),
                "GetPeers": ("", "aa{sv}"), "Send": ("saa{sv}", "s"), "EnterCode": ("sss", "")},
    "signals": {"PeersChanged": "aa{sv}", "OfferReceived": "a{sv}", "Progress": "stt", "Finished": "ssa{sv}"},
}
# What Settings › Nearby (gnome-control-center, cc-luma-live-nearby.c) calls besides.
SHELL["methods"].update({"GetTrusted": ("", "aa{sv}"), "Forget": ("s", ""), "Unblock": ("s", "")})
SHELL["signals"]["TrustedChanged"] = ""

FAKE_BRIDGE = r'''#!/usr/bin/env python3
import json, sys, os
staging = sys.argv[sys.argv.index("--staging") + 1]
def out(o): print(json.dumps(o), flush=True)
for line in sys.stdin:
    m = json.loads(line)
    op = m.get("op")
    if op == "start":
        out({"ev": "ready", "v": 1, "bridge": "localsend", "version": "test", "caps": ["send", "receive"]})
        if m.get("receive"):
            out({"ev": "offer", "id": "o1", "peer": {"id": "localsend:fp2", "name": "Pixel", "kind": "phone"},
                 "items": [{"name": "pic.jpg", "mime": "image/jpeg", "size": 5}]})
    elif op == "discover" and m.get("on"):
        out({"ev": "peer", "peer": {"id": "localsend:fp1", "name": "Fake Phone", "kind": "phone", "addr": "192.0.2.9"}})
    elif op == "answer" and m["decision"] == "accept":
        open(os.path.join(staging, "pic.jpg"), "wb").write(b"jpeg!")
        out({"ev": "progress", "id": m["id"], "done": 5, "total": 5})
        out({"ev": "received", "id": m["id"], "files": [{"path": "pic.jpg", "name": "pic.jpg", "mime": "image/jpeg", "size": 5}]})
    elif op == "answer":
        out({"ev": "done", "id": m["id"], "outcome": "declined"})
    elif op == "send":
        ok = all(os.path.exists(i["path"]) for i in m["items"] if "path" in i)
        out({"ev": "progress", "id": m["id"], "done": 1, "total": 1})
        out({"ev": "done", "id": m["id"], "outcome": "sent" if ok else "failed"})
'''


class Node:
    def __init__(self, tmp: Path, name: str, disc: Path, bridges: Path):
        self.dir = tmp / name
        self.dir.mkdir()
        self.bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                                    stdout=subprocess.PIPE, text=True)
        self.addr = self.bus.stdout.readline().strip()
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": self.addr, "LUMA_NEARBY_HAND_DISCOVERY": f"dir:{disc}",
               "LUMA_NEARBY_BRIDGE_DIR": str(bridges), "LUMA_NEARBY_BRIDGE_SANDBOX": "0",
               "LUMA_NEARBY_NAME": name, "XDG_RUNTIME_DIR": str(self.dir / "run"),
               "XDG_CACHE_HOME": str(self.dir / "cache"), "PYTHONPATH": str(ROOT)}
        (self.dir / "run").mkdir(mode=0o700)
        self.proc = subprocess.Popen([sys.executable, "-m", "luma_nearby_hand.cli", "daemon", "--state",
                                      str(self.dir / "state"), "--port", "0", "--dest", str(self.dir / "Downloads"),
                                      "--form-factor", "computer"], env=env, cwd=ROOT)
        self.conn = Gio.DBusConnection.new_for_address_sync(
            self.addr, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.signals = []
        self.conn.signal_subscribe(None, None, None, PATH, None, Gio.DBusSignalFlags.NONE,
                                   lambda c, s, p, i, sig, params: self.signals.append((sig, params.unpack())))
        deadline = time.time() + 20
        while not self.owner():
            assert time.time() < deadline, "daemon never owned the name"
            spin(0.1)

    def owner(self):
        try:
            return self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                       "GetNameOwner", GLib.Variant("(s)", (NAME,)), None, 0, 1000, None)
        except GLib.Error:
            return None

    def call(self, method, params=None):
        return self.conn.call_sync(NAME, PATH, IFACE, method, params, None, Gio.DBusCallFlags.NONE, 10000,
                                   None).unpack()

    def prop(self, name):
        return self.conn.call_sync(NAME, PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (IFACE, name)), None, 0, 5000, None).unpack()[0]

    def wait(self, sig, pred=lambda a: True, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for i, (s, args) in enumerate(self.signals):
                if s == sig and pred(args):
                    del self.signals[i]
                    return args
            spin(0.05)
        raise AssertionError(f"no {sig} matching; saw {[s for s, _ in self.signals]}")

    def close(self):
        self.proc.terminate()
        self.proc.wait(10)
        self.bus.terminate()
        self.bus.wait(5)


def spin(seconds):
    ctx, end = GLib.MainContext.default(), time.time() + seconds
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


@pytest.fixture
def pair(tmp_path):
    disc, bridges = tmp_path / "disc", tmp_path / "bridges"
    disc.mkdir()
    bridges.mkdir()
    fake = bridges / "luma-nearby-bridge-localsend"
    fake.write_text(FAKE_BRIDGE)
    fake.chmod(0o755)
    a = Node(tmp_path, "alpha", disc, bridges)
    b = Node(tmp_path, "bravo", disc, bridges)
    yield a, b
    a.close()
    b.close()


def test_interface_matches_shell_and_share_sheet(pair):
    a, _ = pair
    xml = a.conn.call_sync(NAME, PATH, "org.freedesktop.DBus.Introspectable", "Introspect", None, None, 0, 5000,
                           None).unpack()[0]
    iface = Gio.DBusNodeInfo.new_for_xml(xml).lookup_interface(IFACE)
    assert iface, "Hand interface not on /org/projectluma/Nearby1"
    props = {p.name: p.signature for p in iface.properties}
    for name, sig in SHELL["properties"].items():
        assert props.get(name) == sig, name
    methods = {m.name: ("".join(x.signature for x in m.in_args), "".join(x.signature for x in m.out_args))
               for m in iface.methods}
    for name, sig in SHELL["methods"].items():
        assert methods.get(name) == sig, name
    signals = {s.name: "".join(x.signature for x in s.args) for s in iface.signals}
    for name, sig in SHELL["signals"].items():
        assert signals.get(name) == sig, name
    assert a.prop("Version") == 1 and a.prop("DeviceName") == "alpha"


def test_reach_ask_first_and_code(pair):
    a, _ = pair
    a.call("SetReach", GLib.Variant("(s)", ("everyone",)))
    changed = a.wait("PropertiesChanged", lambda args: "Reach" in args[1])
    assert changed[1]["Reach"] == "everyone" and changed[1]["ReachRevertsAt"] > time.time()
    a.call("SetAskFirst", GLib.Variant("(b)", (False,)))
    assert a.prop("AskFirst") is False
    code = a.call("ShowCode")[0]
    assert len(code) == 6 and code.isdigit()
    with pytest.raises(GLib.Error, match="InvalidArgs"):
        a.call("SetReach", GLib.Variant("(s)", ("planet",)))


def test_saved_and_blocked_devices(pair):
    a, b = pair
    code = a.call("ShowCode")[0]
    b.call("StartDiscovery")
    alpha = b.wait("PeersChanged", lambda args: any(p["name"] == "alpha" for p in args[0]))[0]
    alpha = next(p for p in alpha if p["name"] == "alpha")
    b.call("EnterCode", GLib.Variant("(sss)", (alpha["id"], code, "device")))
    a.wait("TrustedChanged")
    [bravo] = a.call("GetTrusted")[0]
    assert (bravo["name"], bravo["kind"], bravo["trust"]) == ("bravo", "computer", "my-device")
    a.call("Forget", GLib.Variant("(s)", (bravo["id"],)))
    a.wait("TrustedChanged")
    assert a.call("GetTrusted")[0] == []
    for method in ("Forget", "Unblock"):
        with pytest.raises(GLib.Error, match="NotFound"):
            a.call(method, GLib.Variant("(s)", (bravo["id"],)))

    # Block on the receive card: listed by name, and taken off the list again.
    a.call("SetReach", GLib.Variant("(s)", ("everyone",)))
    tid = b.call("Send", GLib.Variant("(saa{sv})", (alpha["id"], [{"text": GLib.Variant("s", "hello")}])))[0]
    offer = a.wait("OfferReceived", lambda args: args[0]["peer"]["name"] == "bravo")[0]
    a.call("Answer", GLib.Variant("(ss)", (offer["id"], "block")))
    assert b.wait("Finished", lambda args: args[0] == tid)[1] == "declined"
    a.wait("TrustedChanged")
    assert [(d["name"], d["trust"]) for d in a.call("GetTrusted")[0]] == [("bravo", "blocked")]
    a.call("Unblock", GLib.Variant("(s)", (bravo["id"],)))
    assert a.call("GetTrusted")[0] == []
    b.call("StopDiscovery")


def test_send_accept_decline_and_bridges(pair, tmp_path):
    a, b = pair
    a.call("SetReach", GLib.Variant("(s)", ("everyone",)))
    # Everyone starts the bridges on alpha with receive on: the fake bridge offers a photo at once.
    bridged = a.wait("OfferReceived", lambda args: args[0]["id"].startswith("localsend:"))[0]
    assert bridged["peer"]["verified"] is False and bridged["peer"]["route"] == "localsend"
    a.call("Answer", GLib.Variant("(ss)", (bridged["id"], "accept")))
    fin = a.wait("Finished", lambda args: args[0] == bridged["id"])
    assert fin[1] == "received" and Path(fin[2]["paths"][0]).read_bytes() == b"jpeg!"

    # Contacts on bravo: bridges run send-only while the share sheet holds discovery.
    b.call("SetReach", GLib.Variant("(s)", ("contacts",)))
    b.call("StartDiscovery")
    peers = b.wait("PeersChanged", lambda args: {p["name"] for p in args[0]} >= {"alpha", "Fake Phone"})[0]
    alpha = next(p for p in peers if p["name"] == "alpha")
    assert alpha["route"] == "hand" and alpha["trust"] == "everyone" and alpha["verified"] is False
    assert [p["name"] for p in b.call("GetPeers")[0]] == [p["name"] for p in peers]

    src = tmp_path / "trip.bin"
    src.write_bytes(os.urandom(300_000))
    tid = b.call("Send", GLib.Variant("(saa{sv})", (alpha["id"], [{"path": GLib.Variant("s", str(src))}])))[0]
    offer = a.wait("OfferReceived", lambda args: args[0]["peer"]["name"] == "bravo")[0]
    assert offer["items"][0]["name"] == "trip.bin" and offer["total"] == 300_000 and not offer.get("accepted")
    a.call("Answer", GLib.Variant("(ss)", (offer["id"], "accept")))
    fin = a.wait("Finished", lambda args: args[0] == offer["id"])
    assert fin[1] == "received" and fin[2]["landed"] == "downloads"
    assert Path(fin[2]["paths"][0]).read_bytes() == src.read_bytes()
    assert b.wait("Finished", lambda args: args[0] == tid)[1] == "sent"

    tid = b.call("Send", GLib.Variant("(saa{sv})", (alpha["id"], [{"text": GLib.Variant("s", "hello")}])))[0]
    offer = a.wait("OfferReceived", lambda args: args[0]["peer"]["name"] == "bravo")[0]
    assert offer["items"][0]["kind"] == "text"
    a.call("Answer", GLib.Variant("(ss)", (offer["id"], "decline")))
    assert a.wait("Finished", lambda args: args[0] == offer["id"])[1] == "declined"
    assert b.wait("Finished", lambda args: args[0] == tid)[1] == "declined"

    # The sender gives up while the card is up: the card leaves.
    tid = b.call("Send", GLib.Variant("(saa{sv})", (alpha["id"], [{"uri": GLib.Variant("s", "https://x.test/")}])))[0]
    offer = a.wait("OfferReceived", lambda args: args[0]["peer"]["name"] == "bravo")[0]
    b.call("Cancel", GLib.Variant("(s)", (tid,)))
    assert b.wait("Finished", lambda args: args[0] == tid)[1] == "cancelled"
    assert a.wait("Finished", lambda args: args[0] == offer["id"])[1] == "cancelled"

    fake = next(p for p in peers if p["name"] == "Fake Phone")
    tid = b.call("Send", GLib.Variant("(saa{sv})", (fake["id"], [{"path": GLib.Variant("s", str(src))}])))[0]
    assert b.wait("Progress", lambda args: args[0] == tid)
    assert b.wait("Finished", lambda args: args[0] == tid)[1] == "sent"

    with pytest.raises(GLib.Error, match="NotFound"):
        b.call("Send", GLib.Variant("(saa{sv})", ("nope", [{"text": GLib.Variant("s", "x")}])))
    b.call("StopDiscovery")
    peers = b.wait("PeersChanged", lambda args: not args[0])
