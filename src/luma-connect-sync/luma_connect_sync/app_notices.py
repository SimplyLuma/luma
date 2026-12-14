# SPDX-License-Identifier: Apache-2.0
"""The notice when an app opens on a device whose state was replaced, and the one line for an app in use on two devices.

    OpenLator now matches Zenbook
    This device's version from 10 December is kept.          [Use This Version] [OK]

It is shown when the app opens (quiet.Watcher), as a notification of the desktop, so it is there on a computer, a
phone and a TV alike. Only an answer counts as seen: one that went by comes back the next time the app opens, and one
answered elsewhere leaves the screen. An app's folder is never changed while the app runs, so "Use This Version" in an
open app is done when that app closes, and the notice says so.
"""
from __future__ import annotations

import logging
import threading
import time

from .account import SyncStateError

log = logging.getLogger("luma-connect-sync")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def _day(at: float, now: float) -> str:
    at_, now_ = time.localtime(at), time.localtime(now)
    noon = lambda t: time.mktime((*t[:3], 12, 0, 0, 0, 0, -1))  # noqa: E731
    days = round((noon(now_) - noon(at_)) / 86400)
    if days <= 1:
        return "earlier today" if days <= 0 else "yesterday"
    return f"{at_.tm_mday} {MONTHS[at_.tm_mon - 1]}" + (f" {at_.tm_year}" if at_.tm_year != now_.tm_year else "")


def words(row: dict, now: float | None = None) -> tuple[str, str] | None:
    """(title, body) for a row's notice; None without one, or for a kind this version doesn't know."""
    notice, name = row.get("notice") or {}, row.get("name") or ""
    if notice.get("kind") == "both-open":
        names = [n for n in notice.get("devices") or [] if n]
        where = (f"both {names[0]} and {names[1]}" if len(names) == 2 else f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 2
                 else "two devices")
        return f"{name} is open on {where}.", ""
    if notice.get("kind") != "replaced":
        return None
    when = f" from {_day(notice['time'], now or time.time())}" if notice.get("time") else ""
    return f"{name} now matches {notice.get('device') or 'your other device'}", f"This device’s version{when} is kept."


class AppNotices:
    """``backend()`` -> AppData or None (signed out); ``use(app, id)`` and ``seen(app, id)`` as the D-Bus methods;
    ``show(app, title, body, actions, replaces) -> notification id | None``; ``hide(id)``; ``open(app)`` shows the app
    in Luma Connect; ``running(app)``. Every call comes from a worker thread."""

    def __init__(self, backend, use, seen, show, hide, open_app, running) -> None:
        self.backend, self.use, self.seen = backend, use, seen
        self.show, self.hide, self.open_app, self.running = show, hide, open_app, running
        self._lock = threading.RLock()
        self._shown: dict[str, tuple[int, str]] = {}        # app -> (notification, notice id)
        self._answered: set[tuple[str, str]] = set()        # answers on their way: not shown again meanwhile
        self._at_close: dict[str, str] = {}                 # app -> the version to use once it is closed

    def _rows(self) -> list[dict]:
        backend = self.backend()
        try:
            return backend.overview() if backend is not None else []
        except Exception as error:  # noqa: BLE001 - offline, or no such call yet: no notice
            log.debug("no app notices: %s", error)
            return []

    def opened(self, apps: set[str]) -> None:
        for row in self._rows():
            if row["app"] in apps:
                self._tell(row)

    def changed(self, app: str) -> None:
        """Something about this app ("": any) changed: a notice that was answered elsewhere goes, a new one for an app
        that is open now comes."""
        with self._lock:
            shown = dict(self._shown)
        for row in self._rows():
            name = row["app"]
            if app not in ("", name):
                continue
            notice = row.get("notice") or {}
            if name in shown and shown[name][1] != notice.get("id"):
                self._drop(name)
            if notice and self.running(name):
                self._tell(row)

    def _drop(self, app: str) -> None:
        with self._lock:
            shown = self._shown.pop(app, None)
        if shown:
            self.hide(shown[0])

    def _tell(self, row: dict) -> None:
        app, said = row["app"], words(row)
        if said is None:
            return
        notice = row["notice"]
        with self._lock:
            before = self._shown.get(app)
            if (app, notice["id"]) in self._answered or self._at_close.get(app) == notice["id"] or (before and before[1] == notice["id"]):
                return
            actions = [("ok", "OK")]
            if notice["kind"] == "replaced":
                actions.insert(0, ("use", "Use This Version"))
            shown = self.show(app, *said, actions, before[0] if before else 0)
            if shown:
                self._shown[app] = (shown, notice["id"])

    def closed_notice(self, notification: int) -> None:
        """It left the screen without an answer: the next time the app opens, it is shown again."""
        with self._lock:
            for app, shown in list(self._shown.items()):
                if shown[0] == notification:
                    del self._shown[app]

    def holds(self, notification: int) -> bool:
        with self._lock:
            return any(shown[0] == notification for shown in self._shown.values())

    def take(self, notification: int) -> tuple[str, str] | None:
        """(app, notice id) of an answered notification, taken off the list before the server says it closed."""
        with self._lock:
            app = next((a for a, shown in self._shown.items() if shown[0] == notification), None)
            return (app, self._shown.pop(app)[1]) if app is not None else None

    def answered(self, app: str, notice: str, action: str) -> None:
        if action == "default":
            self.open_app(app)
            return
        if action not in ("use", "ok"):
            return
        key = (app, notice)
        with self._lock:
            self._answered.add(key)
        try:
            if action == "ok":
                self.seen(app, notice)
            else:
                self._use(app, notice)
        except Exception as error:  # noqa: BLE001 - it stays unseen, so it comes back
            log.info("the notice of %s wasn't answered: %s", app, error)
        finally:
            with self._lock:
                self._answered.discard(key)

    def _name(self, app: str) -> str:
        return next((r.get("name") or app for r in self._rows() if r["app"] == app), app)

    def _use(self, app: str, version: str) -> None:
        name = self._name(app)
        try:
            if self.running(app):
                raise SyncStateError("app_running", "")
            self.use(app, version)
        except SyncStateError as error:
            if error.code == "app_running":
                with self._lock:
                    self._at_close[app] = version
                self.show(app, f"Close {name} to use this version", "It changes as soon as the app is closed.", [], 0)
            else:
                self.show(app, f"{name} wasn’t changed", str(error), [], 0)

    def closed(self, apps: set[str]) -> None:
        """These apps are quiet now (quiet.Watcher.on_closed)."""
        for app in apps:
            with self._lock:
                version = self._at_close.pop(app, None)
            if version is not None:
                self._use(app, version)
