# SPDX-License-Identifier: MPL-2.0
"""python3 hls_check.py URL [SECONDS] — plays the gateway's HLS output with GStreamer's
playbin (what a Roku does with the same playlist) and prints position and latency."""
import json
import sys
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

Gst.init(None)
url, seconds = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 8
player = Gst.ElementFactory.make("playbin")
player.set_property("uri", url)
player.set_property("video-sink", Gst.ElementFactory.make("fakesink"))
player.set_property("audio-sink", Gst.ElementFactory.make("fakesink"))
result = {"url_ok": True, "error": None}
loop = GLib.MainLoop()
started = time.monotonic()


def on_message(_bus, message):
    if message.type == Gst.MessageType.ERROR:
        result["error"] = message.parse_error()[0].message
        loop.quit()
    elif message.type == Gst.MessageType.STATE_CHANGED and message.src == player:
        if message.parse_state_changed()[1] == Gst.State.PLAYING and "first_play_s" not in result:
            result["first_play_s"] = round(time.monotonic() - started, 2)


bus = player.get_bus()
bus.add_signal_watch()
bus.connect("message", on_message)
player.set_state(Gst.State.PLAYING)
GLib.timeout_add(int(seconds * 1000), loop.quit)
loop.run()
ok, position = player.query_position(Gst.Format.TIME)
result["position_s"] = round(position / Gst.SECOND, 2) if ok else None
result["streams"] = {"video": player.get_property("n-video"), "audio": player.get_property("n-audio")}
player.set_state(Gst.State.NULL)
print(json.dumps(result))
sys.exit(0 if result["error"] is None and (result["position_s"] or 0) > 1 else 1)
