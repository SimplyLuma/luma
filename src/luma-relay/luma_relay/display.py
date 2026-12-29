"""The scale at which a Windows program has to draw itself."""
from __future__ import annotations

import math
from pathlib import Path


def _library() -> Path | None:
    """What tells the desktop that a program draws at the display's scale itself (patches/mutter/0078)."""
    return next(iter(sorted(Path("/usr/lib64").glob("mutter-*/libluma-x11-scale.so"))), None)


def display_scale() -> int:
    """How large programs draw: 1, or the largest scale of the displays, rounded up.

    Windows programs are X11 windows, which the desktop enlarges. Those of a
    program started with environment() are taken as they are, or made smaller
    where the display's scale is less.
    """
    if _library() is None:
        return 1
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        logical = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
            "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()[2]
        # A hair over 1 or 2 is a rounding of the display's size, not a wish.
        return min(4, max(1, math.ceil(max(item[2] for item in logical) - 0.05)))
    except Exception:  # noqa: BLE001 - a program at 100 % is better than none
        return 1


def environment(scale: int) -> dict[str, str]:
    """What a program that draws at this scale is started with."""
    library = _library()
    if scale <= 1 or library is None:
        return {}
    return {"LUMA_X11_SCALE": str(scale), "LD_PRELOAD": str(library)}
