# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1.Files: whole files for Luma's own host apps (files.py), served next to ConnectSync1."""
from __future__ import annotations

import json
from pathlib import Path

from .account import SyncStateError

XML = "org.projectluma.ConnectSync1.Files.xml"
METHODS = ("FilesState", "FilesList", "FilesStore", "FilesLoad", "FilesDrop", "FilesMove", "FilesLookAfter")
SECONDS = 50            # of one call; a caller waits two minutes


def register(connection, object_path: str, call) -> int:
    from gi.repository import Gio
    for path in (Path(__file__).resolve().parent.parent / "data" / XML, Path("/usr/share/dbus-1/interfaces") / XML):
        if path.is_file():
            return connection.register_object(object_path, Gio.DBusNodeInfo.new_for_xml(path.read_text()).interfaces[0], call, None, None)
    raise FileNotFoundError(XML)


def _given(text: str) -> dict:
    try:
        value = json.loads(text) if len(text) <= 16 * 1024 * 1024 else None
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise SyncStateError("invalid", "Not what this call takes.")
    return value


def _path(value) -> Path:
    path = Path(value) if isinstance(value, str) else Path()
    if not path.is_absolute() or "\0" in str(value):
        raise SyncStateError("invalid", "A path is absolute.")
    return path


class FilesMethods:
    """Mixed into the service, as RecordsMethods; sandboxed callers are refused before. One of these runs at a time, on a
    thread of its own (Service.files_pool)."""
    @property
    def files(self):
        from .files import Files
        sync = self.sync
        return vars(sync).get("files") or vars(sync).setdefault("files", Files(sync))

    def _files_for(self, sender: str, zone: str):
        self.files.access._allow(sender, zone)
        return self.files

    def m_FilesState(self, sender, zone):
        out = self.files.access.status(sender, zone)
        if out["state"] == "available":
            out["move"] = self.files.move_state(zone)
            out["device"] = self.sync.hub.device
            out["clock"] = self.sync.engine.room.clock(self.sync.hub) is not None
        return self._json(out)

    def m_FilesList(self, sender, zone, known):
        return self._json(self._files_for(sender, zone).listing(zone, int(known)))

    def m_FilesStore(self, sender, zone, file):
        import time
        files, given = self._files_for(sender, zone), _given(file)
        sha, again = str(given.get("sha256", "")), given.get("again") is True
        try:
            out = files.store(zone, sha, _path(given.get("path")), {"n": given.get("name", ""), "m": given.get("mime", ""), "t": given.get("taken_at", "")},
                              until=time.monotonic() + SECONDS, again=again)
        except OSError as error:
            raise SyncStateError("invalid", "The file can't be read.") from error
        if out["stored"] and again:
            files.mended(zone, sha)
        return self._json(out)

    def m_FilesLoad(self, sender, zone, sha256, path):
        import time
        try:
            return self._json(self._files_for(sender, zone).load(zone, sha256, _path(path), time.monotonic() + SECONDS))
        except OSError as error:
            raise SyncStateError("invalid", "The file can't be written.") from error

    def m_FilesDrop(self, sender, zone, sha256, asked):
        return self._json(self._files_for(sender, zone).drop(zone, [str(sha) for sha in sha256], bool(asked)))

    def m_FilesMove(self, sender, zone, what):
        files, given = self._files_for(sender, zone), _given(what)
        paths = {str(sha): str(_path(path)) for sha, path in dict(given.get("paths") or {}).items()}
        some = {name: {str(sha) for sha in given.get(name) or []} for name in ("deleted", "trashed", "in_album")}
        if some["in_album"]:
            return self._json(files.in_album(zone, some["in_album"]))
        return self._json(files.move(zone, paths, some["deleted"], SECONDS, given.get("now") is True, some["trashed"]))

    def m_FilesLookAfter(self, sender, zone):
        return self._json(self._files_for(sender, zone).look_after(zone))
