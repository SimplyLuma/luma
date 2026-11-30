# SPDX-License-Identifier: Apache-2.0
"""The luma-nearby firewalld service opens exactly the ports Nearby listens on."""
import xml.etree.ElementTree as ET
from pathlib import Path

from luma_nearby_hand import daemon, transport

SERVICE = Path(__file__).resolve().parents[1] / "data/firewalld/luma-nearby.xml"
LOCALSEND = 53317  # luma-nearby-bridge-localsend DEFAULT_PORT
QUICKSHARE = 53533  # luma-nearby-bridge-quickshare QS_PORT
QUIC = 53532  # luma-nearbyd net::PORT


def test_service_ports():
    root = ET.parse(SERVICE).getroot()
    assert root.tag == "service"
    assert [i.get("service") for i in root.findall("include")] == ["mdns"]
    ports = {(int(p.get("port")), p.get("protocol")) for p in root.findall("port")}
    assert ports == {
        (daemon.DPORT, "udp"),
        (daemon.PORT, "tcp"),
        (QUIC, "udp"),
        (QUICKSHARE, "tcp"),
        (LOCALSEND, "tcp"),
        (LOCALSEND, "udp"),
    }
    assert transport.TlsTransport.__init__.__defaults__[0] == daemon.PORT
