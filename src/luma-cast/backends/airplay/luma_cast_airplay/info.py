# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Capability probe: GET /info (binary plist, answered before any pairing).

Read-only: one request, no pairing, nothing played. The answer becomes a Beam
route probe reply (docs/beam/routes.md section 4). AirPlay routes offer `media`
(/play and AirPlay 2 audio); `mirror` appears only while the gated mirror path is
enabled (LUMA_CAST_AIRPLAY_MIRROR=1), which is not the case in shipped builds.
"""

from __future__ import annotations

import plistlib
from typing import Any, Dict, Optional

from luma_cast_backend import netprobe, routecaps

from .features import feature_names, flag_names, parse_features

HEADERS = {"User-Agent": "Luma-Cast/1.0", "X-Apple-ProtocolVersion": "1"}


def fetch_info(host: str, port: int, timeout: float = 1.5) -> Dict[str, Any]:
    """The receiver's /info dictionary; raises netprobe.ProbeError."""
    authority = f"[{host}]" if ":" in host else host
    status, _headers, body = netprobe.http_request("GET", f"http://{authority}:{port}/info",
                                                   headers=HEADERS, timeout=timeout)
    if status in (401, 403, 470):
        raise netprobe.ProbeError("refused")
    if status != 200:
        raise netprobe.ProbeError(f"http-{status}")
    try:
        info = plistlib.loads(body)
    except (plistlib.InvalidFileException, ValueError) as error:
        raise netprobe.ProbeError("unsupported") from error
    if not isinstance(info, dict):
        raise netprobe.ProbeError("unsupported")
    return info


def _int(value: Any) -> int:
    if isinstance(value, int):
        return value
    try:
        return parse_features(str(value)) if value is not None else 0
    except ValueError:
        return 0


def pairing_for(flags: int) -> str:
    """statusFlags -> route pairing: password, homekit, pin (incl. one-time PIN) or none."""
    names = flag_names(flags)
    if names["password_required"]:
        return "password"
    if names["setup_for_hk_access_control"]:
        return "homekit"
    if names["pin_required"] or names["one_time_pairing_required"]:
        return "pin"
    return "none"


def probe_from_info(info: Dict[str, Any], mirror: bool = False) -> Dict[str, Any]:
    """A route probe reply from a /info dictionary."""
    features = feature_names(_int(info.get("features")))
    flags = _int(info.get("statusFlags", info.get("flags")))
    video = features["video"] or features["video_http_live_streams"] or features["airplay_video_v2"]
    audio = features["audio"]
    modes = []
    if video or audio:
        modes.append("media")
    if mirror and features["screen"]:
        modes.append("mirror")
    reply: Dict[str, Any] = {
        "modes": modes,
        "audio": bool(audio),
        "audio_codecs": ["pcm"] if audio else [],
        "pairing": pairing_for(flags),
        "latency": "high",
        "ready": bool(modes),
    }
    if not modes:
        reply["reason"] = "unsupported"
    displays = [d for d in info.get("displays") or [] if isinstance(d, dict)]
    if displays:
        best = max(displays, key=lambda d: _int(d.get("widthPixels")) * _int(d.get("heightPixels")))
        for key, source in (("max_width", "widthPixels"), ("max_height", "heightPixels"), ("max_fps", "maxFPS")):
            if _int(best.get(source)) > 0:
                reply[key] = _int(best.get(source))
    for key in ("manufacturer", "model"):
        if info.get(key):
            reply[key] = str(info[key])
    reply["identifiers"] = identifiers_for(info)
    return routecaps.clean(reply)


def identifiers_for(info: Dict[str, Any], txt: Optional[Dict[str, str]] = None) -> list:
    """airplay-id (deviceID), mac and uuid (pi) identifiers from /info or the TXT record."""
    txt = txt or {}
    device_id = info.get("deviceID") or info.get("deviceid") or txt.get("deviceid")
    pi = info.get("pi") or txt.get("pi")
    macs = [m for m in (info.get("macAddress"), device_id) if m]
    return routecaps.identifiers(airplay_id=device_id, macs=macs, uuid=pi)


def probe(host: str, port: int, timeout: float = 1.5, mirror: bool = False) -> Dict[str, Any]:
    """Blocking probe for netprobe.probe_reply()."""
    return probe_from_info(fetch_info(host, port, timeout), mirror=mirror)
