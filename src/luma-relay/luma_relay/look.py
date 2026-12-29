"""How Windows programs look: smooth text, dark or light, the display's scale.

Written into the program's own registry before each start, so a change in
Settings is there the next time it opens.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

from .fonts import SUBSTITUTES
from .prefix_registry import set_values

def _desktop() -> tuple[bool, float]:
    """(dark, how large programs have to draw themselves); light and 1.0 when the desktop doesn't say.

    Windows programs are X11 windows. The desktop enlarges those itself, so a
    program that did it too would be twice too large. Only with the desktop's
    "xwayland-native-scaling" they draw at the display's scale, rounded up.
    """
    dark, scale = False, 1.0
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        dark = Gio.Settings.new("org.gnome.desktop.interface").get_string("color-scheme") == "prefer-dark"
        if "xwayland-native-scaling" in Gio.Settings.new("org.gnome.mutter").get_strv("experimental-features"):
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            logical = bus.call_sync(
                "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig",
                "GetCurrentState", None, None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None).unpack()[2]
            scale = float(math.ceil(max(item[2] for item in logical)))
    except Exception:  # noqa: BLE001 - a plain look is better than no program
        pass
    return dark, scale


def _write(path: Path, changes: list[tuple[str, dict[str, str]]]) -> None:
    old = text = path.read_text(encoding="utf-8", errors="surrogateescape")
    for section, values in changes:
        text = set_values(text, section, values)
    if text != old:
        temporary = path.with_name(f".{path.name}.luma")
        temporary.write_text(text, encoding="utf-8", errors="surrogateescape")
        os.replace(temporary, path)


def apply(prefix: Path) -> None:
    dark, scale = _desktop()
    light = f"dword:{0 if dark else 1:08x}"
    try:
        _write(prefix / "user.reg", [
            (r"Control Panel\Desktop", {
                "FontSmoothing": '"2"', "FontSmoothingType": "dword:00000001",
                "FontSmoothingGamma": "dword:00000578", "FontSmoothingOrientation": "dword:00000001",
                "LogPixels": f"dword:{max(96, min(480, round(96 * scale))):08x}"}),
            # A program that crashed is told about in our words, not by Wine's debugger.
            (r"Software\Wine\WineDbg", {"ShowCrashDialog": "dword:00000000"}),
            (r"Software\Microsoft\Windows\CurrentVersion\ThemeManager", {"ThemeActive": '"1"'}),
            (r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
             {"AppsUseLightTheme": light, "SystemUsesLightTheme": light}),
        ])
        _write(prefix / "system.reg", [
            (r"Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes",
             {name: f'"{font}"' for name, font in SUBSTITUTES.items()}),
        ])
    except OSError:
        pass
