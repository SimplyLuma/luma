# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Unit tests for the DLNA backend: SSDP parsing, descriptions, SOAP, guards."""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "common"))

from luma_cast_dlna import backend, ssdp, upnp  # noqa: E402

DESCRIPTION = b"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <device>
    <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
    <friendlyName>Living Room TV</friendlyName>
    <manufacturer>Example</manufacturer>
    <modelName>Panel</modelName>
    <modelNumber>42</modelNumber>
    <UDN>uuid:ABCDEF01-2345-6789-abcd-ef0123456789</UDN>
    <serviceList>
      <service>
        <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
        <controlURL>/upnp/control/avt</controlURL>
      </service>
      <service>
        <serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>
        <controlURL>http://192.168.1.20:49494/upnp/control/rc</controlURL>
      </service>
      <service>
        <serviceType>urn:schemas-upnp-org:service:ConnectionManager:1</serviceType>
        <controlURL>http://192.168.1.99/evil</controlURL>
      </service>
    </serviceList>
  </device>
</root>"""


def test_ssdp_response_and_notify():
    seen = []
    browser = ssdp.Browser(lambda *a: seen.append(("alive",) + a), lambda u: seen.append(("bye", u)))
    browser.handle(b"HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=120\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                   b"USN: uuid:AAAA-1::urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                   b"LOCATION: http://10.0.0.5:1234/desc.xml\r\n\r\n", "10.0.0.5")
    browser.handle(b"NOTIFY * HTTP/1.1\r\nNT: urn:schemas-upnp-org:service:AVTransport:3\r\nNTS: ssdp:byebye\r\n"
                   b"USN: uuid:AAAA-1::urn:schemas-upnp-org:service:AVTransport:3\r\n\r\n", "10.0.0.5")
    browser.handle(b"NOTIFY * HTTP/1.1\r\nNT: upnp:rootdevice\r\nNTS: ssdp:alive\r\nUSN: uuid:x\r\nLOCATION: http://a/\r\n\r\n",
                   "10.0.0.6")
    assert seen == [("alive", "aaaa-1", "http://10.0.0.5:1234/desc.xml", 120, "10.0.0.5"), ("bye", "aaaa-1")]


def test_ssdp_helpers():
    assert ssdp.usn_uuid("uuid:Foo-Bar::urn:x") == "foo-bar"
    assert ssdp.usn_uuid("nope") is None
    assert ssdp.max_age({"cache-control": "no-cache, max-age = 99999999"}) == 86400
    assert ssdp.max_age({}) == 1800
    assert b"ST: urn:schemas-upnp-org:device:MediaRenderer:1" in ssdp.search_message(ssdp.RENDERER)


def test_description_parsing_and_url_guard():
    root = ET.fromstring(DESCRIPTION)
    renderer = upnp.parse_description(root, "http://192.168.1.20:49494/description.xml")
    assert renderer.name == "Living Room TV"
    assert renderer.endpoint_uuid == "abcdef01-2345-6789-abcd-ef0123456789"
    assert renderer.model == "Panel 42"
    assert renderer.is_renderer
    assert renderer.services["AVTransport"].control_url == "http://192.168.1.20:49494/upnp/control/avt"
    assert "RenderingControl" in renderer.services
    # A control URL on another host is refused (the renderer could make us POST anywhere).
    assert "ConnectionManager" not in renderer.services


def test_renderer_formats():
    renderer = upnp.Renderer("http://h/", "h", "uuid:1", "x", device_type="urn:schemas-upnp-org:device:MediaRenderer:1",
                             services={"AVTransport": upnp.Service("t", "http://h/c")})
    assert renderer.video and renderer.mpeg_ts
    renderer.sink_protocols = ["http-get:*:audio/mpeg:*", "http-get:*:audio/flac:*"]
    info = backend.endpoint_info(renderer)
    assert info["sources"] == ["media"] and info["kind"] == "unknown"
    renderer.sink_protocols = ["http-get:*:video/mp2t:*", "http-get:*:audio/mpeg:*"]
    info = backend.endpoint_info(renderer)
    assert info["sources"][0] == "screen" and info["high-latency"] and info["latency-class"] == "high"
    assert info["wifi-direct"] is False


def test_refuses_dtd_and_non_http():
    with pytest.raises(upnp.UnsafeDocument):
        upnp._parse_xml(b'<?xml version="1.0"?><!DOCTYPE lol [<!ENTITY a "a">]><root/>')
    with pytest.raises(upnp.UnsafeDocument):
        upnp._check_url("file:///etc/passwd", None)
    with pytest.raises(upnp.UnsafeDocument):
        upnp._check_url("http://other/x", "renderer")


def test_soap_envelope_and_fault():
    body = upnp.soap_envelope("urn:schemas-upnp-org:service:AVTransport:1", "SetAVTransportURI",
                              [("InstanceID", 0), ("CurrentURI", "http://a/b?c=1&d=<2>")])
    assert b"<CurrentURI>http://a/b?c=1&amp;d=&lt;2&gt;</CurrentURI>" in body
    ET.fromstring(body)
    fault = (b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
             b'<detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>714</errorCode>'
             b'<errorDescription>Illegal MIME-type</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>')
    assert upnp.parse_fault(fault) == (714, "Illegal MIME-type")
    assert backend.end_code_for(upnp.UpnpError(714, "x"), False) == "unsupported-source"
    assert backend.end_code_for(ConnectionRefusedError(), True) == "no-answer"
    assert backend.end_code_for(ConnectionResetError(), False) == "lost-connection"


def test_times_and_didl():
    assert upnp.format_time(3_723_000_000) == "1:02:03"
    assert upnp.parse_time("1:02:03.5") == 3_723_500_000
    assert upnp.parse_time("NOT_IMPLEMENTED") is None
    didl = upnp.didl_lite("http://h/a&b.ts", "video/mp2t", "Nick's <screen>", "object.item.videoItem")
    root = ET.fromstring(didl)
    assert root.find(".//{urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/}res").text == "http://h/a&b.ts"


FIXTURES = os.path.join(HERE, "fixtures")


def test_probe_from_recorded_samsung_renderer():
    """Description and GetProtocolInfo recorded from a Samsung TU7000 (identifiers changed)."""
    with open(os.path.join(FIXTURES, "samsung-tu7000-dmr.xml"), "rb") as f:
        root = ET.fromstring(f.read())
    renderer = upnp.parse_description(root, "http://192.0.2.10:9197/dmr")
    with open(os.path.join(FIXTURES, "samsung-tu7000-sink.txt")) as f:
        renderer.sink_protocols = [p for p in f.read().strip().split(",") if p]
    result = upnp.probe_from_renderer(renderer)
    assert result["modes"] == ["mirror", "extend", "window", "media"]
    assert result["latency"] == "high"
    assert result["video_codecs"] == ["h264"]
    assert {"mp3", "aac", "pcm"} <= set(result["audio_codecs"])
    assert "video/vnd.dlna.mpeg-tts" in result["media_types"]
    # ScreenMirroringP2PMAC is the TV's Wi-Fi Direct address
    assert result["identifiers"] == ["uuid:7fec1ff6-0000-4000-8000-000000000001",
                                     "p2p-mac:56:3a:d6:00:00:01", "ip:192.0.2.10"]
    assert result["manufacturer"] == "Samsung Electronics"


def test_probe_of_audio_only_renderer_offers_no_mirroring():
    renderer = upnp.Renderer(location="http://192.0.2.11/d", host="192.0.2.11", udn="uuid:x", name="Speaker",
                             sink_protocols=["http-get:*:audio/mpeg:*", "http-get:*:audio/L16;rate=44100:*"])
    result = upnp.probe_from_renderer(renderer)
    assert result["modes"] == ["media"] and result["video_codecs"] == []
    assert result["audio_codecs"] == ["mp3", "pcm"]
