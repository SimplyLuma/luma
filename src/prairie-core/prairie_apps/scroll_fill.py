# SPDX-License-Identifier: Apache-2.0
"""A long list whose rows are made as the person gets to them.

A row costs a millisecond or two to make, style and lay out, so a few hundred
of them held up the window that shows forty. The rows that fit are made at
once, the next ones before scrolling reaches the last; `finish` makes the rest
for something that needs a row it can't see.

    fill.clear()                # before the old rows are removed
    fill.start(makers)          # each appends its own row, in order
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

FIRST, MORE = 40, 30
BEHIND = 10     # rows made at a time while nothing else is to do


class ScrollFill:
    """`whole` says whether the rest is also made behind the first picture, a few
    rows at a time: for a list something beside it reads, as a phone's A to Z."""

    def __init__(self, scroll: Gtk.ScrolledWindow, whole: Callable[[], bool] = lambda: False) -> None:
        self._whole = whole
        self._makers: list[Callable[[], object]] = []
        self._source = 0
        self._keep = 0
        self.made = 0
        self._scroll, self._adjustment = scroll, scroll.get_vadjustment()
        for signal in ("changed", "value-changed"):
            self._adjustment.connect(signal, self._look)

    @property
    def waiting(self) -> bool:
        return self.made < len(self._makers)

    def clear(self) -> None:
        """The rows go. A list that is scrolled gets as many again, so it keeps its place."""
        if self._source:
            GLib.source_remove(self._source)
        self._keep = self.made if self._adjustment.get_value() > 0 else 0
        self._source, self._makers, self.made = 0, [], 0

    def start(self, makers: Iterable[Callable[[], object]], first: int = 0) -> None:
        """Make the first rows; at least `first` of them."""
        self._makers = list(makers)
        self._make(max(FIRST, first, self._keep))
        self._look()

    def finish(self) -> None:
        self._make(len(self._makers))

    def _make(self, count: int) -> None:
        makers = self._makers[self.made:self.made + count]
        self.made += len(makers)  # first: a maker may look here again
        for make in makers:
            make()

    def _look(self, *_args: object) -> None:
        """Fewer than two screens left below: make more, once this frame is done."""
        page = self._adjustment.get_page_size()
        if not self.waiting or self._source or page <= 0:
            return
        # Measured, because the adjustment knows new rows only after the next frame.
        content = self._scroll.get_child()
        height = content.measure(Gtk.Orientation.VERTICAL, content.get_width()).natural
        if height - self._adjustment.get_value() - page < 2 * page:
            self._source = GLib.idle_add(self._more, MORE)
        elif self._whole():
            self._source = GLib.idle_add(self._more, BEHIND, priority=GLib.PRIORITY_LOW)

    def _more(self, count: int) -> bool:
        self._source = 0
        self._make(count)
        self._look()
        return GLib.SOURCE_REMOVE
