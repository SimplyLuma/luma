# SPDX-License-Identifier: Apache-2.0
"""Per-app counters and the daily anonymous report (ADR-057 §10.5; connect-sync-apps-hub.md §5, §6).

Counters live on the device per (owner, app, UTC day). Once a day ends,
each app that ran gets one report, sent at its own random time in the next
24 hours on a fresh connection, authorised by a single-use anonymous token
and carrying no account, device or zone identifier. Tokens come 64 a day,
whatever is needed, from the signed member request the device already makes.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import platform
import random
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import tokens as tk
from .limits import ERRORS, REFUSALS

log = logging.getLogger("luma-connect-sync")
REPORT_URL = "https://hub.simplyluma.com/api/sync-metrics/v1/report"
METHODS = ("GetStatus", "Subscribe", "Save", "Delete", "FetchChanges", "Get", "List", "PutAsset", "RemoveAsset", "OpenAsset",
           "RequestAsset", "PinAsset", "EvictAsset", "Lease", "Release", "ResolveSiblings", "DeleteZone")
LATENCY = (("le_1s", 1), ("le_5s", 5), ("le_30s", 30), ("le_60s", 60), ("le_300s", 300), ("le_900s", 900),
           ("le_3600s", 3600), ("le_21600s", 21600), ("le_86400s", 86400))
USAGE_SUMS = ("hub_up_bytes", "hub_down_bytes", "peer_bytes", "relay_bytes", "transit_bytes", "writes")
USAGE_PEAKS = ("record_bytes_peak", "asset_bytes_peak", "records", "assets")
HEALTH_SUMS = ("conflicts", "siblings_created", "siblings_resolved", "too_many_siblings", "held_writes")
VERSION = re.compile(r"[0-9A-Za-z.+~_-]{1,64}")
MAX_AGE_DAYS = 7


def today(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time(), timezone.utc).strftime("%Y-%m-%d")


def empty() -> dict:
    return {"usage": {**{k: 0 for k in USAGE_PEAKS + USAGE_SUMS}, "calls": {}},
            "health": {**{k: 0 for k in HEALTH_SUMS}, "refusals": {}, "errors": {}, "outbox_peak_bytes": 0,
                       "latency": {**{name: 0 for name, _ in LATENCY}, "gt_86400s": 0}},
            "context": {}}


def luma_version() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith(("IMAGE_VERSION=", "VERSION_ID=")):
                value = line.split("=", 1)[1].strip().strip('"')
                if VERSION.fullmatch(value):
                    return value
    except OSError:
        pass
    return "0"


def arch() -> str:
    machine = platform.machine()
    return {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine, "x86_64")


class Metrics:
    def __init__(self, path: Path, device_class: str, report_url: str = REPORT_URL, opener=None) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        os.chmod(path, 0o600)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS counters(day TEXT NOT NULL, owner TEXT NOT NULL, app TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(day, owner, app));
            CREATE TABLE IF NOT EXISTS reports(day TEXT NOT NULL, owner TEXT NOT NULL, app TEXT NOT NULL, due REAL NOT NULL,
                state TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, owner, app));
            CREATE TABLE IF NOT EXISTS tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, key_id TEXT NOT NULL,
                token TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.device_class = device_class if device_class in ("computer", "handheld", "tv") else "computer"
        self.report_url = report_url
        self.opener = opener
        self.buffer: dict[tuple[str, str], dict] = {}

    # ------------------------------------------------------------ counting
    def _data(self, owner: str, app: str, day: str) -> dict:
        row = self.db.execute("SELECT data FROM counters WHERE day=? AND owner=? AND app=?", (day, owner, app)).fetchone()
        return json.loads(row[0]) if row else empty()

    def _update(self, owner: str, app: str, change) -> None:
        if not owner.startswith("flatpak:"):
            return                      # only approved publishers are reported (key:… and unverified never)
        day = today()
        with self.lock:
            data = self._data(owner, app, day)
            change(data)
            self.db.execute("INSERT INTO counters VALUES(?,?,?,?) ON CONFLICT(day,owner,app) DO UPDATE SET data=excluded.data",
                            (day, owner, app, json.dumps(data)))

    def add(self, owner: str, app: str, section: str, name: str, amount: int = 1) -> None:
        def change(data: dict) -> None:
            data[section][name] = int(data[section].get(name, 0)) + int(amount)
        self._update(owner, app, change)

    def call(self, owner: str, app: str, method: str) -> None:
        if method in METHODS:
            self._update(owner, app, lambda d: d["usage"]["calls"].__setitem__(method, d["usage"]["calls"].get(method, 0) + 1))

    def refusal(self, owner: str, app: str, limit: str) -> None:
        if limit in REFUSALS:
            self._update(owner, app, lambda d: d["health"]["refusals"].__setitem__(limit, d["health"]["refusals"].get(limit, 0) + 1))

    def error(self, owner: str, app: str, kind: str) -> None:
        kind = kind if kind in ERRORS else "failed"
        self._update(owner, app, lambda d: d["health"]["errors"].__setitem__(kind, d["health"]["errors"].get(kind, 0) + 1))

    def peak(self, owner: str, app: str, section: str, name: str, value: int) -> None:
        def change(data: dict) -> None:
            data[section][name] = max(int(data[section].get(name, 0)), int(value))
        self._update(owner, app, change)

    def usage_snapshot(self, owner: str, app: str, usage: dict) -> None:
        def change(data: dict) -> None:
            u = data["usage"]
            u["record_bytes_peak"] = max(u["record_bytes_peak"], int(usage.get("record_bytes", 0)))
            u["asset_bytes_peak"] = max(u["asset_bytes_peak"], int(usage.get("asset_bytes", 0)))
            u["records"] = max(u["records"], int(usage.get("records", 0)))
            u["assets"] = max(u["assets"], int(usage.get("assets", 0)))
            data["health"]["outbox_peak_bytes"] = max(data["health"]["outbox_peak_bytes"], int(usage.get("outbox_bytes", 0)))
        self._update(owner, app, change)

    def latency(self, owner: str, app: str, seconds: float) -> None:
        name = next((n for n, limit in LATENCY if seconds <= limit), "gt_86400s")
        self._update(owner, app, lambda d: d["health"]["latency"].__setitem__(name, d["health"]["latency"][name] + 1))

    def context(self, owner: str, app: str, app_version: str) -> None:
        version = app_version if VERSION.fullmatch(app_version or "") else "0"
        self._update(owner, app, lambda d: d.__setitem__("context", {"app_version": version}))

    # ------------------------------------------------------------ reports
    def report_body(self, day: str, owner: str, app: str) -> dict:
        with self.lock:
            data = self._data(owner, app, day)
        usage = {k: int(data["usage"].get(k, 0)) for k in USAGE_PEAKS + USAGE_SUMS}
        usage["calls"] = {k: int(v) for k, v in sorted(data["usage"]["calls"].items()) if k in METHODS}
        health = {k: int(data["health"].get(k, 0)) for k in HEALTH_SUMS}
        health["refusals"] = {k: int(v) for k, v in sorted(data["health"]["refusals"].items()) if k in REFUSALS}
        health["errors"] = {k: int(v) for k, v in sorted(data["health"]["errors"].items()) if k in ERRORS}
        health["outbox_peak_bytes"] = int(data["health"].get("outbox_peak_bytes", 0))
        health["latency"] = {k: int(data["health"]["latency"].get(k, 0)) for k in [n for n, _ in LATENCY] + ["gt_86400s"]}
        context = {"class": self.device_class, "arch": arch(), "app_version": data.get("context", {}).get("app_version", "0"),
                   "luma_version": luma_version()}
        return {"v": 1, "day": day, "owner": owner, "app": app, "context": context, "usage": usage, "health": health}

    def schedule(self, approved, now: float | None = None) -> int:
        """Days that have ended get one report per app that ran, each due at its own random time in the next 24 hours."""
        now = now if now is not None else time.time()
        current = today(now)
        added = 0
        with self.lock:
            rows = self.db.execute("SELECT day, owner, app FROM counters WHERE day<?", (current,)).fetchall()
            for day, owner, app in rows:
                if self.db.execute("SELECT 1 FROM reports WHERE day=? AND owner=? AND app=?", (day, owner, app)).fetchone():
                    continue
                state = "due" if approved(owner, app) else "skipped"
                self.db.execute("INSERT INTO reports VALUES(?,?,?,?,?,0)", (day, owner, app, now + random.uniform(60, 86400), state))
                added += 1
            oldest = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=MAX_AGE_DAYS)).strftime("%Y-%m-%d")
            self.db.execute("DELETE FROM reports WHERE day<?", (oldest,))
            self.db.execute("DELETE FROM counters WHERE day<?", (oldest,))
        return added

    def due(self, now: float | None = None) -> list[tuple[str, str, str]]:
        now = now if now is not None else time.time()
        with self.lock:
            return [tuple(r) for r in self.db.execute("SELECT day, owner, app FROM reports WHERE state='due' AND due<=? ORDER BY due",
                                                      (now,)).fetchall()]

    def next_due(self) -> float | None:
        with self.lock:
            row = self.db.execute("SELECT MIN(due) FROM reports WHERE state='due'").fetchone()
        return row[0] if row and row[0] is not None else None

    def _mark(self, day: str, owner: str, app: str, state: str, retry_in: float = 0) -> None:
        with self.lock:
            if retry_in:
                self.db.execute("UPDATE reports SET due=?, tries=tries+1 WHERE day=? AND owner=? AND app=?",
                                (time.time() + retry_in, day, owner, app))
            else:
                self.db.execute("UPDATE reports SET state=? WHERE day=? AND owner=? AND app=?", (state, day, owner, app))

    # ------------------------------------------------------------ tokens
    def tokens_today(self) -> int:
        with self.lock:
            return int(self.db.execute("SELECT COUNT(*) FROM tokens WHERE day=?", (today(),)).fetchone()[0])

    def fetched_today(self) -> bool:
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key='tokens_day'").fetchone()
        return bool(row) and json.loads(row[0]) == today()

    def fetch_tokens(self, hub, snapshot) -> int:
        """Ask for exactly 64 tokens under the registry's current key and keep those whose signatures check out."""
        if snapshot is None or self.fetched_today():
            return 0
        keys = snapshot.token_keys()
        if not keys:
            return 0
        entry = max(keys, key=lambda k: k["not_before"])
        key = tk.load_key(entry["spki"])
        kid = bytes.fromhex(entry["id"])
        issuer = snapshot.tokens.get("issuer") or tk.ISSUER
        requests, pending = [], []
        for _ in range(tk.DAILY):
            request, state = tk.blind(key, kid, issuer)
            requests.append(base64.urlsafe_b64encode(request).rstrip(b"=").decode())
            pending.append(state)
        answer = hub.post("metrics/tokens", {"requests": requests})
        if answer.get("key_id") != entry["id"] or len(answer.get("responses") or []) != tk.DAILY:
            raise tk.TokenError("the Hub answered under another key, or with the wrong number of signatures")
        kept = []
        for state, response in zip(pending, answer["responses"]):
            raw = base64.urlsafe_b64decode(response + "=" * (-len(response) % 4))
            kept.append(tk.finalize(key, state, raw))       # raises when a signature doesn't verify: keep none
        with self.lock:
            self.db.execute("DELETE FROM tokens WHERE day<>?", (today(),))
            for token in kept:
                self.db.execute("INSERT INTO tokens(day, key_id, token) VALUES(?,?,?)",
                                (today(), entry["id"], base64.urlsafe_b64encode(token).rstrip(b"=").decode()))
            self.db.execute("INSERT INTO kv VALUES('tokens_day',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(today()),))
        return len(kept)

    def _take_token(self, snapshot) -> str | None:
        valid = {k["id"] for k in snapshot.token_keys()} if snapshot else set()
        with self.lock:
            self.db.execute("DELETE FROM tokens WHERE day<>?", (today(),))
            row = self.db.execute("SELECT id, key_id, token FROM tokens ORDER BY RANDOM() LIMIT 1").fetchone()
            while row and row[1] not in valid:
                self.db.execute("DELETE FROM tokens WHERE id=?", (row[0],))
                row = self.db.execute("SELECT id, key_id, token FROM tokens ORDER BY RANDOM() LIMIT 1").fetchone()
            if row is None:
                return None
            self.db.execute("DELETE FROM tokens WHERE id=?", (row[0],))
        return row[2]

    def send_one(self, day: str, owner: str, app: str, snapshot) -> str:
        """Send one report on a fresh connection; 'sent', 'dropped' or 'later'."""
        token = self._take_token(snapshot)
        if token is None:
            self._mark(day, owner, app, "", retry_in=random.uniform(1800, 7200))
            return "later"
        body = json.dumps(self.report_body(day, owner, app), separators=(",", ":")).encode()
        from ..hub import _OPENER, USER_AGENT
        request = Request(self.report_url, data=body, method="POST",
                          headers={"Authorization": f'PrivateToken token="{token}"', "Content-Type": "application/json",
                                   "User-Agent": USER_AGENT, "Connection": "close"})
        try:
            with (self.opener or _OPENER).open(request, timeout=30) as response:
                response.read(1024)
            self._mark(day, owner, app, "sent")
            return "sent"
        except HTTPError as error:
            if error.code in (400, 401, 404, 409, 413):
                log.info("A usage report for %s was refused (%s)", app, error.code)
                self._mark(day, owner, app, "dropped")
                return "dropped"
            self._mark(day, owner, app, "", retry_in=random.uniform(1800, 7200))
            return "later"
        except (URLError, OSError):
            self._mark(day, owner, app, "", retry_in=random.uniform(1800, 7200))
            return "later"

    def forget(self, owner: str, app: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM counters WHERE owner=? AND app=?", (owner, app))
            self.db.execute("UPDATE reports SET state='skipped' WHERE owner=? AND app=? AND state='due'", (owner, app))
