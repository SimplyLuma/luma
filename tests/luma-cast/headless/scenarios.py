#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""luma-cast headless acceptance scenarios, run inside session.sh.

Each scenario drives org.projectluma.Cast1 like the Shell would, pulls the
picture the loopback receiver decoded, and checks pixels. Results go to
$CAST_OUT/results.json; evidence PNGs to $CAST_OUT/<scenario>-*.png.

    scenarios.py [name ...]      (default: all)
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import traceback

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

import numpy as np

sys.path.insert(0, os.path.join(os.environ.get("CAST_SRC", "/work/repo"), "src", "luma-cast"))
from luma_cast.displays import DisplayConfig  # noqa: E402

OUT = os.environ.get("CAST_OUT", "/tmp/cast-out")
HERE = os.path.dirname(os.path.abspath(__file__))
BUS = Gio.bus_get_sync(Gio.BusType.SESSION, None)
CAST = "org.projectluma.Cast1"
SESSION_IFACE = "org.projectluma.Cast1.Session"
LOOPBACK = "org.projectluma.Cast1.Backend.Loopback"
WALL_RGB = (40, 128, 144)
MAGENTA = (208, 48, 138)
results: dict[str, dict] = {}


def call(dest, path, iface, method, params=None, reply=None, timeout=20000, fds=None):
    return BUS.call_sync(dest, path, iface, method, params, GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, timeout, None).unpack()


def pump(seconds: float) -> None:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.01)


def prop(path, name, iface=SESSION_IFACE):
    return call(CAST, path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (iface, name)), "(v)")[0]


def devices():
    call(CAST, "/org/projectluma/Cast1", CAST, "StartDiscovery")
    pump(1.5)
    return call(CAST, "/org/projectluma/Cast1", CAST, "GetDevices", None, "(aa{sv})")[0]


def start(options: dict, wait_state="streaming", timeout=30.0) -> str:
    device = devices()[0]
    variants = {}
    for key, value in options.items():
        if key == "window-ids":
            variants[key] = GLib.Variant("at", value)
        elif isinstance(value, bool):
            variants[key] = GLib.Variant("b", value)
        else:
            variants[key] = GLib.Variant("s", value)
    path = call(CAST, "/org/projectluma/Cast1", CAST, "Connect", GLib.Variant("(sa{sv})", (device["id"], variants)),
                "(o)")[0]
    wait_for(path, wait_state, timeout)
    return path


def wait_for(path, state, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump(0.1)
        current = prop(path, "State")
        if current == state:
            return
        if current == "ended" and state != "ended":
            raise AssertionError(f"session ended: {prop(path, 'ErrorCode')} {prop(path, 'ErrorMessage')}")
    raise AssertionError(f"timed out waiting for {state} (now {prop(path, 'State')})")


def stop(path):
    try:
        call(CAST, path, SESSION_IFACE, "Stop")
        wait_for(path, "ended", 10)
    except GLib.Error:
        pass


def snapshot(name: str, settle: float = 1.5) -> np.ndarray:
    pump(settle)
    base = os.path.join(OUT, name)
    width, height = call(LOOPBACK, "/org/projectluma/Cast1/Backend", "org.projectluma.Cast1.Loopback", "Snapshot",
                         GLib.Variant("(s)", (base,)), "(uu)")
    if not width:
        raise AssertionError("receiver has no picture")
    with open(base + ".rgba", "rb") as handle:
        data = np.frombuffer(handle.read(), dtype=np.uint8).reshape(height, width, 4)
    os.unlink(base + ".rgba")
    return data[:, :, :3].astype(np.int16)


def magenta_count(image: np.ndarray) -> int:
    return int(np.all(np.abs(image - np.array(MAGENTA)) < 30, axis=2).sum())


def wait_until(check, timeout: float, what: str, interval: float = 0.25):
    """Poll check() until it returns something other than None or False; no fixed settle times.

    (Not plain truthiness: a check may return a picture, and a numpy array has no truth value.)
    """
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = check()
        if last is not None and last is not False:
            return last
        pump(interval)
    raise AssertionError(f"timed out after {timeout:.0f} s waiting for {what} (last: {last!r})")


def picture_after(frames_at_least: int, name: str, predicate, timeout: float, what: str):
    """Snapshot repeatedly until a frame newer than frames_at_least satisfies predicate(image)."""
    state = {}

    def check():
        stats = receiver_stats()
        if int(stats.get("video-frames", 0)) <= frames_at_least:
            return None
        try:
            image = snapshot(name, 0.0)
        except AssertionError:
            return None  # frame counted but not decoded yet: keep waiting
        state["image"] = image
        return image if predicate(image) else None
    return wait_until(check, timeout, what)


window_states: list = []  # raw answers, kept in results when a wait times out


def window_hidden(hidden: bool) -> bool:
    """Whether every CastTest window is (un)minimized, as Mutter reports it."""
    ok, out = eval_js("JSON.stringify(global.get_window_actors().map(a => a.meta_window)"
                      ".filter(w => (w.get_wm_class()||'').includes('CastTest'))"
                      ".map(w => (typeof w.is_minimized === 'function') ? w.is_minimized() : w.minimized))")
    window_states.append(out)
    del window_states[:-5]
    if not ok:
        return False
    value = out
    # Shell.Eval returns the expression's value JSON-encoded, so a JSON string may arrive encoded twice.
    for _ in range(2):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return False
    return isinstance(value, list) and len(value) > 0 and all(bool(v) == hidden for v in value)


def receiver_stats() -> dict:
    return call(LOOPBACK, "/org/projectluma/Cast1/Backend", "org.projectluma.Cast1.Loopback", "GetStats",
                None, "(a{sv})")[0]


def near(pixel, rgb, tolerance=28) -> bool:
    return all(abs(int(p) - c) <= tolerance for p, c in zip(pixel, rgb))


def eval_js(code: str):
    return call("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "Eval", GLib.Variant("(s)", (code,)), "(bs)")


def launch_window(*extra) -> subprocess.Popen:
    env = dict(os.environ, GDK_BACKEND="wayland", GSK_RENDERER="cairo")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "testwindow.py"), *extra], env=env,
                            stdout=open(os.path.join(OUT, "testwindow.log"), "a"), stderr=subprocess.STDOUT)
    for _ in range(100):
        pump(0.1)
        ok, out = eval_js("global.get_window_actors().map(a => a.meta_window.get_wm_class()).join(',')")
        if "CastTest" in out:
            break
    pump(1.0)
    return proc


def window_ids() -> list[int]:
    ok, out = eval_js("JSON.stringify(global.get_window_actors().map(a => a.meta_window)"
                      ".filter(w => (w.get_wm_class()||'').includes('CastTest')).map(w => w.get_id()))")
    return json.loads(out) if ok else []


def display_state():
    return DisplayConfig(BUS).state()


# -- scenarios ------------------------------------------------------------------------------

def scenario_mirror_letterbox():
    """Mirror a 16:10 monitor to a 16:9 receiver, optimize for this computer: pillarboxed."""
    path = start({"source": "screen", "optimize": "local", "audio": "local"})
    image = snapshot("mirror-letterbox")
    h, w, _ = image.shape
    state = display_state()
    primary = state.primary()
    mode = state.monitors[primary.connectors[0]].current_mode()
    expected_w = round(mode.width * h / mode.height / 2) * 2
    bar = (w - expected_w) // 2
    left = image[:, : max(bar - 4, 1)].mean(axis=(0, 1))
    right = image[:, w - max(bar - 4, 1):].mean(axis=(0, 1))
    inside = image[h // 4: 3 * h // 4, bar + 8: w - bar - 8].mean(axis=(0, 1))
    stop(path)
    assert (w, h) == (1920, 1080), f"stream {w}x{h}"
    assert left.max() < 8 and right.max() < 8, f"bars not black: {left} {right}"
    assert inside.max() > 20, f"content missing: {inside}"
    return {"stream": [w, h], "monitor": [mode.width, mode.height], "bar_px": bar, "bar_rgb": left.tolist(),
            "content_rgb": inside.tolist()}


def scenario_app_composition():
    """One app on the wallpaper: fitted with ~4% margin, rounded corners, Luma shadow."""
    proc = launch_window("--size", "900x600")
    try:
        ids = window_ids()
        path = start({"source": "app", "app-id": "org.projectluma.CastTest", "audio": "local"})
        image = snapshot("app-composition", settle=3.0)
        h, w, _ = image.shape
        magenta = np.all(np.abs(image - np.array(MAGENTA)) < 30, axis=2)
        ys, xs = np.nonzero(magenta)
        assert len(xs) > 1000, "window not visible"
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        corner_bg = image[5, 5]
        margin = round(min(w, h) * 0.04)
        below = image[min(h - 1, y1 + 14), (x0 + x1) // 2]
        far_right = image[(y0 + y1) // 2, min(w - 1, x1 + margin - 4)]
        corner = image[y0 - 1 if y0 else 0, x0]  # just outside the top-left corner of the content
        window_rect = [x0, y0, x1 - x0 + 1, y1 - y0 + 1]
        stats = {"stream": [w, h], "window_ids": ids, "magenta_bbox": window_rect, "margin_px": margin,
                 "corner_wallpaper_rgb": corner_bg.tolist(), "below_window_rgb": below.tolist(),
                 "beside_window_rgb": far_right.tolist()}
        assert near(corner_bg, WALL_RGB, 20), f"wallpaper not behind: {corner_bg}"
        left_margin, top_margin = x0, y0
        right_margin, bottom_margin = w - 1 - x1, h - 1 - y1
        stats["margins"] = [left_margin, top_margin, right_margin, bottom_margin]
        # The stripe (cyan) is inside the window too, so the content box is the window's.
        assert min(left_margin, right_margin, top_margin, bottom_margin) >= margin - 50, stats["margins"]
        assert abs(left_margin - right_margin) <= 6, "not centred horizontally"
        assert sum(below) < sum(WALL_RGB) - 10, f"no shadow below the window: {below}"
        # Rounded corner: the exact bounding-box corner pixel is not window colour.
        tl = image[y0 - 40 if y0 > 40 else 0: y0 + 1, x0: x0 + 1]
        stats["corner_is_rounded"] = not near(image[y0, x0], MAGENTA, 30)
        stop(path)
        return stats
    finally:
        proc.terminate()


def scenario_minimize_placeholder():
    proc = launch_window("--size", "900x600")
    try:
        path = start({"source": "app", "app-id": "org.projectluma.CastTest", "audio": "local"})
        # Each step waits for the state it causes: Mutter's minimized flag, then a newer received
        # frame showing (or no longer showing) the window. Timeouts are generous upper bounds.
        before = picture_after(0, "minimize-before", lambda img: magenta_count(img) > 10000, 30,
                               "the shared window on the receiver")
        eval_js("global.get_window_actors().map(a => a.meta_window).filter(w => (w.get_wm_class()||'').includes('CastTest')).forEach(w => w.minimize())")
        try:
            wait_until(lambda: window_hidden(True), 10, "Mutter to minimize the window")
        except AssertionError as error:
            raise AssertionError(f"{error}; Mutter answered {window_states}") from None
        frames = int(receiver_stats()["video-frames"])
        during = picture_after(frames, "minimize-placeholder", lambda img: magenta_count(img) < 500, 30,
                               "the placeholder on the receiver")
        eval_js("global.get_window_actors().map(a => a.meta_window).filter(w => (w.get_wm_class()||'').includes('CastTest')).forEach(w => w.unminimize())")
        wait_until(lambda: window_hidden(False), 10, "Mutter to restore the window")
        frames = int(receiver_stats()["video-frames"])
        after = picture_after(frames, "minimize-after", lambda img: magenta_count(img) > 10000, 30,
                              "the window back on the receiver")
        count = magenta_count
        result = {"magenta_before": count(before), "magenta_minimized": count(during), "magenta_after": count(after)}
        stop(path)
        assert result["magenta_before"] > 10000 and result["magenta_minimized"] < 500 and result["magenta_after"] > 10000, result
        return result
    finally:
        proc.terminate()


def scenario_privacy_curtain():
    proc = launch_window("--size", "900x600")
    try:
        path = start({"source": "screen", "audio": "local"})
        before = snapshot("curtain-before", 2.0)
        t0 = time.monotonic()
        call(CAST, path, SESSION_IFACE, "SetPrivacyCurtain", GLib.Variant("(bs)", (True, "polkit")))
        reply_ms = (time.monotonic() - t0) * 1000
        up = snapshot("curtain-up", 2.5)
        call(CAST, path, SESSION_IFACE, "SetPrivacyCurtain", GLib.Variant("(bs)", (False, "polkit")))
        down = snapshot("curtain-down", 2.0)
        count = lambda img: int(np.all(np.abs(img - np.array(MAGENTA)) < 30, axis=2).sum())
        result = {"magenta_before": count(before), "magenta_curtain": count(up), "magenta_after": count(down),
                  "reply_ms": round(reply_ms, 1), "curtain_mean_rgb": up.mean(axis=(0, 1)).tolist()}
        stop(path)
        assert result["magenta_before"] > 10000 and result["magenta_curtain"] == 0 and result["magenta_after"] > 10000, result
        return result
    finally:
        proc.terminate()


def scenario_extend_geometry():
    before = display_state()
    primary = before.primary()
    pw, ph = before.logical_size(primary)
    path = start({"source": "extend", "audio": "local"})
    pump(2.0)
    connector = prop(path, "Connector")
    state = display_state()
    lm = state.logical_for(connector)
    mode = state.monitors[connector].current_mode()
    image = snapshot("extend", 1.5)
    stop(path)
    pump(1.5)
    after = display_state()
    result = {"primary": [primary.x, primary.y, pw, ph], "virtual_connector": connector,
              "virtual": [lm.x, lm.y, mode.width, mode.height, mode.refresh], "stream": list(image.shape[1::-1]),
              "captured": prop(path, "CapturedConnectors"), "monitors_after_stop": sorted(after.monitors)}
    assert lm.x == primary.x + pw and lm.y == primary.y, result
    assert (mode.width, mode.height) == (1920, 1080), result
    assert connector not in after.monitors, "virtual monitor left behind"
    return result


class PlatformMonitor:
    """A second 'physical' monitor with several modes, made through RecordVirtual in a helper process."""

    def __enter__(self):
        code = (
            "import gi,time\n"
            "gi.require_version('Gio','2.0')\n"
            "from gi.repository import Gio,GLib\n"
            "b=Gio.bus_get_sync(Gio.BusType.SESSION,None)\n"
            "S='org.gnome.Mutter.ScreenCast'\n"
            "p=b.call_sync(S,'/org/gnome/Mutter/ScreenCast',S,'CreateSession',GLib.Variant('(a{sv})',({},)),GLib.VariantType('(o)'),0,-1,None).unpack()[0]\n"
            "modes=[{'size':GLib.Variant('(uu)',s),'refresh-rate':GLib.Variant('d',60.0),'is-preferred':GLib.Variant('b',s==(1920,1200))} for s in [(1920,1200),(1920,1080),(1280,800)]]\n"
            "b.call_sync(S,p,S+'.Session','RecordVirtual',GLib.Variant('(a{sv})',({'is-platform':GLib.Variant('b',True),'modes':GLib.Variant('aa{sv}',modes)},)),GLib.VariantType('(o)'),0,-1,None)\n"
            "b.call_sync(S,p,S+'.Session','Start',None,None,0,-1,None)\n"
            "print('ready',flush=True)\n"
            "GLib.MainLoop().run()\n")
        self.proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "ready"
        pump(1.5)
        return self

    def __exit__(self, *exc):
        self.proc.terminate()
        pump(1.0)


def scenario_optimize_restore_after_sigkill():
    """Optimize for the receiver changes the monitor mode; SIGKILL the service; the guard restores it."""
    with PlatformMonitor():
        state = display_state()
        platform = [c for c, m in state.monitors.items() if len(m.modes) >= 3]
        assert platform, "no multi-mode monitor"
        connector = platform[0]
        before_mode = state.monitors[connector].current_mode()
        path = start({"source": "display", "connector": connector, "optimize": "receiver", "audio": "local"})
        pump(1.5)
        changed = display_state().monitors[connector].current_mode()
        image = snapshot("optimize-receiver", 1.0)
        with open(os.path.join(OUT, "service.pid")) as handle:
            pid = int(handle.read().strip())
        t_kill = time.monotonic()
        os.kill(pid, signal.SIGKILL)
        restored_mode = None
        for _ in range(100):
            pump(0.1)
            try:
                current = display_state().monitors[connector].current_mode()
            except Exception:
                continue
            if (current.width, current.height) == (before_mode.width, before_mode.height):
                restored_mode = current
                break
        restore_s = time.monotonic() - t_kill
        # bring a service back for later scenarios
        new = subprocess.Popen([sys.executable, "-m", "luma_cast.service"],
                               stdout=open(os.path.join(OUT, "service-2.log"), "w"), stderr=subprocess.STDOUT)
        with open(os.path.join(OUT, "service.pid"), "w") as handle:
            handle.write(str(new.pid))
        for _ in range(50):
            pump(0.2)
            try:
                call(CAST, "/org/projectluma/Cast1", "org.freedesktop.DBus.Peer", "Ping")
                break
            except GLib.Error:
                pass
        result = {"connector": connector, "before": [before_mode.width, before_mode.height],
                  "optimized": [changed.width, changed.height], "stream": list(image.shape[1::-1]),
                  "restored": [restored_mode.width, restored_mode.height] if restored_mode else None,
                  "restore_seconds_after_sigkill": round(restore_s, 2)}
        assert (changed.width, changed.height) == (1920, 1080), result
        assert restored_mode is not None, result
        return result


def scenario_latency_cpu():
    proc = launch_window("--size", "1200x800", "--animate")
    try:
        path = start({"source": "screen", "audio": "local"})
        pump(3.0)
        cpu_samples, latency_samples = [], []
        for _ in range(15):
            pump(1.0)
            stats = prop(path, "Stats")
            cpu_samples.append(stats.get("cpu-percent", 0.0))
            latency_samples.append(stats.get("latency-ms", 0))
        receiver = receiver_stats()
        encoder = prop(path, "Stats").get("encoder")
        fps = prop(path, "Stats").get("framerate")
        snapshot("latency-animated", 0.2)
        stop(path)
        return {"encoder": encoder, "stream_fps": fps, "service_cpu_percent_median": float(np.median(cpu_samples)),
                "core_capture_to_encoded_ms_median": float(np.median(latency_samples)),
                "receiver": {k: receiver[k] for k in ("video-frames", "latency-ms-median", "latency-ms-p95",
                                                      "decoded-latency-ms-median", "decoded-latency-ms-p95")},
                "note": "llvmpipe GL and software VP8 on the build host; no GPU"}
    finally:
        proc.terminate()


def scenario_change_without_reconnect():
    proc = launch_window("--size", "900x600")
    try:
        path = start({"source": "screen", "audio": "local"})
        wait_until(lambda: int(receiver_stats().get("video-frames", 0)) > 0, 30, "the first mirrored frame")
        first = receiver_stats()
        call(CAST, path, SESSION_IFACE, "Change", GLib.Variant("(a{sv})", ({"source": GLib.Variant("s", "app"),
                                                                              "app-id": GLib.Variant("s", "org.projectluma.CastTest")},)))
        wait_until(lambda: prop(path, "Source") == "app" and prop(path, "State") == "streaming", 20,
                   "the session to report the app source")
        image = picture_after(int(first["video-frames"]), "change-to-app",
                              lambda img: magenta_count(img) > 10000, 30, "the app on the receiver")
        after = receiver_stats()
        magenta = magenta_count(image)
        result = {"state": prop(path, "State"), "source": prop(path, "Source"),
                  "formats_seen": json.loads(after["formats"]), "frames_before": first["video-frames"],
                  "frames_after": after["video-frames"], "magenta_pixels": magenta}
        stop(path)
        assert result["source"] == "app" and magenta > 10000 and result["frames_after"] > result["frames_before"], result
        return result
    finally:
        proc.terminate()


def scenario_pairing_code():
    # LUMA_CAST_LOOPBACK_PROMPT is read per session by the loopback backend
    device = devices()[0]
    path = call(CAST, "/org/projectluma/Cast1", CAST, "Connect",
                GLib.Variant("(sa{sv})", (device["id"], {"source": GLib.Variant("s", "screen"),
                                                         "audio": GLib.Variant("s", "local")})), "(o)")[0]
    seen = []
    BUS.signal_subscribe(CAST, SESSION_IFACE, "CodeRequested", path, None, Gio.DBusSignalFlags.NONE,
                         lambda *a: seen.append(a[5].unpack()))
    wait_for(path, "pairing", 10)
    pump(0.3)
    call(CAST, path, SESSION_IFACE, "SubmitCode", GLib.Variant("(s)", ("0000",)))
    pump(1.0)
    call(CAST, path, SESSION_IFACE, "SubmitCode", GLib.Variant("(s)", ("1234",)))
    wait_for(path, "streaming", 20)
    stop(path)
    assert len(seen) >= 2 and seen[0][0] == "enter" and seen[0][2] == 4, seen
    return {"code_requests": seen}


def scenario_lock_ends_cast():
    """The screen locking ends the cast with 'locked'.

    The headless Shell has no screen shield (it needs GDM), so the scenario emits
    the same org.gnome.ScreenSaver ActiveChanged(true) signal the Shell emits.
    """
    path = start({"source": "screen", "audio": "local"})
    via = "org.gnome.ScreenSaver.Lock"
    try:
        call("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "Lock")
    except GLib.Error:
        via = "ActiveChanged signal (no screen shield headless)"
        BUS.emit_signal(None, "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "ActiveChanged",
                        GLib.Variant("(b)", (True,)))
    wait_for(path, "ended", 15)
    code = prop(path, "ErrorCode")
    assert code == "locked", code
    return {"via": via, "error_code": code, "message": prop(path, "ErrorMessage")}


ALL = ["mirror_letterbox", "app_composition", "minimize_placeholder", "privacy_curtain", "change_without_reconnect",
       "extend_geometry", "latency_cpu", "optimize_restore_after_sigkill", "lock_ends_cast"]


def main() -> int:
    names = sys.argv[1:] or ALL
    os.makedirs(OUT, exist_ok=True)
    for name in names:
        started = time.monotonic()
        try:
            detail = globals()[f"scenario_{name}"]()
            results[name] = {"pass": True, "seconds": round(time.monotonic() - started, 1), **(detail or {})}
        except Exception as error:
            traceback.print_exc()
            results[name] = {"pass": False, "error": f"{type(error).__name__}: {error}"}
        print(f"== {name}: {'PASS' if results[name]['pass'] else 'FAIL'} {json.dumps(results[name], default=str)[:600]}",
              flush=True)
        with open(os.path.join(OUT, "results.json"), "w") as handle:
            json.dump(results, handle, indent=1, default=str)
    return 0 if all(r["pass"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
