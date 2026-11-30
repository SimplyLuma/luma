# SPDX-License-Identifier: MPL-2.0
"""luma_cast_backend.coreroute: Beam routes over a fake luma-cast core on a private bus."""
import os
import shutil
import subprocess

import pytest

from luma_cast_backend import coreroute

DEVICE = {
    "id": "d1", "name": "Meeting Room", "kind": "tv", "manufacturer": "Contoso",
    "routes": [
        {"protocol": "googlecast", "backend": "googlecast", "endpoint": "g1", "modes": ["mirror", "media"]},
        {"protocol": "ms-mice", "backend": "miracast", "endpoint": "mice-1", "modes": ["mirror", "extend", "window"],
         "identifiers": ["mac:aa:bb:cc:dd:ee:01", "ip:192.0.2.7"], "latency": "low", "ready": True,
         "video_codecs": ["h264"], "probed": "advertised"},
        {"protocol": "miracast", "backend": "miracast", "endpoint": "p2p-1", "modes": ["mirror", "extend"],
         "identifiers": ["mac:aa:bb:cc:dd:ee:02"]},
    ],
}


def test_endpoint_info_and_probe_answer_from_a_core_route():
    route = DEVICE["routes"][1]
    info = coreroute.endpoint_info(DEVICE, route)
    assert info == {"name": "Meeting Room", "kind": "tv", "manufacturer": "Contoso",
                    "identifiers": ["mac:aa:bb:cc:dd:ee:01", "ip:192.0.2.7"],
                    "sources": ["screen", "extend", "app"]}
    answer = coreroute.probe_answer(route)
    assert "protocol" not in answer and "backend" not in answer and "endpoint" not in answer
    assert answer["modes"] == ["mirror", "extend", "window"] and answer["video_codecs"] == ["h264"]


CORE_XML = """<node>
  <interface name="org.projectluma.Cast1">
    <property name="WifiDirectAvailable" type="b" access="read"/>
    <method name="StartDiscovery"/>
    <method name="StopDiscovery"/>
    <method name="GetDevices"><arg name="devices" type="aa{sv}" direction="out"/></method>
    <method name="Connect">
      <arg name="device_id" type="s" direction="in"/>
      <arg name="options" type="a{sv}" direction="in"/>
      <arg name="session" type="o" direction="out"/>
    </method>
    <signal name="DevicesChanged">
      <arg name="changed" type="aa{sv}"/>
      <arg name="removed" type="as"/>
    </signal>
  </interface>
  <interface name="org.projectluma.Cast1.Session">
    <property name="State" type="s" access="read"/>
    <property name="ErrorCode" type="s" access="read"/>
    <property name="ErrorMessage" type="s" access="read"/>
    <method name="Stop"/>
  </interface>
</node>"""
SESSION = "/org/projectluma/Cast1/Session/1"


@pytest.mark.skipif(not shutil.which("dbus-daemon"), reason="needs dbus-daemon")
def test_routes_over_the_core():
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    from luma_cast_backend import route

    daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                              stdout=subprocess.PIPE, text=True)
    address = daemon.stdout.readline().strip()
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = address
    ctx = GLib.MainContext.default()

    def bus():
        return Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)

    def pump(until, rounds=1000):
        for _ in range(rounds):
            if until():
                return True
            ctx.iteration(False) or GLib.usleep(2000)
        return until()

    # -- the fake core ----------------------------------------------------------------------
    core_bus = bus()
    node = Gio.DBusNodeInfo.new_for_xml(CORE_XML)
    core = {"calls": [], "connect": None, "state": "connecting", "devices": [DEVICE]}

    def core_call(conn, sender, path, iface, method, params, invocation):
        core["calls"].append(method)
        if method == "GetDevices":
            invocation.return_value(GLib.Variant("(aa{sv})", ([variant_device(d) for d in core["devices"]],)))
        elif method == "Connect":
            core["connect"] = params.unpack()
            invocation.return_value(GLib.Variant("(o)", (SESSION,)))
        elif method == "Stop":
            set_state("ended")
            invocation.return_value(None)
        else:
            invocation.return_value(None)

    def core_property(conn, sender, path, iface, name):
        return {"WifiDirectAvailable": GLib.Variant("b", False), "State": GLib.Variant("s", core["state"]),
                "ErrorCode": GLib.Variant("s", ""), "ErrorMessage": GLib.Variant("s", "")}.get(name)

    def set_state(state):
        core["state"] = state
        core_bus.emit_signal(None, SESSION, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                             GLib.Variant("(sa{sv}as)", ("org.projectluma.Cast1.Session",
                                                         {"State": GLib.Variant("s", state)}, [])))

    core_bus.register_object(route.CAST_PATH, node.lookup_interface(route.CAST_IFACE), core_call, core_property, None)
    core_bus.register_object(SESSION, node.lookup_interface(route.CAST_SESSION_IFACE), core_call, core_property, None)
    core_bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                       GLib.Variant("(su)", (route.CAST_BUS_NAME, 4)), None, Gio.DBusCallFlags.NONE, -1, None)

    try:
        loop = GLib.MainLoop()
        mice = coreroute.CoreRoute(loop, "miracast", "ms-mice", allow_any_caller=True, idle_exit=False)
        mice.attach(bus())
        p2p = coreroute.CoreRoute(loop, "miracast", "miracast", allow_any_caller=True, idle_exit=False)
        p2p.attach(bus())

        client = bus()
        signals = []
        client.signal_subscribe(None, route.ROUTE_IFACE, None, route.ROUTE_PATH, None, Gio.DBusSignalFlags.NONE,
                                lambda *a: signals.append((a[4], a[5].unpack())))

        def call(name, method, params=None, reply_type=None, iface=route.ROUTE_IFACE):
            result = {}
            client.call(f"org.projectluma.Beam1.Route.{name}", route.ROUTE_PATH, iface, method, params,
                        GLib.VariantType(reply_type) if reply_type else None, Gio.DBusCallFlags.NONE, 5000, None,
                        lambda c, r: result.setdefault("v", _finish(c, r)))
            pump(lambda: "v" in result)
            if isinstance(result["v"], GLib.Error):
                raise result["v"]
            return result["v"].unpack() if result["v"] is not None else None

        def get(name, prop):  # the routes run on this thread's main context: no sync calls
            return call(name, "Get", GLib.Variant("(ss)", (route.ROUTE_IFACE, prop)), "(v)",
                        "org.freedesktop.DBus.Properties")[0]

        assert pump(lambda: "mice-1" in mice.endpoints and not p2p.available)
        # One screen per route: ms-mice and Wi-Fi Direct endpoints of the same device stay apart.
        (screens,) = call("ms-mice", "GetScreens", None, "(aa{sv})")
        assert [s["endpoint_id"] for s in screens] == ["mice-1"]
        assert screens[0]["name"] == "Meeting Room" and "mac:aa:bb:cc:dd:ee:01" in screens[0]["identifiers"]
        assert screens[0]["modes_hint"] == ["mirror", "extend", "window"]
        # Wi-Fi Direct follows the core's WifiDirectAvailable.
        assert get("miracast", "Available") is False
        assert get("miracast", "UnavailableReason") == "no Wi-Fi Direct device"
        assert call("miracast", "GetScreens", None, "(aa{sv})") == ([],)

        (caps,) = call("ms-mice", "Probe", GLib.Variant("(sa{sv})", ("mice-1", {})), "(a{sv})")
        assert caps["modes"] == ["mirror", "extend", "window"] and caps["latency"] == "low"
        assert caps["video_codecs"] == ["h264"]

        call("ms-mice", "StartDiscovery", GLib.Variant("(a{sv})", ({},)))
        assert pump(lambda: core["calls"].count("StartDiscovery") == 1)
        call("ms-mice", "StopDiscovery")
        assert pump(lambda: core["calls"].count("StopDiscovery") == 1)

        with pytest.raises(GLib.Error) as error:
            call("ms-mice", "Start", GLib.Variant("(ssa{sv})", ("mice-1", "media", {
                "uri": GLib.Variant("s", "http://192.0.2.1/v.mp4")})), "(s)")
        assert "NotSupported" in error.value.message or "NotSupported" in str(error.value)

        # Casts are core Connect calls naming the backend's endpoint.
        (cast_id,) = call("ms-mice", "Start", GLib.Variant("(ssa{sv})", ("mice-1", "mirror", {})), "(s)")
        assert pump(lambda: core["connect"] is not None)
        device_id, options = core["connect"]
        assert device_id == "" and options["endpoint"] == "miracast/mice-1" and options["source"] == "screen"
        set_state("streaming")
        assert pump(lambda: any(s == "CastChanged" and a[0] == cast_id and a[1] == "active" for s, a in signals))
        call("ms-mice", "Stop", GLib.Variant("(ss)", (cast_id, "stopped")))
        assert pump(lambda: any(s == "CastChanged" and a[0] == cast_id and a[1] == "ended" for s, a in signals))

        # A device the core drops leaves the route's screens.
        call("ms-mice", "StartDiscovery", GLib.Variant("(a{sv})", ({},)))
        core_bus.emit_signal(None, route.CAST_PATH, route.CAST_IFACE, "DevicesChanged",
                             GLib.Variant("(aa{sv}as)", ([], ["d1"])))
        assert pump(lambda: any(s == "ScreensChanged" and "mice-1" in a[1] for s, a in signals))
        assert mice.endpoints == {}
    finally:
        daemon.terminate()
        daemon.wait()


def _finish(conn, result):
    from gi.repository import GLib
    try:
        return conn.call_finish(result)
    except GLib.Error as e:
        return e


def variant_device(device):
    from gi.repository import GLib
    types = {"protocol": "s", "backend": "s", "endpoint": "s", "modes": "as", "identifiers": "as", "latency": "s",
             "ready": "b", "video_codecs": "as", "probed": "s"}
    routes = [{k: GLib.Variant(types[k], v) for k, v in r.items()} for r in device["routes"]]
    result = {k: GLib.Variant("s", v) for k, v in device.items() if k != "routes"}
    result["routes"] = GLib.Variant("aa{sv}", routes)
    return result
