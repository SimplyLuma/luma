# SPDX-License-Identifier: Apache-2.0
"""Parity: the status-page empty state adapter (luma-empty-state.c, widgets.empty_state_*)."""
import gi

gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402


def _build(steps):
    page = Adw.StatusPage(icon_name="folder-symbolic", title="Connection lost",
                          description="Surface Pro 11 stopped answering.")
    for step, args in steps:
        step(page, *args)
    return page


CASES = [
    ("pane", lambda C, Gtk: _build([(C.empty_state_configure, (False,))]),
     lambda K, Gtk: _build([(K.empty_state_configure, (False,))])),
    ("compact", lambda C, Gtk: _build([(C.empty_state_configure, (True,))]),
     lambda K, Gtk: _build([(K.empty_state_configure, (True,))])),
    ("inline", lambda C, Gtk: _build([(C.empty_state_configure_inline, ())]),
     lambda K, Gtk: _build([(K.empty_state_configure_inline, ())])),
    ("inline-on-media", lambda C, Gtk: _build([(C.empty_state_configure_inline, ()),
                                               (C.empty_state_set_on_media, (True,))]),
     lambda K, Gtk: _build([(K.empty_state_configure_inline, ()), (K.empty_state_set_on_media, (True,))])),
    ("on-media-off", lambda C, Gtk: _build([(C.empty_state_set_on_media, (True,)),
                                            (C.empty_state_configure_inline, ()),
                                            (C.empty_state_set_on_media, (False,))]),
     lambda K, Gtk: _build([(K.empty_state_set_on_media, (True,)), (K.empty_state_configure_inline, ()),
                            (K.empty_state_set_on_media, (False,))])),
]
