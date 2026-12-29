"""How Windows programs look: smooth text, dark or light, the display's scale.

Written into the program's own registry before each start, so a change in
Settings is there the next time it opens.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from . import fonts, inside
from .display import display_scale
from .prefix import set_folders, set_values


def _dark() -> bool:
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        return Gio.Settings.new("org.gnome.desktop.interface").get_string("color-scheme") == "prefer-dark"
    except Exception:  # noqa: BLE001 - a plain look is better than no program
        return False


LARGEST_REGISTRY = 256 * 1024 * 1024


def _write(prefix: Path, name: str, changes: list[tuple[str, dict[str, str]]]) -> None:
    old = text = inside.read(prefix, name, LARGEST_REGISTRY).decode("utf-8", "surrogateescape")
    for section, values in changes:
        text = set_values(text, section, values)
    if text != old:
        inside.write(prefix, name, text.encode("utf-8", "surrogateescape"))


def set_up(prefix: Path, grants: Iterable[dict[str, Any]]) -> None:
    """Everything about this start that isn't about the program: folders, look, scale."""
    set_folders(prefix, grants)
    fonts.link_faces(prefix)
    dark, scale = _dark(), display_scale()
    light = f"dword:{0 if dark else 1:08x}"
    try:
        _write(prefix, "user.reg", [
            (r"Control Panel\Desktop", {
                "FontSmoothing": '"2"', "FontSmoothingType": "dword:00000001",
                "FontSmoothingGamma": "dword:00000578", "FontSmoothingOrientation": "dword:00000001",
                "LogPixels": f"dword:{max(96, min(480, round(96 * scale))):08x}"}),
            # A program that crashed is told about in our words, not by Wine's debugger.
            (r"Software\Wine\WineDbg", {"ShowCrashDialog": "dword:00000000"}),
            # Wine's own Wayland windows have a title bar of Wine's, and it isn't ours.
            (r"Software\Wine\Drivers", {"Graphics": '"x11"'}),
            # DirectWrite doesn't look at FontSubstitutes. Chromium takes its text from
            # there and ends when none of the typefaces it falls back to exists.
            (r"Software\Wine\Fonts\Replacements",
             {name: f'"{font}"' for name, font in fonts.SUBSTITUTES.items() if not name.startswith("MS Shell Dlg")}),
            (r"Software\Microsoft\Windows\CurrentVersion\ThemeManager", {"ThemeActive": '"1"'}),
            # Squirrel, the installer of Discord and Slack, takes it for granted and fails without.
            (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\TrayNotify",
             {}),
            (r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
             {"AppsUseLightTheme": light, "SystemUsesLightTheme": light}),
        ])
        _write(prefix, "system.reg", [
            (r"Software\Microsoft\Windows NT\CurrentVersion\Fonts", fonts.installed()),
            (r"Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes",
             {name: f'"{font}"' for name, font in fonts.SUBSTITUTES.items()}),
            (r"Software\Microsoft\Windows NT\CurrentVersion\FontLink\SystemLink", fonts.links()),
        ])
    except OSError:
        pass
