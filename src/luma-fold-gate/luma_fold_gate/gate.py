# SPDX-License-Identifier: Apache-2.0
"""luma-fold-gate: only the panel facing the user takes touch.

A foldable's hinge reports as a lid switch (SW_LID, set while folded). The
touchscreen facing away is inhibited through the kernel (the input device's
"inhibited" attribute), so it stops reporting and its controller can sleep;
the one facing the user is released. Which device is which comes from udev
properties the device's rules set on the event devices:

  LUMA_FOLD_HINGE=1            the hinge switch
  LUMA_FOLD_PANEL=inner|outer  each touchscreen

When the service stops, both touchscreens are released. Nothing is shown;
the journal records each change.

The posture goes to /run/luma/posture as one word, folded or unfolded, when
the hinge is first read and on every change; without a hinge (or when the
service stops) there is no file.
"""
from __future__ import annotations

import fcntl
import logging
import os
import signal

import gi

gi.require_version("GUdev", "1.0")
from gi.repository import GLib, GUdev  # noqa: E402

from .policy import (HINGE_PROPERTY, PANEL_PROPERTY, PANELS, eviocgsw,  # noqa: E402
                     folded_from_switches, hinge_events, inhibited)
from .posture import clear_posture, write_posture  # noqa: E402

log = logging.getLogger("luma-fold-gate")

READ_SIZE = 64 * 24


class Gate:
    def __init__(self, client: GUdev.Client):
        self.client = client
        self.folded: bool | None = None
        self.hinge_node: str | None = None
        self.hinge_fd: int | None = None
        self.hinge_watch = 0
        client.connect("uevent", self.on_uevent)

    def start(self) -> None:
        for device in self.client.query_by_subsystem("input"):
            self.consider(device)
        if self.hinge_fd is None:
            log.info("no hinge switch (udev property %s=1) yet; waiting", HINGE_PROPERTY)

    def consider(self, device: GUdev.Device) -> None:
        node = device.get_device_file()
        if not node:
            return
        if self.hinge_fd is None and device.get_property(HINGE_PROPERTY) == "1":
            self.open_hinge(node)
        panel = device.get_property(PANEL_PROPERTY)
        if panel in PANELS and self.folded is not None:
            self.apply(device, panel)

    def open_hinge(self, node: str) -> None:
        try:
            fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as error:
            log.warning("hinge %s: %s", node, error)
            return
        state = bytearray(8)
        try:
            fcntl.ioctl(fd, eviocgsw(len(state)), state)
        except OSError as error:
            log.warning("hinge %s: reading the switch state: %s", node, error)
            os.close(fd)
            return
        self.hinge_node, self.hinge_fd = node, fd
        self.hinge_watch = GLib.io_add_watch(
            fd, GLib.PRIORITY_DEFAULT,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
            self.on_hinge_readable)
        self.set_folded(folded_from_switches(state))
        log.info("hinge %s: %s", node, "folded" if self.folded else "unfolded")

    def close_hinge(self) -> None:
        if self.hinge_watch:
            GLib.source_remove(self.hinge_watch)
        if self.hinge_fd is not None:
            os.close(self.hinge_fd)
        self.hinge_watch, self.hinge_fd, self.hinge_node = 0, None, None

    def lose_hinge(self) -> None:
        """The posture is unknown again: no posture word, both touchscreens take touch."""
        self.close_hinge()
        self.folded = None
        clear_posture()
        self.release()

    def on_hinge_readable(self, fd: int, condition: GLib.IOCondition) -> bool:
        if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            log.info("hinge went away")
            self.hinge_watch = 0  # removed by returning False
            self.lose_hinge()
            return False
        try:
            data = os.read(fd, READ_SIZE)
        except BlockingIOError:
            return True
        except OSError as error:
            log.warning("hinge: %s", error)
            self.hinge_watch = 0  # removed by returning False
            self.lose_hinge()
            return False
        for folded in hinge_events(data):
            if folded != self.folded:
                self.set_folded(folded)
                log.info("hinge: %s", "folded" if folded else "unfolded")
        return True

    def set_folded(self, folded: bool) -> None:
        self.folded = folded
        try:
            write_posture(folded)
        except OSError as error:
            log.warning("posture: %s", error)
        for device in self.client.query_by_subsystem("input"):
            panel = device.get_property(PANEL_PROPERTY)
            if panel in PANELS and device.get_device_file():
                self.apply(device, panel)

    def apply(self, device: GUdev.Device, panel: str) -> None:
        if self.folded is not None:
            self.write(device, panel, inhibited(panel, self.folded))

    def release(self) -> None:
        """Leave every touchscreen active, e.g. when the service stops."""
        for device in self.client.query_by_subsystem("input"):
            panel = device.get_property(PANEL_PROPERTY)
            if panel in PANELS and device.get_device_file():
                self.write(device, panel, False)

    def write(self, device: GUdev.Device, panel: str, inhibit: bool) -> None:
        parent = device.get_parent()  # the input device owning the event node
        if parent is None:
            return
        path = os.path.join(parent.get_sysfs_path(), "inhibited")
        wanted = "1" if inhibit else "0"
        try:
            with open(path) as attribute:
                if attribute.read().strip() == wanted:
                    return
            with open(path, "w") as attribute:
                attribute.write(wanted)
        except OSError as error:
            log.warning("%s touch (%s): %s", panel, parent.get_sysfs_attr("name"), error)
            return
        log.info("%s touch %s", panel, "inhibited" if wanted == "1" else "active")

    def on_uevent(self, client: GUdev.Client, action: str, device: GUdev.Device) -> None:
        if action in ("add", "change"):
            self.consider(device)
        elif (action == "remove" and self.hinge_node is not None
              and device.get_device_file() == self.hinge_node):
            log.info("hinge removed")
            self.lose_hinge()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    loop = GLib.MainLoop()
    gate = Gate(GUdev.Client(subsystems=["input"]))
    for signum in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, signum, loop.quit)
    gate.start()
    loop.run()
    gate.lose_hinge()
    return 0
