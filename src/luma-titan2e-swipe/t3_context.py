# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Spacing hint for T3 Code when Wayland supplies no surrounding text.

Only consider a focused, editable T3 composer. Query at most the two
characters immediately before its caret. Never store or log their values.
"""

import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi as A
from gi.repository import GLib


def prefix(tail):
    if not tail or tail == "\n":
        return 2
    if tail[-1].isspace():
        return 2 if len(tail) > 1 and tail[-2] in ".!?" else 0
    if tail[-1] in "([{/\\-_@":
        return 0
    return 3 if tail[-1] in ".!?" else 1


def has(node, flag):
    return node.get_state_set().contains(flag)


def composer(node):
    return (
        node.get_role() == A.Role.ENTRY
        and has(node, A.StateType.FOCUSED)
        and has(node, A.StateType.EDITABLE)
        and has(node, A.StateType.SHOWING)
        and node.get_name().startswith("Message ")
    )


def find(frame):
    # Bound the search on large chat histories. Skip static text entirely.
    deadline = time.monotonic() + 0.30
    stack = [frame]
    while stack and time.monotonic() < deadline:
        n = stack.pop()
        if not n:
            continue
        if composer(n):
            return n
        if n.get_role() in (
            A.Role.PASSWORD_TEXT,
            A.Role.STATIC,
            A.Role.PARAGRAPH,
            A.Role.LIST_ITEM,
            A.Role.LIST,
        ):
            continue
        count = n.get_child_count()
        if 0 < count <= 96:
            stack.extend(n)
    return None


class Context:
    def __init__(self):
        self.frame = None
        self.entry = None
        A.set_timeout(80, 160)

    def bind(self):
        self.frame = self.entry = None
        try:
            for app in A.get_desktop(0):
                if not app or app.get_name() != "t3code":
                    continue
                for frame in app:
                    if frame and has(frame, A.StateType.ACTIVE):
                        self.frame = frame
                        self.entry = find(frame)
                        return
        except (GLib.Error, RuntimeError, AttributeError, TypeError, IndexError):
            self.frame = self.entry = None

    def read(self):
        try:
            f, n = self.frame, self.entry
            if not f or not n or not has(f, A.StateType.ACTIVE) or not composer(n):
                return None
            if n.get_child_count() > 12 or A.Text.get_n_selections(n):
                return None
            caret = None
            for p in n:
                if not p or p.get_role() != A.Role.PARAGRAPH:
                    continue
                end = A.Text.get_caret_offset(p)
                if end < 0:
                    continue
                if caret or A.Text.get_n_selections(p):
                    return None
                caret = p, end
            if not caret:
                return None
            paragraph, end = caret
            if not end:
                return 2
            tail = A.Text.get_text(paragraph, max(0, end - 2), end)
            if not tail or "\ufffc" in tail:
                return None
            return prefix(tail)
        except (GLib.Error, RuntimeError, AttributeError, TypeError, IndexError):
            return None
