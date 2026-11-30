# SPDX-License-Identifier: MPL-2.0
"""luma-cast: find screens and cast from a terminal, before (and beside) the Shell UI.

    luma-cast list [--wait SECONDS]
    luma-cast start DEVICE [--mode screen|extend|display|app] [--connector C] [--app-id ID]
                           [--window-id N] [--optimize receiver|local] [--audio receiver|local] [--wait]
    luma-cast change [--mode ...] [--optimize ...] [--audio ...] [--app-id ...]
    luma-cast status [--watch]
    luma-cast stop
    luma-cast forget DEVICE | pin DEVICE | unpin DEVICE
    luma-cast displays

DEVICE is a device id or (part of) its name, case-insensitive.
"""
from __future__ import annotations

import argparse
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

BUS = "org.projectluma.Cast1"
PATH = "/org/projectluma/Cast1"
IFACE = "org.projectluma.Cast1"
SESSION_IFACE = "org.projectluma.Cast1.Session"


class Client:
    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(self, method, params=None, reply=None, path=PATH, iface=IFACE, timeout=30000):
        try:
            result = self.bus.call_sync(BUS, path, iface, method, params,
                                        GLib.VariantType(reply) if reply else None,
                                        Gio.DBusCallFlags.NONE, timeout, None)
        except GLib.Error as error:
            message = error.message.split(": ", 1)[-1] if error.message else str(error)
            raise SystemExit(f"luma-cast: {message}")
        return result.unpack() if result is not None else None

    def prop(self, name, path=PATH, iface=IFACE):
        value = self.call("Get", GLib.Variant("(ss)", (iface, name)), "(v)", path, "org.freedesktop.DBus.Properties")
        return value[0]

    def all_props(self, path, iface):
        return self.call("GetAll", GLib.Variant("(s)", (iface,)), "(a{sv})", path, "org.freedesktop.DBus.Properties")[0]


def discover(client: Client, wait: float) -> list[dict]:
    client.call("StartDiscovery")
    loop = GLib.MainLoop()
    GLib.timeout_add(int(wait * 1000), loop.quit)
    loop.run()
    devices = client.call("GetDevices", None, "(aa{sv})")[0]
    return devices


def find_device(devices: list[dict], wanted: str) -> dict:
    wanted_fold = wanted.casefold()
    exact = [d for d in devices if d["id"] == wanted or d["name"].casefold() == wanted_fold]
    if exact:
        return exact[0]
    partial = [d for d in devices if wanted_fold in d["name"].casefold()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise SystemExit(f"luma-cast: no screen matches {wanted!r}. Try `luma-cast list`.")
    names = ", ".join(d["name"] for d in partial)
    raise SystemExit(f"luma-cast: {wanted!r} matches several screens: {names}")


def describe_device(device: dict) -> str:
    notes = []
    if device.get("pinned"):
        notes.append("pinned")
    elif device.get("recent"):
        notes.append("recent")
    if device.get("direct"):
        notes.append("connects directly")
    if device.get("higher-delay"):
        notes.append("higher delay")
    if device.get("busy"):
        notes.append("busy")
    if device.get("casting"):
        notes.append("casting")
    size = f"{device['native-width']}x{device['native-height']}" if device.get("native-width") else "?"
    protocols = ",".join(device.get("protocols", []))
    return (f"{device['id']}  {device['name']:<28} {device['kind']:<16} {size:<10} "
            f"[{protocols}] {' · '.join(notes)}")


def option_dict(args) -> dict:
    options = {}
    if args.mode:
        options["source"] = GLib.Variant("s", args.mode)
    if getattr(args, "connector", None):
        options["connector"] = GLib.Variant("s", args.connector)
    if getattr(args, "app_id", None):
        options["app-id"] = GLib.Variant("s", args.app_id)
    if getattr(args, "window_id", None):
        options["window-ids"] = GLib.Variant("at", [int(w) for w in args.window_id])
    if getattr(args, "optimize", None):
        options["optimize"] = GLib.Variant("s", args.optimize)
    if getattr(args, "audio", None):
        options["audio"] = GLib.Variant("s", args.audio)
    if getattr(args, "no_cursor", False):
        options["cursor"] = GLib.Variant("b", False)
    if getattr(args, "max_framerate", None):
        options["max-framerate"] = GLib.Variant("u", args.max_framerate)
    return options


def print_status(client: Client, path: str) -> dict:
    props = client.all_props(path, SESSION_IFACE)
    stats = props.get("Stats", {})
    line = (f"{props['State']:<12} {props['DeviceName']} · {props['Source']}"
            f"{' ' + props['Connector'] if props.get('Connector') else ''}"
            f"{' ' + props['AppId'] if props.get('AppId') else ''} · optimize {props['Optimize']} · "
            f"sound {props['Audio']}")
    if props.get("Resolution") and props["Resolution"][0]:
        w, h = props["Resolution"]
        line += f" · {w}x{h}@{props['Framerate']:.0f} {props['Codec']}{' (hardware)' if props['HardwareEncoding'] else ''}"
    if stats:
        line += (f" · {stats.get('framerate', 0):.0f} fps, {stats.get('bitrate', 0) // 1000} kbit/s, "
                 f"latency {stats.get('latency-ms', '?')} ms, cpu {stats.get('cpu-percent', 0):.0f}%")
    if props.get("PrivacyCurtain"):
        line += " · curtain"
    if props.get("ErrorCode"):
        line += f"\n  {props['ErrorCode']}: {props['ErrorMessage']}"
    print(line, flush=True)
    return props


def wait_for_session(client: Client, path: str, until_streaming: bool) -> int:
    loop = GLib.MainLoop()
    result = {"code": 0}

    def on_signal(_conn, _sender, _path, _iface, name, params):
        if name == "CodeRequested":
            mode, code, digits = params.unpack()
            if mode == "enter":
                try:
                    entered = input(f"Enter the {digits}-digit code shown on the screen: ").strip()
                except EOFError:
                    entered = ""
                if entered:
                    client.call("SubmitCode", GLib.Variant("(s)", (entered,)), path=path, iface=SESSION_IFACE)
                else:
                    client.call("CancelPairing", path=path, iface=SESSION_IFACE)
            elif mode == "show":
                print(f"Enter this code on the screen: {code}", flush=True)
            elif mode == "confirm":
                print("Accept the request on the screen…", flush=True)
        elif name == "Ended":
            code, message = params.unpack()
            if code:
                print(f"luma-cast: {message} ({code})", file=sys.stderr, flush=True)
                result["code"] = 1
            else:
                print("Casting stopped.", flush=True)
            loop.quit()
        elif name == "PropertiesChanged":
            _iface_name, changed, _inv = params.unpack()
            state = changed.get("State")
            if state:
                print(f"  {state}", flush=True)
                if state == "streaming" and until_streaming:
                    print_status(client, path)
                    loop.quit()

    client.bus.signal_subscribe(BUS, SESSION_IFACE, None, path, None, Gio.DBusSignalFlags.NONE, on_signal)
    client.bus.signal_subscribe(BUS, "org.freedesktop.DBus.Properties", "PropertiesChanged", path, None,
                                Gio.DBusSignalFlags.NONE, on_signal)
    state = client.prop("State", path, SESSION_IFACE)
    if state == "streaming" and until_streaming:
        print_status(client, path)
        return 0
    if state == "ended":
        print_status(client, path)
        return 1 if client.prop("ErrorCode", path, SESSION_IFACE) else 0
    GLib.timeout_add_seconds(120, loop.quit)
    loop.run()
    return result["code"]


def describe_route(route: dict) -> str:
    modes = list(route.get("modes") or ()) + (["audio"] if route.get("audio") else [])
    parts = [f"{route.get('protocol', '?'):<14}", ",".join(modes) or "-"]
    if route.get("max_width"):
        parts.append(f"{route['max_width']}x{route.get('max_height', 0)}")
    if route.get("video_codecs"):
        parts.append("/".join(route["video_codecs"]))
    if route.get("pairing", "none") != "none":
        parts.append(f"pairing={route['pairing']}")
    if route.get("luma_receiver"):
        parts.append("luma-receiver")
    if route.get("ready") is False:
        parts.append(f"not ready: {route.get('reason', '?')}")
    parts.append(f"{route.get('probed', '?')} {route.get('probe_ms', 0)} ms")
    return "  ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-cast", description="Cast this computer to a screen.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="find screens")
    p_list.add_argument("--wait", type=float, default=4.0, help="seconds to look (default 4)")
    p_probe = sub.add_parser("probe", help="find screens and show what each route to them can do")
    p_probe.add_argument("--wait", type=float, default=4.0, help="seconds to look (default 4)")
    for name in ("start", "change"):
        p = sub.add_parser(name, help="start casting" if name == "start" else "change what is shared")
        if name == "start":
            p.add_argument("device")
            p.add_argument("--discover-wait", type=float, default=4.0)
            p.add_argument("--wait", action="store_true", help="stay until the cast ends")
        p.add_argument("--mode", choices=["screen", "extend", "display", "app"])
        p.add_argument("--connector")
        p.add_argument("--app-id")
        p.add_argument("--window-id", action="append", type=int)
        p.add_argument("--optimize", choices=["receiver", "local"])
        p.add_argument("--audio", choices=["receiver", "local"])
        p.add_argument("--no-cursor", action="store_true")
        p.add_argument("--max-framerate", type=int)
    p_status = sub.add_parser("status", help="show the current cast")
    p_status.add_argument("--watch", action="store_true")
    sub.add_parser("stop", help="stop casting")
    for name in ("forget", "pin", "unpin"):
        sub.add_parser(name).add_argument("device")
    sub.add_parser("displays", help="list monitors that can be shared")
    sub.add_parser("remembered", help="list remembered screens")
    args = parser.parse_args(argv)
    client = Client()

    if args.command == "list":
        devices = discover(client, args.wait)
        if not devices:
            print("No screens found.")
            return 1
        for device in devices:
            print(describe_device(device))
        return 0
    if args.command == "probe":
        devices = discover(client, args.wait)
        if not devices:
            print("No screens found.")
            return 1
        for device in devices:
            print(describe_device(device) + "  modes: " + (", ".join(device.get("modes") or []) or "none"))
            for route in device.get("routes") or []:
                print("    " + describe_route(route))
        return 0
    if args.command == "remembered":
        for device in client.call("GetRememberedDevices", None, "(aa{sv})")[0]:
            print(describe_device(device) + ("" if device.get("present") else "  (away)"))
        return 0
    if args.command == "start":
        devices = client.call("GetDevices", None, "(aa{sv})")[0]
        try:
            device = find_device(devices, args.device)
        except SystemExit:
            devices = discover(client, args.discover_wait)
            device = find_device(devices, args.device)
        print(f"Casting to {device['name']}…", flush=True)
        path = client.call("Connect", GLib.Variant("(sa{sv})", (device["id"], option_dict(args))), "(o)")[0]
        code = wait_for_session(client, path, until_streaming=not args.wait)
        if code == 0 and not args.wait:
            print("Stop with `luma-cast stop`.")
        return code
    if args.command in ("change", "stop", "status"):
        path = client.prop("Session")
        if path == "/":
            print("Not casting.")
            return 1 if args.command != "status" else 0
        if args.command == "stop":
            client.call("Stop", path=path, iface=SESSION_IFACE)
            print("Stopped.")
            return 0
        if args.command == "change":
            client.call("Change", GLib.Variant("(a{sv})", (option_dict(args),)), path=path, iface=SESSION_IFACE)
            time.sleep(0.5)
            print_status(client, path)
            return 0
        if args.watch:
            try:
                while True:
                    props = print_status(client, path)
                    if props["State"] == "ended":
                        return 0
                    time.sleep(1)
            except KeyboardInterrupt:
                return 0
        print_status(client, path)
        return 0
    if args.command in ("forget", "pin", "unpin"):
        devices = client.call("GetRememberedDevices", None, "(aa{sv})")[0] or []
        devices += client.call("GetDevices", None, "(aa{sv})")[0]
        device = find_device(devices, args.device)
        if args.command == "forget":
            client.call("ForgetDevice", GLib.Variant("(s)", (device["id"],)))
        else:
            client.call("SetPinned", GLib.Variant("(sb)", (device["id"], args.command == "pin")))
        print(f"{args.command.capitalize()}: {device['name']}")
        return 0
    if args.command == "displays":
        from .displays import DisplayConfig
        state = DisplayConfig(client.bus).state()
        if not state.monitors:
            print("No monitors.")
        for connector, monitor in state.monitors.items():
            mode = monitor.current_mode()
            lm = state.logical_for(connector)
            size = f"{mode.width}x{mode.height}@{mode.refresh:.2f}" if mode else "off"
            where = f"at {lm.x},{lm.y} scale {lm.scale:g}{' primary' if lm.primary else ''}" if lm else ""
            print(f"{connector:<10} {monitor.display_name:<28} {size:<18} {where}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
