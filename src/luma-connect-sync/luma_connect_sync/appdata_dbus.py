# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1.AppData: each app's state, its other versions and its notices, served next to
ConnectSync1 for Luma's own UI. The answers come from a backend with the calls of ``AppData``:

    overview() -> [app rows]       versions(app) -> [rows]        use_version(app, id)      delete_version(app, id)
    open_version(app, id) -> path  seen(app, id)                  devices() -> [rows]       remove_device(id)
    give_up(app, path)

LUMA_APPDATA_FAKE=<scene> serves made-up answers instead (appdata_fake.py); only a source tree reads it."""
from __future__ import annotations

import os
from pathlib import Path

INTERFACE = "org.projectluma.ConnectSync1.AppData"
XML = "org.projectluma.ConnectSync1.AppData.xml"
METHODS = ("ListApps", "Versions", "UseVersion", "DeleteVersion", "OpenVersion", "SeenNotice", "GiveUpFile", "Devices", "RemoveDevice")
SOURCE_DATA = Path(__file__).resolve().parent.parent / "data"


def introspection() -> str:
    # A source tree's own file first (a preview), then the image's.
    for path in (SOURCE_DATA / XML, Path("/usr/share/dbus-1/interfaces") / XML):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError(XML)


def register(connection, object_path: str, call) -> int:
    from gi.repository import Gio
    node = Gio.DBusNodeInfo.new_for_xml(introspection())
    return connection.register_object(object_path, node.interfaces[0], call, None, None)


def handler(service, method: str):
    """This interface's methods share names with ConnectSync1's (ListApps, UseVersion, RemoveDevice) and do other
    things: the dispatcher finds them here, never by m_<Method>."""
    return getattr(service, f"appdata_{method}", None) if method in METHODS else None


class AppDataMethods:
    """Mixed into the service. The dispatcher has already refused sandboxed callers (callers.py)."""
    _appdata_fake = None

    @property
    def appdata_backend(self):
        scene = os.environ.get("LUMA_APPDATA_FAKE", "")
        if scene and (SOURCE_DATA / XML).is_file():
            if self._appdata_fake is None:
                from .appdata_fake import FakeAppData
                self._appdata_fake = FakeAppData(scene)
            return self._appdata_fake
        return self.sync.appdata

    def _appdata_changed(self, app: str) -> None:
        self.sync.emit("AppDataChanged", app)
        self.sync.emit("AppsChanged")
        self.wake.set()

    def appdata_ListApps(self, _sender):
        return self._json(self.appdata_backend.overview())

    def appdata_Versions(self, _sender, app):
        return self._json(self.appdata_backend.versions(app))

    def appdata_UseVersion(self, _sender, app, version):
        with self.sync.exclusive():
            self.appdata_backend.use_version(app, version)
        self._appdata_changed(app)

    def appdata_DeleteVersion(self, _sender, app, version):
        with self.sync.exclusive():
            self.appdata_backend.delete_version(app, version)
        self._appdata_changed(app)

    def appdata_OpenVersion(self, _sender, app, version):
        from gi.repository import GLib
        return GLib.Variant("(s)", (str(self.appdata_backend.open_version(app, version)),))

    def appdata_SeenNotice(self, _sender, app, notice):
        self.appdata_backend.seen(app, notice)
        self._appdata_changed(app)

    def appdata_GiveUpFile(self, _sender, app, path):
        with self.sync.exclusive():
            self.appdata_backend.give_up(app, path)
        self._appdata_changed(app)

    def appdata_Devices(self, _sender):
        return self._json(self.appdata_backend.devices())

    def appdata_RemoveDevice(self, _sender, device):
        self.appdata_backend.remove_device(device)
        self._appdata_changed("")
