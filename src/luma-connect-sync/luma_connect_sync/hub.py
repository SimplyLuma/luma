# SPDX-License-Identifier: Apache-2.0
"""The Hub's /api/sync/v1/ (website repo deploy/hub/connect-sync/API.md).

The device's Luma Connect registration (``~/.local/share/luma/connect/
device.json``, written at sign-in) supplies the Hub address and the bearer
token. Bodies and tokens are never logged.
"""
from __future__ import annotations

from typing import Callable

import http.client
import json
import logging
import random
import os
import socket
import ssl
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPErrorProcessor, HTTPRedirectHandler, OpenerDirector, Request, build_opener

from .appuse import boottime

PREFIX = "/api/sync/v1/"
MAX_RESPONSE = 32 * 1024 * 1024    # the largest answer read (a key rotation's zone list); more is refused (review L2)


class _NoRedirect(HTTPRedirectHandler):
    """A redirect is an error: the bearer token never follows one to another host or to plain http (review L3)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise HTTPError(req.full_url, code, "The Hub answered with a redirect, which Sync doesn't follow.", headers, fp)


_OPENER: OpenerDirector = build_opener(_NoRedirect, HTTPErrorProcessor)
# One TLS context for every connection (loading the CA list is the slow part of a handshake in Python).
_TLS = ssl.create_default_context()
# A connection the Hub closed while it sat idle fails on its next use before any answer: sent again once, on a new one.
_STALE = (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
TIMEOUT = 30
# A new connection may take long on a poor link (seen: a TLS handshake of ~14 s at 15 % packet loss on 2.4 GHz Wi-Fi).
CONNECT_TIMEOUT = 45
CLOCK_OFF = 240                  # s: a signed request further from the Hub's time than about this is refused (its window is 300)
CLOCK = "This device's clock is wrong."
OFFLINE = "Can't reach Luma's server."
SIGNED_IN_ELSE = "The Luma account on this device changed."
log = logging.getLogger("luma-connect-sync")
USER_AGENT = "luma-connect-sync/1"
# The Hub allows 3600 requests an hour per device (a fixed window). Past PACE_FROM in the last hour, wakes from the
# Hub are paced (service.Service.poller) so a busy hour of changes on other devices never uses the rest up.
HOURLY_LIMIT = 3600
PACE_FROM = 1800


class HubError(Exception):
    def __init__(self, status: int, message: str, code: str = "", body: dict | None = None, retry_after: int = 0) -> None:
        super().__init__(message)
        self.status, self.code, self.body, self.retry_after = status, code, body or {}, retry_after


def whole_writes(page: dict) -> tuple[list[dict], int]:
    """A page of a zone's changes without a write that it cuts, and where to go on. The records of one write have the same
    number, and the Hub goes on after it: what didn't fit was never sent. A write has at most 200 records, so a page
    of 200 or more has the whole of the first."""
    rows = page["records"]
    if page.get("more") and rows[0]["seq"] != rows[-1]["seq"]:
        rows = [row for row in rows if row["seq"] != rows[-1]["seq"]]
        return rows, rows[-1]["seq"]
    return rows, page["seq"]


class Offline(HubError):
    def __init__(self, message: str) -> None:
        super().__init__(0, message, "offline")


def refuses(error: HubError) -> str:
    """Why the Hub itself turns this device away: ``not_enabled`` (Sync isn't open to its account), ``not_enrolled`` (it was
    removed from Luma Connect), or "" for everything else: no connection, a Hub that is restarting or busy, another
    server's answer, a request the Hub couldn't check (``signature_required``, ``clock``)."""
    if error.status == 403 and error.code == "not_enabled":
        return "not_enabled"
    if error.status == 401 and error.body.get("error") and error.code not in ("signature_required", "clock"):
        return "not_enrolled"
    return ""


@dataclass
class Registration:
    device: str
    token: str
    hub: str
    name: str


def connect_directory() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "luma" / "connect"


def load_registration(path: Path | None = None) -> Registration | None:
    path = path or connect_directory() / "device.json"
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if info.st_mode & 0o077 or path.parent.stat().st_mode & 0o077:
        raise HubError(0, f"{path} must be private to you (chmod 600, its folder 700).", "unsafe_registration")
    data = json.loads(path.read_text())
    hub = str(data.get("hub") or "").rstrip("/")
    parsed = urlparse(hub)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HubError(0, "The Luma Connect registration has no Hub address.", "no_hub")
    if parsed.scheme == "http" and parsed.hostname not in LOCAL_HOSTS:
        raise HubError(0, "Refusing plain http to a Hub that is not on this machine.", "insecure_hub")
    if not data.get("device_id") or not data.get("token"):
        raise HubError(0, "The Luma Connect registration is incomplete. Sign in again.", "no_registration")
    return Registration(str(data["device_id"]), str(data["token"]), hub, str(data.get("name") or ""))


class SignIn:
    """Who is signed in on this device now: the registration file, read again only when it changed (one ``stat``).

    No file, or one that can't be used (damaged, not private): signed out. An error that says nothing about the file (no
    free descriptor, no memory, an I/O error) is neither: it isn't remembered, and until a look succeeds nobody is
    answered or sent for."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or connect_directory() / "device.json"
        self._lock = threading.Lock()
        self._seen: object = ()
        self._now: Registration | None = None

    def look(self) -> Registration | None:
        """Who is signed in, or OSError: it can't be told now."""
        with self._lock:
            try:
                info = self.path.stat()
                stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, self.path.parent.stat().st_mode)
            except (FileNotFoundError, NotADirectoryError, PermissionError):
                stamp = None
            if stamp != self._seen:
                try:
                    self._now = load_registration(self.path) if stamp else None
                except FileNotFoundError:           # signed out since the stat
                    self._now = stamp = None
                except (HubError, PermissionError, ValueError) as error:
                    log.warning("The Luma Connect registration can't be used: %s", error)
                    self._now = None
                self._seen = stamp
            return self._now

    def now(self) -> Registration | None:
        """None: signed out, or it can't be told now (then nothing is sent for anyone until it can)."""
        try:
            return self.look()
        except OSError as error:
            log.warning("The Luma Connect registration can't be read now: %s", error)
            return None

    def holds(self, registration) -> bool:
        """``registration`` is still the sign-in of this device. Its name may have changed."""
        now = self.now()
        return now is not None and (now.device, now.token, now.hub) == (registration.device, registration.token, registration.hub)


def request_kind(method: str, path: str) -> str:
    """A request's kind for the rate log: the method and the path without ids or query ("GET zones/*/changes")."""
    path = path.split("?", 1)[0]
    if path.startswith(PREFIX):
        path = path[len(PREFIX):]
    shown = ["*" if len(part) >= 16 or any(c.isdigit() for c in part) else part for part in path.strip("/").split("/")]
    return f"{method} {'/'.join(shown)}"


def paused_message(seconds: float) -> str:
    return "Sync paused until " + time.strftime("%H:%M", time.localtime(time.time() + seconds + 59)) + "."


class Hub:
    def __init__(self, registration: Registration, timeout: float = TIMEOUT) -> None:
        self.registration = registration
        self.timeout = timeout
        self.requests = 0
        self._recent: deque[float] = deque()    # monotonic times of this process's requests in the last hour
        self._kinds: dict[str, int] = {}         # requests by kind since take_kinds (the rate log's breakdown)
        self._recent_lock = threading.Lock()
        # Each thread keeps its connection to the Hub open between requests (the long-poll, the settings pass, the
        # cycle, D-Bus calls): a request then costs a round trip, not a new TCP + TLS handshake (~150 ms each).
        self._local = threading.local()
        self._warned: dict[str, float] = {}     # reason -> monotonic time of its last warning
        self._warn_lock = threading.Lock()
        # This sign-in is still the device's (SignIn.holds, set by the service). Once it isn't, nothing more is sent or
        # taken for it, in the middle of a cycle too: what is left waits until that account signs in again.
        self.signed_in: Callable[[], bool] = lambda: True
        self._retired = False
        self._waiting: set = set()              # the sockets of open long-polls: retire() ends them
        # The Hub said "too many": every request waits until then (no thread keeps asking), monotonic seconds.
        self.paused_until = 0.0
        # The Hub's clock in its last answer: (its Date in ms, this device's running time then, sleep included).
        self._date: tuple[int, int] | None = None
        # Told each answer's Date in ms and how long the exchange took (appuse.UseLog.server_time, set by Sync).
        self.on_time: Callable[[int, int], None] | None = None
        # Signs requests that change something with this device's key (set by Account); see crypto.request_message.
        self.signer: Callable[[bytes], bytes] | None = None

    @property
    def device(self) -> str:
        return self.registration.device

    def retire(self) -> None:
        """Another sign-in took this one's place: no request from now on, and the open long-poll ends."""
        self._retired = True
        with self._recent_lock:
            waiting = list(self._waiting)
        for sock in waiting:
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except OSError:
                pass

    def _check_signed_in(self) -> None:
        if self._retired or not self.signed_in():
            raise Offline(SIGNED_IN_ELSE)

    def _send(self, method: str, path: str, data: bytes | None, content_type: str, timeout: float | None) -> tuple[int, bytes, str]:
        """One request. Where the Hub refuses one for its time, it did nothing, and its answer brought the time it goes by:
        signed with that, the request is tried once more. The system's clock stays as it is."""
        at = self.now()
        try:
            return self._send_once(method, path, data, content_type, timeout, at)
        except HubError as error:
            if error.code != "signature_required" or abs(self.now() - at) <= CLOCK_OFF:
                raise
        try:
            return self._send_once(method, path, data, content_type, timeout, self.now())
        except HubError as error:
            if error.code != "signature_required" or abs(time.time() - self.now()) <= CLOCK_OFF:
                raise
            raise HubError(error.status, CLOCK, "clock", error.body) from None

    def now(self) -> int:
        """What a request is signed with (s): the Hub's time as of its last answer, this device's before the first one."""
        at = self.clock()
        return int(time.time()) if at is None else at // 1000

    def _send_once(self, method: str, path: str, data: bytes | None, content_type: str, timeout: float | None, at: int) -> tuple[int, bytes, str]:
        url = self.registration.hub + (path if path.startswith("/") else PREFIX + path)
        headers = {"Authorization": f"Bearer {self.registration.token}", "Accept": "application/json", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = content_type
        relative = path if not path.startswith("/") else ""
        if method != "GET" and relative and not relative.startswith("devices/self") and self.signer is not None:
            from .crypto import b64, request_message
            headers["X-Luma-Sync-Time"] = str(at)
            headers["X-Luma-Sync-Signature"] = b64(self.signer(request_message(self.device, method, relative, at, data or b"")))
        left = self.paused_until - time.monotonic()
        if left > 0:
            raise HubError(429, paused_message(left), "rate_limited", retry_after=int(left) + 1)
        self.requests += 1
        with self._recent_lock:
            self._recent.append(time.monotonic())
            kind = request_kind(method, path)
            self._kinds[kind] = self._kinds.get(kind, 0) + 1
        status, raw, answer_headers = self._exchange(method, url, data, headers, timeout or self.timeout)
        if 200 <= status < 300:
            if len(raw) > MAX_RESPONSE:
                raise HubError(0, "The Hub's answer was larger than Sync accepts.", "too_large")
            return status, raw, answer_headers.get("Content-Type", "")
        # Anything else is an error, a redirect included: the token never follows one (review L3).
        try:
            body = json.loads(raw[:65536])
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if 300 <= status < 400:
            message = "The Hub answered with a redirect, which Sync doesn't follow."
        else:
            message = str(body.get("error") or body.get("message") or f"The Hub answered {status}.")
        if status >= 500 or status == 429:
            self.warn(f"answer {status}", f"{method} {urlparse(url).path}: {message}")
        retry = 0
        if status == 429:
            try:
                retry = int(answer_headers.get("Retry-After") or body.get("retry_after") or 0)
            except (TypeError, ValueError):
                retry = 0
            # Never "busy": the device used its share for now. Everything here waits until the Hub says.
            retry = max(retry, 5)
            self.paused_until = time.monotonic() + retry
            message = paused_message(retry)
        raise HubError(status, message, str(body.get("code") or ""), body, retry)

    def _connection(self, fresh: bool = False) -> http.client.HTTPConnection:
        connection = getattr(self._local, "connection", None)
        if connection is not None and not fresh:
            return connection
        if connection is not None:
            connection.close()
        parsed = urlparse(self.registration.hub)
        if parsed.scheme == "https":
            connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=self.timeout, context=_TLS)
        else:
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=self.timeout)
        self._local.connection = connection
        return connection

    def _exchange(self, method: str, url: str, data: bytes | None, headers: dict, timeout: float) -> tuple[int, bytes, dict]:
        """One request on this thread's kept connection: (status, body, headers). Offline when the Hub can't be reached."""
        parsed = urlparse(url)
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        # A request that changes nothing (GET, PUT of a blob by its id) is sent once more after a timeout or a failed
        # connection: on a lossy link one lost exchange shouldn't cost a whole cycle.
        tries = 3 if method in ("GET", "HEAD", "PUT") and "wait?" not in target else 2
        for attempt in range(tries):
            self._check_signed_in()
            connection = self._connection(fresh=attempt > 0)
            reused = connection.sock is not None
            try:
                if connection.sock is None:
                    connection.timeout = max(timeout, CONNECT_TIMEOUT)
                    connection.connect()        # TCP and TLS: CONNECT_TIMEOUT, then the request's own timeout
                connection.sock.settimeout(timeout)
                sent = boottime()
                with self._long_poll(connection.sock, target):
                    connection.request(method, target, body=data, headers=headers)
                    response = connection.getresponse()
                    answered = boottime()
                    raw = response.read(MAX_RESPONSE + 1)
                if method == "GET":
                    self._check_signed_in()     # an answer for an account that has left is taken nowhere
                answer = {key.title(): value for key, value in response.getheaders()}
                self._note_date(answer.get("Date"), sent, answered)
                if response.will_close:
                    connection.close()
                return response.status, raw, answer
            except Offline:
                connection.close()
                raise
            except _STALE as error:
                connection.close()
                if reused and attempt == 0:
                    continue                    # the Hub closed it while idle: once more on a new connection
                if attempt + 1 < tries and method in ("GET", "HEAD", "PUT"):
                    time.sleep(random.uniform(1.0, 3.0))
                    continue
                self.warn("connection", f"{method} {parsed.path}: {error or type(error).__name__}")
                raise Offline(f"{OFFLINE} ({error or type(error).__name__})") from None
            except (TimeoutError, socket.timeout, ssl.SSLError, http.client.HTTPException, OSError) as error:
                connection.close()
                why = getattr(error, "reason", None) or str(error) or type(error).__name__
                # The Hub's name doesn't resolve: no network yet (just after a resume) rather than a lossy link. Asking
                # again only holds the caller (each try waits on the resolver), so it is Offline now; whoever asked
                # tries again when the network is back.
                if not isinstance(error, socket.gaierror) and attempt + 1 < tries and method in ("GET", "HEAD", "PUT") and "wait?" not in target:
                    time.sleep(random.uniform(1.0, 3.0))
                    continue
                self.warn("connection", f"{method} {parsed.path}: {why}")
                raise Offline(f"{OFFLINE} ({why})") from None
        raise Offline(OFFLINE)

    @contextmanager
    def _long_poll(self, sock, target: str):
        if "wait?" not in target:
            yield
            return
        with self._recent_lock:
            self._waiting.add(sock)
        try:
            self._check_signed_in()             # retired just before: retire() didn't see this one
            yield
        finally:
            with self._recent_lock:
                self._waiting.discard(sock)

    def _note_date(self, value: str | None, sent: int, answered: int) -> None:
        """An answer's Date, made between ``sent`` and ``answered`` (boottime ms)."""
        try:
            date = int(parsedate_to_datetime(value or "").timestamp() * 1000)
        except (TypeError, ValueError, OverflowError):
            return
        self._date = date, answered
        if self.on_time is not None:
            try:
                self.on_time(date, max(0, boottime() - sent))
            except Exception:  # noqa: BLE001 - the answer itself is good; the next one measures again
                log.exception("The server's time couldn't be kept")

    def clock(self) -> int | None:
        """The Hub's time now in ms, to about a second, from its last answer; None before the first one."""
        seen = self._date
        return None if seen is None else seen[0] + boottime() - seen[1]

    WARN_EVERY = 60.0

    def warn(self, kind: str, reason: str) -> None:
        """A Hub failure, at WARNING with its reason, at most once a minute for each kind (never silence, never a flood)."""
        now = time.monotonic()
        with self._warn_lock:
            last = self._warned.get(kind)
            if last is not None and now - last < self.WARN_EVERY:
                return
            self._warned[kind] = now
        log.warning("Hub %s failed: %s", kind, reason)

    def take_kinds(self) -> dict[str, int]:
        """Requests by kind since the last call (request_kind), and start counting again."""
        with self._recent_lock:
            kinds, self._kinds = self._kinds, {}
        return kinds

    def last_hour(self) -> int:
        """Requests this process made in the last hour."""
        with self._recent_lock:
            edge = time.monotonic() - 3600
            while self._recent and self._recent[0] < edge:
                self._recent.popleft()
            return len(self._recent)

    def pace(self) -> float:
        """Seconds to let Hub wakes gather before acting on the next: 0 under PACE_FROM requests in the last hour,
        rising to 60 s near the Hub's limit, so the rate falls as the hour fills and never reaches it."""
        used = self.last_hour()
        if used < PACE_FROM:
            return 0.0
        return min(60.0, 2.0 + 58.0 * (used - PACE_FROM) / (HOURLY_LIMIT - 600 - PACE_FROM))

    def call(self, method: str, path: str, value: object | None = None, timeout: float | None = None) -> dict:
        data = None if value is None else json.dumps(value).encode()
        status, raw, _ = self._send(method, path, data, "application/json", timeout)
        return json.loads(raw) if raw else {}

    def get(self, path: str, timeout: float | None = None) -> dict:
        return self.call("GET", path, timeout=timeout)

    def post(self, path: str, value: object) -> dict:
        return self.call("POST", path, value)

    def put(self, path: str, value: object) -> dict:
        return self.call("PUT", path, value)

    def delete(self, path: str) -> dict:
        return self.call("DELETE", path)

    def put_blob(self, zone: str, blob: str, data: bytes) -> None:
        self._send("PUT", f"zones/{zone}/blobs/{blob}", data, "application/octet-stream", 120)

    def get_blob(self, zone: str, blob: str) -> bytes:
        return self._send("GET", f"zones/{zone}/blobs/{blob}", None, "", 120)[1]

    def wait(self, after: int, seconds: int) -> int:
        return int(self.get(f"wait?after={after}&timeout={seconds}", timeout=seconds + 30)["seq"])

    def revoke(self, device: str) -> dict:
        return self.call("POST", f"/api/hub/sync/devices/{device}/revoke", {})


def backoff(attempt: int) -> float:
    return min(300.0, 2.0 ** min(attempt, 8)) + (time.time() % 1)
