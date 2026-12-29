"""How Windows programs look: Luma's typeface, smooth text, dark or light, the display's scale.

Written into the program's own registry before each start, so a change in
Settings is there the next time it opens.
"""
from __future__ import annotations

import os
from pathlib import Path

from .prefix_registry import set_values

#: Figtree is within 3 % of Tahoma's width, so labels keep their room.
FONTS = ("MS Shell Dlg", "MS Shell Dlg 2", "Tahoma", "MS Sans Serif", "Microsoft Sans Serif", "Segoe UI",
         "Segoe UI Variable", "MS UI Gothic")
TYPEFACE = "Figtree"


def _desktop() -> tuple[bool, float]:
    """(dark, scale of the primary display); light at 100 % when the desktop doesn't say."""
    dark, scale = False, 1.0
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        dark = Gio.Settings.new("org.gnome.desktop.interface").get_string("color-scheme") == "prefer-dark"
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        logical = bus.call_sync(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig",
            "GetCurrentState", None, None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None).unpack()[2]
        scale = float(next((item for item in logical if item[4]), logical[0])[2]) or 1.0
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
                "FontSmoothing": '"2"', "FontSmoothingType": "dword:00000002",
                "FontSmoothingGamma": "dword:00000578", "FontSmoothingOrientation": "dword:00000001",
                "LogPixels": f"dword:{max(96, min(480, round(96 * scale))):08x}"}),
            (r"Software\Microsoft\Windows\CurrentVersion\ThemeManager", {"ThemeActive": '"1"'}),
            (r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
             {"AppsUseLightTheme": light, "SystemUsesLightTheme": light}),
        ])
        _write(prefix / "system.reg", [
            (r"Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes",
             {name: f'"{TYPEFACE}"' for name in FONTS}),
        ])
    except OSError:
        pass
