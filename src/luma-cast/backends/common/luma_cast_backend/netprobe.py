# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Small blocking HTTP and SSDP helpers for capability probes and LAN discovery.

Standard library only, so probe code runs (and is tested) without GObject.
Backends call these from a worker thread through run_in_thread().
"""

from __future__ import annotations

import http.client
import select
import socket
import ssl
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple

SSDP_ADDR = ("239.255.255.250", 1900)
MAX_BODY = 1 << 20


class ProbeError(Exception):
    """A probe request failed; str() is a short reason (timeout, unreachable, http-404)."""


def http_request(method: str, url: str, *, body: bytes = b"", headers: Optional[Dict[str, str]] = None,
                 timeout: float = 1.5, insecure_tls: bool = False) -> Tuple[int, Dict[str, str], bytes]:
    """One HTTP request. insecure_tls is for receivers with self-signed certificates on the LAN."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        context = ssl.create_default_context()
        if insecure_tls:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    try:
        conn.request(method, path, body=body or None, headers=dict(headers or {}))
        response = conn.getresponse()
        data = response.read(MAX_BODY)
        return response.status, {k.lower(): v for k, v in response.getheaders()}, data
    except socket.timeout as e:
        raise ProbeError("timeout") from e
    except (OSError, http.client.HTTPException) as e:
        raise ProbeError("unreachable") from e
    finally:
        conn.close()


def http_get(url: str, **kwargs) -> bytes:
    status, _headers, data = http_request("GET", url, **kwargs)
    if status != 200:
        raise ProbeError(f"http-{status}")
    return data


def xml_text(root: ET.Element, name: str) -> str:
    """Text of the first element called name in any namespace, or ""."""
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == name:
            return (element.text or "").strip()
    return ""


def ssdp_search(targets: List[str], wait: float = 2.0, mx: int = 1,
                sock: Optional[socket.socket] = None) -> List[Tuple[str, Dict[str, str]]]:
    """M-SEARCH for each target; returns (sender address, lowercased headers) per answer."""
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.bind(("", 0))
    try:
        for target in targets:
            message = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                       f"MX: {mx}\r\nST: {target}\r\n\r\n").encode()
            sock.sendto(message, SSDP_ADDR)
        answers = []
        end = time.monotonic() + wait
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select([sock], [], [], left)
            if not ready:
                break
            data, sender = sock.recvfrom(65535)
            headers = parse_ssdp(data)
            if headers is not None:
                answers.append((sender[0], headers))
        return answers
    finally:
        if own:
            sock.close()


def parse_ssdp(data: bytes) -> Optional[Dict[str, str]]:
    """Headers of an SSDP response or NOTIFY, lowercased; None for anything else."""
    lines = data.decode("utf-8", "replace").split("\r\n")
    if not lines or not (lines[0].startswith("HTTP/1.1 200") or lines[0].startswith("NOTIFY ")):
        return None
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return headers


def run_in_thread(function: Callable[[], Any], deliver: Callable[[Any, Optional[BaseException]], None]) -> None:
    """Runs function in a daemon thread; deliver(result, error) on the GLib main loop."""
    from gi.repository import GLib  # noqa: PLC0415 - probes stay importable without GObject

    def worker():
        try:
            result, error = function(), None
        except BaseException as e:  # noqa: BLE001
            result, error = None, e
        GLib.idle_add(lambda: (deliver(result, error), False)[1])
    threading.Thread(target=worker, daemon=True).start()


def timed(function: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """function() with probe_ms added; a ProbeError becomes ready=False with a route reason."""
    started = time.monotonic()
    try:
        result = function()
    except ProbeError as e:
        result = {"ready": False, "reason": reason_for(str(e)), "message": str(e)}
    result.setdefault("probe_ms", int((time.monotonic() - started) * 1000))
    return result


def reason_for(error: str) -> str:
    """A ProbeError reason as a Beam route reason: unreachable, refused, unsupported, timeout."""
    if error in ("timeout", "unreachable", "refused", "unsupported"):
        return error
    if error in ("http-401", "http-403"):
        return "refused"
    return "unsupported"


def probe_reply(function: Callable[[], Dict[str, Any]], reply: Callable[[Dict[str, Any]], None]) -> None:
    """The usual Backend.on_probe body: run a blocking probe in a thread and reply with it."""
    run_in_thread(lambda: timed(function),
                  lambda result, error: reply(result if error is None else
                                                      {"ready": False, "reason": "unreachable", "message": str(error)}))
