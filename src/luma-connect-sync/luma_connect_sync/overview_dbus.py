# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1.Overview: the read-only overview interface, served next to ConnectSync1."""
from __future__ import annotations

from pathlib import Path

INTERFACE = "org.projectluma.ConnectSync1.Overview"
XML = "org.projectluma.ConnectSync1.Overview.xml"
METHODS = ("GetDevices", "GetCategories", "GetStorage", "GetProgress")


def introspection() -> str:
    for path in (Path("/usr/share/dbus-1/interfaces") / XML, Path(__file__).resolve().parent.parent / "data" / XML):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError(XML)


def register(connection, object_path: str, call) -> int:
    from gi.repository import Gio
    node = Gio.DBusNodeInfo.new_for_xml(introspection())
    return connection.register_object(object_path, node.interfaces[0], call, None, None)


class OverviewMethods:
    """Mixed into the service: the handlers its dispatcher finds as m_<Method>."""
    _overview = None

    @property
    def overview(self):
        if self._overview is None or self._overview.sync is not self.sync:
            from .overview import Overview
            self._overview = Overview(self.sync)
        return self._overview

    def m_GetDevices(self, _sender):
        return self._json(self.overview.devices())

    def m_GetCategories(self, _sender):
        return self._json(self.overview.categories())

    def m_GetStorage(self, _sender):
        return self._json(self.overview.storage())

    def m_GetProgress(self, _sender):
        return self._json(self.overview.progress())
