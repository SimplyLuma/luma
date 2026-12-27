#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stand-in for luma-nearbyd's org.projectluma.Nearby1.Hand on the session bus.

The interface as the Shell uses it, plus Mock* methods the test driver uses to
play the other device: MockOffer(json), MockProgress(id, done, total),
MockFinished(id, outcome, receipt json), MockSet(json) (properties change by
themselves), MockRelease() (the service goes away).
Every call is appended to $NEARBY_MOCK_LOG as one JSON line.
"""
import json, os, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

LOG = os.environ.get("NEARBY_MOCK_LOG", "/tmp/nearby-mock.log")
NAME, PATH, IFACE = "org.projectluma.Nearby1.Hand", "/org/projectluma/Nearby1", "org.projectluma.Nearby1.Hand"
XML = f"""<node><interface name="{IFACE}">
<property name="Version" type="u" access="read"/>
<property name="Reach" type="s" access="read"/>
<property name="ReachRevertsAt" type="x" access="read"/>
<property name="AskFirst" type="b" access="read"/>
<property name="DeviceName" type="s" access="read"/>
<property name="BeamOpen" type="b" access="read"/>
<property name="Saved" type="u" access="read"/>
<method name="SetReach"><arg type="s" direction="in"/></method>
<method name="SetAskFirst"><arg type="b" direction="in"/></method>
<method name="Cancel"><arg type="s" direction="in"/></method>
<method name="Answer"><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="MockSet"><arg type="s" direction="in"/></method>
<method name="MockOffer"><arg type="s" direction="in"/></method>
<method name="MockProgress"><arg type="s" direction="in"/><arg type="t" direction="in"/><arg type="t" direction="in"/></method>
<method name="MockFinished"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="MockRelease"/>
<signal name="PeersChanged"><arg type="aa{{sv}}"/></signal>
<signal name="OfferReceived"><arg type="a{{sv}}"/></signal>
<signal name="Progress"><arg type="s"/><arg type="t"/><arg type="t"/></signal>
<signal name="Finished"><arg type="s"/><arg type="s"/><arg type="a{{sv}}"/></signal>
</interface></node>"""

TYPES = {"total": "t", "size": "t", "count": "u"}
state = {"Version": 1, "Reach": "contacts", "ReachRevertsAt": 0, "AskFirst": True, "DeviceName": "Dell XPS 14",
         "BeamOpen": False, "Saved": 2}
SIG = {"Version": "u", "Reach": "s", "ReachRevertsAt": "x", "AskFirst": "b", "DeviceName": "s", "BeamOpen": "b", "Saved": "u"}
ask = True


def log(**entry):
    with open(LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")


def var(key, v):
    if isinstance(v, bool):
        return GLib.Variant("b", v)
    if isinstance(v, int):
        return GLib.Variant(TYPES.get(key, "x"), v)
    if isinstance(v, str):
        return GLib.Variant("s", v)
    if isinstance(v, dict):
        return GLib.Variant("a{sv}", {k: var(k, x) for k, x in v.items()})
    if isinstance(v, list) and all(isinstance(x, dict) for x in v):
        return GLib.Variant("aa{sv}", [{k: var(k, x) for k, x in d.items()} for d in v])
    return GLib.Variant("as", [str(x) for x in v])


def dict_v(d):
    return {k: var(k, v) for k, v in d.items()}


conn = None
reg = 0
owner = 0


def changed(*keys):
    conn.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                     GLib.Variant("(sa{sv}as)", (IFACE, {k: GLib.Variant(SIG[k], state[k]) for k in keys}, [])))


def emit(signal, sig, args):
    conn.emit_signal(None, PATH, IFACE, signal, GLib.Variant(sig, args))


def on_call(_c, sender, _path, _iface, method, params, inv):
    global ask
    args = params.unpack()
    log(method=method, args=list(args))
    if method == "SetReach":
        state["Reach"] = args[0]
        # Everyone for 10 minutes; the test sees it at 9:41.
        state["ReachRevertsAt"] = int(time.time()) + 581 if args[0] == "everyone" else 0
        state["AskFirst"] = ask or args[0] == "everyone"  # the service says what holds
        changed("Reach", "ReachRevertsAt", "AskFirst")
    elif method == "SetAskFirst":
        ask = args[0]
        state["AskFirst"] = ask or state["Reach"] == "everyone"
        changed("AskFirst")
    elif method == "MockSet":
        state.update(json.loads(args[0]))
        changed(*json.loads(args[0]))
    elif method == "MockOffer":
        emit("OfferReceived", "(a{sv})", (dict_v(json.loads(args[0])),))
    elif method == "MockProgress":
        emit("Progress", "(stt)", tuple(args))
    elif method == "MockFinished":
        emit("Finished", "(ssa{sv})", (args[0], args[1], dict_v(json.loads(args[2]))))
    elif method == "MockRelease":
        inv.return_value(None)
        GLib.idle_add(lambda: Gio.bus_unown_name(owner))
        return
    inv.return_value(None)


def on_get(_c, _s, _p, _i, prop):
    return GLib.Variant(SIG[prop], state[prop])


def on_bus(c, _name):
    global conn, reg
    conn = c
    node = Gio.DBusNodeInfo.new_for_xml(XML)
    reg = c.register_object(PATH, node.interfaces[0], on_call, on_get, None)


owner = Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, on_bus, None, None)
GLib.MainLoop().run()
