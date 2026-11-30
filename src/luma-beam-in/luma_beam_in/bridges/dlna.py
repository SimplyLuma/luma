# SPDX-License-Identifier: MPL-2.0
"""DLNA/UPnP media renderer: Rygel's Playbin renderer plugin only.

Rygel runs as its own instance with a generated configuration and its own
XDG_CONFIG_HOME, so the person's media-sharing Rygel (Settings > Sharing) is
not touched and no media server is exported. UPnP has no admission step, so
policy allows this bridge only in room mode without a room code.
"""

from __future__ import annotations

RYGEL = "/usr/bin/rygel"

DISABLED = ("MediaExport", "LocalSearch", "Tracker3", "GstLaunch", "Test", "MPRIS",
            "External", "Ruih", "ExampleServerPluginVala", "ExampleServerPluginC",
            "ExampleRendererPluginVala", "ExampleRendererPluginC")


def config_text(s) -> str:
    lines = ["[general]", "upnp-enabled=true", "enable-transcoding=false", "interface=",
             "port=" + (s.option("dlna", "port") or "0"), "log-level=*:3", "",
             "[Renderer]", "image-timeout=15", "",
             "[Playbin]", "enabled=true", "title=" + s.display_name.replace("\n", " ")]
    lines += [f"{k}={s.option('dlna', k)}" for k in ("audio-sink", "video-sink") if s.option("dlna", k)]
    lines.append("")
    for section in DISABLED:
        lines += [f"[{section}]", "enabled=false", ""]
    return "\n".join(lines)


def command(s, decision, state_dir):
    conf = state_dir / "config" / "rygel.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(config_text(s), encoding="utf-8")
    return [RYGEL, "--config", str(conf)]


def environment(s, decision, state_dir):
    # GSETTINGS_BACKEND=memory: Rygel reads no dconf settings of the person's.
    return {"GSETTINGS_BACKEND": "memory",
            "XDG_CONFIG_HOME": str(state_dir / "config"),
            "XDG_CACHE_HOME": str(state_dir / "cache"),
            "XDG_DATA_HOME": str(state_dir / "data")}


def watch(line):
    if "Playing" in line and "uri" in line.lower():
        return {"kind": "session", "mode": "media"}
    return None
