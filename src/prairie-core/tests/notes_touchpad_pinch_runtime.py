# SPDX-License-Identifier: Apache-2.0
"""A touchpad pinch (a Type Cover's) zooms the note through the same path as a two-finger pinch on the
screen, anchored at the pointer (touch rig: real mutter, real pointer).

Mutter's remote desktop sends no touchpad gestures, so the pinch is a real GdkTouchpadEvent built here and
queued with gdk_display_put_event: from there on it goes the way a compositor's pinch goes (GTK's pointer
focus, propagation, GestureZoom, the touch router). GTK sends a touchpad gesture to the pointer's focus,
so the pointer moves over the note first, as it does on a device.
"""
import ctypes
import math
import unittest

from gi.repository import Gdk, GLib
import notes_touch_runtime as T
from notes_ink_runtime import pump

_gobject = ctypes.CDLL('libgobject-2.0.so.0')
_gtk = ctypes.CDLL('libgtk-4.so.1')
_gobject.g_type_create_instance.restype = ctypes.c_void_p
_gobject.g_type_create_instance.argtypes = [ctypes.c_size_t]
_gobject.g_object_ref.restype = ctypes.c_void_p
_gobject.g_object_ref.argtypes = [ctypes.c_void_p]
_gtk.gdk_touchpad_event_get_type.restype = ctypes.c_size_t
_gtk.gdk_display_put_event.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_gtk.gdk_event_unref.argtypes = [ctypes.c_void_p]


class _TouchpadEvent(ctypes.Structure):
    """GdkTouchpadEvent (gdk/gdkeventsprivate.h, GTK 4.22)."""
    _fields_ = [('g_class', ctypes.c_void_p), ('ref_count', ctypes.c_int), ('event_type', ctypes.c_int),
                ('surface', ctypes.c_void_p), ('device', ctypes.c_void_p), ('time', ctypes.c_uint32),
                ('flags', ctypes.c_uint16), ('sequence', ctypes.c_void_p), ('state', ctypes.c_int),
                ('phase', ctypes.c_int8), ('n_fingers', ctypes.c_int8), ('x', ctypes.c_double),
                ('y', ctypes.c_double), ('dx', ctypes.c_double), ('dy', ctypes.c_double),
                ('angle_delta', ctypes.c_double), ('scale', ctypes.c_double)]


def _pinch_event(surface, device, t, phase, x, y, scale):
    p = _gobject.g_type_create_instance(_gtk.gdk_touchpad_event_get_type())
    ev = _TouchpadEvent.from_address(p)
    ev.ref_count = 1
    ev.event_type = int(Gdk.EventType.TOUCHPAD_PINCH)
    ev.surface = _gobject.g_object_ref(hash(surface))    # hash() of a PyGObject wrapper: its C pointer
    ev.device = _gobject.g_object_ref(hash(device))
    ev.time, ev.phase, ev.n_fingers = t, int(phase), 2
    ev.x, ev.y, ev.scale = x, y, scale
    return p


class TouchpadPinch(T.TouchTest):
    def move_pointer(self, x, y):
        rig = T.RIG
        rig._call('org.gnome.Mutter.RemoteDesktop', rig.rd_session, 'org.gnome.Mutter.RemoteDesktop.Session',
                  'NotifyPointerMotionAbsolute', GLib.Variant('(sdd)', (rig.stream, float(x), float(y))), None)
        pump(.2)

    def touchpad_pinch(self, at, to):
        display = self.w.get_display()
        device, surface = display.get_default_seat().get_pointer(), self.w.get_surface()
        phase = Gdk.TouchpadGesturePhase
        steps = [(phase.BEGIN, 1.0)] + [(phase.UPDATE, 1.0 + (to - 1.0) * k / 20) for k in range(1, 21)]
        steps.append((phase.END, to))
        t = 1000
        for ph, scale in steps:
            event = _pinch_event(surface, device, t, ph, at[0], at[1], scale)
            _gtk.gdk_display_put_event(hash(display), event)
            _gtk.gdk_event_unref(event)
            t += 11
            pump(.02)
        pump(.6)

    def check(self, layout):
        if layout != 'scroll':
            self.w._set_ink_layout(layout)
            pump(.6)
        if self.ink.frame.zoom != 1.0:
            self.ink.set_zoom(1.0)
            pump(.4)
        mx, my = self.middle_of_note()
        # off the middle (the zoom holds the pointer, not the middle), where 160 % has room to hold it
        at = (mx + 40, my - 60)
        self.move_pointer(at[0] - 20, at[1])          # (the first motion gives the window the pointer)
        self.move_pointer(*at)
        before, z0 = self.state(), self.ink.frame.zoom
        held = self.ink.sheet_point(*self.frame_xy(*at))
        self.touchpad_pinch(at, 1.6)
        want = self.ink.settle_zoom(z0 * 1.6)
        self.assertAlmostEqual(self.ink.frame.zoom, want, delta=0.05 * want, msg=f'{layout}: a touchpad pinch did not zoom')
        self.assertEqual(self.state(), before, 'a touchpad pinch changed the note')
        frame = self.ink.frame
        fx, fy = frame.from_sheet(held[0] + frame.offset[0], held[1] + frame.offset[1])
        now = self.win(frame, fx - frame.lag[0], fy - frame.lag[1])
        self.assertLess(math.hypot(now[0] - at[0], now[1] - at[1]), 12,
                        f'{layout}: the point under the pointer moved away: {now} vs {at}')
        self.assertFalse(self.page.view.is_focus(), 'a touchpad pinch focused the text')
        self.assertIsNone(frame.pinch_from)

    def test_touchpad_pinch_zooms_canvas_at_the_pointer(self):
        self.check('canvas')

    def test_touchpad_pinch_zooms_scroll_at_the_pointer(self):
        self.check('scroll')

    def test_touchpad_pinch_zooms_pages_at_the_pointer(self):
        self.check('pages')

    # Ctrl and the wheel, the pointer still
    def wheel(self, steps):
        rig, name, iface = T.RIG, 'org.gnome.Mutter.RemoteDesktop', 'org.gnome.Mutter.RemoteDesktop.Session'
        key = lambda down: rig._call(name, rig.rd_session, iface, 'NotifyKeyboardKeycode',
                                     GLib.Variant('(ub)', (29, down)), None)
        for _ in range(2):                           # mutter adds its keyboard with the first key, GTK binds it later
            key(True)
            pump(.1)
            key(False)
            pump(.1)
        key(True)
        pump(.1)
        for _ in range(abs(steps)):
            rig._call(name, rig.rd_session, iface, 'NotifyPointerAxisDiscrete',
                      GLib.Variant('(ui)', (0, -1 if steps > 0 else 1)), None)
            pump(.012)                               # a quick turn: steps between a layout and the next motion
        key(False)
        pump(.5)

    def check_wheel(self, layout):
        if layout != 'scroll':
            self.w._set_ink_layout(layout)
            pump(.6)
        mx, my = self.middle_of_note()
        at = (mx + 40, my - 60)
        self.move_pointer(at[0] - 20, at[1])
        self.move_pointer(*at)
        if layout != 'canvas':
            self.ink.set_zoom(2.0)                       # wider than the window: narrower, it stays centred
            pump(.6)
        z0, held = self.ink.frame.zoom, self.ink.sheet_point(*self.frame_xy(*at))
        self.wheel(12)
        self.assertGreater(self.ink.frame.zoom, z0 * 1.5, f'{layout}: Ctrl and the wheel did not zoom')
        now = self.ink.sheet_point(*self.frame_xy(*at))
        off = [(a - b) * self.ink.frame.scale for a, b in zip(now, held)]
        self.assertLess(math.hypot(*off), 4, f'{layout}: the point under the pointer moved by {off} px')

    def test_ctrl_wheel_zooms_canvas_at_the_still_pointer(self):
        self.check_wheel('canvas')

    def test_ctrl_wheel_zooms_scroll_at_the_still_pointer(self):
        self.check_wheel('scroll')

    def test_ctrl_wheel_zooms_pages_at_the_still_pointer(self):
        self.check_wheel('pages')


def load_tests(loader, _tests, _pattern):
    """Only this module's tests (TouchTest's own run in notes_touch_runtime)."""
    names = [n for n in vars(TouchpadPinch) if n.startswith('test_')]
    return unittest.TestSuite(TouchpadPinch(n) for n in sorted(names))


if __name__ == '__main__':
    unittest.main()
