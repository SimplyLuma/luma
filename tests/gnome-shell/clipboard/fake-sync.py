#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stand-in for luma-connect-syncd on a private bus: records what the shell shares
and offers copies "from another device" when the driver asks (TestOffer)."""
import base64
import json
import os
import sys

from gi.repository import Gio, GLib

out = sys.argv[1]
XML = """<node><interface name="org.projectluma.ConnectSync1">
<method name="GetState"><arg type="s" direction="out"/></method>
<method name="PublishClipboard"><arg type="a{say}" direction="in"/><arg type="as" direction="in"/>
  <arg type="s" direction="in"/><arg type="x" direction="in"/><arg type="s" direction="out"/></method>
<method name="CopiedHere"><arg type="x" direction="in"/></method>
<method name="GetClipboard"><arg type="s" direction="out"/></method>
<method name="TakeClipboard"><arg type="s" direction="in"/><arg type="a{say}" direction="out"/><arg type="s" direction="out"/></method>
<method name="TestOffer"><arg type="s" direction="in"/></method>
<signal name="ClipboardChanged"><arg type="s"/></signal>
<signal name="StateChanged"/>
</interface></node>"""
offers = {}


def record(kind, value):
    with open(os.path.join(out, "calls.jsonl"), "a") as handle:
        handle.write(json.dumps({"call": kind, **value}) + "\n")


def handle(connection, _sender, path, iface, method, params, invocation):
    args = params.unpack()
    if method == "GetState":
        invocation.return_value(GLib.Variant("(s)", (json.dumps({"enabled": True, "categories": {"clipboard": True}}),)))
    elif method == "PublishClipboard":
        items, mimetypes, app, copied = args
        record("publish", {"items": {m: base64.b64encode(bytes(d)).decode() for m, d in items.items()},
                           "mimetypes": mimetypes, "app": app, "copied": copied})
        invocation.return_value(GLib.Variant("(s)", (json.dumps({"result": "published"}),)))
    elif method == "CopiedHere":
        record("copied_here", {"copied": args[0]})
        invocation.return_value(None)
    elif method == "GetClipboard":
        invocation.return_value(GLib.Variant("(s)", ("null",)))
    elif method == "TakeClipboard":
        offer = offers[args[0]]
        items = {m: base64.b64decode(d) for m, d in offer["items"].items()}
        record("take", {"id": args[0]})
        invocation.return_value(GLib.Variant("(a{say}s)", (items, json.dumps({"copied": offer["copied"], "name": "Surface"}))))
    elif method == "TestOffer":
        offer = json.loads(args[0])
        offers[offer["id"]] = offer
        invocation.return_value(None)
        connection.emit_signal(None, path, iface, "ClipboardChanged", GLib.Variant("(s)", (json.dumps(
            {"id": offer["id"], "device": "surface", "name": "Surface", "copied": offer["copied"]}),)))


def acquired(connection, _name):
    node = Gio.DBusNodeInfo.new_for_xml(XML)
    connection.register_object("/org/projectluma/ConnectSync1", node.interfaces[0], handle, None, None)


Gio.bus_own_name(Gio.BusType.SESSION, "org.projectluma.ConnectSync1", Gio.BusNameOwnerFlags.NONE, None, acquired, None)
GLib.MainLoop().run()
