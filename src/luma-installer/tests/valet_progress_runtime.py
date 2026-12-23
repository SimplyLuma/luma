# SPDX-License-Identifier: Apache-2.0
"""Valet's progress fills its whole control, behind the words: measured as painted,
in the desktop ticket and on the phone page, in every surface treatment.

With a directory as the argument, a picture of each window is saved there."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import gi
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

from luma_installer.installer import InstallerWindow
from luma_installer.model import PackageReport

FRACTION = 0.4
INSET = 24  # past the corner radius, short of the words
# (page, window width, the control's name, its height: the bar's own on the phone page)
PAGES = (('desktop', 820, 'vl-progress', 42), ('phone', 360, 'vl-phone-progress', None))
pictures = Path(sys.argv[1]) if len(sys.argv) > 1 else None
failures = []


def settle(seconds=0.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.005)


def named(widget, name):
    if widget.get_name() == name and widget.get_mapped():
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = named(child, name)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def painted(widget, scale=1):
    width, height = widget.get_width(), widget.get_height()
    paintable = Gtk.WidgetPaintable.new(widget)
    for _attempt in range(50):  # a busy machine may not have drawn the first frame yet
        snapshot = Gtk.Snapshot()
        snapshot.scale(scale, scale)
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None:
            break
        widget.queue_draw()
        settle(0.1)
    assert node is not None, 'the window was never drawn'
    return widget.get_native().get_renderer().render_texture(
        node, Graphene.Rect().init(0, 0, width * scale, height * scale))


def pixels(widget):
    texture = painted(widget)
    data, stride = Gdk.TextureDownloader.new(texture).download_bytes()
    data = data.get_data()
    return lambda x, y: data[y * stride + x * 4:y * stride + x * 4 + 4]


def columns(widget):
    """The painted tones down the filled and the empty side, clear of the words."""
    at = pixels(widget)
    return [[at(x, y) for y in range(widget.get_height())] for x in (INSET, widget.get_width() - INSET)]


def stands_out(window, control):
    """How far the empty side is from the surface beside the control, in its strongest channel."""
    ok, bounds = control.compute_bounds(window)
    assert ok
    at, middle = pixels(window), int(bounds.get_y() + bounds.get_height() / 2)
    end = int(bounds.get_x() + bounds.get_width())
    return max(abs(a - b) for a, b in zip(at(end - INSET, middle), at(end + 3, middle)))


app = Adw.Application(application_id='org.projectluma.ValetProgressTest')
assert app.register(None)
Gtk.Settings.get_default().set_property('gtk-enable-animations', False)
appearance = Gio.Settings.new('org.project_luma.shell-state')
report = PackageReport(Path('/owned/download.apk'), 'android', 'Crossy Road', 'Android application',
                       1234, 'a' * 64, 'arm64-v8a', version='7.2.0')
with patch('luma_installer.installer.iter_records', return_value=[]), \
     patch.object(InstallerWindow, '_start_inspection'):
    for treatment in ('light', 'dark', 'frost', 'glass'):
        appearance.set_string('surface-treatment', treatment)
        for page, width, name, wanted in PAGES:
            os.environ['LUMA_FORM_FACTOR'] = page
            window = InstallerWindow(app, path=report.path)
            window.inspected(report)
            window.set_default_size(width, 640)
            window.present()
            window.card.set_progress_label('Installing Crossy Road')
            window.card.set_phase('working', 'Installing…', '', FRACTION)
            settle()
            control = named(window, name)
            assert control is not None, f'{treatment} {page}: no progress on screen'
            filled, empty = columns(control)
            height = control.get_height()
            fill = filled.count(filled[height // 2])
            print(f'{treatment} {page} (+{stands_out(window, control)}): control {control.get_width()}x{height}, fill {fill} high')
            # The control's own ring may shade its first and last row.
            if fill < height - 2:
                failures.append(f'{treatment} {page}: the fill is {fill} of {height} px')
            if wanted not in (None, height):
                failures.append(f'{treatment} {page}: the control is {height} px high, not {wanted}')
            if len(set(empty[2:-2])) != 1:
                failures.append(f'{treatment} {page}: a thinner line is outlined behind the words')
            if filled[height // 2] == empty[height // 2]:
                failures.append(f'{treatment} {page}: the fill does not show')
            if page == 'desktop' and stands_out(window, control) < 8:
                failures.append(f'{treatment} {page}: the control does not stand out from its surface')
            if pictures is not None:
                painted(window, 2).save_to_png(str(pictures / f'{treatment}-{page}.png'))
            window.close()
            settle(0.05)
if failures:
    raise SystemExit('FAIL\n' + '\n'.join(failures))
print('PASS: the progress fills its control in every treatment, on desktop and phone')
