#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""GTK's stock maximized state on a Wayland compositor that is not Luma's.

Luma's compositor advertises luma_window_shape_manager_v1 and gives maximized
and tiled windows an inset work area, so there they keep the LumaUI frame and
its shadow extents (0017). A compositor without it puts a maximized window
edge to edge, and some draw the surface at the tile without the geometry
offset, so GTK must drop the frame there. A headless weston, which has no such
global, stands in for those compositors. The application sheet below asks for
Luma's frame in every state, as the LumaUI sheets do; GTK's own stock rules
must still win while the window is maximized.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

runtime = tempfile.mkdtemp(prefix='gtk-edge-states-')
os.chmod(runtime, 0o700)
os.environ['XDG_RUNTIME_DIR'] = runtime
os.environ['WAYLAND_DISPLAY'] = 'gtk-edge-states'
os.environ['GDK_BACKEND'] = 'wayland'
os.environ.setdefault('GSK_RENDERER', 'cairo')
weston = subprocess.Popen(
    ['weston', '--backend=headless', '--renderer=pixman', '--shell=desktop',
     '--socket=gtk-edge-states', '--width=1600', '--height=1000',
     '--idle-time=0', '--no-config'],
    stdout=subprocess.DEVNULL, stderr=open(os.path.join(runtime, 'weston.log'), 'w'))
socket = os.path.join(runtime, 'gtk-edge-states')
deadline = time.monotonic() + 20
while not os.path.exists(socket):
    if weston.poll() is not None or time.monotonic() > deadline:
        sys.stderr.write(open(os.path.join(runtime, 'weston.log')).read())
        raise SystemExit('weston did not start')
    time.sleep(.05)

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('GdkWayland', '4.0')
from gi.repository import Gdk, GdkWayland, GLib, Gtk


def settle(seconds=.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def wait_for(predicate, what):
    end = time.monotonic() + 10
    while not predicate():
        if time.monotonic() > end:
            raise SystemExit(f'timed out waiting for {what}')
        settle(.05)
    settle()


try:
    Gtk.init()
    display = Gdk.Display.get_default()
    assert isinstance(display, GdkWayland.WaylandDisplay), display
    assert not display.query_registry('luma_window_shape_manager_v1')
    window = Gtk.Window(title='Stock maximized state off Luma')
    window.add_css_class('luma-no-native-surfaces')
    window.set_titlebar(Gtk.HeaderBar())
    window.set_child(Gtk.Label(label='Stock maximized state off Luma'))
    window.set_default_size(360, 240)
    css = Gtk.CssProvider()
    css.load_from_string('''
    window.csd, window.csd.maximized, window.csd.tiled {
      margin: 0; border-radius: 20px; box-shadow: 0 8px 24px rgba(0,0,0,.6); }
    ''')
    Gtk.StyleContext.add_provider_for_display(
        display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    window.present()
    wait_for(window.get_mapped, 'the window to map')

    observed = {'floating': tuple(window.get_surface_transform())}
    assert all(value >= 6 for value in observed['floating']), observed
    window.maximize()
    wait_for(window.is_maximized, 'the compositor to maximize the window')
    observed['maximized'] = tuple(window.get_surface_transform())
    assert observed['maximized'] == (0.0, 0.0), (
        'A maximized window off Luma kept shadow extents', observed)
    window.unmaximize()
    wait_for(lambda: not window.is_maximized(), 'the window to restore')
    observed['restored'] = tuple(window.get_surface_transform())
    assert observed['restored'] == observed['floating'], observed
    window.destroy()
    settle()
    print(json.dumps({'status': 'PASS', 'observed_native_shadow_origins': observed},
                     sort_keys=True))
finally:
    weston.terminate()
    try:
        weston.wait(10)
    except subprocess.TimeoutExpired:
        weston.kill()
    shutil.rmtree(runtime, ignore_errors=True)
