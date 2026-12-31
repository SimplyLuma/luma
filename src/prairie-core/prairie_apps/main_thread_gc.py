# SPDX-License-Identifier: Apache-2.0
"""Garbage collection on the main thread only, for a GTK program with worker threads.

Python runs its cycle collector in whichever thread happens to allocate. Every view that is rebuilt
leaves widgets in reference cycles, so a worker thread that reads contacts or places a call can be the
one that disposes of them, while the main thread uses GTK. GTK is not thread-safe: the heap is damaged
and the program dies, seconds later and somewhere else.
"""
from __future__ import annotations

import gc

_source = 0


def install() -> None:
    """Call from the main thread, once GTK is up. Reference counting works as before."""
    global _source
    if _source:
        return
    from gi.repository import GLib
    young, *_ = gc.get_threshold()
    gc.disable()
    rounds = 0

    def collect() -> bool:
        nonlocal rounds
        if gc.get_count()[0] > young:
            rounds += 1
            gc.collect(2 if rounds % 10 == 0 else 1)
        return GLib.SOURCE_CONTINUE

    _source = GLib.timeout_add_seconds(2, collect)
