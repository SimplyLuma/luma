# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""UPnP device descriptions and SOAP control for DLNA media renderers.

Blocking helpers; the backend runs them on worker threads. Descriptions come
from the network and are untrusted: only plain http URLs on the host that
answered discovery are followed, sizes are capped and DTDs are refused.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape, quoteattr

from luma_cast_backend import routecaps

log = logging.getLogger("luma-cast-dlna.upnp")

NS_DEVICE = "urn:schemas-upnp-org:device-1-0"
NS_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
NS_CONTROL = "urn:schemas-upnp-org:control-1-0"
USER_AGENT = "Linux UPnP/1.1 LumaCast/0.1"
MAX_DOCUMENT = 512 * 1024
SERVICE_NAMES = ("AVTransport", "RenderingControl", "ConnectionManager")

# UPnP AVTransport errors that mean "this renderer cannot play what we sent".
UNSUPPORTED_ERRORS = {714, 715, 716}


class UpnpError(Exception):
    def __init__(self, code: int, description: str, action: str = ""):
        super().__init__(f"{action} failed with UPnP error {code}: {description}".strip())
        self.code = code
        self.description = description


class UnsafeDocument(ValueError):
    pass


@dataclass
class Service:
    service_type: str
    control_url: str


@dataclass
class Renderer:
    location: str
    host: str
    udn: str
    name: str
    manufacturer: str = ""
    model: str = ""
    device_type: str = ""
    services: Dict[str, Service] = field(default_factory=dict)
    sink_protocols: List[str] = field(default_factory=list)
    # MACs the description names, e.g. Samsung's sec:ProductCap ScreenMirroringP2PMAC
    # (its Wi-Fi Direct address, which merges the TV's DLNA and Miracast entries).
    mac_addresses: List[str] = field(default_factory=list)

    @property
    def endpoint_uuid(self) -> str:
        return re.sub(r"^uuid:", "", self.udn.strip(), flags=re.IGNORECASE).lower()

    @property
    def is_renderer(self) -> bool:
        return ":MediaRenderer:" in self.device_type and "AVTransport" in self.services

    @property
    def video(self) -> bool:
        """True unless the renderer listed its formats and none of them is video."""
        if not self.sink_protocols:
            return True
        return any(":video/" in p for p in self.sink_protocols)

    @property
    def mpeg_ts(self) -> bool:
        if not self.sink_protocols:
            return True
        return any(":video/mp2t" in p or ":video/mpeg" in p or ":video/vnd.dlna.mpeg-tts" in p or ":*:*:" in p
                   for p in self.sink_protocols)


AUDIO_MIME_CODECS = (("audio/mpeg", "mp3"), ("audio/mp4", "aac"), ("audio/aac", "aac"), ("audio/vnd.dlna.adts", "aac"),
                     ("audio/l16", "pcm"), ("audio/wav", "pcm"), ("audio/x-wav", "pcm"), ("audio/flac", "flac"),
                     ("audio/x-flac", "flac"))


def probe_from_renderer(renderer: Renderer) -> Dict[str, object]:
    """Probe answer (contract section 2a) from a fresh description and GetProtocolInfo."""
    mimes = []
    for entry in renderer.sink_protocols:
        parts = entry.split(":")
        if len(parts) >= 3 and parts[0].lower() == "http-get" and parts[2] not in mimes and parts[2] != "*":
            mimes.append(parts[2].lower())
    streamable = renderer.video and renderer.mpeg_ts
    audio = []
    for mime, codec in AUDIO_MIME_CODECS:
        if any(m == mime or m.startswith(mime + ";") for m in mimes) and codec not in audio:
            audio.append(codec)
    return {
        "modes": ["mirror", "extend", "window", "media"] if streamable else ["media"],
        "audio": True, "pairing": "none", "latency": "high",
        "video_codecs": ["h264"] if streamable else [],
        "audio_codecs": audio or ["aac"],
        "media_types": mimes,
        "identifiers": routecaps.identifiers(uuid=renderer.endpoint_uuid, p2p_macs=renderer.mac_addresses,
                                             addresses=[renderer.host]),
        "manufacturer": renderer.manufacturer or None,
        "model": renderer.model or None,
        "probed": "queried",
    }


def _check_url(url: str, host: Optional[str]) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise UnsafeDocument(f"refusing non-http URL {url!r}")
    if host is not None and parsed.hostname.lower() != host.lower():
        raise UnsafeDocument(f"refusing URL {url!r} on a host other than {host}")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - never follow renderer redirects
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _read(response) -> bytes:
    data = response.read(MAX_DOCUMENT + 1)
    if len(data) > MAX_DOCUMENT:
        raise UnsafeDocument("document larger than 512 KiB")
    return data


def _parse_xml(data: bytes) -> ET.Element:
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise UnsafeDocument("refusing an XML document with a DTD")
    return ET.fromstring(data)


def _text(element: Optional[ET.Element], path: str, ns: Dict[str, str]) -> str:
    if element is None:
        return ""
    found = element.find(path, ns)
    return (found.text or "").strip() if found is not None and found.text else ""


def describe(location: str, timeout: float = 5.0) -> Renderer:
    """Fetch and parse a device description (and the renderer's sink formats)."""
    host = urllib.parse.urlparse(location).hostname or ""
    _check_url(location, None)
    started = time.monotonic()
    request = urllib.request.Request(location, headers={"User-Agent": USER_AGENT})
    with _opener.open(request, timeout=timeout) as response:
        root = _parse_xml(_read(response))
    renderer = parse_description(root, location)
    log.debug("described %s (%s) in %.0f ms", renderer.name, location, (time.monotonic() - started) * 1000)
    cm = renderer.services.get("ConnectionManager")
    if renderer.is_renderer and cm is not None:
        try:
            info = soap(cm, "GetProtocolInfo", (), timeout=timeout)
            renderer.sink_protocols = [p.strip() for p in info.get("Sink", "").split(",") if p.strip()]
        except (UpnpError, OSError, ET.ParseError, UnsafeDocument) as error:
            log.info("%s did not list its formats: %s", renderer.name, error)
    del host
    return renderer


def parse_description(root: ET.Element, location: str) -> Renderer:
    ns = {"d": NS_DEVICE}
    host = urllib.parse.urlparse(location).hostname or ""
    base = _text(root, "d:URLBase", ns) or location
    devices = [root.find("d:device", ns)]
    renderer_device = None
    while devices:
        device = devices.pop(0)
        if device is None:
            continue
        if ":MediaRenderer:" in _text(device, "d:deviceType", ns):
            renderer_device = device
            break
        devices.extend(device.findall("d:deviceList/d:device", ns))
    device = renderer_device if renderer_device is not None else root.find("d:device", ns)
    if device is None:
        raise ValueError("the description has no device")

    renderer = Renderer(
        location=location, host=host,
        udn=_text(device, "d:UDN", ns),
        name=_text(device, "d:friendlyName", ns)[:200],
        manufacturer=_text(device, "d:manufacturer", ns)[:200],
        model=" ".join(p for p in (_text(device, "d:modelName", ns), _text(device, "d:modelNumber", ns)) if p)[:200],
        device_type=_text(device, "d:deviceType", ns),
    )
    for service in device.findall("d:serviceList/d:service", ns):
        service_type = _text(service, "d:serviceType", ns)
        control = _text(service, "d:controlURL", ns)
        for short in SERVICE_NAMES:
            if service_type.startswith(f"urn:schemas-upnp-org:service:{short}:") and control:
                url = urllib.parse.urljoin(base, control)
                try:
                    renderer.services[short] = Service(service_type, _check_url(url, host))
                except UnsafeDocument as error:
                    log.warning("%s: %s", renderer.name or location, error)
    for element in device.iter():
        if element.tag.rsplit("}", 1)[-1] == "ProductCap" and element.text:
            for mac in re.findall(r"P2PMAC=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", element.text):
                if mac.lower() not in renderer.mac_addresses:
                    renderer.mac_addresses.append(mac.lower())
    if not renderer.udn:
        raise ValueError("the description has no UDN")
    if not renderer.name:
        renderer.name = renderer.model or host
    return renderer


def soap_envelope(service_type: str, action: str, arguments: Sequence[Tuple[str, object]]) -> bytes:
    args = "".join(f"<{name}>{escape(str(value))}</{name}>" for name, value in arguments)
    return ('<?xml version="1.0" encoding="utf-8"?>'
            f'<s:Envelope xmlns:s="{NS_SOAP}" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u={quoteattr(service_type)}>{args}</u:{action}></s:Body>'
            '</s:Envelope>').encode("utf-8")


def soap(service: Service, action: str, arguments: Sequence[Tuple[str, object]], timeout: float = 6.0) -> Dict[str, str]:
    """Call one action; returns the response arguments, raises UpnpError or OSError."""
    started = time.monotonic()
    request = urllib.request.Request(
        service.control_url, data=soap_envelope(service.service_type, action, arguments), method="POST",
        headers={"Content-Type": 'text/xml; charset="utf-8"',
                 "SOAPACTION": f'"{service.service_type}#{action}"',
                 "User-Agent": USER_AGENT})
    try:
        with _opener.open(request, timeout=timeout) as response:
            root = _parse_xml(_read(response))
    except urllib.error.HTTPError as error:
        body = b""
        try:
            body = error.read(MAX_DOCUMENT)
        except OSError:
            pass
        code, description = parse_fault(body)
        log.info("%s -> HTTP %s, UPnP error %s %s (%.0f ms)", action, error.code, code, description,
                 (time.monotonic() - started) * 1000)
        raise UpnpError(code or error.code, description or str(error.reason), action) from None
    body_element = root.find(f"{{{NS_SOAP}}}Body")
    result: Dict[str, str] = {}
    if body_element is not None and len(body_element):
        for child in body_element[0]:
            result[child.tag.split("}")[-1]] = (child.text or "").strip()
    log.debug("%s -> ok (%.0f ms)", action, (time.monotonic() - started) * 1000)
    return result


def parse_fault(body: bytes) -> Tuple[int, str]:
    try:
        root = _parse_xml(body)
    except (ET.ParseError, UnsafeDocument):
        return 0, ""
    code = root.find(f".//{{{NS_CONTROL}}}errorCode")
    description = root.find(f".//{{{NS_CONTROL}}}errorDescription")
    try:
        number = int((code.text or "0").strip()) if code is not None else 0
    except ValueError:
        number = 0
    return number, (description.text or "").strip() if description is not None else ""


def format_time(microseconds: int) -> str:
    seconds = max(0, int(microseconds // 1_000_000))
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def parse_time(value: str) -> Optional[int]:
    """'1:02:03.500' -> microseconds; None for NOT_IMPLEMENTED or garbage."""
    match = re.fullmatch(r"\s*(\d+):(\d{1,2}):(\d{1,2})(?:\.(\d+))?\s*", value or "")
    if not match:
        return None
    hours, minutes, seconds = (int(match.group(i)) for i in (1, 2, 3))
    fraction = match.group(4) or ""
    micro = int((fraction + "000000")[:6]) if fraction else 0
    return ((hours * 60 + minutes) * 60 + seconds) * 1_000_000 + micro


def didl_lite(url: str, mime_type: str, title: str, upnp_class: str, features: str = "*") -> str:
    protocol_info = f"http-get:*:{mime_type}:{features}"
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="luma-cast" parentID="0" restricted="1">'
            f'<dc:title>{escape(title)}</dc:title>'
            f'<upnp:class>{escape(upnp_class)}</upnp:class>'
            f'<res protocolInfo={quoteattr(protocol_info)}>{escape(url)}</res>'
            '</item></DIDL-Lite>')


def upnp_class_for(mime_type: str) -> str:
    if mime_type.startswith("audio/"):
        return "object.item.audioItem.musicTrack"
    if mime_type.startswith("image/"):
        return "object.item.imageItem.photo"
    return "object.item.videoItem"
