# SPDX-License-Identifier: Apache-2.0
"""Two `luma-nearby-hand daemon`s on private session buses, driven the way the Shell (gnome-shell 0418) and the
share sheet (luma_appkit.bar_nearby) drive org.projectluma.Nearby1.Hand, plus a fake bridge on the bridge/1 pipe."""
import json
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
    "properties": {"Version": "u", "Reach": "s", "ReachRevertsAt": "x", "AskFirst": "b", "DeviceName": "s",
                   "BeamOpen": "b", "Saved": "u"},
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
    def __init__(self, tmp: Path, name: str, disc: Path, bridges: Path, env: dict | None = None):
        self.dir = tmp / name
        self.dir.mkdir(exist_ok=True)
        self.bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                                    stdout=subprocess.PIPE, text=True)
        self.addr = self.bus.stdout.readline().strip()
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": self.addr, "LUMA_NEARBY_HAND_DISCOVERY": f"dir:{disc}",
               "LUMA_NEARBY_BRIDGE_DIR": str(bridges), "LUMA_NEARBY_BRIDGE_SANDBOX": "0",
               "LUMA_NEARBY_NAME": name, "XDG_RUNTIME_DIR": str(self.dir / "run"),
               "XDG_CACHE_HOME": str(self.dir / "cache"), "PYTHONPATH": str(ROOT),
               "XDG_STATE_HOME": str(self.dir / "xdg-state"), "LUMA_NEARBY_COMMAND": "/nonexistent", **(env or {})}
        (self.dir / "run").mkdir(mode=0o700, exist_ok=True)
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
        if self.proc.poll() is not None:
            return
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
    assert a.prop("AskFirst") is True  # while everyone can send it always asks, and that is what is shown
    a.call("SetReach", GLib.Variant("(s)", ("contacts",)))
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
    assert a.prop("Saved") == 1
    a.call("Forget", GLib.Variant("(s)", (bravo["id"],)))
    a.wait("TrustedChanged")
    assert a.call("GetTrusted")[0] == [] and a.prop("Saved") == 0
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


# ── one choice, for Beam too, and the step at the first start ───────────────

COMMAND = """#!/bin/sh
exec gdbus call --session -d org.projectluma.Nearby1 -o /org/projectluma/Nearby1 -m org.projectluma.Nearby1.SetReach "$2"
"""


class Around:
    """luma-nearbyd and the Shell's notifications, played on a node's bus."""

    def __init__(self, conn, reach="contacts"):
        self.conn, self.reach, self.told, self.said = conn, reach, [], []

    def own(self, name, path, xml, call):
        self.conn.register_object(path, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0], call,
                                  lambda *_a: GLib.Variant("s", self.reach), None)
        self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                            GLib.Variant("(su)", (name, 4)), None, 0, 5000, None)

    def beam(self):
        def call(_c, _s, _p, _i, _method, params, invocation):
            self.told.append(params.unpack()[0])
            self.set(self.told[-1])
            invocation.return_value(None)
        self.own("org.projectluma.Nearby1", PATH, "<node><interface name='org.projectluma.Nearby1'><property name='Reach' "
                 "type='s' access='read'/><method name='SetReach'><arg type='s' direction='in'/></method></interface></node>",
                 call)

    def set(self, reach):
        self.reach = reach
        self.conn.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                              GLib.Variant("(sa{sv}as)", ("org.projectluma.Nearby1", {"Reach": GLib.Variant("s", reach)}, [])))

    def notifications(self):
        def call(_c, _s, _p, _i, _method, params, invocation):
            self.said.append(params.unpack()[3:5])
            invocation.return_value(GLib.Variant("(u)", (1,)))
        self.own("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                 "<node><interface name='org.freedesktop.Notifications'><method name='Notify'>"
                 "<arg type='s' direction='in'/><arg type='u' direction='in'/><arg type='s' direction='in'/>"
                 "<arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='as' direction='in'/>"
                 "<arg type='a{sv}' direction='in'/><arg type='i' direction='in'/><arg type='u' direction='out'/>"
                 "</method></interface></node>", call)


def until(test, seconds=15):
    end = time.time() + seconds
    while not test():
        assert time.time() < end, "never happened"
        spin(0.05)


@pytest.fixture
def start(tmp_path):
    """start(reach, beam): a node that had these two choices before; again() starts it once more."""
    nodes, bridges, disc = [], tmp_path / "bridges", tmp_path / "disc"
    bridges.mkdir()
    disc.mkdir()
    command = tmp_path / "luma-nearby"
    command.write_text(COMMAND)
    command.chmod(0o755)

    def one(name="alpha", hand=None, beam=None):
        home = tmp_path / name
        (home / "state").mkdir(parents=True, exist_ok=True)
        if hand:
            (home / "state/hand.json").write_text(json.dumps({"previous": "my-devices", "ask_first": True, **hand}, indent=1))
        if beam:
            (home / "xdg-state/luma-nearbyd").mkdir(parents=True, exist_ok=True)
            (home / "xdg-state/luma-nearbyd/settings.json").write_text(json.dumps(
                {"previous_reach": "contacts", "reach_reverts_at": 0, "ask_first": True, "room_mode": False, **beam}))
        nodes.append(Node(tmp_path, name, disc, bridges, {"LUMA_NEARBY_COMMAND": str(command)}))
        return nodes[-1]
    yield one
    for n in nodes:
        n.close()


def saved(node):
    return json.loads((node.dir / "state/hand.json").read_text())


def test_nobody_in_settings_before_the_update(start):
    a = start(hand={"reach": "contacts"}, beam={"reach": "nobody"})
    assert a.prop("Reach") == "nobody" and saved(a)["settled"]["files"] == "contacts"
    # It is said once, when there is somewhere to say it.
    around = Around(a.conn, "nobody")
    around.beam()
    around.notifications()
    until(lambda: around.said)
    assert around.said[0][0] == "Nobody can send you anything"
    until(lambda: "tell" not in saved(a))
    assert a.prop("BeamOpen") is False and around.told == []
    # Chosen anew, and it stays so at the next start.
    a.call("SetReach", GLib.Variant("(s)", ("contacts",)))
    until(lambda: around.told == ["contacts"])
    a.close()
    a = start(beam={"reach": "nobody"})
    assert a.prop("Reach") == "contacts"


def test_nobody_in_quick_options_before_the_update(start):
    a = start(hand={"reach": "nobody"}, beam={"reach": "contacts"})
    assert a.prop("Reach") == "nobody" and saved(a)["beam"] == "nobody"  # luma-nearbyd isn't there yet
    around = Around(a.conn)
    around.beam()
    until(lambda: around.told == ["nobody"] and "beam" not in saved(a))
    assert a.prop("BeamOpen") is False


def test_nothing_is_said_when_nothing_changes(start):
    a = start(hand={"reach": "my-devices"}, beam={"reach": "contacts"})
    around = Around(a.conn)
    around.beam()
    around.notifications()
    spin(1.5)
    assert (a.prop("Reach"), around.told, around.said) == ("my-devices", [], []) and saved(a)["settled"]


def test_beam_follows_and_everyone_stays_here(start):
    a = start()
    around = Around(a.conn)
    around.beam()
    for reach in ("nobody", "everyone", "my-devices"):
        a.call("SetReach", GLib.Variant("(s)", (reach,)))
        if reach != "everyone":
            until(lambda: around.reach == reach)
    assert around.told == ["nobody", "my-devices"]
    # Beam's own page: told to whoever says "can't be seen", and nothing here changes.
    a.call("SetReach", GLib.Variant("(s)", ("nobody",)))
    until(lambda: around.reach == "nobody" and "beam" not in saved(a))
    around.set("contacts")
    until(lambda: a.prop("BeamOpen") is True)
    assert a.prop("Reach") == "nobody"


def test_a_waiting_choice_gives_way_to_a_stricter_one_for_beam(start, tmp_path):
    a = start()
    around = Around(a.conn, "my-devices")
    around.beam()
    command = tmp_path / "luma-nearby"
    works = command.read_text()
    command.write_text("#!/bin/sh\nexit 1\n")
    a.call("SetReach", GLib.Variant("(s)", ("contacts",)))
    until(lambda: a.prop("Reach") == "contacts" and saved(a).get("beam") == "contacts")
    spin(0.5)
    around.set("nobody")
    command.write_text(works)
    spin(3)  # past the first retry
    assert (around.told, around.reach, "beam" in saved(a)) == ([], "nobody", False)


def test_what_a_sandboxed_app_may_call(monkeypatch):
    from luma_nearby_hand import daemon
    host, answers = object.__new__(daemon.Host), []
    for method in SHELL["methods"]:
        monkeypatch.setattr(host, f"m_{method}", lambda *_a: None, raising=False)
    monkeypatch.setattr(daemon.Host, "_caller_pid", staticmethod(lambda _c, _s: 7))

    class Invocation:
        def return_value(self, _v):
            answers.append("done")

        def return_dbus_error(self, name, _said):
            answers.append(name.rpartition(".")[2])

    def allowed(inside):
        monkeypatch.setattr(daemon, "sandboxed", lambda _pid: inside)
        answers.clear()
        for method in SHELL["methods"]:
            host.method_call(None, ":1.7", PATH, IFACE, method, GLib.Variant("()", ()), Invocation())
        assert set(answers) <= {"done", "PermissionDenied"}
        return {m for m, said in zip(SHELL["methods"], answers) if said == "done"}
    # What luma_appkit.bar_nearby calls, and nothing that opens this device or takes something in.
    assert allowed(True) == {"StartDiscovery", "StopDiscovery", "GetPeers", "Send", "Cancel"}
    assert allowed(False) == set(SHELL["methods"])


def test_who_is_sandboxed(tmp_path):
    from luma_nearby_hand.daemon import sandboxed
    for pid, cgroup, info in ((1, "0::/user.slice/app.slice/app-gnome-settings-1.scope", False),
                              (2, "0::/user.slice/app.slice/app-gnome-settings-1.scope", True),
                              (3, "0::/user.slice/app.slice/app-flatpak-org.example.App-1.scope", False),
                              (4, "0::/user.slice/app.slice/snap.example.app-1.scope", False)):
        (tmp_path / str(pid) / "root").mkdir(parents=True)
        (tmp_path / str(pid) / "cgroup").write_text(cgroup + "\n")
        if info:
            (tmp_path / str(pid) / "root/.flatpak-info").write_text("[Application]\n")
    assert [sandboxed(pid, tmp_path) for pid in (1, 2, 3, 4, 5)] == [False, True, True, True, True]


def test_the_command_line_reaches_the_running_service(start):
    a = start()
    env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": a.addr, "PYTHONPATH": str(ROOT), "XDG_DATA_HOME": str(a.dir / "data")}
    out = subprocess.run([sys.executable, "-m", "luma_nearby_hand.cli", "reach", "nobody"], env=env, cwd=ROOT,
                         capture_output=True, text=True, timeout=30)
    assert json.loads(out.stdout)["reach"] == "nobody" and a.prop("Reach") == "nobody", out.stderr


def test_at_nobody_there_is_no_handshake(start, tmp_path):
    from luma_nearby_hand.transport import Identity, TlsTransport
    a, disc = start(), tmp_path / "disc"
    until(lambda: list(disc.glob("*.json")))
    port = json.loads(next(disc.glob("*.json")).read_text())["port"]
    other = TlsTransport(Identity(tmp_path / "other"), 0)
    other.open(("127.0.0.1", port), None, "C").close()
    a.call("SetReach", GLib.Variant("(s)", ("nobody",)))
    with pytest.raises(OSError):  # closed before this device's certificate is shown
        other.open(("127.0.0.1", port), None, "C")
