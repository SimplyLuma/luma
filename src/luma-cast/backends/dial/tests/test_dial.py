# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""DIAL backend: descriptions, app status, probe, launch and stop against a fake receiver on 127.0.0.1."""

from __future__ import annotations

import http.server
import os
import sys
import threading

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "common"))

from luma_cast_dial import dial  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")
SAMSUNG_SSDP = {"st": dial.SSDP_TARGET, "wakeup": "MAC=02:00:00:00:00:16;Timeout=10",
                "usn": "uuid:00000000-1111-4222-8333-444455556666::urn:dial-multiscreen-org:service:dial:1"}
ROKU_SSDP = {"st": dial.SSDP_TARGET, "wakeup": "MAC=0a:1b:2c:3d:4e:5f;Timeout=10"}
LUMA_STATUS = (b'<?xml version="1.0" encoding="UTF-8"?><service xmlns="urn:dial-multiscreen-org:schemas:dial" '
               b'dialVer="2.2"><name>LumaBeam</name><options allowStop="true"/><state>%s</state>%s</service>')


def fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


class FakeReceiver:
    """A DIAL receiver shaped like the recorded Samsung: description on /dd.xml, apps under /ws/app/."""

    def __init__(self, luma_installed=True, need_origin=True):
        self.luma_installed = luma_installed
        self.need_origin = need_origin
        self.accepted_origin = dial.ORIGIN
        self.running = False
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, status, body=b"", headers=None):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def record(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                fake.requests.append((self.command, self.path, self.headers.get("Origin"), body))

            def refused(self):
                if fake.need_origin and self.headers.get("Origin") != fake.accepted_origin:
                    self.answer(403, fixture("roku-app-no-origin.txt"))
                    return True
                return False

            def do_GET(self):
                self.record()
                if self.path == "/dd.xml":
                    self.answer(200, fixture("samsung-tu7000-dd.xml"),
                                {"Application-URL": f"http://127.0.0.1:{fake.port}/ws/app/"})
                elif self.path == "/ws/app/YouTube":
                    self.answer(200, fixture("samsung-app-youtube.xml"))
                elif self.path == "/ws/app/LumaBeam":
                    if self.refused():
                        return
                    if not fake.luma_installed:
                        self.answer(404)
                    elif fake.running:
                        self.answer(200, LUMA_STATUS % (b"running", b'<link rel="run" href="run"/>'))
                    else:
                        self.answer(200, LUMA_STATUS % (b"stopped", b""))
                else:
                    self.answer(404)

            def do_POST(self):
                self.record()
                if self.path != "/ws/app/LumaBeam" or not fake.luma_installed:
                    self.answer(404)
                elif not self.refused():
                    fake.running = True
                    self.answer(201, b"", {"Location": f"http://127.0.0.1:{fake.port}/ws/app/LumaBeam/run"})

            def do_DELETE(self):
                self.record()
                if self.path == "/ws/app/LumaBeam/run" and fake.running and not self.refused():
                    fake.running = False
                    self.answer(200)
                else:
                    self.answer(404)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def location(self) -> str:
        return f"http://127.0.0.1:{self.port}/dd.xml"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver():
    fakes = []

    def make(**kwargs):
        fake = FakeReceiver(**kwargs)
        fakes.append(fake)
        return fake
    yield make
    for fake in fakes:
        fake.close()


def test_samsung_description_recorded():
    rcv = dial.parse_description("192.0.2.20", "http://192.0.2.20:7678/nservice/", "http://192.0.2.20:8080/ws/app/",
                                 fixture("samsung-tu7000-dd.xml"), SAMSUNG_SSDP)
    assert rcv.name == "[TV] Samsung 7 Series (65)"
    assert rcv.manufacturer == "Samsung Electronics" and rcv.model == "UN65TU7000FXZA"
    assert rcv.udn == "00000000-1111-4222-8333-444455556666" and not rcv.is_roku
    assert rcv.app_resource("YouTube") == "http://192.0.2.20:8080/ws/app/YouTube"
    # Samsung's DIAL serial is one value for many sets: never an identifier.
    assert dial.identifiers(rcv) == ["mac:02:00:00:00:00:16", "uuid:00000000-1111-4222-8333-444455556666"]


def test_roku_description_matches_ecp_identifiers():
    rcv = dial.parse_description("192.0.2.30", "http://192.0.2.30:8060/dial/dd.xml", "http://192.0.2.30:8060/dial",
                                 fixture("roku-g820x-dd.xml"), ROKU_SSDP)
    assert rcv.is_roku
    assert rcv.app_resource("Netflix") == "http://192.0.2.30:8060/dial/Netflix"
    # The same values the Roku backend reports from /query/device-info, so the core merges them.
    assert dial.identifiers(rcv) == ["mac:0a:1b:2c:3d:4e:5f", "uuid:28001080-0000-1000-8000-0a1b2c3d4e5f",
                                     "serial:onn/x00000test01"]


def test_endpoint_info_never_offers_app_source():
    rcv = dial.parse_description("192.0.2.20", "http://192.0.2.20:7678/nservice/", "http://192.0.2.20:8080/ws/app/",
                                 fixture("samsung-tu7000-dd.xml"), SAMSUNG_SSDP)
    endpoint = dial.endpoint_info(rcv)
    assert endpoint["sources"] == ["receiver-app"] and "app" not in endpoint["sources"]
    assert endpoint["protocol"] == "dial" and endpoint["mac-addresses"] == ["02:00:00:00:00:16"]
    assert endpoint["identifiers"] == dial.identifiers(rcv)


def test_application_url_on_another_host_is_rejected():
    with pytest.raises(dial.DialError):
        dial.parse_description("192.0.2.20", "http://192.0.2.20:7678/nservice/", "http://198.51.100.1/apps/",
                               fixture("samsung-tu7000-dd.xml"))
    with pytest.raises(dial.DialError):
        dial.parse_description("192.0.2.20", "http://192.0.2.20:7678/nservice/", "",
                               fixture("samsung-tu7000-dd.xml"))


def test_app_status_recorded():
    status = dial.parse_app_status("http://192.0.2.20:8080/ws/app/YouTube", fixture("samsung-app-youtube.xml"))
    assert status.name == "YouTube" and status.state == "stopped" and status.allow_stop and status.installed
    assert status.run_url == "http://192.0.2.20:8080/ws/app/YouTube/run"
    status = dial.parse_app_status("http://192.0.2.30:8060/dial/Netflix", fixture("roku-app-netflix.xml"))
    assert status.name == "Netflix" and status.run_url == "http://192.0.2.30:8060/dial/Netflix/run"


def test_describe_and_probe_with_luma_app(receiver):
    fake = receiver()
    rcv = dial.describe("127.0.0.1", fake.location, SAMSUNG_SSDP)
    result = dial.probe(rcv)
    assert result["ready"] is True and result["modes"] == ["mirror"]
    assert result["luma_receiver"] is True and result["luma-receiver"] is True and result["app"] is True
    assert result["apps"] == [dial.LUMA_APP]
    assert result["pairing"] == "none" and result["latency"] == "normal"
    assert "uuid:00000000-1111-4222-8333-444455556666" in result["identifiers"]
    assert all(origin == dial.ORIGIN for method, path, origin, _ in fake.requests if path.startswith("/ws/app/"))


def test_probe_without_luma_app(receiver):
    fake = receiver(luma_installed=False)
    result = dial.probe(dial.describe("127.0.0.1", fake.location, SAMSUNG_SSDP))
    assert result["ready"] is True and result["modes"] == [] and result["luma_receiver"] is False


def test_probe_refused_origin(receiver, monkeypatch):
    fake = receiver()
    rcv = dial.describe("127.0.0.1", fake.location, SAMSUNG_SSDP)
    monkeypatch.setattr(dial, "ORIGIN", "https://example.invalid")
    result = dial.probe(rcv)
    assert result["ready"] is False and result["reason"] == "refused" and result["modes"] == []


def test_launch_and_stop(receiver):
    fake = receiver()
    rcv = dial.describe("127.0.0.1", fake.location, SAMSUNG_SSDP)
    run_url = dial.launch(rcv, dial.LUMA_APP, {"sender": "Sam's laptop", "session": "s1"})
    assert run_url == f"http://127.0.0.1:{fake.port}/ws/app/LumaBeam/run"
    post = [r for r in fake.requests if r[0] == "POST"][0]
    assert post[2] == dial.ORIGIN and post[3] == b"sender=Sam%27s+laptop&session=s1"
    assert dial.app_status(rcv, dial.LUMA_APP).state == "running"
    assert dial.stop(rcv, run_url) is True
    assert dial.app_status(rcv, dial.LUMA_APP).state == "stopped"


def test_stop_never_leaves_the_receiver():
    rcv = dial.Receiver(host="127.0.0.1", location="http://127.0.0.1:1/dd.xml", app_url="http://127.0.0.1:1/apps")
    assert dial.stop(rcv, "http://198.51.100.1/apps/LumaBeam/run") is False
    assert dial.stop(rcv, "") is False


def test_launch_not_installed(receiver):
    fake = receiver(luma_installed=False)
    rcv = dial.describe("127.0.0.1", fake.location, SAMSUNG_SSDP)
    with pytest.raises(dial.DialError) as error:
        dial.launch(rcv, dial.LUMA_APP, {})
    assert error.value.reason == "unsupported"


def test_bad_app_name():
    rcv = dial.Receiver(host="127.0.0.1", location="", app_url="http://127.0.0.1:1/apps")
    with pytest.raises(ValueError):
        rcv.app_resource("../run")


def test_backend_wire_and_params():
    pytest.importorskip("gi")
    from luma_cast_backend.service import to_vardict
    from luma_cast_dial import backend

    assert backend.launch_params({"sender-name": "Sam", "receiver-params": {"room": "4821"}}) == \
        {"sender": "Sam", "room": "4821"}
    to_vardict(backend.wire({"modes": ["mirror"], "ready": True, "identifiers": ["uuid:x"]}))
    assert backend.end_code(dial.DialError("refused")) == "declined"


def test_backend_discovery_and_probe(receiver, monkeypatch):
    pytest.importorskip("gi")
    from gi.repository import GLib

    from luma_cast_dial import backend

    fake = receiver()
    answer = dict(SAMSUNG_SSDP, location=fake.location)
    loop = GLib.MainLoop()
    dials = backend.DialBackend(loop, search=lambda _targets: [("127.0.0.1", answer)], idle_exit=False)
    added = []
    monkeypatch.setattr(dials, "set_endpoint", lambda eid, info: (added.append((eid, info)), loop.quit()))
    dials.on_start_discovery({"active": True})
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    dials.on_stop_discovery()
    assert added and added[0][0] == "00000000-1111-4222-8333-444455556666"
    assert added[0][1]["sources"] == ["receiver-app"]
    replies = []
    dials.on_probe(added[0][0], {"timeout-ms": 2000}, lambda r: (replies.append(r), loop.quit()))
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    assert replies and replies[0]["ready"] is True and replies[0]["luma-receiver"] is True
