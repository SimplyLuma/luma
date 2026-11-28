# SPDX-License-Identifier: MPL-2.0
"""Inside session.sh: luma_appkit.cast against the running service and loopback backend."""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "src", "luma-platform", "appkit"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import GLib  # noqa: E402

from luma_appkit import cast  # noqa: E402


def pump(seconds: float) -> None:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.01)


def main() -> int:
    controller = cast.CastController()
    pump(1.0)
    result = {"available": controller.available}
    controller.start_discovery()
    pump(4.0)
    devices = controller.devices
    result["devices"] = [d.name for d in devices]
    result["kinds"] = [d.kind for d in devices]
    result["media_devices"] = [d.name for d in controller.media_devices]
    controller.start_discovery()   # nested pickers share one service reference
    controller.stop_discovery()
    controller.stop_discovery()
    controller.stop_discovery()    # an extra stop is harmless
    pump(1.0)
    result["pass"] = bool(result["available"] and "Loopback TV" in result["devices"]
                          and result["media_devices"] == [])
    out = os.environ.get("CAST_OUT", ".")
    with open(os.path.join(out, "kit.json"), "w") as handle:
        json.dump({"kit": result}, handle, indent=1)
    print(json.dumps({"kit": result}))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
