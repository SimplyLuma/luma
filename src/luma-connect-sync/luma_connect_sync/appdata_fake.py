# SPDX-License-Identifier: Apache-2.0
"""Made-up answers for org.projectluma.ConnectSync1.AppData, so its pages, notices and tests run without an account.

Scenes: ``full`` (one app in every state), ``synced`` (nothing to say), ``empty`` (no apps)."""
from __future__ import annotations

import copy
import os
import tempfile
import time
from pathlib import Path

from .account import SyncStateError

DAY = 86400
MB, GB = 10 ** 6, 10 ** 9


def _days(now: int, days: float) -> int:
    return int(now - days * DAY)


def scene(name: str, now: int) -> dict:
    def row(app, title, status="synced", reason="", since=None, notice=None, **detail):
        return {"app": app, "name": title, "status": status, "reason": reason, "since": since, "detail": detail, "versions": 0,
                "notice": notice}
    if name == "empty":
        return {"apps": [], "versions": {}, "devices": []}
    if name == "synced":
        return {"apps": [row("org.example.Sketches", "Sketches", since=now - 240), row("org.projectluma.Tide", "Tide", since=now - 3600)],
                "versions": {}, "devices": []}
    games = "com.openlator.OpenLator"
    return {
        "apps": [
            row(games, "OpenLator", since=now - 240, notice={"kind": "replaced", "id": "v-games-1", "device": "Zenbook", "time": _days(now, 3)}),
            row("org.projectluma.Tide", "Tide", since=now - 3600),
            row("org.example.Films", "Films", "held", "large-files", _days(now, 1), device="Zenbook", count=1, size=int(3.4 * GB)),
            row("org.example.Archive", "Archive", "held", "large-database", _days(now, 6), device="Zenbook", size=int(1.7 * GB)),
            row("org.example.Sketches", "Sketches", "waiting", "app-open", _days(now, 0.2),
                notice={"kind": "both-open", "id": "both-sketches", "devices": ["Zenbook", "Surface"]}),
            row("org.example.Models", "Models", "problem", "no-room", _days(now, 2), needed=int(3.1 * GB), free=int(1.2 * GB)),
            row("org.example.Maps", "Maps", "problem", "no-room-here", _days(now, 2), needed=int(3.1 * GB), free=int(1.2 * GB)),
            row("org.projectluma.VoiceMemos", "Voice Memos", "off", "off", _days(now, 15)),
            row("org.example.Editor", "Editor", "held", "other-source", None, device="Zenbook"),
            row("org.example.Journal", "Journal", "waiting", "app-update", _days(now, 4)),
            row("org.example.Recipes", "Recipes", "waiting", "failed", _days(now, 1)),
            row("org.example.Scans", "Scans", "problem", "unreadable", _days(now, 1), path="data/scans/2026"),
        ],
        "versions": {
            games: [{"id": "v-games-1", "device": "Surface", "time": _days(now, 3), "size": int(412 * MB), "seen": False, "until": None},
                    {"id": "v-games-2", "device": "Zenbook", "time": _days(now, 18), "size": int(36 * MB), "seen": True, "until": _days(now, 18) + 90 * 86400}],
            "org.projectluma.Tide": [{"id": "v-tide-1", "device": "Dell", "time": _days(now, 101), "size": 4 * MB, "seen": True, "until": None}],
        },
        "devices": [{"device": "d-dell", "name": "Dell", "class": "computer", "last_seen": _days(now, 101),
                     "apps": [{"app": "org.projectluma.Tide", "name": "Tide"}]}],
    }


class FakeAppData:
    def __init__(self, name: str = "full", now: int | None = None, root: Path | None = None) -> None:
        self.now = int(now or os.environ.get("LUMA_APPDATA_FAKE_NOW") or time.time())
        self.state = copy.deepcopy(scene(name, self.now))
        self.root = root
        self.calls: list[tuple] = []

    def _app(self, app: str) -> dict:
        for row in self.state["apps"]:
            if row["app"] == app:
                return row
        raise SyncStateError("unknown_app", "That app isn't on this device.")

    def _version(self, app: str, version: str) -> dict:
        self._app(app)
        for row in self.state["versions"].get(app, []):
            if row["id"] == version:
                return row
        raise SyncStateError("no_version", "That version isn't kept any more.")

    def overview(self) -> list[dict]:
        rows = copy.deepcopy(self.state["apps"])
        for row in rows:
            row["versions"] = len(self.state["versions"].get(row["app"], []))
        return rows

    def versions(self, app: str) -> list[dict]:
        self._app(app)
        return copy.deepcopy(self.state["versions"].get(app, []))

    def use_version(self, app: str, version: str) -> None:
        self.calls.append(("use", app, version))
        row, used = self._app(app), self._version(app, version)
        kept = [v for v in self.state["versions"][app] if v is not used]
        self.state["versions"][app] = [{"id": f"{version}-before", "device": "Zenbook", "time": self.now, "size": used["size"], "seen": True}, *kept]
        row.update(status="synced", reason="", since=self.now, notice=None)

    def give_up(self, app: str, path: str) -> None:
        self.calls.append(("give-up", app, path))
        detail = self._app(app)["detail"]
        detail["wanted"] = [one for one in detail.get("wanted") or [] if one["path"] != path]

    def delete_version(self, app: str, version: str) -> None:
        self.calls.append(("delete", app, version))
        self.state["versions"][app].remove(self._version(app, version))
        row = self._app(app)
        if (row["notice"] or {}).get("id") == version:
            row["notice"] = None

    def open_version(self, app: str, version: str) -> Path:
        self._version(app, version)
        self.root = self.root or Path(tempfile.mkdtemp(prefix="luma-appdata-fake-"))
        folder = self.root / app / version
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "example.txt").write_text("Example\n")
        return folder

    def seen(self, app: str, notice: str) -> None:
        self.calls.append(("seen", app, notice))
        row = self._app(app)
        if (row["notice"] or {}).get("id") == notice:
            row["notice"] = None
        for version in self.state["versions"].get(app, []):
            if version["id"] == notice:
                version["seen"] = True

    def devices(self) -> list[dict]:
        return copy.deepcopy(self.state["devices"])

    def remove_device(self, device: str) -> None:
        self.calls.append(("remove", device))
        if not any(d["device"] == device for d in self.state["devices"]):
            raise SyncStateError("unknown_device", "That device isn't in the list.")
        self.state["devices"] = [d for d in self.state["devices"] if d["device"] != device]
