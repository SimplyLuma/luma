"""The scale of the display a Windows program will open on."""
from __future__ import annotations


def display_scale() -> float:
    """The primary display's scale, 1.0 when the desktop does not say."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        )
        _serial, _monitors, logical, _properties = reply.unpack()
    except Exception:  # noqa: BLE001 - a program at 100 % is better than none
        return 1.0
    if not logical:
        return 1.0
    primary = next((item for item in logical if item[4]), logical[0])
    return float(primary[2]) or 1.0
