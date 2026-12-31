"""Which X11 windows there are: Windows programs have those, and nothing else says when one has opened."""
from __future__ import annotations

import ctypes
import ctypes.util


_ignore = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda _display, _error: 0)


def _library() -> ctypes.CDLL | None:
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
    x11.XGetClassHint.argtypes = [ctypes.c_void_p, ctypes.c_ulong, pointer(_Class)]
    x11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, pointer(_Message)]
    return x11


class _Class(ctypes.Structure):
    _fields_ = [("name", ctypes.c_void_p), ("kind", ctypes.c_void_p)]


class _Message(ctypes.Structure):
    """XClientMessageEvent; the last field is there because every event has this size."""
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("sent", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message", ctypes.c_ulong), ("format", ctypes.c_int), ("data", ctypes.c_long * 5),
                ("rest", ctypes.c_long * 24)]


def windows() -> set[int] | None:
    """The desktop's own list (_NET_CLIENT_LIST), None when it can't be read."""
    if (x11 := _library()) is None:
        return None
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
        found = set(ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[:count.value]) if width.value == 32 else set()
        x11.XFree(data)
        return found
    finally:
        x11.XCloseDisplay(display)


def bring_forward(kind: str) -> bool:
    """Put the windows of one program in front, as its icon in the Dock does. Only for what the person just asked for."""
    x11, found = _library(), windows()
    if x11 is None or not found or not (display := x11.XOpenDisplay(None)):
        return False
    brought = False
    try:
        x11.XSetErrorHandler(_ignore)  # a window may close at any time
        for window in sorted(found):
            names = _Class()
            if not x11.XGetClassHint(display, window, ctypes.byref(names)):
                continue
            its = ctypes.string_at(names.kind).decode("utf-8", "replace") if names.kind else ""
            for text in (names.name, names.kind):
                if text:
                    x11.XFree(text)
            if its.lower() != kind:
                continue
            client_message, from_a_dock, to_the_desktop = 33, 2, 0x180000
            message = _Message(type=client_message, window=window, format=32,
                               message=x11.XInternAtom(display, b"_NET_ACTIVE_WINDOW", 0))
            message.data[0] = from_a_dock
            x11.XSendEvent(display, x11.XDefaultRootWindow(display), 0, to_the_desktop, ctypes.byref(message))
            brought = True
        return brought
    finally:
        x11.XCloseDisplay(display)
