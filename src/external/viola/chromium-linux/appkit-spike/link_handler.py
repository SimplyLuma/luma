# SPDX-License-Identifier: GPL-3.0-only
"""Which app opens links of a scheme: its real name and icon, from the desktop.

Runs where the desktop's applications are: in the private display's owner
(viola_host.py) for the sandboxed browser, else in the browser itself.
"""
import os
from pathlib import Path
import re

SCHEME = re.compile(r'[a-z][a-z0-9+.-]{1,63}\Z')
ICON_NAME = re.compile(r'[A-Za-z0-9_.+-]{1,255}\Z')
ICON_SIZE = 96
MAX_ICON_FILE = 4 * 1024 * 1024


def valid_scheme(scheme):
    return isinstance(scheme, str) and bool(SCHEME.fullmatch(scheme))


def clean_name(name):
    """One line a person can read; never the shape of the sentence around it."""
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in name or '').split())[:60]


def _roots():
    home = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    shared = os.environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share'
    return [home, *(Path(entry) for entry in shared.split(':') if entry.startswith('/'))]


def icon_file(icon, theme='hicolor'):
    """The picture file of a desktop entry's icon, or None."""
    from gi.repository import Gio
    if isinstance(icon, Gio.FileIcon):
        path = icon.get_file().get_path()
        return Path(path) if path and Path(path).is_file() else None
    names = [name for name in icon.get_names() if ICON_NAME.fullmatch(name)] if isinstance(icon, Gio.ThemedIcon) else []
    sizes = ('scalable', '128x128', '96x96', '256x256', '64x64', '512x512', '48x48', '1024x1024')
    for name in names:
        if name.endswith('-symbolic'):
            continue
        for root in _roots():
            for folder in dict.fromkeys((theme, 'hicolor')):
                if not ICON_NAME.fullmatch(folder):
                    continue
                for size in sizes:
                    for ending in ('.svg', '.png'):
                        path = root / 'icons' / folder / size / 'apps' / (name + ending)
                        if path.is_file():
                            return path
            for ending in ('.svg', '.png'):
                path = root / 'pixmaps' / (name + ending)
                if path.is_file():
                    return path
    return None


def icon_png(icon):
    from gi.repository import Gio, GLib
    try:
        source = Gio.SettingsSchemaSource.get_default()
        known = source and source.lookup('org.gnome.desktop.interface', True)
        theme = Gio.Settings.new('org.gnome.desktop.interface').get_string('icon-theme') if known else 'hicolor'
        path = icon_file(icon, theme)
        if path is None or path.stat().st_size > MAX_ICON_FILE:
            return b''
        from gi.repository import GdkPixbuf
        picture = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), ICON_SIZE, ICON_SIZE, True)
        return bytes(picture.save_to_bufferv('png', [], [])[1])
    except (GLib.Error, OSError):
        return b''


def find(scheme):
    """(there is one, its name, its icon as PNG)."""
    if not valid_scheme(scheme):
        raise ValueError('The link type is invalid.')
    from gi.repository import Gio
    app = Gio.AppInfo.get_default_for_uri_scheme(scheme)
    if app is None:
        return False, '', b''
    icon = app.get_icon()
    return True, clean_name(app.get_display_name() or app.get_name()), icon_png(icon) if icon else b''
