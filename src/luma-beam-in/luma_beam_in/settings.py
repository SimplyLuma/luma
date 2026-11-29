# SPDX-License-Identifier: MPL-2.0
"""Beam receiver settings (ADR-059 section 2, ADR-060 section 4).

Read from a key file until luma-nearbyd exports org.projectluma.Beam1 receiver
settings; /etc/luma/beam/receiver.conf holds the image default (a TV image sets
room mode there) and $XDG_CONFIG_HOME/luma/beam/receiver.conf the person's
choice. Later files override earlier ones key by key.
"""

from __future__ import annotations

import configparser
import os
import re
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

REACH_VALUES = ("nobody", "my-devices", "contacts", "everyone")
BRIDGES = ("airplay", "dlna", "spotify", "youtube", "jellyfin", "plex")

SYSTEM_CONFIG = Path("/etc/luma/beam/receiver.conf")
VENDOR_CONFIG = Path("/usr/share/luma/beam/receiver.conf")


def user_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "luma" / "beam" / "receiver.conf"


def config_paths() -> list[Path]:
    override = os.environ.get("LUMA_BEAM_RECEIVER_CONF")
    if override:
        return [Path(p) for p in override.split(":") if p]
    return [VENDOR_CONFIG, SYSTEM_CONFIG, user_config_path()]


@dataclass(frozen=True)
class ReceiverSettings:
    reach: str = "nobody"
    ask_first: bool = True
    room_mode: bool = False
    room_code: str = ""
    name: str = ""
    bridges: dict[str, bool] = field(default_factory=dict)
    # Per-bridge options ([airplay], [jellyfin] ...): raw strings.
    options: dict[str, dict[str, str]] = field(default_factory=dict)

    def bridge_enabled(self, bridge: str) -> bool:
        return self.bridges.get(bridge, True)

    def option(self, bridge: str, key: str, default: str = "") -> str:
        return self.options.get(bridge, {}).get(key, default)

    @property
    def display_name(self) -> str:
        return self.name or default_name()


def default_name() -> str:
    try:
        text = Path("/etc/machine-info").read_text(encoding="utf-8")
        match = re.search(r'^PRETTY_HOSTNAME="?([^"\n]+)"?$', text, re.M)
        if match:
            return match.group(1)
    except OSError:
        pass
    return socket.gethostname().split(".")[0] or "Luma"


def is_tv() -> bool:
    """TV posture (org.project_luma.shell-state posture, or a TV chassis on automatic)."""
    forced = os.environ.get("LUMA_POSTURE")
    if forced:
        return forced == "tv"
    try:
        posture = subprocess.run(["gsettings", "get", "org.project_luma.shell-state", "posture"],
                                 capture_output=True, text=True, timeout=5).stdout.strip().strip("'")
    except (OSError, subprocess.SubprocessError):
        posture = ""
    if posture == "tv":
        return True
    if posture not in ("", "automatic"):
        return False
    try:
        return re.search(r'^CHASSIS="?tv"?$', Path("/etc/machine-info").read_text(), re.M) is not None
    except OSError:
        return False


def _bool(value: str, default: bool) -> bool:
    value = value.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def load(paths: list[Path] | None = None) -> ReceiverSettings:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read([str(p) for p in (paths or config_paths())], encoding="utf-8")
    recv = parser["receiver"] if parser.has_section("receiver") else {}
    reach = str(recv.get("reach", "")).strip().lower()
    # A TV is in room mode unless the person turned it off (ADR-060 section 4).
    room_default = recv.get("room-mode") is None and is_tv()
    room_mode = _bool(str(recv.get("room-mode", "")), room_default)
    ask_first = _bool(str(recv.get("ask-first", "true")), True)
    if room_mode and reach in ("", "everyone"):
        reach, ask_first = "everyone", False  # ADR-059 section 2.6
    else:
        room_mode = False
        if reach not in REACH_VALUES:
            reach = "nobody"
        if reach == "everyone":
            ask_first = True  # section 2.5: always on for Everyone
    code = str(recv.get("room-code", "")).strip()
    if not re.fullmatch(r"\d{4}", code):
        code = ""
    bridges = {}
    if parser.has_section("bridges"):
        for key, value in parser["bridges"].items():
            bridges[key] = _bool(value, True)
    options = {s: dict(parser[s]) for s in parser.sections() if s in BRIDGES}
    return ReceiverSettings(reach=reach, ask_first=ask_first, room_mode=room_mode,
                            room_code=code, name=str(recv.get("name", "")).strip(),
                            bridges=bridges, options=options)
