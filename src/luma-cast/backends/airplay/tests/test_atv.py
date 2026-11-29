# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""pyatv glue, /info probe and endpoint info. Needs python3-pyatv; no network, no GLib."""

import asyncio
import os
import plistlib
import re
import sys

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(BACKEND, "tests", "fixtures")
sys.path.insert(0, BACKEND)

from luma_cast_airplay import atv, dbus_service, info  # noqa: E402
from luma_cast_airplay.discovery import receiver_from_txt  # noqa: E402

pytest.importorskip("pyatv")

SAMSUNG_TXT = {"deviceid": "02:00:00:00:00:01", "features": "0x7F8AD0,0x38BCB46", "flags": "0x244",
               "model": "QRQ70", "pi": "aaaaaaaa-0000-4000-8000-000000000001", "srcvers": "377.17.24.6"}


def fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as handle:
        return plistlib.load(handle)


# -- /info probe ---------------------------------------------------------------------------------

def test_probe_samsung_one_time_pin():
    reply = info.probe_from_info(fixture("info-samsung-q70.bplist"))
    assert reply["modes"] == ["media"]
    assert (reply["max_width"], reply["max_height"], reply["max_fps"]) == (1920, 1080, 60)
    assert reply["audio"] is True and reply["audio_codecs"] == ["pcm"]
    assert reply["pairing"] == "pin" and reply["latency"] == "high" and reply["ready"] is True
    assert reply["identifiers"] == ["uuid:aaaaaaaa-0000-4000-8000-000000000001", "mac:02:00:00:00:00:01",
                                    "airplay-id:02:00:00:00:00:01"]
    assert reply["manufacturer"] == "Samsung"


def test_probe_never_offers_mirror_while_gated():
    data = fixture("info-vizio-d70.bplist")
    assert "mirror" not in info.probe_from_info(data)["modes"]
    assert info.probe_from_info(data, mirror=True)["modes"] == ["mirror", "media"]


def test_pairing_flags():
    assert info.pairing_for(0x4) == "none"
    assert info.pairing_for(0x204) == "pin"
    assert info.pairing_for(0x8) == "pin"
    assert info.pairing_for(0x80) == "password"
    assert info.pairing_for(0x400) == "homekit"


def test_probe_without_media_features_is_not_ready():
    reply = info.probe_from_info({"features": 0, "statusFlags": 0})
    assert reply["ready"] is False and reply["reason"] == "unsupported" and reply["modes"] == []


def test_fetch_info_over_http():
    import http.server
    import threading

    body = plistlib.dumps(fixture("info-samsung-q70.bplist"), fmt=plistlib.FMT_BINARY)
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-apple-binary-plist")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        reply = info.probe("127.0.0.1", server.server_port, timeout=2)
    finally:
        server.server_close()
    assert seen == [("GET", "/info")]
    assert reply["pairing"] == "pin" and reply["modes"] == ["media"]


# -- endpoint info -------------------------------------------------------------------------------

def test_endpoint_info_is_media_only_and_identified(monkeypatch):
    monkeypatch.setattr(dbus_service, "MIRROR", False)
    receiver = receiver_from_txt("Test TV", "192.0.2.10", 7000, SAMSUNG_TXT)
    endpoint = dbus_service.endpoint_info(receiver)
    assert endpoint["sources"] == ["media"]
    assert endpoint["latency-class"] == "high"
    assert "airplay-id:02:00:00:00:00:01" in endpoint["identifiers"]


def test_media_kind():
    caps = receiver_from_txt("Test TV", "192.0.2.10", 7000, SAMSUNG_TXT).caps
    assert dbus_service.media_kind("audio/mpeg", caps) == "audio"
    assert dbus_service.media_kind("video/mp4", caps) == "video"
    assert dbus_service.media_kind("", caps) == "video"


# -- sender identity -----------------------------------------------------------------------------

def test_sender_device_id_is_locally_administered():
    device_id = atv.sender_device_id()
    assert re.fullmatch(r"02(:[0-9A-F]{2}){5}", device_id)
    assert device_id == atv.sender_device_id()


def test_rewrite_body_replaces_identity_only():
    body = plistlib.dumps({"model": "iPhone14,3", "osName": "iPhone OS", "timingPort": 7},
                          fmt=plistlib.FMT_BINARY)
    data = plistlib.loads(atv.rewrite_body(body))
    assert data == {"model": "Luma", "osName": "Luma", "timingPort": 7}
    assert atv.rewrite_body(b"not a plist") == b"not a plist"
    untouched = plistlib.dumps({"Content-Location": "http://x/"}, fmt=plistlib.FMT_BINARY)
    assert atv.rewrite_body(untouched) is untouched


class Wire(asyncio.Protocol):
    """A fake receiver transport: records what pyatv writes, answers every request 200 OK."""

    def __init__(self, connection):
        self.connection = connection
        self.sent = b""
        self.bodies = []

    def write(self, data):
        self.sent += data
        raw_head, _, body = data.partition(b"\r\n\r\n")
        if body.startswith(b"bplist00"):
            self.bodies.append(plistlib.loads(body))
        head = raw_head.decode("latin-1")
        protocol = "RTSP/1.0" if " RTSP/1.0" in head.split("\r\n")[0] else "HTTP/1.1"
        cseq = re.search(r"CSeq: (\d+)", head)
        reply = plistlib.dumps({"eventPort": 1}, fmt=plistlib.FMT_BINARY)
        response = (f"{protocol} 200 OK\r\n" + (f"CSeq: {cseq.group(1)}\r\n" if cseq else "")
                    + "Content-Type: application/x-apple-binary-plist\r\n"
                    + f"Content-Length: {len(reply)}\r\n\r\n").encode() + reply
        asyncio.get_running_loop().call_soon(self.connection.data_received, response)

    class Socket:
        def getsockname(self):
            return ("192.0.2.2", 50000)

        def getpeername(self):
            return ("192.0.2.1", 7000)

    def get_extra_info(self, name, default=None):
        return self.Socket() if name == "socket" else default

    def close(self):
        pass

    def is_closing(self):
        return False


def test_pyatv_airplay2_setup_and_play_carry_luma_identity(monkeypatch):
    """Runs pyatv 0.18's own AirPlay 2 SETUP and /play builders against a fake wire."""
    from pyatv.protocols.raop.protocols import StreamContext, airplayv2
    from pyatv.support.http import HttpConnection
    from pyatv.support.rtsp import RtspSession

    async def no_verify(*_args):
        return None

    async def no_channel(*_args, **_kwargs):
        return object(), None

    async def no_feedback(self):
        return None
    monkeypatch.setattr(airplayv2, "verify_connection", no_verify)
    monkeypatch.setattr(airplayv2, "setup_channel", no_channel)
    monkeypatch.setattr(airplayv2.AirPlayV2, "start_feedback", no_feedback)
    atv.install_identity()
    atv.install_identity()  # idempotent

    async def run():
        connection = HttpConnection()
        wire = Wire(connection)
        connection.connection_made(wire)
        protocol = airplayv2.AirPlayV2(StreamContext(), RtspSession(connection))
        await protocol.play_url(1234, "http://192.0.2.1/movie.mp4", 0)
        return wire
    wire = asyncio.run(run())
    sent, bodies = wire.sent, wire.bodies
    assert b"iPhone" not in sent and "pyatv" not in repr(bodies)
    setup = next(b for b in bodies if "timingPort" in b)
    play = next(b for b in bodies if "Content-Location" in b)
    assert setup["model"] == "Luma" and setup["osName"] == "Luma"
    assert setup["deviceID"] == atv.sender_device_id()
    assert play["model"] == "Luma" and play["clientBundleID"] == "org.projectluma.Beam"


# -- playback status -----------------------------------------------------------------------------

def test_parse_playback_info():
    assert atv.parse_playback_info({}, started=False) == {"state": "buffering"}
    assert atv.parse_playback_info({}, started=True) == {"state": "idle"}
    playing = atv.parse_playback_info({"duration": 120.5, "position": 10.2, "rate": 1.0, "readyToPlay": True}, True)
    assert playing == {"state": "playing", "duration": 120, "position": 10}
    assert atv.parse_playback_info({"duration": 120.0, "position": 3, "rate": 0.0}, True)["state"] == "paused"
