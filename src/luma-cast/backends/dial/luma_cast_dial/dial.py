# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""DIAL client (DIAL 2.x): device description, app status, launch and stop, probe.

Standard library plus luma_cast_backend.netprobe only, so it is tested without
GObject. Every function blocks; the backend calls them from a worker thread.
"""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from luma_cast_backend import netprobe

SSDP_TARGET = "urn:dial-multiscreen-org:service:dial:1"
# DIAL name of the Luma receiver app (stream W: Fire TV and other DIAL receivers).
LUMA_APP = "LumaBeam"
# Origin sent with every app request. DIAL 2 receivers check it against the
# app's allowed origins and answer 403 without one; the Luma app allows this one.
ORIGIN = "https://projectluma.org"
MAX_LAUNCH_PARAMS = 16


class DialError(Exception):
    """A DIAL request failed. reason is a Beam probe reason: refused, unsupported, unreachable."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


@dataclass
class Receiver:
    host: str
    location: str
    app_url: str
    udn: str = ""
    name: str = ""
    manufacturer: str = ""
    model: str = ""
    device_type: str = ""
    serial: str = ""
    wake_mac: str = ""

    @property
    def endpoint_id(self) -> str:
        return (self.udn or self.host).lower()

    @property
    def is_roku(self) -> bool:
        return self.device_type.startswith("urn:roku-com:")

    def app_resource(self, name: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name):
            raise ValueError(f"bad DIAL app name {name!r}")
        return self.app_url.rstrip("/") + "/" + name


@dataclass
class AppStatus:
    name: str
    state: str
    allow_stop: bool
    run_url: str

    @property
    def installed(self) -> bool:
        return not self.state.startswith("installable")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(root: ET.Element, name: str) -> Optional[ET.Element]:
    for element in root.iter():
        if _local(element.tag) == name:
            return element
    return None


def _same_host(url: str, host: str) -> bool:
    return (urllib.parse.urlsplit(url).hostname or "").lower() == host.lower()


def wake_mac(headers: Dict[str, str]) -> str:
    """The MAC in an SSDP `WAKEUP: MAC=aa:bb:...;Timeout=10` header, or ""."""
    match = re.search(r"MAC=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", headers.get("wakeup", ""))
    mac = match.group(1).lower() if match else ""
    return "" if mac == "00:00:00:00:00:00" else mac


def parse_description(host: str, location: str, app_url: str, body: bytes,
                      ssdp_headers: Optional[Dict[str, str]] = None) -> Receiver:
    if not app_url:
        raise DialError("unsupported", "no Application-URL header: not a DIAL server")
    app_url = urllib.parse.urljoin(location, app_url)
    if not _same_host(app_url, host):
        raise DialError("unsupported", "Application-URL points at another host")
    root = ET.fromstring(body)
    device = _child(root, "device")
    if device is None:
        raise DialError("unsupported", "no device in the description")

    def text(name: str) -> str:
        for element in device:
            if _local(element.tag) == name:
                return (element.text or "").strip()
        return ""
    udn = text("UDN").lower()
    return Receiver(
        host=host, location=location, app_url=app_url,
        udn=udn[5:] if udn.startswith("uuid:") else udn,
        name=text("friendlyName") or host,
        manufacturer=text("manufacturer"),
        model=text("modelName"),
        device_type=text("deviceType"),
        serial=text("serialNumber"),
        wake_mac=wake_mac(ssdp_headers or {}),
    )


def describe(host: str, location: str, ssdp_headers: Optional[Dict[str, str]] = None,
             timeout: float = 1.5) -> Receiver:
    if not _same_host(location, host):
        raise DialError("unsupported", "LOCATION points at another host")
    status, headers, body = netprobe.http_request("GET", location, timeout=timeout)
    if status != 200:
        raise DialError("unsupported", f"description answered {status}")
    try:
        return parse_description(host, location, headers.get("application-url", ""), body, ssdp_headers)
    except ET.ParseError as e:
        raise DialError("unsupported", f"bad description: {e}") from e


def identifiers(receiver: Receiver) -> List[str]:
    """Beam `type:value` identifiers, lower case. A serial only for Rokus: other
    receivers' DIAL serials are often one value for a whole model line."""
    found = []
    if receiver.wake_mac:
        found.append(f"mac:{receiver.wake_mac}")
    if receiver.udn:
        found.append(f"uuid:{receiver.udn}")
    if receiver.is_roku and receiver.serial and receiver.manufacturer:
        found.append(f"serial:{receiver.manufacturer}/{receiver.serial}")
    return list(dict.fromkeys(i.lower() for i in found))


def endpoint_info(receiver: Receiver) -> Dict[str, Any]:
    """luma-cast endpoint info (docs/architecture/luma-cast-backends.md section 2)."""
    return {
        "protocol": "dial",
        "name": receiver.name,
        "unique-id": receiver.udn or None,
        "mac-addresses": [receiver.wake_mac] if receiver.wake_mac else [],
        "addresses": [receiver.host],
        "manufacturer": receiver.manufacturer or None,
        "model": receiver.model or None,
        "kind": "tv",
        # A receiver app, not a stream: "app" in sources would mean "share one window".
        "sources": ["receiver-app"],
        "audio": True,
        "busy": False,
        "wifi-direct": False,
        "may-ask-for-code": False,
        "identifiers": identifiers(receiver),
    }


def parse_app_status(resource: str, body: bytes) -> AppStatus:
    root = ET.fromstring(body)
    if _local(root.tag) != "service":
        raise DialError("unsupported", "not a DIAL app status")
    name = _child(root, "name")
    state = _child(root, "state")
    options = _child(root, "options")
    run_url = ""
    for element in root.iter():
        if _local(element.tag) == "link" and element.get("rel") == "run" and element.get("href"):
            run_url = urllib.parse.urljoin(resource + "/", element.get("href"))
    return AppStatus(
        name=(name.text or "").strip() if name is not None else "",
        state=(state.text or "").strip() if state is not None else "",
        allow_stop=options is None or options.get("allowStop", "true").lower() == "true",
        run_url=run_url,
    )


def _headers(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    return dict({"Origin": ORIGIN}, **(extra or {}))


def app_status(receiver: Receiver, name: str, timeout: float = 1.5) -> Optional[AppStatus]:
    """The app's status, or None when the receiver does not have it."""
    resource = receiver.app_resource(name)
    status, _headers_in, body = netprobe.http_request("GET", resource, headers=_headers(), timeout=timeout)
    if status == 404:
        return None
    if status == 403:
        raise DialError("refused", f"{receiver.name} does not let Luma ask about {name}")
    if status != 200:
        raise DialError("unsupported", f"app status answered {status}")
    try:
        result = parse_app_status(resource, body)
    except ET.ParseError as e:
        raise DialError("unsupported", f"bad app status: {e}") from e
    if result.run_url and not _same_host(result.run_url, receiver.host):
        result.run_url = ""
    return result


def launch_body(params: Dict[str, str]) -> bytes:
    items = [(str(k), str(v)) for k, v in list(params.items())[:MAX_LAUNCH_PARAMS] if v is not None]
    return urllib.parse.urlencode(items).encode()


def launch(receiver: Receiver, name: str, params: Dict[str, str], timeout: float = 3.0) -> str:
    """Starts the app; returns its run URL ("" when the receiver gave none)."""
    resource = receiver.app_resource(name)
    body = launch_body(params)
    headers = _headers({"Content-Type": 'text/plain; charset="utf-8"'})
    status, headers_in, _body = netprobe.http_request("POST", resource, body=body, headers=headers,
                                                      timeout=timeout)
    if status == 403:
        raise DialError("refused", f"{receiver.name} refused to start {name}")
    if status == 404:
        raise DialError("unsupported", f"{name} is not installed on {receiver.name}")
    if status not in (200, 201):
        raise DialError("unsupported", f"launch answered {status}")
    run_url = urllib.parse.urljoin(resource + "/", headers_in.get("location", "")) \
        if headers_in.get("location") else ""
    if not run_url:
        current = app_status(receiver, name, timeout=timeout)
        run_url = current.run_url if current else ""
    return run_url if run_url and _same_host(run_url, receiver.host) else ""


def stop(receiver: Receiver, run_url: str, timeout: float = 1.5) -> bool:
    """DELETE the run link we got from launch. True if the receiver stopped the app."""
    if not run_url or not _same_host(run_url, receiver.host):
        return False
    status, _headers_in, _body = netprobe.http_request("DELETE", run_url, headers=_headers(), timeout=timeout)
    return status == 200


def failure(error: Exception, receiver: Optional[Receiver] = None) -> Dict[str, Any]:
    text = str(error)
    if isinstance(error, DialError):
        reason, code = error.reason, "bad-answer" if error.reason == "unsupported" else "failed"
    elif text in ("timeout", "unreachable"):
        reason, code = text, text
    else:
        reason, code = "unsupported", "bad-answer"
    result = {"ready": False, "reason": reason, "message": text, "modes": [], "apps": [],
              "luma_receiver": False, "error": code}
    if receiver is not None:
        result["identifiers"] = identifiers(receiver)
    return result


def probe(receiver: Receiver, timeout: float = 1.5) -> Dict[str, Any]:
    """Probe answer with the Beam route keys (docs/beam/routes.md section 4) and the
    luma-cast probe keys (docs/architecture/luma-cast-backends.md section 2a)."""
    try:
        status = app_status(receiver, LUMA_APP, timeout=timeout)
    except (DialError, netprobe.ProbeError) as e:
        return failure(e, receiver)
    luma = status is not None and status.installed
    result: Dict[str, Any] = {
        "ready": True,
        "modes": ["mirror"] if luma else [],
        "audio": True,
        "pairing": "none",
        "latency": "normal",
        "apps": [LUMA_APP] if luma else [],
        "luma_receiver": luma,
        "identifiers": identifiers(receiver),
        "app": True,
        "luma-receiver": luma,
        "probed": "queried",
    }
    if receiver.wake_mac:
        result["mac-addresses"] = [receiver.wake_mac]
    if receiver.udn:
        result["unique-id"] = receiver.udn
    return result
