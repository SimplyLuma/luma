# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Roku ECP backend: device info, probe, launch and stop against a fake Roku on 127.0.0.1."""

from __future__ import annotations

import http.server
import os
import sys
import threading

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "common"))

from luma_cast_roku import ecp  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")


def fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


class FakeRoku:
    """Answers ECP paths from a table and records every request."""

    def __init__(self, mode: str = "permissive"):
        self.mode = mode
        self.active = fixture("active-app-home.xml")
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, status, body=b"", kind="text/xml"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.requests.append(("GET", self.path))
                if self.path == "/query/device-info":
                    body = fixture("device-info-onn-g820x.xml")
                    if fake.mode != "limited":
                        body = body.replace(b"<ecp-setting-mode>limited", b"<ecp-setting-mode>permissive")
                    self.answer(200, body)
                elif self.path == "/query/apps":
                    if fake.mode == "limited":
                        self.answer(403, fixture("apps-limited.txt"), 'text/plain; charset="utf-8"')
                    elif fake.mode == "no-luma":
                        self.answer(200, fixture("apps-permissive.xml").replace(b'id="dev"', b'id="99"')
                                    .replace(b"Luma Beam", b"Weather"))
                    else:
                        self.answer(200, fixture("apps-permissive.xml"))
                elif self.path == "/query/active-app":
                    self.answer(200, fake.active)
                else:
                    self.answer(404)

            def do_POST(self):
                fake.requests.append(("POST", self.path))
                if fake.mode == "limited":
                    self.answer(403, fixture("apps-limited.txt"), "text/plain")
                elif self.path.startswith("/launch/dev"):
                    fake.active = fixture("active-app-luma.xml")
                    self.answer(200)
                elif self.path == "/keypress/Home":
                    fake.active = fixture("active-app-home.xml")
                    self.answer(200)
                else:
                    self.answer(404)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def roku(monkeypatch):
    fakes = []

    def make(mode="permissive"):
        fake = FakeRoku(mode)
        monkeypatch.setattr(ecp, "PORT", fake.port)
        fakes.append(fake)
        return fake
    yield make
    for fake in fakes:
        fake.close()


def test_device_info_recorded():
    info = ecp.parse_device_info("192.0.2.10", fixture("device-info-onn-g820x.xml"))
    assert info.name == '75" onn. Roku TV'
    assert info.vendor == "onn" and info.model == "G820X"
    assert info.udn == "28001080-0000-1000-8000-0a1b2c3d4e5f"
    assert info.ecp_mode == "limited" and info.is_tv and info.ui_resolution == "1080p"
    assert ecp.identifiers(info) == [
        "mac:0a:1b:2c:3d:4e:5f", "mac:0a:1b:2c:3d:4e:60",
        "uuid:28001080-0000-1000-8000-0a1b2c3d4e5f", "serial:onn/x00000test01"]


def test_endpoint_info_never_offers_app_source():
    info = ecp.parse_device_info("192.0.2.10", fixture("device-info-onn-g820x.xml"))
    endpoint = ecp.endpoint_info(info)
    assert endpoint["sources"] == ["receiver-app"]
    assert "app" not in endpoint["sources"]
    assert endpoint["protocol"] == "roku" and endpoint["kind"] == "tv"
    assert endpoint["unique-id"] == info.udn
    assert endpoint["mac-addresses"] == ["0a:1b:2c:3d:4e:5f", "0a:1b:2c:3d:4e:60"]
    assert endpoint["identifiers"] == ecp.identifiers(info)


def test_apps_and_luma_match():
    apps = ecp.parse_apps(fixture("apps-permissive.xml"))
    assert ("12", "Netflix") in apps
    assert ecp.luma_app_id(apps) == "dev"
    assert ecp.is_luma_app("1234", "Beam for Roku")
    assert not ecp.is_luma_app("1234", "Beamz Interactive")
    assert ecp.parse_active_app(fixture("active-app-home.xml"))[1] == "Roku Dynamic Menu"


def test_probe_limited_mode_is_refused(roku):
    roku("limited")
    result = ecp.probe("127.0.0.1")
    assert result["ready"] is False and result["reason"] == "refused"
    assert "Control by mobile apps" in result["message"] and "Permissive" in result["message"]
    assert result["modes"] == [] and result["luma_receiver"] is False
    assert result["max_width"] == 1920 and result["max_height"] == 1080
    assert "uuid:28001080-0000-1000-8000-0a1b2c3d4e5f" in result["identifiers"]


def test_probe_permissive_with_luma_channel(roku):
    roku()
    result = ecp.probe("127.0.0.1")
    assert result["ready"] is True
    assert result["modes"] == ["mirror"]
    assert result["luma_receiver"] is True and result["luma-receiver"] is True and result["app"] is True
    assert result["apps"] == ["HDMI 1", "Netflix", "YouTube", "Luma Beam"]
    assert result["pairing"] == "none" and result["latency"] == "normal" and result["audio"] is True


def test_probe_without_luma_channel_offers_no_mode(roku):
    roku("no-luma")
    result = ecp.probe("127.0.0.1")
    assert result["ready"] is True and result["modes"] == [] and result["luma_receiver"] is False


def test_probe_unreachable():
    # A closed port on loopback refuses at once.
    saved = ecp.PORT
    try:
        ecp.PORT = 9
        result = ecp.probe("127.0.0.1", timeout=0.3)
    finally:
        ecp.PORT = saved
    assert result["ready"] is False and result["reason"] == "unreachable"


def test_launch_and_stop(roku):
    fake = roku()
    info = ecp.device_info("127.0.0.1")
    assert ecp.stop(info, "dev") is False  # home screen: no key press
    ecp.launch(info, "dev", {"sender": "Sam's laptop", "session": "s1"})
    assert ("POST", "/launch/dev?sender=Sam%27s+laptop&session=s1") in fake.requests
    assert ecp.stop(info, "dev") is True
    assert ("POST", "/keypress/Home") in fake.requests


def test_stop_leaves_other_apps_alone(roku):
    fake = roku()
    fake.active = fixture("active-app-luma.xml").replace(b'id="dev"', b'id="12"')
    info = ecp.device_info("127.0.0.1")
    assert ecp.stop(info, "dev") is False
    assert ("POST", "/keypress/Home") not in fake.requests


def test_launch_limited_is_refused(roku):
    roku("limited")
    info = ecp.device_info("127.0.0.1")
    with pytest.raises(ecp.EcpError) as error:
        ecp.launch(info, "dev", {})
    assert error.value.reason == "refused"


def test_launch_path_rejects_bad_channel():
    with pytest.raises(ValueError):
        ecp.launch_path("../keypress/Home", {})


def test_backend_wire_and_params():
    pytest.importorskip("gi")
    from luma_cast_roku import backend

    params = backend.launch_params({"sender-name": "Sam", "session-id": "", "receiver-params": {"room": "4821"}})
    assert params == {"sender": "Sam", "room": "4821"}
    wired = backend.wire({"modes": ["mirror"], "ready": True})
    from luma_cast_backend.service import to_vardict
    to_vardict(wired)  # every key the backend sends must be typeable
    assert backend.end_code(ecp.EcpError("refused")) == "declined"


def test_backend_discovery_and_probe(roku, monkeypatch):
    pytest.importorskip("gi")
    from gi.repository import GLib

    from luma_cast_roku import backend

    roku()
    answer = {"st": "roku:ecp", "usn": "uuid:roku:ecp:X00000TEST01", "location": "http://127.0.0.1:8060/"}
    loop = GLib.MainLoop()
    rokus = backend.RokuBackend(loop, search=lambda _targets: [("127.0.0.1", answer)], idle_exit=False)
    added = []
    monkeypatch.setattr(rokus, "set_endpoint", lambda eid, info: (added.append((eid, info)), loop.quit()))
    rokus.on_start_discovery({"active": True})
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    rokus.on_stop_discovery()
    assert added and added[0][0] == "28001080-0000-1000-8000-0a1b2c3d4e5f"
    replies = []
    rokus.on_probe(added[0][0], {"timeout-ms": 2000}, lambda r: (replies.append(r), loop.quit()))
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    assert replies and replies[0]["ready"] is True and replies[0]["luma-receiver"] is True
