# SPDX-License-Identifier: Apache-2.0
"""What runs, waits or failed for an item, as every page shows it: the button's word and the line of
the step beside it. They follow the store in place while they are on screen, so a step never redraws
the page."""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from luma_appkit import Button, ProgressLine

from ..model import rules
from ..model.store import Store, Work
from ..pages.base import label as text

__all__ = ["follow", "progress_line", "work_button", "work_line"]


def follow(widget: Gtk.Widget, store: Store, item_id: str, moved: Callable[[Work], None]) -> None:
    """`moved(work)` for as long as `widget` is on screen."""
    stops: list = []

    def mapped(_w) -> None:
        stops.append(store.follow(item_id, moved))
        work = store.work.get(item_id)
        if work is not None:
            moved(work)

    widget.connect("map", mapped)
    widget.connect("unmap", lambda _w: stops.pop()() if stops else None)


def work_button(store: Store, item_id: str, label: str, on_click: Callable[[], None], *,
                quiet: str = "dq-act-none", **style) -> Gtk.Widget:
    """`label`, or what its item is doing (words, nothing to press), or Try again after a failure.
    `quiet` is the place's style for words in a button's stead: a row's, or the bar's (dq-bar-none)."""
    work = store.work.get(item_id)
    if work is None:
        return Button(label, on_click=on_click, **style)
    if work.failed:
        return Button("Try again", on_click=on_click, **style)
    doing = text(rules.work_word(work), quiet, xalign=0.5)
    doing.set_valign(Gtk.Align.CENTER)
    doing.add_css_class("dq-work")
    follow(doing, store, item_id, lambda now: doing.set_label(rules.work_word(now)))
    return doing


def work_line(store: Store, item_id: str, words: Gtk.Label) -> Gtk.Label:
    """`words` says the step (or the failure) instead of its own text while its item has work."""
    work = store.work.get(item_id)
    if work is not None:
        words.set_label(rules.work_line(work))
        words.add_css_class("dq-work")
        if work.failed:
            words.set_wrap(True)
            words.set_lines(2)
            words.set_tooltip_text(work.failed)  # a narrow row cuts a long sentence
        else:
            follow(words, store, item_id, lambda now: words.set_label(rules.work_line(now)))
    return words


def progress_line(store: Store, item_id: str, name: str, css: str) -> ProgressLine | None:
    """The thin line of an app that is being installed or updated now; None when nothing runs."""
    if item_id not in store.busy:
        return None
    line = ProgressLine(store.work[item_id].fraction, label=name)
    line.add_css_class(css)

    def moved(work: Work) -> None:
        line.set_fraction(work.fraction)
        line.set_opacity(0 if work.parts else 1)  # no share is known: an empty line would say 0
    follow(line, store, item_id, moved)
    return line
