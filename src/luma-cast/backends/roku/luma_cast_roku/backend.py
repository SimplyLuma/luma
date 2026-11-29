# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""org.projectluma.Cast1.Backend.Roku: Roku players and TVs through ECP.

A Roku route launches the Luma receiver channel; the picture travels over
Beam, not through this backend, so endpoints list only `receiver-app`.
"""

from __future__ import annotations

import logging
import os
import time
import urllib.parse
from typing import Any, Dict, Optional

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_cast_backend import netprobe
from luma_cast_backend.service import Backend, BackendSession, DBusError, to_variant

from . import ecp
from .ssdpscan import MISSED_ROUNDS, Scanner

log = logging.getLogger("luma-cast-roku")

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
    if isinstance(error, ecp.EcpError):
        return "declined" if error.reason == "refused" else "unsupported-source"
    if isinstance(error, netprobe.ProbeError):
        return "no-answer"
    return "backend-failed"


class RokuSession(BackendSession):
    backend: "RokuBackend"

    def __init__(self, backend, number, endpoint_id, options):
        super().__init__(backend, number, endpoint_id, options)
        self.channel = ""

    def on_connect(self) -> None:
        info = self.backend.devices.get(self.endpoint_id)
        if info is None:
            self.ended("no-answer", "the Roku is gone")
            return
        params = launch_params(self.options)

        def work() -> str:
            channel = ecp.luma_app_id(ecp.query_apps(info))
            if not channel:
                raise ecp.EcpError("unsupported", f"the Luma receiver app is not installed on {info.name}")
            ecp.launch(info, channel, params)
            return channel
        netprobe.run_in_thread(work, self._launched)

    def _launched(self, channel: Optional[str], error: Optional[BaseException]) -> None:
        if self.state == "ended":
            if channel:
                self._stop_channel(channel)
            return
        if error is not None:
            log.info("launch on %s failed: %s", self.endpoint_id, error)
            self.ended(end_code(error), str(error))
            return
        self.channel = channel or ""
        self.connected({"receiver-app": self.channel})

    def on_start_stream(self, stream: Dict[str, Any], fds) -> None:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        raise DBusError("NotSupported", "the Luma receiver app takes its stream over Beam")

    def _stop_channel(self, channel: str) -> None:
        info = self.backend.devices.get(self.endpoint_id)
        if info is not None:
            netprobe.run_in_thread(lambda: ecp.stop(info, channel),
                                   lambda pressed, error: log.info("stop %s: pressed=%s error=%s",
                                                                   self.endpoint_id, pressed, error))

    def on_stop(self) -> None:
        channel, self.channel = self.channel, ""
        self.ended("", "")
        if channel:
            self._stop_channel(channel)


class RokuBackend(Backend):
    name = "roku"
    bus_name = "org.projectluma.Cast1.Backend.Roku"
    protocols = ("roku",)
    session_class = RokuSession

    def __init__(self, loop: GLib.MainLoop, search=None, **kwargs):
        super().__init__(loop, **kwargs)
        self.devices: Dict[str, ecp.DeviceInfo] = {}
        self.hosts: Dict[str, str] = {}
        self.seen: Dict[str, int] = {}
        self.described_at: Dict[str, float] = {}
        self.describing: set = set()
        self.scanner = Scanner(ecp.SSDP_TARGET, self._found, self._round_done, search)

    def capabilities(self) -> Dict[str, Any]:
        return {"media": False}

    def on_start_discovery(self, options: Dict[str, Any]) -> None:
        self.scanner.start(bool(options.get("active", True)))

    def on_stop_discovery(self) -> None:
        self.scanner.stop()

    def _found(self, sender: str, headers: Dict[str, str]) -> None:
        if headers.get("st", "").lower() != ecp.SSDP_TARGET and \
                not headers.get("usn", "").lower().startswith("uuid:roku:ecp"):
            return
        # Only talk to the address that answered, whatever LOCATION says.
        location_host = urllib.parse.urlsplit(headers.get("location", "")).hostname or ""
        if location_host.lower() != sender.lower():
            return
        eid = self.hosts.get(sender)
        if eid:
            self.seen[eid] = self.scanner.round
            if time.monotonic() - self.described_at.get(eid, 0) < REDESCRIBE_S:
                return
        if sender in self.describing:
            return
        self.describing.add(sender)
        netprobe.run_in_thread(lambda: ecp.device_info(sender),
                               lambda info, error: self._described(sender, info, error))

    def _described(self, sender: str, info: Optional[ecp.DeviceInfo], error) -> None:
        self.describing.discard(sender)
        if error is not None or info is None:
            log.debug("device-info from %s failed: %s", sender, error)
            return
        eid = info.endpoint_id
        old = self.devices.get(eid)
        if old is not None and old.host != info.host:
            self.hosts.pop(old.host, None)
        self.devices[eid] = info
        self.hosts[sender] = eid
        self.seen[eid] = self.scanner.round
        self.described_at[eid] = time.monotonic()
        self.set_endpoint(eid, ecp.endpoint_info(info))

    def _in_session(self, eid: str) -> bool:
        return any(s.endpoint_id == eid and s.state != "ended" for s in self.sessions.values())

    def _round_done(self, round_number: int) -> None:
        for eid, last in list(self.seen.items()):
            if round_number - last >= MISSED_ROUNDS and not self._in_session(eid):
                info = self.devices.pop(eid, None)
                if info is not None:
                    self.hosts.pop(info.host, None)
                self.seen.pop(eid, None)
                self.described_at.pop(eid, None)
                self.remove_endpoint(eid)

    def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
        info = self.devices.get(endpoint_id)
        if info is None:
            reply({"ready": False, "reason": "unreachable", "error": "unreachable"})
            return
        timeout = max(0.3, int(options.get("timeout-ms") or 2000) / 1000 - 0.2) / 2
        netprobe.probe_reply(lambda: ecp.probe(info.host, timeout=timeout), lambda r: reply(wire(r)))

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        # ECP stores no pairing.
        log.info("forget %s: nothing stored", endpoint_id)
