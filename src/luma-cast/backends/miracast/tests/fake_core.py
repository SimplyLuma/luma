#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Stand-in for the luma-cast core in backend tests. Test-only; never shipped.

Owns org.projectluma.Cast1 on the session bus (the backend accepts calls only
from that name's owner), drives org.projectluma.Cast1.Backend.Miracast through
discovery, Connect, StartStream (fd transport fed by
luma_cast_backend.source, or the pipewire transport) and Stop, honours
KeyframeRequested by sending SIGUSR1 to the source, and writes every signal
it saw to --results as JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

BUS_NAME = "org.projectluma.Cast1.Backend.Miracast"
PATH = "/org/projectluma/Cast1/Backend"
IFACE = "org.projectluma.Cast1.Backend"
SESSION_IFACE = "org.projectluma.Cast1.BackendSession"


def now_ms() -> float:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) / 1e6


class Core:
    def __init__(self, args):
        self.args = args
        self.loop = GLib.MainLoop()
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.events = []
        self.session_path = None
        self.source = None
        self.result = {"ok": False}
        self.keyframe_requests = 0
        self.stats = []
        self.ended = None
        self.connected = None
        self.stop_called_at = None
        self.timeout_id = None
        self.prompts = []

    def log(self, event, **fields):
        fields["event"] = event
        fields["t"] = round(now_ms(), 1)
        self.events.append(fields)
        print(json.dumps(fields, default=str), flush=True)

    def call(self, path, iface, method, params, reply_type=None, fd_list=None, timeout=10000):
        if fd_list is not None:
            ret, _ = self.bus.call_with_unix_fd_list_sync(
                BUS_NAME, path, iface, method, params, GLib.VariantType(reply_type) if reply_type else None,
                Gio.DBusCallFlags.NONE, timeout, fd_list, None)
            return ret
        return self.bus.call_sync(BUS_NAME, path, iface, method, params,
                                  GLib.VariantType(reply_type) if reply_type else None,
                                  Gio.DBusCallFlags.NONE, timeout, None)

    def own_core_name(self):
        ret = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                 "RequestName", GLib.Variant("(su)", ("org.projectluma.Cast1", 4)),
                                 GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
        self.log("core-name", reply=ret.unpack()[0])

    def on_signal(self, conn, sender, path, iface, name, params):
        v = params.unpack()
        if iface == IFACE:
            if name == "EndpointAdded":
                self.log("endpoint-added", id=v[0], info=v[1])
                if v[0] == self.args.endpoint and not self.session_path and not self.args.list_only:
                    GLib.idle_add(self.connect)
            elif name == "EndpointChanged":
                self.log("endpoint-changed", id=v[0], info=v[1])
            elif name == "EndpointRemoved":
                self.log("endpoint-removed", id=v[0])
        elif iface == SESSION_IFACE and path == self.session_path:
            if name == "Connected":
                self.connected = v[0]
                self.log("connected", receiver=v[0])
                GLib.idle_add(self.start_stream)
            elif name == "KeyframeRequested":
                self.keyframe_requests += 1
                self.log("keyframe-requested", count=self.keyframe_requests)
                if self.source and self.source.poll() is None:
                    os.kill(self.source.pid, signal.SIGUSR1)
            elif name == "Stats":
                self.stats.append(v[0])
            elif name == "AuthRequested":
                self.prompts.append({"id": v[0], "kind": v[1], "details": v[2]})
                self.log("auth-requested", prompt=v[0], kind=v[1], details=v[2])
                if v[1] == "enter" and self.args.pin:
                    self.call(self.session_path, SESSION_IFACE, "SubmitAuth",
                              GLib.Variant("(sa{sv})", (v[0], {"code": GLib.Variant("s", self.args.pin)})))
            elif name == "AuthCancelled":
                self.log("auth-cancelled", prompt=v[0], reason=v[1])
            elif name == "Ended":
                self.ended = {"code": v[0], "message": v[1], "t": now_ms()}
                if self.stop_called_at:
                    self.ended["after_stop_ms"] = round(now_ms() - self.stop_called_at, 1)
                self.log("ended", code=v[0], message=v[1])
                GLib.timeout_add(300, self.finish)
        elif name == "PropertiesChanged" and path == self.session_path:
            changed = v[1]
            if "State" in changed:
                self.log("state", state=changed["State"])

    def start(self):
        self.own_core_name()
        self.bus.signal_subscribe(BUS_NAME, None, None, None, None, Gio.DBusSignalFlags.NONE, self.on_signal)
        props = self.call(PATH, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (IFACE,)),
                          "(a{sv})").unpack()[0]
        self.result["backend_properties"] = props
        self.log("backend-properties", **props)
        opts = {"active": GLib.Variant("b", True), "wifi-direct": GLib.Variant("b", not self.args.no_wifi_direct)}
        self.call(PATH, IFACE, "StartDiscovery", GLib.Variant("(a{sv})", (opts,)))
        endpoints = self.call(PATH, IFACE, "GetEndpoints", None, "(a{sa{sv}})").unpack()[0]
        self.log("get-endpoints", endpoints=endpoints)
        if self.args.endpoint in endpoints and not self.args.list_only:
            GLib.idle_add(self.connect)
        self.timeout_id = GLib.timeout_add_seconds(self.args.timeout, self.on_timeout)

    def on_timeout(self):
        self.result["error"] = "test timed out"
        self.log("timeout")
        self.finish()
        return False

    def connect(self):
        if self.session_path:
            return False
        opts = {
            "purpose": GLib.Variant("s", "stream"),
            "session-id": GLib.Variant("s", "test-session"),
            "sender-name": GLib.Variant("s", self.args.sender_name),
            "want-audio": GLib.Variant("b", False),
        }
        if self.args.wps_method:
            opts["wps-method"] = GLib.Variant("s", self.args.wps_method)
        try:
            ret = self.call(PATH, IFACE, "Connect", GLib.Variant("(sa{sv})", (self.args.endpoint, opts)), "(o)")
        except GLib.Error as e:
            self.result["connect_error"] = e.message
            self.log("connect-error", message=e.message)
            GLib.timeout_add(100, self.finish)
            return False
        self.session_path = ret.unpack()[0]
        self.log("session", path=self.session_path)
        return False

    def start_stream(self):
        w, h = (int(x) for x in self.args.size.split("x"))
        video = {
            "codec": GLib.Variant("s", "h264" if self.args.transport == "fd" else "raw"),
            "profile": GLib.Variant("s", "constrained-baseline"),
            "width": GLib.Variant("u", w),
            "height": GLib.Variant("u", h),
            "framerate-num": GLib.Variant("u", self.args.fps),
            "framerate-den": GLib.Variant("u", 1),
            "bitrate": GLib.Variant("u", self.args.bitrate),
        }
        fd_list = Gio.UnixFDList.new()
        stream = {"transport": GLib.Variant("s", self.args.transport), "video": GLib.Variant("a{sv}", video),
                  "latency-target-ms": GLib.Variant("u", 150)}
        if self.args.transport == "fd":
            core_end, backend_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            idx = fd_list.append(backend_end.fileno())
            backend_end.close()
            stream["fd"] = GLib.Variant("h", idx)
            env = dict(os.environ)
            cmd = [sys.executable, "-m", "luma_cast_backend.source", "--codec", "h264", "--size", self.args.size,
                   "--fps", str(self.args.fps), "--bitrate", str(self.args.bitrate),
                   "--keyframe-interval", str(self.args.keyframe_interval), "--fd", str(core_end.fileno())]
            self.source = subprocess.Popen(cmd, pass_fds=(core_end.fileno(),), env=env)
            core_end.close()
            self.log("source-started", pid=self.source.pid, cmd=" ".join(cmd))
        else:
            pw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            pw.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], "pipewire-0"))
            idx = fd_list.append(pw.fileno())
            pw.close()
            stream["pipewire-fd"] = GLib.Variant("h", idx)
            stream["pipewire-video-node"] = GLib.Variant("u", self.args.pipewire_node)
        try:
            self.call(self.session_path, SESSION_IFACE, "StartStream", GLib.Variant("(a{sv})", (stream,)),
                      fd_list=fd_list)
            self.log("start-stream-ok")
        except GLib.Error as e:
            self.result["start_stream_error"] = e.message
            self.log("start-stream-error", message=e.message)
        if self.args.duration > 0:
            GLib.timeout_add(int(self.args.duration * 1000), self.stop)
        return False

    def stop(self):
        if self.ended:
            return False
        self.stop_called_at = now_ms()
        self.call(self.session_path, SESSION_IFACE, "Stop", None)
        self.result["stop_reply_ms"] = round(now_ms() - self.stop_called_at, 1)
        self.log("stop-returned", ms=self.result["stop_reply_ms"])
        return False

    def finish(self):
        if self.source and self.source.poll() is None:
            self.source.terminate()
            try:
                self.source.wait(5)
            except subprocess.TimeoutExpired:
                self.source.kill()
        self.result["events"] = self.events
        self.result["keyframe_requests"] = self.keyframe_requests
        self.result["stats_samples"] = len(self.stats)
        self.result["stats_last"] = self.stats[-1] if self.stats else None
        self.result["ended"] = self.ended
        self.result["receiver"] = self.connected
        self.result["prompts"] = self.prompts
        if self.args.list_only:
            self.result["ok"] = True
        else:
            expected = self.args.expect_ended
            self.result["ok"] = bool(self.ended) and (expected is None or self.ended["code"] == expected) \
                and "error" not in self.result
        self.loop.quit()
        return False

    def run(self):
        self.start()
        if self.args.list_only:
            GLib.timeout_add_seconds(self.args.duration or 5, self.finish)
        self.loop.run()
        with open(self.args.results, "w") as f:
            json.dump(self.result, f, indent=2, default=str)
        return 0 if self.result["ok"] else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--endpoint", default="")
    p.add_argument("--list-only", action="store_true")
    p.add_argument("--transport", choices=["fd", "pipewire"], default="fd")
    p.add_argument("--pipewire-node", type=int, default=0)
    p.add_argument("--size", default="1280x720")
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--bitrate", type=int, default=4_000_000)
    p.add_argument("--keyframe-interval", type=float, default=2.0)
    p.add_argument("--duration", type=float, default=20.0, help="seconds after StartStream before Stop (0: never)")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--sender-name", default="Luma test source")
    p.add_argument("--wps-method", default="")
    p.add_argument("--pin", default="")
    p.add_argument("--no-wifi-direct", action="store_true")
    p.add_argument("--expect-ended", default=None)
    p.add_argument("--results", required=True)
    args = p.parse_args()
    return Core(args).run()


if __name__ == "__main__":
    sys.exit(main())
