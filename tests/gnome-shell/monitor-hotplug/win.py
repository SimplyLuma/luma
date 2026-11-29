# SPDX-License-Identifier: Apache-2.0
# win.py N: N GTK4 windows (the first maximized), kept open until killed.
import sys, gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib
n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
app = Gtk.Application(application_id="org.projectluma.HotplugRig")
def act(a):
    for i in range(n):
        w = Gtk.ApplicationWindow(application=a, title=f"rig {i}")
        w.set_default_size(640 + 40 * i, 420)
        w.set_child(Gtk.Label(label=f"rig window {i}"))
        if i == 0: w.maximize()
        w.present()
    a.hold()
app.connect("activate", act)
app.run([])
