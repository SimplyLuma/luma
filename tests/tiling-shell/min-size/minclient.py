#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# X11 helpers for the minimum-size trace.
#   minclient.py CLASS W H MINW MINH   a window with a minimum size in
#                                     WM_NORMAL_HINTS that changes colour every
#                                     400 ms (so it keeps drawing)
#   minclient.py --set-min XID MINW MINH   add a minimum size to another
#                                     client's WM_NORMAL_HINTS
#   minclient.py --allow XID          print _XWAYLAND_ALLOW_COMMITS of the
#                                     window and of its frame ("-" when unset)
import sys
import time
from Xlib import X, Xatom, Xutil, display

d = display.Display()


def allow(xid):
    atom = d.intern_atom("_XWAYLAND_ALLOW_COMMITS")
    win = d.create_resource_object("window", xid)

    def value(w):
        prop = w.get_full_property(atom, Xatom.CARDINAL)
        return str(prop.value[0]) if prop and len(prop.value) else "-"
    parent = win.query_tree().parent
    frame = "-" if parent.id == d.screen().root.id else value(parent)
    print(f"client={value(win)} frame={frame}")


def set_min(xid, mw, mh):
    win = d.create_resource_object("window", xid)
    old = win.get_wm_normal_hints()
    hints = {}
    if old:
        for key in ("flags", "min_width", "min_height", "max_width", "max_height", "width_inc",
                    "height_inc", "min_aspect", "max_aspect", "base_width", "base_height", "win_gravity"):
            hints[key] = getattr(old, key)
    hints["flags"] = hints.get("flags", 0) | Xutil.PMinSize
    hints["min_width"], hints["min_height"] = mw, mh
    win.set_wm_normal_hints(hints)
    d.sync()


if sys.argv[1] == "--allow":
    allow(int(sys.argv[2], 0))
    sys.exit(0)
if sys.argv[1] == "--set-min":
    set_min(int(sys.argv[2], 0), int(sys.argv[3]), int(sys.argv[4]))
    sys.exit(0)

cls, w, h, mw, mh = sys.argv[1], *map(int, sys.argv[2:6])
screen = d.screen()
colours = [0xd97757, 0x2e7d32, 0x1565c0, 0x6d4c41]
win = screen.root.create_window(0, 0, w, h, 0, screen.root_depth, X.InputOutput, X.CopyFromParent,
                                background_pixel=colours[0], event_mask=X.StructureNotifyMask | X.ExposureMask)
win.set_wm_name(cls)
win.set_wm_class(cls.lower(), cls)
win.set_wm_normal_hints(flags=Xutil.PSize | Xutil.PMinSize, width=w, height=h, min_width=mw, min_height=mh)
win.map()
d.flush()
i = 0
next_flip = time.monotonic() + 0.4
while True:
    while d.pending_events():
        d.next_event()
    if time.monotonic() >= next_flip:
        i += 1
        win.change_attributes(background_pixel=colours[i % len(colours)])
        win.clear_area()
        d.flush()
        next_flip += 0.4
    time.sleep(0.02)
