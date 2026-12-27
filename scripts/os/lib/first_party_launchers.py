#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""Hide the image's launcher of a first-party app while its Flatpak is missing.

The apps in first-party-app-roles.json run from their signed system Flatpak,
whose export replaces the launcher in /usr. Without the Flatpak the launcher in
/usr is what a desktop finds: an app the person removed stays in the Dock and
in search, and opens a repair window or an old native copy with its own data.
TryExec is the desktop entry key for this: with its program missing, the entry
does not exist, and it is back when the app is. It is written when the image is
composed, because only an image with the role contract installs those Flatpaks.
"""
import argparse
import json
from pathlib import Path
import shlex

EXPORTS = '/var/lib/flatpak/exports/bin'
FOLDERS = ('usr/share/applications', 'usr/share/luma/desktop-overrides/applications')
GROUP = '[Desktop Entry]'


def main_group(text):
    """(line number of each key of the [Desktop Entry] group, its last line + 1)."""
    lines = text.splitlines()
    start = lines.index(GROUP)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('[')), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    keys = {}
    for number in range(start + 1, end):
        key, equals, value = lines[number].partition('=')
        if equals and not key.startswith('#'):
            keys.setdefault(key.strip(), value.strip())
    return keys, end


def program(keys):
    words = shlex.split(keys.get('Exec', ''))
    return Path(words[0]).name if words else ''


def compose(root):
    """Give every launcher of a first-party app its TryExec; the changed files."""
    contract = json.loads((root / 'usr/share/luma/first-party-app-roles.json').read_text())
    apps = sorted(contract['roles'])
    entries = {}
    for folder in FOLDERS:
        for path in sorted((root / folder).glob('*.desktop')):
            keys, end = main_group(path.read_text())
            entries[path] = keys, end
    # An app's other launchers (viola-browser.desktop, Depot's Software Update)
    # start the same program, so they go with it.
    programs = {}
    for app in apps:
        native = root / FOLDERS[0] / f'{app}.desktop'
        if native in entries and program(entries[native][0]):
            owner = programs.setdefault(program(entries[native][0]), app)
            if owner != app:
                raise ValueError(f'{owner} and {app} start the same program')
    changed = []
    for path, (keys, end) in entries.items():
        app = path.stem if path.stem in contract['roles'] else programs.get(program(keys))
        # The entry that a link falls back to while the app is missing says so
        # itself (missing_app); it is never shown.
        if app is None or keys.get('X-Luma-Without-App') == 'true':
            continue
        if 'TryExec' in keys:
            raise ValueError(f'{path.name} already has a TryExec')
        lines = path.read_text().splitlines()
        lines.insert(end, f'TryExec={EXPORTS}/{app}')
        path.write_text('\n'.join(lines) + '\n')
        changed.append(path)
    return changed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/'))
    for output in compose(parser.parse_args().root):
        print(output)
