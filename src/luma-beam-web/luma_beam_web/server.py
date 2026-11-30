# SPDX-License-Identifier: MPL-2.0
"""The sender's own web origin: the receiver page, /beam/info and the signalling
WebSocket (/beam/ws). LAN only, no cloud dependency (README, Signalling)."""

from __future__ import annotations

import hmac
import json
import re
import socket
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup  # noqa: E402

from . import session  # noqa: E402

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.mjs": ("app.mjs", "text/javascript; charset=utf-8"),
    "/receiver.mjs": ("receiver.mjs", "text/javascript; charset=utf-8"),
    "/beam-crypto.mjs": ("beam-crypto.mjs", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}


REMOTE_PATH = re.compile(r"^/beam/remote/([A-Za-z0-9_-]{16,64})$")
HLS_FILE = re.compile(r"^/beam/hls/([A-Za-z0-9_-]{16,64})/(index\.m3u8|segment\d{5}\.ts)$")


def lan_address() -> str:
    """The address other devices on the LAN reach this one at (no packets sent)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # TEST-NET-1: selects the default-route interface
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


class WebServer:
    def __init__(self, room: session.Room, web_root: Path, *, port: int, gateway, approve: Callable,
                 allowed_origins: tuple[str, ...] = (), log: Callable[[str], None] = print):
        self.room, self.web_root, self.port, self.gateway = room, web_root, port, gateway
        self.approve, self.log = approve, log
        self.allowed_origins = set(allowed_origins)
        self.peers: dict[str, tuple[session.Peer, Soup.WebsocketConnection]] = {}
        self.hls_dir: Path | None = None
        self.hls_token = ""
        self.on_remote: Callable[[dict], None] = lambda event: None
        self.server = Soup.Server(server_header="luma-beam-web")
        for path in STATIC:
            self.server.add_handler(path, self._static)
        self.server.add_handler("/beam/info", self._info)
        self.server.add_handler("/beam/hls", self._hls)
        self.server.add_handler("/beam/remote", self._remote)
        self.server.add_early_handler("/beam/ws", self._ws_gate)
        self.server.add_websocket_handler("/beam/ws", None, None, self._websocket)

    def listen(self, address: str = "0.0.0.0") -> None:
        self.server.listen(Gio.InetSocketAddress.new_from_string(address, self.port), 0)
        self.port = int(self.server.get_uris()[0].get_port())

    def url(self, host: str | None = None) -> str:
        return f"http://{host or lan_address()}:{self.port}/"

    def _headers(self, msg) -> None:
        headers = msg.get_response_headers()
        headers.replace("Cache-Control", "no-store")
        headers.replace("X-Content-Type-Options", "nosniff")
        headers.replace("Referrer-Policy", "no-referrer")
        headers.replace("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        headers.replace("Content-Security-Policy",
                        "default-src 'self'; connect-src 'self' ws: wss:; media-src 'self' blob:; "
                        "img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'")

    def _static(self, _server, msg, path, _query) -> None:
        if msg.get_method() not in ("GET", "HEAD"):
            msg.set_status(405, None)
            return
        if path not in STATIC:
            msg.set_status(404, None)
            return
        name, mime = STATIC[path]
        try:
            body = (self.web_root / name).read_bytes()
        except OSError:
            msg.set_status(404, None)
            return
        self._headers(msg)
        msg.set_status(200, None)
        msg.set_response(mime, Soup.MemoryUse.COPY, body)

    def enable_hls(self, directory: Path, token: str) -> str:
        self.hls_dir, self.hls_token = directory, token
        return f"/beam/hls/{token}/index.m3u8"

    def _hls(self, _server, msg, path, _query) -> None:
        """HLS for receivers without WebRTC (Roku). The token in the path is the only
        credential; see README, Roku."""
        match = HLS_FILE.match(path)
        if (msg.get_method() not in ("GET", "HEAD") or not match or self.hls_dir is None
                or not self.hls_token or not hmac.compare_digest(match.group(1), self.hls_token)):
            msg.set_status(404, None)
            return
        try:
            body = (self.hls_dir / match.group(2)).read_bytes()
        except OSError:
            msg.set_status(404, None)
            return
        mime = "application/vnd.apple.mpegurl" if match.group(2).endswith(".m3u8") else "video/mp2t"
        msg.get_response_headers().replace("Cache-Control", "no-store")
        msg.set_status(200, None)
        msg.set_response(mime, Soup.MemoryUse.COPY, body)

    def _remote(self, _server, msg, path, _query) -> None:
        """Remote keys from receivers without a data channel (Roku): POST {"key": ...}
        to the URL the route passed at launch. Same token as the HLS stream."""
        match = REMOTE_PATH.match(path)
        if (msg.get_method() != "POST" or not match or not self.hls_token
                or not hmac.compare_digest(match.group(1), self.hls_token)):
            msg.set_status(404, None)
            return
        from .inputs import normalise
        try:
            body = msg.get_request_body().flatten().get_data()
            event = normalise({"k": "remote", **json.loads(body[:1024])})
        except (ValueError, TypeError, AttributeError):
            event = None
        if event is None:
            msg.set_status(400, None)
            return
        self.on_remote(event)
        msg.set_status(204, None)

    def _info(self, _server, msg, _path, _query) -> None:
        body = json.dumps({"service": "luma-beam-web", "v": session.PROTOCOL_VERSION,
                           "name": self.room.sender_name, "digits": self.room.digits}).encode()
        self._headers(msg)
        msg.get_response_headers().replace("Access-Control-Allow-Origin", "*")
        msg.set_status(200, None)
        msg.set_response("application/json", Soup.MemoryUse.COPY, body)

    def _origin_ok(self, msg) -> bool:
        origin = msg.get_request_headers().get_one("Origin")
        host = msg.get_request_headers().get_one("Host") or ""
        if origin is None:
            return True  # native receiver apps; the room code still gates everything
        return origin == f"http://{host}" or origin in self.allowed_origins

    def _ws_gate(self, _server, msg, _path, _query) -> None:
        if not self._origin_ok(msg):
            msg.set_status(403, None)

    def _websocket(self, _server, msg, _path, connection) -> None:
        if not self._origin_ok(msg):
            connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "origin")
            return
        connection.set_max_incoming_payload_size(session.MAX_MESSAGE)
        connection.set_keepalive_interval(15)

        def send(message: dict) -> None:
            if connection.get_state() == Soup.WebsocketState.OPEN:
                connection.send_text(json.dumps(message))

        def closed(peer, reason) -> None:
            self.log(json.dumps({"event": "receiver-left", "receiver": peer.peer_id, "reason": reason}))
            self.gateway.remove(peer)
            self.peers.pop(peer.peer_id, None)
            def close_later():
                if connection.get_state() == Soup.WebsocketState.OPEN:
                    connection.close(Soup.WebsocketCloseCode.NORMAL, reason[:100])
                return False

            GLib.timeout_add(200, close_later)

        def approved(peer) -> None:
            self.log(json.dumps({"event": "receiver-joined", "receiver": peer.peer_id, "name": peer.name}))
            self.gateway.add(peer)

        peer = session.Peer(self.room, send, approve=self.approve, on_approved=approved,
                            on_answer=self.gateway.answer, on_ice=self.gateway.ice, on_closed=closed)
        self.peers[peer.peer_id] = (peer, connection)
        connection.connect("message", lambda _c, kind, data: peer.receive_text(data.get_data().decode("utf-8", "replace"))
                           if kind == Soup.WebsocketDataType.TEXT else peer.close("binary message"))
        connection.connect("closed", lambda _c: peer.receive({"t": "bye"}))
        peer.start()
