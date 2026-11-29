# SPDX-License-Identifier: MPL-2.0
"""luma_cast_backend.route: a backend served as org.projectluma.Beam1.Route on a private bus."""
import os
import shutil

import pytest

from luma_cast_backend import routecaps

HERE = os.path.dirname(os.path.abspath(__file__))
XML_CANDIDATES = [os.environ.get("LUMA_CAST_BACKEND_XML", ""),
                  os.path.join(HERE, "org.projectluma.Cast1.Backend.xml"),
                  os.path.join(HERE, "..", "..", "..", "data", "dbus", "org.projectluma.Cast1.Backend.xml"),
                  "/usr/share/dbus-1/interfaces/org.projectluma.Cast1.Backend.xml"]


def test_identifiers_are_typed_and_lower_case():
    assert routecaps.identifiers(uuid="uuid:ABC", macs=["A0-6A-44-00-00-01", "nope"], p2p_macs=["563AD6000001"],
                                 serial="X1", manufacturer="Roku", airplay_id="AA:BB:CC:DD:EE:FF",
                                 hostname="tv.local.", addresses=["10.0.0.5"]) == [
        "uuid:abc", "mac:a0:6a:44:00:00:01", "p2p-mac:56:3a:d6:00:00:01", "airplay-id:aa:bb:cc:dd:ee:ff",
        "serial:roku/x1", "hostname:tv.local", "ip:10.0.0.5"]


def test_screen_entry_from_endpoint_info():
    entry = routecaps.screen_entry("e1", {"name": "Lobby", "kind": "unknown", "unique-id": "u1",
                                          "addresses": ["10.0.0.9"], "sources": ["screen", "app", "media"],
                                          "identifiers": ["serial:roku/1"]})
    assert entry["kind"] == "other"
    assert entry["identifiers"] == ["serial:roku/1", "uuid:u1", "ip:10.0.0.9"]
    assert entry["modes_hint"] == ["mirror", "window", "media"]


def test_clean_drops_unknown_values():
    caps = routecaps.clean({"modes": ["media", "teleport", "mirror"], "pairing": "magic", "latency": "slow",
                            "reason": "bad-answer", "secret": 1})
    assert caps == {"modes": ["mirror", "media"], "pairing": "none", "latency": "normal", "reason": "unsupported"}


def _xml():
    return next((p for p in XML_CANDIDATES if p and os.path.exists(p)), None)


@pytest.mark.skipif(not shutil.which("dbus-daemon") or not _xml(), reason="needs dbus-daemon and the Cast1 XML")
def test_backend_serves_the_beam_route():
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    from luma_cast_backend import route, service

    service.INTERFACE_XML_PATHS = (os.path.abspath(_xml()),)
    import subprocess
    # A private bus of our own: Gio.TestDBus.down() waits 30 s for the session bus singleton.
    daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                              stdout=subprocess.PIPE, text=True)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = daemon.stdout.readline().strip()
    loop = GLib.MainLoop()
    loaded = []

    class Session(service.BackendSession):
        def on_connect(self):
            self.connected({})

        def on_load_media(self, media):
            loaded.append(media["uri"])

    class Fake(service.Backend):
        name = "fake"
        bus_name = "org.projectluma.Cast1.Backend.Fake"
        protocols = ("fake",)
        session_class = Session

        def on_probe(self, endpoint_id, options, reply):
            reply({"modes": ["media"], "latency": "high", "identifiers": ["mac:aa:bb:cc:dd:ee:ff"]})

    try:
        backend = Fake(loop, allow_any_caller=True, idle_exit=False)
        backend.set_endpoint("e1", {"name": "Lobby TV", "unique-id": "u1", "sources": ["media"]})
        backend.run()
        client = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        signals = []
        client.signal_subscribe(None, route.ROUTE_IFACE, None, route.ROUTE_PATH, None, Gio.DBusSignalFlags.NONE,
                                lambda *a: signals.append((a[4], a[5].unpack())))

        def call(method, params, reply_type):
            ctx = GLib.MainContext.default()
            for _ in range(200):  # wait for the route's bus name
                if client.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                    "NameHasOwner", GLib.Variant("(s)", ("org.projectluma.Beam1.Route.fake",)),
                                    None, Gio.DBusCallFlags.NONE, -1, None).unpack()[0]:
                    break
                ctx.iteration(True)
            result = {}
            client.call("org.projectluma.Beam1.Route.fake", route.ROUTE_PATH, route.ROUTE_IFACE, method, params,
                        GLib.VariantType(reply_type) if reply_type else None, Gio.DBusCallFlags.NONE, 5000, None,
                        lambda c, r: result.setdefault("v", c.call_finish(r)))
            while "v" not in result:
                ctx.iteration(True)
            return result["v"].unpack()

        def pump(until):
            ctx = GLib.MainContext.default()
            for _ in range(500):
                if until():
                    return
                ctx.iteration(False) or GLib.usleep(2000)

        (screens,) = call("GetScreens", None, "(aa{sv})")
        assert screens[0]["endpoint_id"] == "e1" and "uuid:u1" in screens[0]["identifiers"]
        (caps,) = call("Probe", GLib.Variant("(sa{sv})", ("e1", {})), "(a{sv})")
        assert caps["modes"] == ["media"] and caps["ready"] is True and caps["latency"] == "high"
        call("StartDiscovery", GLib.Variant("(a{sv})", ({},)), None)
        pump(lambda: any(s == "ScreensChanged" and any("mac:aa:bb:cc:dd:ee:ff" in e["identifiers"]
                                                       for e in a[0]) for s, a in signals))
        assert any(s == "ScreensChanged" and any("mac:aa:bb:cc:dd:ee:ff" in e["identifiers"] for e in a[0])
                   for s, a in signals), "a probe-learned identifier is reported for merging"
        (cast_id,) = call("Start", GLib.Variant("(ssa{sv})", ("e1", "media", {
            "uri": GLib.Variant("s", "http://192.0.2.1/v.mp4")})), "(s)")
        pump(lambda: any(s == "CastChanged" and a[1] == "active" for s, a in signals))
        assert loaded == ["http://192.0.2.1/v.mp4"]
        call("Stop", GLib.Variant("(ss)", (cast_id, "stopped")), None)
        pump(lambda: any(s == "CastChanged" and a[1] == "ended" for s, a in signals))
        assert [a[1] for s, a in signals if s == "CastChanged"] == ["starting", "active", "ended"]
    finally:
        daemon.terminate()
        daemon.wait()
