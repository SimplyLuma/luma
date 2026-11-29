# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""org.projectluma.Cast1.Backend.DIAL: Fire TV and other DIAL receivers.

A DIAL route launches the Luma receiver app; the picture travels over Beam,
not through this backend, so endpoints list only `receiver-app`. Rokus answer
DIAL too: their endpoints carry the same identifiers as the Roku backend's, so
the core merges them into one device.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Optional

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_cast_backend import netprobe  # noqa: E402
from luma_cast_backend.service import Backend, BackendSession, DBusError, to_variant  # noqa: E402

from . import dial  # noqa: E402
from .ssdpscan import MISSED_ROUNDS, Scanner  # noqa: E402

log = logging.getLogger("luma-cast-dial")

REDESCRIBE_S = 300


def wire(result: Dict[str, Any]) -> Dict[str, Any]:
    """The probe answer as the shared helper can type it. Its `modes` key is the
    endpoint `a(uud)` mode list; Beam's `modes` (as) is sent once it fits."""
    try:
        to_variant("modes", ["mirror"])
    except (TypeError, ValueError):
        result = {k: v for k, v in result.items() if k != "modes"}
    return result


def launch_params(options: Dict[str, Any]) -> Dict[str, str]:
    params = {"sender": options.get("sender-name"), "session": options.get("session-id")}
    for key, value in dict(options.get("receiver-params") or {}).items():
        params[str(key)] = value
    return {k: str(v) for k, v in params.items() if v not in (None, "")}


def end_code(error: BaseException) -> str:
    if isinstance(error, dial.DialError):
        return "declined" if error.reason == "refused" else "unsupported-source"
    if isinstance(error, netprobe.ProbeError):
        return "no-answer"
    return "backend-failed"


class DialSession(BackendSession):
    backend: "DialBackend"

    def __init__(self, backend, number, endpoint_id, options):
        super().__init__(backend, number, endpoint_id, options)
        self.run_url = ""

    def on_connect(self) -> None:
        receiver = self.backend.receivers.get(self.endpoint_id)
        if receiver is None:
            self.ended("no-answer", "the receiver is gone")
            return
        params = launch_params(self.options)
        netprobe.run_in_thread(lambda: dial.launch(receiver, dial.LUMA_APP, params), self._launched)

    def _launched(self, run_url: Optional[str], error: Optional[BaseException]) -> None:
        if self.state == "ended":
            if run_url:
                self._stop_app(run_url)
            return
        if error is not None:
            log.info("launch on %s failed: %s", self.endpoint_id, error)
            self.ended(end_code(error), str(error))
            return
        self.run_url = run_url or ""
        self.connected({"receiver-app": dial.LUMA_APP})

    def on_start_stream(self, stream: Dict[str, Any], fds) -> None:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        raise DBusError("NotSupported", "the Luma receiver app takes its stream over Beam")

    def _stop_app(self, run_url: str) -> None:
        receiver = self.backend.receivers.get(self.endpoint_id)
        if receiver is not None:
            netprobe.run_in_thread(lambda: dial.stop(receiver, run_url),
                                   lambda stopped, error: log.info("stop %s: stopped=%s error=%s",
                                                                   self.endpoint_id, stopped, error))

    def on_stop(self) -> None:
        run_url, self.run_url = self.run_url, ""
        self.ended("", "")
        if run_url:
            self._stop_app(run_url)


class DialBackend(Backend):
    name = "dial"
    bus_name = "org.projectluma.Cast1.Backend.DIAL"
    protocols = ("dial",)
    session_class = DialSession

    def __init__(self, loop: GLib.MainLoop, search=None, **kwargs):
        super().__init__(loop, **kwargs)
        self.receivers: Dict[str, dial.Receiver] = {}
        self.locations: Dict[str, str] = {}  # location -> endpoint id
        self.seen: Dict[str, int] = {}
        self.described_at: Dict[str, float] = {}
        self.describing: set = set()
        self.scanner = Scanner(dial.SSDP_TARGET, self._found, self._round_done, search)

    def capabilities(self) -> Dict[str, Any]:
        return {"media": False}

    def on_start_discovery(self, options: Dict[str, Any]) -> None:
        self.scanner.start(bool(options.get("active", True)))

    def on_stop_discovery(self) -> None:
        self.scanner.stop()

    def _found(self, sender: str, headers: Dict[str, str]) -> None:
        if headers.get("st", "").lower() != dial.SSDP_TARGET:
            return
        location = headers.get("location", "")
        eid = self.locations.get(location)
        if eid:
            self.seen[eid] = self.scanner.round
            if time.monotonic() - self.described_at.get(eid, 0) < REDESCRIBE_S:
                return
        if location in self.describing:
            return
        self.describing.add(location)
        netprobe.run_in_thread(lambda: dial.describe(sender, location, headers),
                               lambda receiver, error: self._described(location, receiver, error))

    def _described(self, location: str, receiver: Optional[dial.Receiver], error) -> None:
        self.describing.discard(location)
        if error is not None or receiver is None:
            log.debug("description %s failed: %s", location, error)
            return
        eid = receiver.endpoint_id
        old = self.receivers.get(eid)
        if old is not None and old.location != location:
            self.locations.pop(old.location, None)
        self.receivers[eid] = receiver
        self.locations[location] = eid
        self.seen[eid] = self.scanner.round
        self.described_at[eid] = time.monotonic()
        self.set_endpoint(eid, dial.endpoint_info(receiver))

    def _in_session(self, eid: str) -> bool:
        return any(s.endpoint_id == eid and s.state != "ended" for s in self.sessions.values())

    def _round_done(self, round_number: int) -> None:
        for eid, last in list(self.seen.items()):
            if round_number - last >= MISSED_ROUNDS and not self._in_session(eid):
                receiver = self.receivers.pop(eid, None)
                if receiver is not None:
                    self.locations.pop(receiver.location, None)
                self.seen.pop(eid, None)
                self.described_at.pop(eid, None)
                self.remove_endpoint(eid)

    def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
        receiver = self.receivers.get(endpoint_id)
        if receiver is None:
            reply({"ready": False, "reason": "unreachable", "error": "unreachable"})
            return
        timeout = max(0.3, int(options.get("timeout-ms") or 2000) / 1000 - 0.2)
        netprobe.probe_reply(lambda: dial.probe(receiver, timeout=timeout), lambda r: reply(wire(r)))

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        # DIAL stores no pairing.
        log.info("forget %s: nothing stored", endpoint_id)
