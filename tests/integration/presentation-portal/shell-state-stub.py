#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""org.project_luma.ShellState1 as the Shell leaves it, for the probe: the
three context properties, plus bars.json the way presentation.js writes it.
Set(s) switches the presentation; argv[1] is the starting one."""
import json
import os
import sys
from pathlib import Path

from gi.repository import Gio, GLib

XML = """<node><interface name='org.project_luma.ShellState1'>
<property name='Presentation' type='s' access='read'/>
<property name='Posture' type='s' access='read'/>
<property name='InputCapabilities' type='a{sb}' access='read'/>
<method name='Set'><arg type='s' direction='in'/></method>
</interface></node>"""
PATH = "/org/project_luma/ShellState1"
state = {"mode": sys.argv[1] if len(sys.argv) > 1 else "tablet"}
bars = Path(os.environ["XDG_RUNTIME_DIR"]) / "luma-shell" / "bars.json"


def props():
    mode = state["mode"]
    return {"Presentation": GLib.Variant("s", mode), "Posture": GLib.Variant("s", mode),
            "InputCapabilities": GLib.Variant("a{sb}", {"touchscreen": mode != "desktop"})}


def write_bars():
    top, bottom = (0, 0) if state["mode"] == "desktop" else (44, 28)
    bars.parent.mkdir(parents=True, exist_ok=True)
    tmp = bars.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema": 1, "mode": state["mode"], "top": top, "bottom": bottom}) + "\n")
    tmp.rename(bars)


def call(connection, _sender, _path, _iface, method, params, invocation):
    state["mode"] = params.unpack()[0]
    write_bars()
    connection.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                           GLib.Variant("(sa{sv}as)", ("org.project_luma.ShellState1", props(), [])))
    invocation.return_value(None)


def get(_c, _s, _p, _i, name):
    return props().get(name)


bus = Gio.bus_get_sync(Gio.BusType.SESSION)
bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, get, None)
write_bars()
Gio.bus_own_name_on_connection(bus, "org.project_luma.ShellState1", 0, None, None)
GLib.MainLoop().run()
