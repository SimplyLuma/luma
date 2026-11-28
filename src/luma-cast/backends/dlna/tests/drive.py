#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Stand-in for the luma-cast core in DLNA backend tests. Test-only; never shipped.

Owns org.projectluma.Cast1 (the backend only accepts calls from its owner),
discovers renderers through org.projectluma.Cast1.Backend.DLNA and runs one
scenario: `stream` (screen as live MPEG-TS, fed by luma_cast_backend.source)
or `media` (LoadMedia of a URL, pause, seek, volume, stop). Writes every signal
it saw to --results as JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

BUS_NAME = "org.projectluma.Cast1.Backend.DLNA"
PATH = "/org/projectluma/Cast1/Backend"
IFACE = "org.projectluma.Cast1.Backend"
SESSION_IFACE = "org.projectluma.Cast1.BackendSession"


def unpack(value):
    return value.unpack() if isinstance(value, GLib.Variant) else value


class Driver:
    def __init__(self, args):
        self.args = args
        self.loop = GLib.MainLoop()
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.events = []
        self.result = {"ok": False, "scenario": args.scenario}
        self.endpoints = {}
        self.session = None
        self.source = None
        self.source_started = 0.0
        self.states = []
        self.media_status = []
        self.stats = []
        self.ended = None

    def log(self, event, **fields):
        fields.update(event=event, t=round(time.monotonic(), 2))
        self.events.append(fields)
        print(json.dumps(fields, default=str)[:600], flush=True)

    def call(self, path, iface, method, params=None, reply=None, fd_list=None, timeout=15000):
        if fd_list is not None:
            ret, _ = self.bus.call_with_unix_fd_list_sync(BUS_NAME, path, iface, method, params,
                                                           GLib.VariantType(reply) if reply else None,
                                                           Gio.DBusCallFlags.NONE, timeout, fd_list, None)
            return ret
        return self.bus.call_sync(BUS_NAME, path, iface, method, params,
                                  GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, timeout, None)

    def on_signal(self, _conn, _sender, path, iface, name, params):
        values = params.unpack()
        if iface == IFACE and name in ("EndpointAdded", "EndpointChanged"):
            self.endpoints[values[0]] = values[1]
            self.log(name, id=values[0], info=values[1])
        elif iface == IFACE and name == "EndpointRemoved":
            self.endpoints.pop(values[0], None)
            self.log(name, id=values[0])
        elif iface == SESSION_IFACE and path == self.session:
            if name == "Connected":
                self.log("connected", receiver=values[0])
                GLib.idle_add(self.after_connected)
            elif name == "KeyframeRequested":
                self.log("keyframe-requested")
                # SIGUSR1 before the source has installed its handler would kill it;
                # it sends a keyframe every second anyway.
                if self.source and self.source.poll() is None and time.monotonic() - self.source_started > 5:
                    self.source.send_signal(10)  # SIGUSR1
            elif name == "Stats":
                self.stats.append(values[0])
            elif name == "MediaStatus":
                self.media_status.append(values[0])
                self.log("media-status", **values[0])
            elif name == "Ended":
                self.ended = {"code": values[0], "message": values[1]}
                self.log("ended", **self.ended)
                GLib.timeout_add(500, self.finish)
        elif iface == "org.freedesktop.DBus.Properties" and path == self.session:
            changed = values[1]
            if "State" in changed:
                self.states.append(changed["State"])
                self.log("state", state=changed["State"])

    def start(self):
        Gio.bus_own_name_on_connection(self.bus, "org.projectluma.Cast1", Gio.BusNameOwnerFlags.NONE, None, None)
        self.bus.signal_subscribe(BUS_NAME, None, None, None, None, Gio.DBusSignalFlags.NONE, self.on_signal)
        GLib.timeout_add(300, self.discover)
        GLib.timeout_add_seconds(self.args.timeout, self.on_timeout)

    def discover(self):
        props = self.call(PATH, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (IFACE,)),
                          "(a{sv})").unpack()[0]
        self.result["backend_properties"] = props
        self.log("backend-properties", **props)
        self.call(PATH, IFACE, "StartDiscovery", GLib.Variant("(a{sv})", ({"active": GLib.Variant("b", True)},)))
        GLib.timeout_add(self.args.discover_ms, self.pick)
        return False

    def pick(self):
        endpoints = self.call(PATH, IFACE, "GetEndpoints", None, "(a{sa{sv}})").unpack()[0]
        self.endpoints.update(endpoints)
        self.result["endpoints"] = self.endpoints
        chosen = next((k for k, v in self.endpoints.items() if self.args.name in v.get("name", "")), None)
        if chosen is None:
            self.result["error"] = f"no renderer named {self.args.name!r}"
            self.finish()
            return False
        if self.args.scenario == "list":
            self.result["ok"] = True
            self.finish()
            return False
        opts = {"purpose": GLib.Variant("s", "media" if self.args.scenario == "media" else "stream"),
                "session-id": GLib.Variant("s", "dlna-test"),
                "sender-name": GLib.Variant("s", "Luma test"),
                "want-audio": GLib.Variant("b", self.args.audio)}
        self.bus.signal_subscribe(BUS_NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, None,
                                  Gio.DBusSignalFlags.NONE, self.on_signal)
        self.session = self.call(PATH, IFACE, "Connect", GLib.Variant("(sa{sv})", (chosen, opts)), "(o)").unpack()[0]
        self.log("session", path=self.session, endpoint=chosen)
        return False

    def after_connected(self):
        if self.args.scenario == "stream":
            self.start_stream()
        else:
            self.load_media()
        return False

    def start_stream(self):
        w, h = (int(x) for x in self.args.size.split("x"))
        video = {"codec": GLib.Variant("s", "h264"), "profile": GLib.Variant("s", "constrained-baseline"),
                 "width": GLib.Variant("u", w), "height": GLib.Variant("u", h),
                 "framerate-num": GLib.Variant("u", 30), "framerate-den": GLib.Variant("u", 1),
                 "bitrate": GLib.Variant("u", 4_000_000)}
        core_end, backend_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        fd_list = Gio.UnixFDList.new()
        index = fd_list.append(backend_end.fileno())
        backend_end.close()
        stream = {"transport": GLib.Variant("s", "fd"), "fd": GLib.Variant("h", index),
                  "video": GLib.Variant("a{sv}", video), "latency-target-ms": GLib.Variant("u", 150)}
        cmd = [sys.executable, "-m", "luma_cast_backend.source", "--codec", "h264", "--size", self.args.size,
               "--fps", "30", "--bitrate", "4000000", "--keyframe-interval", "1", "--fd", str(core_end.fileno())]
        self.source = subprocess.Popen(cmd, pass_fds=(core_end.fileno(),))
        self.source_started = time.monotonic()
        core_end.close()
        self.call(self.session, SESSION_IFACE, "StartStream", GLib.Variant("(a{sv})", (stream,)),
                  fd_list=fd_list)
        self.log("start-stream-ok")
        GLib.timeout_add_seconds(self.args.duration, self.stop)

    def load_media(self):
        media = {"uri": GLib.Variant("s", self.args.media_uri), "mime-type": GLib.Variant("s", self.args.media_mime),
                 "title": GLib.Variant("s", "Luma media test"), "autoplay": GLib.Variant("b", True)}
        self.call(self.session, SESSION_IFACE, "LoadMedia", GLib.Variant("(a{sv})", (media,)))
        self.log("load-media-ok")
        steps = [(4, "pause", {}), (6, "play", {}), (8, "volume", {"level": GLib.Variant("d", 0.35)}),
                 (9, "seek", {"position": GLib.Variant("x", 2_000_000)})]
        for delay, action, arguments in steps:
            GLib.timeout_add_seconds(delay, self.control, action, arguments)
        GLib.timeout_add_seconds(self.args.duration, self.stop)

    def control(self, action, arguments):
        if self.ended:
            return False
        self.call(self.session, SESSION_IFACE, "MediaControl", GLib.Variant("(sa{sv})", (action, arguments)))
        self.log("media-control", action=action)
        return False

    def stop(self):
        if self.ended:
            return False
        started = time.monotonic()
        self.call(self.session, SESSION_IFACE, "Stop")
        self.result["stop_reply_ms"] = round((time.monotonic() - started) * 1000, 1)
        return False

    def on_timeout(self):
        self.result["error"] = "timed out"
        self.finish()
        return False

    def finish(self):
        if self.source and self.source.poll() is None:
            self.source.terminate()
            try:
                self.source.wait(5)
            except subprocess.TimeoutExpired:
                self.source.kill()
        peak = max((int(s.get("sent-bitrate", 0)) for s in self.stats), default=0)
        self.result.update(events=self.events, states=self.states, stats=self.stats[-3:],
                           stats_samples=len(self.stats), peak_sent_bitrate=peak,
                           media_status=self.media_status, ended=self.ended)
        if self.args.scenario != "list":
            expected = self.args.expect_ended
            self.result["ok"] = bool(self.ended) and self.ended["code"] == expected and "error" not in self.result
            if self.args.scenario == "stream":
                # The renderer must have fetched the stream and real MPEG-TS must have flowed.
                self.result["ok"] = self.result["ok"] and "streaming" in self.states and peak > 100_000
            if self.args.scenario == "media":
                self.result["ok"] = self.result["ok"] and any(s.get("state") == "playing" for s in self.media_status)
        self.loop.quit()
        return False

    def run(self):
        self.start()
        self.loop.run()
        with open(self.args.results, "w") as f:
            json.dump(self.result, f, indent=2, default=str)
        return 0 if self.result["ok"] else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("scenario", choices=["list", "stream", "media"])
    p.add_argument("--name", default="", help="pick the first renderer whose name contains this")
    p.add_argument("--size", default="1280x720")
    p.add_argument("--audio", action="store_true")
    p.add_argument("--duration", type=int, default=15)
    p.add_argument("--discover-ms", type=int, default=4000)
    p.add_argument("--media-uri", default="")
    p.add_argument("--media-mime", default="video/mp4")
    p.add_argument("--expect-ended", default="")
    p.add_argument("--timeout", type=int, default=90)
    p.add_argument("--results", required=True)
    return Driver(p.parse_args()).run()


if __name__ == "__main__":
    sys.exit(main())
