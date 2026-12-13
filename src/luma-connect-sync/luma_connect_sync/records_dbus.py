# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1.Records: records for Luma's own host apps (records.py), served next to ConnectSync1."""
from __future__ import annotations

from pathlib import Path

INTERFACE = "org.projectluma.ConnectSync1.Records"
XML = "org.projectluma.ConnectSync1.Records.xml"
METHODS = ("GetZone", "FetchChanges", "Put", "Delete")


def introspection() -> str:
    # A source tree's own file first (a preview), then the image's.
    for path in (Path(__file__).resolve().parent.parent / "data" / XML, Path("/usr/share/dbus-1/interfaces") / XML):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError(XML)


def register(connection, object_path: str, call) -> int:
    from gi.repository import Gio
    node = Gio.DBusNodeInfo.new_for_xml(introspection())
    return connection.register_object(object_path, node.interfaces[0], call, None, None)


class RecordsMethods:
    """Mixed into the service: the handlers its dispatcher finds as m_<Method>. The dispatcher has already refused
    sandboxed callers (callers.py); none of these is TRUSTED_ONLY."""
    _records = None

    @property
    def records(self):
        if self._records is None or self._records.sync is not self.sync:
            from .records import Records
            self._records = Records(self.sync)
        return self._records

    def m_GetZone(self, _sender, zone):
        return self._json(self.records.status(zone))

    def m_FetchChanges(self, sender, zone, token):
        return self._json(self.records.fetch_changes(sender, zone, int(token)))

    def m_Put(self, sender, zone, records):
        return self._json(self.records.put(sender, zone, records))

    def m_Delete(self, sender, zone, records):
        return self._json(self.records.delete(sender, zone, records))
