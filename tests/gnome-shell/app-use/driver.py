# SPDX-License-Identifier: Apache-2.0
"""Sync's side: the service's own Source and UseLog on the session bus. org.test.AppUse: Dump -> what is recorded,
Contact -> an answer of the server now, Closed(app) -> the service's watcher saw the app close."""
import json
import logging
import os
import sys
import time
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, os.environ["SOURCE"] + "/src/luma-connect-sync")
from luma_connect_sync.appuse import UseLog, awake  # noqa: E402
from luma_connect_sync.appuse_source import Source  # noqa: E402

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
out = Path(os.environ["PRESENTATION_OUT"])


class Local:
    """engine.LocalState's get and put, in a file: what is recorded outlives the service."""
    file = out / "local.json"

    def __init__(self):
        self.values = json.loads(self.file.read_text()) if self.file.exists() else {}

    def get(self, key):
        return self.values.get(key)

    def put(self, key, value):
        self.values[key] = json.loads(json.dumps(value))
        self.file.write_text(json.dumps(self.values))


class Log(UseLog):
    def seen(self, app, *, front, input, at=None):
        counted = super().seen(app, front=front, input=input, at=at)
        print(f"{awake()} {app} front={front} input={input} at={at.up if at else None} -> {counted}", flush=True)
        return counted


class Told(Source):
    asked = 0

    def ask(self):
        self.asked += 1
        super().ask()


uses = Log(Local(), "this device")
source = Told(lambda: uses, controller=(out / "pad").exists)
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
XML = """<node><interface name="org.test.AppUse"><method name="Dump"><arg type="s" direction="out"/></method>
<method name="Contact"/><method name="Quit"/><method name="Closed"><arg type="s" direction="in"/></method></interface></node>"""


def call(_c, _s, _p, _i, method, args, invocation):
    if method == "Dump":
        last = {app: uses.last(app) for app in uses._uses}
        answer = {"uses": uses._uses, "last": {app: use and use.record() for app, use in last.items()}, "tells": source.tells,
                  "asked": source.asked, "up": awake(), "now": int(time.time() * 1000)}
        return invocation.return_value(GLib.Variant("(s)", (json.dumps(answer),)))
    if method == "Contact":
        uses.server_time(int(time.time()) * 1000, 20)
    if method == "Closed":
        source.closed(args[0])
    invocation.return_value(None)
    if method == "Quit":
        GLib.timeout_add(50, loop.quit)


bus.register_object("/org/test/AppUse", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, None, None)
Gio.bus_own_name_on_connection(bus, "org.test.AppUse", Gio.BusNameOwnerFlags.NONE, None, None)
uses.server_time(int(time.time()) * 1000, 20)
source.start(bus)
loop = GLib.MainLoop()
loop.run()
