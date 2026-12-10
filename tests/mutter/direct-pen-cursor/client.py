#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# client.py MODE: a maximized GTK 4 window for the pen cursor test.
#   none     the content asks for no cursor
#   default  the content inherits the default cursor (control: a cursor shows)
#   notes    like Notes' PenCursor: no cursor of its own, hidden from the pen's
#            first enter/motion event on (appkit pen_cursor.py behaviour)
# SIGUSR1 blocks the main loop for 2.5 s (a client slow to answer proximity_in).
import gi, signal, sys, time
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk
mode = sys.argv[1] if len(sys.argv) > 1 else 'none'
w = Gtk.Window(title='pen cursor test (%s)' % mode)
area = Gtk.DrawingArea()
if mode == 'none':
    area.set_cursor_from_name('none')
if mode == 'notes':
    def motion(controller, *_):
        event = controller.get_current_event()
        tool = event.get_device_tool() if event else None
        if tool is not None and tool.get_tool_type() != Gdk.DeviceToolType.MOUSE:
            area.set_cursor_from_name('none')
    c = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    c.connect('enter', motion)
    c.connect('motion', motion)
    area.add_controller(c)
w.set_child(area)
w.maximize()
w.present()
def busy():
    time.sleep(2.5)
    return GLib.SOURCE_CONTINUE
GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGUSR1, busy)
GLib.MainLoop().run()
