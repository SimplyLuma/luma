#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Two presses within 100 ms leave no timer behind (patch 0020).

GtkDragSource starts a timer at each press. One it forgets fires after the
drag source is freed and writes into that memory.
"""
import ctypes
import gc

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk  # noqa: E402

glib = ctypes.CDLL('libglib-2.0.so.0')
find = glib.g_main_context_find_source_by_user_data
find.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
find.restype = ctypes.c_void_p

Gtk.init()
source = Gtk.DragSource()
address = hash(source)  # PyGObject: the address of the object
gone = []
source.weak_ref(lambda: gone.append(True))
source.emit('begin', None)
assert find(None, address), 'a press starts no timer'
source.emit('begin', None)
del source
gc.collect()
assert gone, 'the drag source is still there'
# Only the address is compared, nothing is read there.
assert not find(None, address), 'a timer of the first press still knows the freed drag source'
print('PASS drag source: no timer after two quick presses')
