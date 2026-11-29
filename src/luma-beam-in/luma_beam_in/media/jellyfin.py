# SPDX-License-Identifier: MPL-2.0
"""Jellyfin cast target: a remote-controllable Jellyfin client that plays in mpv.

Written from the Jellyfin server's public REST and WebSocket API (GPL-2.0
server, open API; see docs/beam/provenance/jellyfin.md). The client signs in
with Quick Connect: it shows a code here, and the person approves it from
their own account in a Jellyfin app. It then reports remote-control
capabilities, so Jellyfin apps list this screen as a cast target, and takes
Play / Playstate / GeneralCommand messages over the server's WebSocket.

The access token stays in the bridge's state directory (0600).

    python3 -m luma_beam_in.media.jellyfin --state-dir DIR --name NAME
        [--server URL] [--discover] [--fullscreen] [--mpv-args ARGS]
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shlex
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import event, log
from .mpv import Player

CLIENT = "Luma Beam"
VERSION = "0.1.0"
DISCOVERY_PORT = 7359
DISCOVERY_PROBE = b"Who is JellyfinServer?"
TICKS = 10_000_000  # Jellyfin ticks per second
PROGRESS_EVERY = 5.0
COMMANDS = ["SetVolume", "VolumeUp", "VolumeDown", "Mute", "Unmute", "ToggleMute",
            "DisplayMessage", "SetRepeatMode", "PlayState", "PlayNext", "PlayMediaSource"]


class AuthError(Exception):
    pass


def discover(timeout: float = 3.0, port: int = DISCOVERY_PORT) -> list[dict]:
    """Jellyfin servers answering the UDP discovery broadcast."""
    found: dict[str, dict] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.5)
        s.sendto(DISCOVERY_PROBE, ("255.255.255.255", port))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, _ = s.recvfrom(4096)
            except socket.timeout:
                continue
            reply = parse_discovery(data)
            if reply:
                found.setdefault(reply["Id"], reply)
    return list(found.values())


def parse_discovery(data: bytes) -> dict | None:
    try:
        reply = json.loads(data)
    except ValueError:
        return None
    if not isinstance(reply, dict) or not reply.get("Id"):
        return None
    address = str(reply.get("Address") or "")
    if not address.startswith(("http://", "https://")):
        return None
    return {"Id": str(reply["Id"]), "Name": str(reply.get("Name") or ""), "Address": address.rstrip("/")}


def authorization(device_id: str, device: str, token: str = "") -> str:
    def q(v: str) -> str:
        return urllib.parse.quote(v, safe=" ")
    fields = [f'Client="{CLIENT}"', f'Device="{q(device)}"', f'DeviceId="{device_id}"',
              f'Version="{VERSION}"']
    if token:
        fields.append(f'Token="{token}"')
    return "MediaBrowser " + ", ".join(fields)


class Store:
    """Device id and credentials in the state directory."""

    def __init__(self, state_dir: str):
        self.path = os.path.join(state_dir, "jellyfin.json")
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}
        if not self.data.get("device_id"):
            self.data["device_id"] = uuid.uuid4().hex
            self.save()

    def save(self) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, sort_keys=True)
        os.replace(tmp, self.path)

    def credentials(self, server: str) -> dict | None:
        cred = self.data.get("credentials")
        if cred and cred.get("server") == server and cred.get("token"):
            return cred
        return None

    def set_credentials(self, cred: dict | None) -> None:
        if cred:
            self.data["credentials"] = cred
        else:
            self.data.pop("credentials", None)
        self.save()


class Api:
    def __init__(self, server: str, device_id: str, device: str, token: str = ""):
        self.server = server.rstrip("/")
        self.device_id = device_id
        self.device = device
        self.token = token

    def headers(self) -> dict:
        return {"Authorization": authorization(self.device_id, self.device, self.token),
                "Accept": "application/json"}

    def request(self, method: str, path: str, query: dict | None = None, body=None, timeout: float = 15.0):
        url = self.server + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = self.headers()
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthError(f"{method} {path}: HTTP {e.code}") from None
            raise
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", "replace")

    def socket_url(self) -> str:
        parts = urllib.parse.urlsplit(self.server)
        scheme = "wss" if parts.scheme == "https" else "ws"
        query = urllib.parse.urlencode({"deviceId": self.device_id})
        return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path + "/socket", query, ""))


def quick_connect(api: Api, wait: float = 3.0, sleep=time.sleep) -> dict:
    """Sign in with a Quick Connect code approved from the person's own account."""
    if api.request("GET", "/QuickConnect/Enabled") is not True:
        raise AuthError("Quick Connect is turned off on this server")
    while True:
        init = api.request("POST", "/QuickConnect/Initiate")
        secret, code = init["Secret"], init["Code"]
        event("code", code=code, label="Jellyfin")
        log(f"jellyfin: approve code {code} in a Jellyfin app (Settings > Quick Connect)")
        while True:
            sleep(wait)
            try:
                state = api.request("GET", "/QuickConnect/Connect", {"Secret": secret})
            except urllib.error.HTTPError as e:
                if e.code == 404:  # expired: new code
                    break
                raise
            if state.get("Authenticated"):
                auth = api.request("POST", "/Users/AuthenticateWithQuickConnect", body={"Secret": secret})
                return {"server": api.server, "token": auth["AccessToken"],
                        "user_id": auth["User"]["Id"], "user": auth["User"].get("Name", ""),
                        "server_id": auth.get("ServerId", "")}


def capabilities() -> dict:
    return {"PlayableMediaTypes": ["Audio", "Video"], "SupportedCommands": COMMANDS,
            "SupportsMediaControl": True, "SupportsPersistentIdentifier": True}


def stream_url(server: str, item: dict, source_id: str | None) -> str:
    kind = "Audio" if item.get("MediaType") == "Audio" else "Videos"
    query = {"static": "true", "mediaSourceId": source_id or item["Id"]}
    return f"{server.rstrip('/')}/{kind}/{item['Id']}/stream?" + urllib.parse.urlencode(query)


class Target:
    """The cast target: WebSocket commands in, mpv out, playback reports back."""

    def __init__(self, api: Api, cred: dict, player: Player, events: queue.Queue):
        self.api = api
        self.cred = cred
        self.player = player
        self.events = events
        self.playlist: list[str] = []
        self.index = 0
        self.item: dict | None = None
        self.source_id: str | None = None
        self.play_session = ""
        self.keepalive = 0.0
        self.ws = None
        self.last_progress = 0.0
        self.stopping = False
        self._wanted_source: str | None = None

    # Server reports.
    def report(self, what: str, event_name: str | None = None) -> None:
        if not self.item:
            return
        body = {"ItemId": self.item["Id"], "MediaSourceId": self.source_id,
                "PositionTicks": int(self.player.position() * TICKS),
                "IsPaused": bool(self.player.props.get("pause")), "CanSeek": True,
                "PlayMethod": "DirectPlay", "PlaySessionId": self.play_session,
                "VolumeLevel": int(self.player.props.get("volume") or 100),
                "IsMuted": bool(self.player.props.get("mute")),
                "NowPlayingQueue": [{"Id": i, "PlaylistItemId": f"p{n}"} for n, i in enumerate(self.playlist)],
                "PlaylistItemId": f"p{self.index}"}
        if event_name:
            body["EventName"] = event_name
        path = {"start": "/Sessions/Playing", "progress": "/Sessions/Playing/Progress",
                "stop": "/Sessions/Playing/Stopped"}[what]
        try:
            self.api.request("POST", path, body=body)
        except (OSError, urllib.error.URLError) as e:
            log(f"jellyfin: report {what} failed: {e}")
        self.last_progress = time.monotonic()

    # Playback.
    def play_index(self, index: int, start_ticks: int = 0) -> None:
        if self.item:
            self.report("stop")
        if not 0 <= index < len(self.playlist):
            self.idle()
            return
        self.index = index
        item_id = self.playlist[index]
        item = self.api.request("GET", f"/Items/{item_id}", {"userId": self.cred["user_id"]})
        sources = item.get("MediaSources") or []
        self.source_id = self.source_id_for(item, sources)
        self.item = item
        self.play_session = uuid.uuid4().hex
        self.player.load(stream_url(self.api.server, item, self.source_id), start_ticks / TICKS,
                         item.get("Name", ""))
        self.player.pause(False)
        event("session", mode="media", sender="Jellyfin", title=item.get("Name", ""))
        self.report("start")

    def source_id_for(self, item: dict, sources: list) -> str | None:
        wanted, self._wanted_source = self._wanted_source, None
        if wanted and any(s.get("Id") == wanted for s in sources):
            return wanted
        return sources[0]["Id"] if sources else None

    def idle(self) -> None:
        self.item = None
        self.playlist = []
        self.index = 0
        event("idle")

    def stop(self) -> None:
        if self.item:
            self.report("stop")
        self.item = None
        self.stopping = True
        self.player.stop()
        self.idle()

    # Commands from the server.
    def handle(self, msg: dict) -> None:
        kind = msg.get("MessageType")
        data = msg.get("Data") or {}
        if kind == "ForceKeepAlive":
            self.keepalive = max(float(data or 60) / 2, 5.0)
        elif kind == "KeepAlive":
            pass
        elif kind == "Play":
            self.on_play(data)
        elif kind == "Playstate":
            self.on_playstate(data)
        elif kind == "GeneralCommand":
            self.on_general(data)

    def on_play(self, data: dict) -> None:
        ids = [str(i) for i in data.get("ItemIds") or []]
        if not ids:
            return
        command = data.get("PlayCommand") or "PlayNow"
        if command in ("PlayNext", "PlayLast") and self.item:
            if command == "PlayNext":
                self.playlist[self.index + 1:self.index + 1] = ids
            else:
                self.playlist += ids
            self.report("progress", "playlistitemadd")
            return
        self.playlist = ids
        self._wanted_source = data.get("MediaSourceId")
        self.play_index(int(data.get("StartIndex") or 0), int(data.get("StartPositionTicks") or 0))

    def on_playstate(self, data: dict) -> None:
        command = data.get("Command")
        if not self.item and command != "Stop":
            return
        if command == "Stop":
            self.stop()
        elif command == "Pause":
            self.player.pause(True)
        elif command == "Unpause":
            self.player.pause(False)
        elif command == "PlayPause":
            self.player.pause(not self.player.props.get("pause"))
        elif command == "Seek":
            self.player.seek(int(data.get("SeekPositionTicks") or 0) / TICKS)
        elif command == "NextTrack":
            self.play_index(self.index + 1)
        elif command == "PreviousTrack":
            if self.player.position() > 5:
                self.player.seek(0)
            else:
                self.play_index(max(self.index - 1, 0))
        elif command in ("Rewind", "FastForward"):
            step = -10 if command == "Rewind" else 30
            self.player.seek(self.player.position() + step)

    def on_general(self, data: dict) -> None:
        name = data.get("Name")
        args = data.get("Arguments") or {}
        volume = int(self.player.props.get("volume") or 100)
        if name == "SetVolume":
            self.player.set_volume(int(args.get("Volume", volume)))
        elif name in ("VolumeUp", "VolumeDown"):
            self.player.set_volume(volume + (5 if name == "VolumeUp" else -5))
        elif name in ("Mute", "Unmute"):
            self.player.set_mute(name == "Mute")
        elif name == "ToggleMute":
            self.player.set_mute(not self.player.props.get("mute"))
        elif name == "DisplayMessage":
            text = " - ".join(v for v in (args.get("Header"), args.get("Text")) if v)
            if text:
                self.player.show_text(text, int(args.get("TimeoutMs") or 4000))

    # Player events.
    def on_player(self, name: str, reason, data) -> None:
        if name == "end-file":
            if self.stopping:
                self.stopping = False
                return
            if reason in ("eof", "error") and self.item:
                self.play_index(self.index + 1)
        elif name == "property" and reason in ("pause", "volume", "mute") and self.item:
            event_name = {"pause": "pause" if data else "unpause"}.get(reason, "volumechange")
            self.report("progress", event_name)
        elif name in ("seek", "playback-restart") and self.item:
            self.report("progress", "timeupdate")
        elif name == "exit":
            raise RuntimeError("mpv exited")

    def tick(self) -> None:
        if self.item and time.monotonic() - self.last_progress >= PROGRESS_EVERY:
            self.report("progress", "timeupdate")


def run_socket(api: Api, events: queue.Queue, connected: threading.Event) -> None:
    """WebSocket reader thread: server messages into the event queue."""
    import websocket  # python3-websocket-client
    try:
        ws = websocket.create_connection(api.socket_url(), header=[f"Authorization: {api.headers()['Authorization']}"],
                                         timeout=30)
    except websocket.WebSocketBadStatusException as e:
        events.put(("ws-closed", "auth" if e.status_code in (401, 403) else str(e), None))
        return
    except (OSError, websocket.WebSocketException) as e:
        events.put(("ws-closed", str(e), None))
        return
    events.put(("ws-open", None, ws))
    connected.set()
    ws.settimeout(None)
    try:
        while True:
            raw = ws.recv()
            if not raw:
                break
            try:
                events.put(("ws", None, json.loads(raw)))
            except ValueError:
                pass
    except (OSError, websocket.WebSocketException) as e:
        events.put(("ws-closed", str(e), None))
        return
    events.put(("ws-closed", "closed", None))


def serve(api: Api, cred: dict, player: Player, events: queue.Queue) -> None:
    """Run the cast target until the token is rejected (AuthError) or mpv exits."""
    target = Target(api, cred, player, events)
    backoff = 2.0
    while True:
        api.request("POST", "/Sessions/Capabilities/Full", body=capabilities())
        connected = threading.Event()
        threading.Thread(target=run_socket, args=(api, events, connected), daemon=True).start()
        last_keepalive = time.monotonic()
        while True:
            try:
                kind, reason, data = events.get(timeout=1.0)
            except queue.Empty:
                kind = None
            if kind == "ws-open":
                target.ws = data
                backoff = 2.0
                event("ready", server=api.server, user=cred.get("user", ""))
                log(f"jellyfin: cast target ready on {api.server} as {cred.get('user', '')}")
            elif kind == "ws-closed":
                target.ws = None
                if reason == "auth":
                    raise AuthError("WebSocket refused the token")
                log(f"jellyfin: socket closed ({reason}); reconnecting in {backoff:.0f}s")
                break
            elif kind == "ws":
                try:
                    target.handle(data)
                except (OSError, urllib.error.URLError, RuntimeError, KeyError) as e:
                    log(f"jellyfin: {data.get('MessageType')} failed: {e}")
            elif kind is not None:
                target.on_player(kind, reason, data)
            if target.ws is not None and target.keepalive and \
                    time.monotonic() - last_keepalive >= target.keepalive:
                try:
                    target.ws.send(json.dumps({"MessageType": "KeepAlive"}))
                except Exception as e:  # noqa: BLE001 - reader thread reports the close
                    log(f"jellyfin: keepalive failed: {e}")
                last_keepalive = time.monotonic()
            target.tick()
        time.sleep(backoff)
        backoff = min(backoff * 2, 60.0)


def pick_server(args) -> str:
    if args.server:
        return args.server.rstrip("/")
    if not args.discover:
        return ""
    for _ in range(5):
        servers = discover()
        if servers:
            log("jellyfin: found " + ", ".join(f"{s['Name']} {s['Address']}" for s in servers))
            return servers[0]["Address"]
        time.sleep(10)
    return ""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="luma-beam-in-jellyfin")
    p.add_argument("--state-dir", required=True)
    p.add_argument("--name", default="Luma")
    p.add_argument("--server", default="")
    p.add_argument("--discover", action="store_true")
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--mpv-args", default="")
    args = p.parse_args(argv)

    server = pick_server(args)
    if not server:
        event("setup", need="server", label="Jellyfin")
        log("jellyfin: no server: set [jellyfin] server= in receiver.conf"
            + ("" if args.discover else " (LAN discovery only in room mode)"))
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # close mpv on stop
    store = Store(args.state_dir)
    events: queue.Queue = queue.Queue()
    player = Player(os.path.join(args.state_dir, "mpv.sock"), args.fullscreen,
                    shlex.split(args.mpv_args), events)
    player.start()
    try:
        while True:
            cred = store.credentials(server)
            api = Api(server, store.data["device_id"], args.name, cred["token"] if cred else "")
            try:
                if not cred:
                    cred = quick_connect(api)
                    store.set_credentials(cred)
                    api.token = cred["token"]
                    event("signed-in", label="Jellyfin", user=cred["user"])
                player.set_headers([f'Authorization: MediaBrowser Token="{api.token}"'])
                serve(api, cred, player, events)
            except AuthError as e:
                log(f"jellyfin: {e}; signing in again")
                store.set_credentials(None)
                if "turned off" in str(e):
                    event("setup", need="quick-connect", label="Jellyfin")
                    return 1
            except (OSError, urllib.error.URLError) as e:
                log(f"jellyfin: server unreachable ({e}); retrying in 30s")
                time.sleep(30)
    finally:
        player.close()


if __name__ == "__main__":
    sys.exit(main())
