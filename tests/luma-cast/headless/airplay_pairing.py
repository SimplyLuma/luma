# SPDX-License-Identifier: MPL-2.0
"""Inside session.sh: AirPlay through luma-cast against the fake receiver.

Checks, with no real device (the fake receiver listens on 127.0.0.1):
- a receiver's code reaches the client as CodeRequested, a wrong code asks again,
  and the right code pairs;
- the screen is then presented through /play: the session reaches streaming and
  the receiver fetches the LL-HLS playlist, a valid init segment and CMAF parts;
- the second cast reuses the pairing without asking and presents again.

Needs an H.264 encoder for the core (VA-API, or OpenH264 in a test container).
Run with LUMA_CAST_BACKEND_DIRS pointing at a directory holding airplay.backend.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
AIRPLAY = os.path.join(REPO, "src", "luma-cast", "backends", "airplay")
sys.path.insert(0, AIRPLAY)
sys.path.insert(0, os.path.join(AIRPLAY, "tests"))

import gi  # noqa: E402

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from fake_receiver import FakeReceiver  # noqa: E402

PIN = "8041"
BUS = Gio.bus_get_sync(Gio.BusType.SESSION, None)
OUT = os.environ.get("CAST_OUT", ".")


def pump(seconds: float) -> None:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.01)


def call(path, iface, method, params=None, reply=None, dest="org.projectluma.Cast1"):
    result = BUS.call_sync(dest, path, iface, method, params, GLib.VariantType(reply) if reply else None,
                           Gio.DBusCallFlags.NONE, 20000, None)
    return result.unpack() if result is not None else None


def cast_once(device_id: str, answers: list, fake: FakeReceiver, want_parts: int = 3) -> dict:
    """Connect, answer code prompts, wait for the receiver to fetch parts, then stop."""
    events = {"codes": [], "ended": None, "states": [], "streaming": False}
    fake.presentation.clear()
    fake.stopped = 0
    (path,) = call("/org/projectluma/Cast1", "org.projectluma.Cast1", "Connect",
                   GLib.Variant("(sa{sv})", (device_id, {"source": GLib.Variant("s", "screen"),
                                                         "audio": GLib.Variant("s", "local")})), "(o)")

    def on_signal(_c, _s, _p, _i, name, params):
        values = params.unpack()
        if name == "CodeRequested":
            events["codes"].append(list(values))
            answer = answers.pop(0) if answers else ""
            GLib.idle_add(lambda: (call(path, "org.projectluma.Cast1.Session", "SubmitCode",
                                        GLib.Variant("(s)", (answer,))), False)[1])
        elif name == "Ended":
            events["ended"] = list(values)
        elif name == "PropertiesChanged" and "State" in values[1]:
            events["states"].append(values[1]["State"])
            if values[1]["State"] == "streaming":
                events["streaming"] = True

    subs = [BUS.signal_subscribe("org.projectluma.Cast1", iface, None, path, None, Gio.DBusSignalFlags.NONE, on_signal)
            for iface in ("org.projectluma.Cast1.Session", "org.freedesktop.DBus.Properties")]
    deadline = time.monotonic() + 90
    while events["ended"] is None and time.monotonic() < deadline:
        pump(0.2)
        if events["streaming"] and fake.presentation.get("valid_parts", 0) >= want_parts:
            # What the receiver had fetched before we stopped: fetch errors after Stop (the origin
            # closing under the player) are expected and not a presentation failure.
            events["presentation_at_stop"] = json.loads(json.dumps(fake.presentation))
            call(path, "org.projectluma.Cast1.Session", "Stop")
            stop_deadline = time.monotonic() + 10
            while events["ended"] is None and time.monotonic() < stop_deadline:
                pump(0.2)
            break
    for sub in subs:
        BUS.signal_unsubscribe(sub)
    events["presentation"] = dict(fake.presentation)
    events["plays"] = len(fake.plays)
    events["receiver_stops"] = fake.stopped
    return events


def main() -> int:
    fake = FakeReceiver(pin=PIN)
    port = fake.start_in_thread()
    info = fake.info()
    txt = {"deviceid": info["deviceID"], "features": "0x7F8AD0,0x38BCF46", "flags": "0x244",
           "model": info["model"], "pi": info["pi"], "srcvers": "0.0-test"}
    common = os.path.join(REPO, "src", "luma-cast", "backends", "common")
    env = dict(os.environ, LUMA_CAST_AIRPLAY_TESTING="1", PYTHONPATH=os.pathsep.join([AIRPLAY, common]),
               LUMA_CAST_BACKEND_XML=os.path.join(REPO, "src", "luma-cast", "data", "dbus",
                                                  "org.projectluma.Cast1.Backend.xml"),
               LUMA_CAST_AIRPLAY_ENDPOINTS=json.dumps([{"name": "Fake TV", "address": "127.0.0.1",
                                                        "port": port, "txt": txt}]))
    backend = subprocess.Popen([sys.executable, "-m", "luma_cast_airplay", "--serve", "-v"], env=env,
                               stdout=open(os.path.join(OUT, "airplay.log"), "w"), stderr=subprocess.STDOUT)
    result = {"pass": False}
    try:
        for _ in range(100):
            pump(0.1)
            try:
                BUS.call_sync("org.projectluma.Cast1.Backend.AirPlay", "/org/projectluma/Cast1/Backend",
                              "org.freedesktop.DBus.Peer", "Ping", None, None, Gio.DBusCallFlags.NO_AUTO_START, 500, None)
                break
            except GLib.Error:
                continue
        call("/org/projectluma/Cast1", "org.projectluma.Cast1", "StartDiscovery")
        device = None
        for _ in range(50):
            pump(0.2)
            (devices,) = call("/org/projectluma/Cast1", "org.projectluma.Cast1", "GetDevices", None, "(aa{sv})")
            device = next((d for d in devices if d.get("name") == "Fake TV"), None)
            if device:
                break
        if device is None:
            raise AssertionError("Fake TV never appeared in GetDevices")
        result["device"] = {k: device.get(k) for k in ("name", "higher-delay", "latency-class", "protocols",
                                                      "may-ask-for-code")}

        first = cast_once(device["id"], ["1111", PIN], fake)
        result["first"] = first
        pairings_after_first = len(fake.paired)
        second = cast_once(device["id"], [], fake)
        result["second"] = second
        result["pin_starts"] = fake.pin_starts
        result["pairings"] = len(fake.paired)

        def presented(run):
            p = run.get("presentation_at_stop") or {}
            return (run["streaming"] and p.get("init_ok") is True and p.get("valid_parts", 0) >= 3
                    and not p.get("errors") and p.get("codecs", "").startswith("avc1."))

        checks = {
            "listed_with_higher_delay": device.get("higher-delay") is True and device.get("latency-class") == "buffered",
            "asked_for_code": len(first["codes"]) >= 1 and first["codes"][0][0] == "enter",
            "wrong_code_asked_again": len(first["codes"]) == 2,
            "paired": pairings_after_first >= 1,
            "first_presented_via_play": presented(first),
            "first_stopped_cleanly": (first["ended"] or ["?"])[0] == "",
            "second_no_code": second["codes"] == [],
            "second_presented_via_play": presented(second),
        }
        result["checks"] = checks
        result["pass"] = all(checks.values())
    except Exception as error:  # noqa: BLE001
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        backend.terminate()
        try:
            backend.wait(5)
        except subprocess.TimeoutExpired:
            backend.kill()
        fake.stop()
    with open(os.path.join(OUT, "results.json"), "w") as handle:
        json.dump({"airplay_pairing": result}, handle, indent=1, default=str)
    print(json.dumps({"airplay_pairing": result}, default=str))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
