# SPDX-License-Identifier: Apache-2.0
"""Signal handlers that don't keep the widget they belong to.

A widget holds its children, controllers and adjustments in C, and each of
those holds its Python handlers. A handler that holds the widget closes a
circle Python's collector can't see (the link from widget to child is C's), so
the widget and everything in it stay in memory after it leaves the window.

A kit widget therefore connects to anything it owns through ``weakly``. The
handler runs for as long as the widget exists. Connecting to the widget itself
(``self.connect``) needs none of this.

The weak reference is the widget's own (``GObject.weak_ref``). Python's
``weakref`` is no use here: the Python object of a widget that only GTK holds
goes, and a new one with the same attributes comes back when it is needed.
"""
from __future__ import annotations

import inspect
import weakref
from collections.abc import Callable, Iterator

from gi.repository import GObject


def ref(owner: object) -> Callable[[], object | None]:
    """A weak reference to a widget, or to any other object."""
    return owner.weak_ref() if isinstance(owner, GObject.Object) else weakref.ref(owner)


def method_ref(method: Callable) -> Callable[[], Callable | None]:
    """The same for a bound method, as ``weakref.WeakMethod``."""
    owner, function = ref(method.__self__), method.__func__

    def bound() -> Callable | None:
        alive = owner()
        return None if alive is None else function.__get__(alive)
    return bound


def weakly(owner: object, handler: Callable | None = None) -> Callable:
    """``weakly(self._changed)``, or ``weakly(self, lambda self, *_: self.queue_draw())``."""
    if handler is None:
        if not inspect.ismethod(owner):
            raise TypeError("weakly() takes a Python method, or an owner and a handler")
        owner, handler = owner.__self__, owner.__func__
    if not isinstance(owner, GObject.Object):
        raise TypeError("weakly() is for widgets; something else is held with kept()")
    reference = ref(owner)

    def call(*args: object, **named: object) -> object:
        alive = reference()
        return None if alive is None else handler(alive, *args, **named)
    return call


def kept(owner: object, handler: Callable) -> Callable:
    """``handler`` for a signal, kept by ``owner`` instead of by the signal's source.

    For a handler that closes over the widget it serves and is connected to one of
    the widget's controllers, or to something that outlives the widget (the window,
    the bar around it). Python sees the widget holding the handler, so both go
    when the widget goes.
    """
    owner.__dict__.setdefault("_kept_handlers", []).append(handler)
    reference = weakref.ref(handler)

    def call(*args: object, **named: object) -> object:
        alive = reference()
        return None if alive is None else alive(*args, **named)
    return call


class Alive:
    """The widgets added that still exist, as ``weakref.WeakSet`` for other objects."""

    def __init__(self) -> None:
        self._references: list[Callable[[], object | None]] = []

    def add(self, widget: object) -> None:
        if widget not in self:
            self._references.append(ref(widget))

    def __iter__(self) -> Iterator:
        found = [(reference, reference()) for reference in self._references]
        self._references = [reference for reference, widget in found if widget is not None]
        return iter([widget for _reference, widget in found if widget is not None])
