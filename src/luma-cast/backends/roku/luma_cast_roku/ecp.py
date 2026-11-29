# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Roku External Control Protocol (ECP) client: device info, apps, launch, probe.

Standard library plus luma_cast_backend.netprobe only, so it is tested without
GObject. Every function blocks; the backend calls them from a worker thread.
"""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from luma_cast_backend import netprobe

SSDP_TARGET = "roku:ecp"
PORT = 8060
# The Luma receiver channel (stream W, src/luma-beam-receivers). A sideloaded
# developer channel always has the id "dev"; a published channel is matched by name.
LUMA_CHANNEL_IDS = ("dev",)
LUMA_APP_NAME = re.compile(r"\b(luma|beam)\b", re.IGNORECASE)
LIMITED_MESSAGE = ("This Roku only accepts commands from apps it trusts. On the Roku, open "
                   "Settings > System > Advanced system settings > Control by mobile apps "
                   "and choose Permissive.")
DISABLED_MESSAGE = ("Control by mobile apps is off on this Roku. On the Roku, open "
                    "Settings > System > Advanced system settings > Control by mobile apps "
                    "and choose Permissive.")
RESOLUTIONS = {"480p": (720, 480), "720p": (1280, 720), "1080p": (1920, 1080),
               "4k": (3840, 2160), "2160p": (3840, 2160)}
MAX_LAUNCH_PARAMS = 16


class EcpError(Exception):
    """An ECP command failed. reason is a Beam probe reason: refused, unsupported, unreachable."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


@dataclass
class DeviceInfo:
    host: str
    udn: str = ""
    serial: str = ""
    name: str = ""
    vendor: str = ""
    model: str = ""
    wifi_mac: str = ""
    ethernet_mac: str = ""
    is_tv: bool = False
    ui_resolution: str = ""
    ecp_mode: str = ""
    extra: Dict[str, str] = field(default_factory=dict)

    @property
    def endpoint_id(self) -> str:
        return (self.udn or self.serial or self.host).lower()

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{PORT}"


def _text(root: ET.Element, name: str) -> str:
    element = root.find(name)
    return (element.text or "").strip() if element is not None else ""


def _mac(value: str) -> str:
    value = value.strip().lower()
    return value if re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", value) and value != "00:00:00:00:00:00" else ""


def parse_device_info(host: str, data: bytes) -> DeviceInfo:
    root = ET.fromstring(data)
    if root.tag != "device-info":
        raise EcpError("unsupported", "not an ECP device-info answer")
    return DeviceInfo(
        host=host,
        udn=_text(root, "udn").lower(),
        serial=_text(root, "serial-number"),
        name=_text(root, "user-device-name") or _text(root, "friendly-device-name")
        or _text(root, "default-device-name") or "Roku",
        vendor=_text(root, "vendor-name"),
        model=_text(root, "model-number") or _text(root, "model-name"),
        wifi_mac=_mac(_text(root, "wifi-mac")),
        ethernet_mac=_mac(_text(root, "ethernet-mac")),
        is_tv=_text(root, "is-tv").lower() == "true",
        ui_resolution=_text(root, "ui-resolution").lower(),
        ecp_mode=_text(root, "ecp-setting-mode").lower(),
    )


def parse_apps(data: bytes) -> List[Tuple[str, str]]:
    root = ET.fromstring(data)
    return [(app.get("id", ""), (app.text or "").strip()) for app in root.iter("app") if app.get("id")]


def parse_active_app(data: bytes) -> Optional[Tuple[str, str]]:
    root = ET.fromstring(data)
    app = root.find("app")
    if app is None:
        return None
    return app.get("id", ""), (app.text or "").strip()


def is_luma_app(app_id: str, name: str) -> bool:
    return app_id in LUMA_CHANNEL_IDS or bool(LUMA_APP_NAME.search(name or ""))


def luma_app_id(apps: List[Tuple[str, str]]) -> str:
    """The installed Luma receiver channel's id, or ""."""
    for app_id, name in apps:
        if is_luma_app(app_id, name):
            return app_id
    return ""


def identifiers(info: DeviceInfo) -> List[str]:
    """Beam `type:value` identifiers, lower case, for merging with other routes."""
    found = [f"mac:{mac}" for mac in (info.wifi_mac, info.ethernet_mac) if mac]
    if info.udn:
        found.append(f"uuid:{info.udn}")
    if info.serial and info.vendor:
        found.append(f"serial:{info.vendor}/{info.serial}".lower())
    return list(dict.fromkeys(i.lower() for i in found))


def endpoint_info(info: DeviceInfo) -> Dict[str, Any]:
    """luma-cast endpoint info (docs/architecture/luma-cast-backends.md section 2)."""
    return {
        "protocol": "roku",
        "name": info.name,
        "unique-id": info.udn or None,
        "mac-addresses": [m for m in (info.wifi_mac, info.ethernet_mac) if m],
        "addresses": [info.host],
        "manufacturer": info.vendor or "Roku",
        "model": info.model or None,
        "kind": "tv",
        # A receiver app, not a stream: "app" in sources would mean "share one window".
        "sources": ["receiver-app"],
        "audio": True,
        "busy": False,
        "wifi-direct": False,
        "may-ask-for-code": False,
        "identifiers": identifiers(info),
    }


def device_info(host: str, timeout: float = 1.5) -> DeviceInfo:
    base = DeviceInfo(host=host).base_url
    try:
        return parse_device_info(host, netprobe.http_get(f"{base}/query/device-info", timeout=timeout))
    except ET.ParseError as e:
        raise EcpError("unsupported", f"bad device-info: {e}") from e


def query_apps(info: DeviceInfo, timeout: float = 1.5) -> List[Tuple[str, str]]:
    status, _headers, body = netprobe.http_request("GET", f"{info.base_url}/query/apps", timeout=timeout)
    if status == 403:
        raise EcpError("refused", DISABLED_MESSAGE if info.ecp_mode == "disabled" else LIMITED_MESSAGE)
    if status != 200:
        raise EcpError("unsupported", f"/query/apps answered {status}")
    try:
        return parse_apps(body)
    except ET.ParseError as e:
        raise EcpError("unsupported", f"bad app list: {e}") from e


def active_app(info: DeviceInfo, timeout: float = 1.5) -> Optional[Tuple[str, str]]:
    status, _headers, body = netprobe.http_request("GET", f"{info.base_url}/query/active-app", timeout=timeout)
    if status == 403:
        raise EcpError("refused", LIMITED_MESSAGE)
    if status != 200:
        raise EcpError("unsupported", f"/query/active-app answered {status}")
    return parse_active_app(body)


def launch_path(channel: str, params: Dict[str, str]) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", channel):
        raise ValueError(f"bad channel id {channel!r}")
    items = [(str(k), str(v)) for k, v in list(params.items())[:MAX_LAUNCH_PARAMS] if v is not None]
    query = urllib.parse.urlencode(items)
    return f"/launch/{channel}" + (f"?{query}" if query else "")


def launch(info: DeviceInfo, channel: str, params: Dict[str, str], timeout: float = 3.0) -> None:
    status, _headers, _body = netprobe.http_request(
        "POST", info.base_url + launch_path(channel, params), timeout=timeout)
    if status == 403:
        raise EcpError("refused", LIMITED_MESSAGE)
    if status == 404:
        raise EcpError("unsupported", f"channel {channel} is not installed")
    if status not in (200, 202, 204):
        raise EcpError("unsupported", f"launch answered {status}")


def stop(info: DeviceInfo, channel: str, timeout: float = 1.5) -> bool:
    """Press Home, but only while our channel is the app on screen. True if it pressed."""
    current = active_app(info, timeout=timeout)
    if current is None or current[0] != channel:
        return False
    status, _headers, _body = netprobe.http_request("POST", f"{info.base_url}/keypress/Home", timeout=timeout)
    if status == 403:
        raise EcpError("refused", LIMITED_MESSAGE)
    return status in (200, 202, 204)


def probe_result(info: DeviceInfo, apps: Optional[List[Tuple[str, str]]],
                 error: Optional[EcpError] = None) -> Dict[str, Any]:
    """Probe answer with the Beam route keys (docs/beam/routes.md section 4) and the
    luma-cast probe keys (docs/architecture/luma-cast-backends.md section 2a)."""
    ids = identifiers(info)
    macs = [m for m in (info.wifi_mac, info.ethernet_mac) if m]
    result: Dict[str, Any] = {"audio": True, "pairing": "none", "latency": "normal",
                              "identifiers": ids, "mac-addresses": macs, "probed": "queried"}
    if info.udn:
        result["unique-id"] = info.udn
    size = RESOLUTIONS.get(info.ui_resolution)
    if size:
        result["max_width"], result["max_height"] = size
        result["max-width"], result["max-height"] = size
    if error is not None:
        result.update(ready=False, reason=error.reason, message=str(error), modes=[], apps=[],
                      luma_receiver=False, error="failed")
        return result
    names = [name for _id, name in apps or []]
    luma = bool(luma_app_id(apps or []))
    result.update({
        "ready": True,
        "modes": ["mirror"] if luma else [],
        "apps": names,
        "luma_receiver": luma,
        "app": True,
        "luma-receiver": luma,
    })
    return result


def failure(error: Exception) -> Dict[str, Any]:
    """Probe answer when the Roku could not be asked at all."""
    text = str(error)
    if isinstance(error, EcpError):
        reason, code = error.reason, "bad-answer"
    elif text in ("timeout", "unreachable"):
        reason, code = text, text
    else:  # http-<status>
        reason, code = "unsupported", "bad-answer"
    return {"ready": False, "reason": reason, "message": text, "modes": [], "error": code}


def probe(host: str, timeout: float = 1.5) -> Dict[str, Any]:
    try:
        info = device_info(host, timeout=timeout)
    except (EcpError, netprobe.ProbeError) as e:
        return failure(e)
    try:
        apps = query_apps(info, timeout=timeout)
    except EcpError as e:
        return probe_result(info, None, e)
    except netprobe.ProbeError as e:
        return dict(failure(e), identifiers=identifiers(info))
    return probe_result(info, apps)
