# SPDX-License-Identifier: MPL-2.0
"""DIAL server (DIAL 2.x, public spec) exposing only the YouTube app.

Used only in room mode without a room code: a YouTube sender on the LAN finds
the screen over SSDP, POSTs a pairing code to /apps/YouTube, and the receiver
registers that code with the lounge. The device description names Project Luma
and Luma Beam; it never claims to be another vendor's device.
"""

from __future__ import annotations

import random
import socket
import struct
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

SSDP_ADDR = ("239.255.255.250", 1900)
DIAL_ST = "urn:dial-multiscreen-org:service:dial:1"
APP_NAME = "YouTube"


def device_description(name: str, udn: str) -> str:
    return f"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <device>
    <deviceType>urn:dial-multiscreen-org:device:dial:1</deviceType>
    <friendlyName>{escape(name)}</friendlyName>
    <manufacturer>Project Luma</manufacturer>
    <modelName>Luma Beam</modelName>
    <UDN>uuid:{escape(udn)}</UDN>
    <serviceList>
      <service>
        <serviceType>urn:dial-multiscreen-org:service:dial:1</serviceType>
        <serviceId>urn:dial-multiscreen-org:serviceId:dial</serviceId>
        <SCPDURL>/dial.xml</SCPDURL>
        <controlURL></controlURL>
        <eventSubURL></eventSubURL>
      </service>
    </serviceList>
  </device>
</root>
"""


def app_description(running: bool) -> str:
    run = '\n  <link rel="run" href="run"/>' if running else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<service xmlns="urn:dial-multiscreen-org:schemas:dial" dialVer="2.1">
  <name>{APP_NAME}</name>
  <options allowStop="false"/>
  <state>{"running" if running else "stopped"}</state>{run}
</service>
"""


def ssdp_response(location: str, udn: str, st: str) -> bytes:
    return ("HTTP/1.1 200 OK\r\n"
            "CACHE-CONTROL: max-age=1800\r\n"
            f"DATE: {time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime())}\r\n"
            "EXT:\r\n"
            f"LOCATION: {location}\r\n"
            "SERVER: Linux UPnP/1.0 LumaBeam/1\r\n"
            f"ST: {st}\r\n"
            f"USN: uuid:{udn}::{st}\r\n"
            "\r\n").encode()


def parse_msearch(data: bytes) -> tuple[str, float] | None:
    """(ST, MX) for an M-SEARCH we answer, else None."""
    try:
        text = data.decode("utf-8", "replace")
    except Exception:
        return None
    lines = text.split("\r\n")
    if not lines or not lines[0].upper().startswith("M-SEARCH"):
        return None
    headers = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().upper()] = value.strip()
    st = headers.get("ST", "")
    if st not in (DIAL_ST, "ssdp:all"):
        return None
    try:
        mx = float(headers.get("MX", "1"))
    except ValueError:
        mx = 1.0
    return (DIAL_ST, min(max(mx, 0.0), 1.0))


def local_ip_for(peer: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 1900))
        return s.getsockname()[0]
    finally:
        s.close()


class Dial:
    def __init__(self, name: str, udn: str, launch, port: int = 0, log=print):
        self.name = name
        self.udn = udn
        self.launch = launch  # launch(pairing_code) -> bool
        self.log = log
        self.running = False
        dial = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "LumaBeam/1"

            def log_message(self, *args):
                pass

            def _reply(self, code, body="", ctype="text/xml; charset=utf-8", headers=None):
                data = body.encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                if data:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                if data and self.command != "HEAD":
                    self.wfile.write(data)

            def _base(self):
                host = self.connection.getsockname()[0]
                return f"http://{host}:{self.server.server_address[1]}"

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                if path == "/dd.xml":
                    self._reply(200, device_description(dial.name, dial.udn),
                                headers={"Application-URL": self._base() + "/apps/"})
                elif path == f"/apps/{APP_NAME}":
                    self._reply(200, app_description(dial.running))
                else:
                    self._reply(404)

            do_HEAD = do_GET

            def do_POST(self):
                path = urllib.parse.urlsplit(self.path).path
                if path != f"/apps/{APP_NAME}":
                    self._reply(404)
                    return
                length = min(int(self.headers.get("Content-Length") or 0), 4096)
                body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
                code = (urllib.parse.parse_qs(body).get("pairingCode") or [""])[0]
                if not code or not dial.launch(code):
                    self._reply(503 if code else 400)
                    return
                dial.running = True
                self._reply(201, headers={"Location": f"{self._base()}/apps/{APP_NAME}/run"})

            def do_DELETE(self):
                self._reply(405 if self.path.startswith(f"/apps/{APP_NAME}") else 404)

        self.httpd = ThreadingHTTPServer(("", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._ssdp, daemon=True).start()
        self.log(f"youtube: DIAL on port {self.port}")

    def stop(self) -> None:
        self.httpd.shutdown()

    def _ssdp(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        try:
            s.bind(("", SSDP_ADDR[1]))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         struct.pack("4s4s", socket.inet_aton(SSDP_ADDR[0]), socket.inet_aton("0.0.0.0")))
        except OSError as err:
            self.log(f"youtube: SSDP unavailable: {err}")
            return
        while True:
            data, peer = s.recvfrom(4096)
            found = parse_msearch(data)
            if not found:
                continue
            st, mx = found
            threading.Timer(random.uniform(0, mx), self._answer, (peer, st)).start()

    def _answer(self, peer, st) -> None:
        try:
            location = f"http://{local_ip_for(peer[0])}:{self.port}/dd.xml"
            out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            out.sendto(ssdp_response(location, self.udn, st), peer)
            out.close()
        except OSError as err:
            self.log(f"youtube: SSDP reply: {err}")
