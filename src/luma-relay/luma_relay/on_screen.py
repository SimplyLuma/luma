"""Which X11 windows there are: Windows programs have those, and nothing else says when one has opened."""
from __future__ import annotations

import ctypes
import ctypes.util


def windows() -> set[int] | None:
    """The desktop's own list (_NET_CLIENT_LIST), None when it can't be read."""
    try:
        x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    except OSError:
        return None
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    for function in (x11.XDefaultRootWindow, x11.XCloseDisplay, x11.XFree):
        function.argtypes = [ctypes.c_void_p]
    pointer = ctypes.POINTER
    x11.XGetWindowProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
        pointer(ctypes.c_ulong), pointer(ctypes.c_int), pointer(ctypes.c_ulong), pointer(ctypes.c_ulong),
        pointer(ctypes.c_void_p)]
    display = x11.XOpenDisplay(None)
    if not display:
        return None
    try:
        kind, width = ctypes.c_ulong(), ctypes.c_int()
        count, left, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        x11.XGetWindowProperty(
            display, x11.XDefaultRootWindow(display), x11.XInternAtom(display, b"_NET_CLIENT_LIST", 0), 0, 4096, 0, 0,
            ctypes.byref(kind), ctypes.byref(width), ctypes.byref(count), ctypes.byref(left), ctypes.byref(data))
        if not data:
            return set()
        found = set(ctypes.cast(data, pointer(ctypes.c_ulong))[:count.value]) if width.value == 32 else set()
        x11.XFree(data)
        return found
    finally:
        x11.XCloseDisplay(display)
