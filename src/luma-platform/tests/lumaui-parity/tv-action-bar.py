# SPDX-License-Identifier: Apache-2.0
"""Parity: LumaTvActionBar vs tv_parts.TvActionBar."""


def _items(bar, add_item, add_divider):
    add_item("New session", "plus", "", False)
    add_divider()
    add_item("", "arrow-up", "Up", False)
    add_item("esc", None, "", True)
    return bar


def _c_single(C):
    bar = C.TvActionBar.new("Terminal")
    return _items(bar, lambda l, i, f, m: bar.add_item(l, i, f, m), bar.add_divider)


def _py_single(K):
    bar = K.TvActionBar("Terminal")
    return _items(bar, lambda l, i, f, m: bar.add_item(l, icon=i, label_for=f, mono=m), bar.add_divider)


def _c_transport(C, heading=True, grown=False):
    bar = C.TvActionBar.new_transport("Hop")
    if heading:
        bar.set_heading("Surface Pro 11", "laptop", "Wi-Fi · 4 ms", None)
    bar.add_item("Resume", "play", None, False)
    keys = bar.add_item("Special keys", "keyboard", None, False)
    bar.add_item("Disconnect", "x", None, False)
    if grown:
        keys.set_on(True)
        bar.grow()
        bar.add_item("Ctrl Alt Delete", None, None, False)
        bar.add_item("Super", None, None, False)
    return bar


def _py_transport(K, heading=True, grown=False):
    bar = K.TvActionBar("Hop", transport=True)
    if heading:
        bar.set_heading("Surface Pro 11", icon="laptop", time="Wi-Fi · 4 ms")
    bar.add_item("Resume", icon="play")
    keys = bar.add_item("Special keys", icon="keyboard")
    bar.add_item("Disconnect", icon="x")
    if grown:
        keys.set_on(True)
        bar.grow()
        bar.add_item("Ctrl Alt Delete")
        bar.add_item("Super")
    return bar


def _folded(make):
    bar = make()
    bar.fold()
    return bar


CASES = [
    ("single", lambda C, Gtk: _c_single(C), lambda K, Gtk: _py_single(K)),
    ("transport", lambda C, Gtk: _c_transport(C), lambda K, Gtk: _py_transport(K)),
    ("transport-bare", lambda C, Gtk: _c_transport(C, heading=False), lambda K, Gtk: _py_transport(K, heading=False)),
    ("transport-grown", lambda C, Gtk: _c_transport(C, grown=True), lambda K, Gtk: _py_transport(K, grown=True)),
    ("transport-folded", lambda C, Gtk: _folded(lambda: _c_transport(C, grown=True)),
     lambda K, Gtk: _folded(lambda: _py_transport(K, grown=True))),
]
