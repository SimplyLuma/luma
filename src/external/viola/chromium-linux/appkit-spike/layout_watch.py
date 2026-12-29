# SPDX-License-Identifier: GPL-3.0-only
"""Adapt the window's chrome when its layout may have changed, and only then.

A tick callback that stays installed keeps GTK's frame clock running at the
display's rate for as long as the window is visible, even over a page that
does not change. This one is installed for the frame after a layout and
removes itself.
"""
from gi.repository import GLib


class LayoutWatch:
    def __init__(self, window, steps, busy=lambda: False):
        self.window, self.steps, self.busy = window, tuple(steps), busy
        self.surface = None
        self.tick = 0
        window.connect('realize', self.realized)
        window.connect('map', self.schedule)
        if window.get_realized():
            self.realized()
        self.schedule()

    def realized(self, *_):
        surface = self.window.get_surface()
        if surface is not None and surface is not self.surface:
            self.surface = surface
            surface.connect('layout', self.schedule)

    def schedule(self, *_):
        if not self.tick:
            self.tick = self.window.add_tick_callback(self.run)

    def run(self, *_):
        for step in self.steps:
            step()
        if self.busy():
            return GLib.SOURCE_CONTINUE
        self.tick = 0
        return GLib.SOURCE_REMOVE
