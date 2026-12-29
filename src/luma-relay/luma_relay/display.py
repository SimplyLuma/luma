"""The scale at which a Windows program has to draw itself."""
from __future__ import annotations

import math


def display_scale() -> float:
    """How large programs draw, 1.0 for as large as on a plain display.

    Windows programs are X11 windows. Luma sets "xwayland-scaling-factor" to 1
    and enlarges those itself, so a program that did it too would be twice too
    large. 0 means that they draw at the display's scale, rounded up.
    """
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        factor = Gio.Settings.new("org.gnome.mutter.wayland").get_double("xwayland-scaling-factor")
        if factor >= 0.5:
            return float(round(factor))
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        logical = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()[2]
        return float(math.ceil(max(item[2] for item in logical)))
    except Exception:  # noqa: BLE001 - a program at 100 % is better than none
        return 1.0
