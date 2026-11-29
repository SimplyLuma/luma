# SPDX-License-Identifier: MPL-2.0
"""YouTube lounge screen: pairing and the bind channel, and the remote commands.

Protocol references (independent implementations, read for the wire format):
yt-cast-receiver (MIT) and plaincast (BSD-2-Clause). Endpoints under
https://www.youtube.com/api/lounge:

    pairing/generate_screen_id        new screen id (kept in the state directory)
    pairing/get_lounge_token_batch    lounge token for the screen id
    pairing/get_pairing_code          "Link with TV code" code for this screen
    pairing/register_pairing_code     code a DIAL sender handed us
    bc/bind                           BrowserChannel: session, long poll, send

The screen id is a credential (whoever has it can get a lounge token), so it
stays in the bridge's state directory and is never advertised.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE = "https://www.youtube.com/api/lounge"
APP = "luma-beam"
THEME = "cl"  # YouTube (YouTube Music is "m")
DEVICE_INFO = {
    "brand": "Project Luma",
    "model": "Luma Beam",
    "year": 0,
    "os": "Linux",
    "osVersion": "",
    "chipset": "",
    "clientName": "TVHTML5",
    "dialAdditionalDataSupportLevel": "unsupported",
    "mdxDialServerType": "MDX_DIAL_SERVER_TYPE_UNKNOWN",
}

# Player states in lounge messages.
IDLE, PLAYING, PAUSED, LOADING, STOPPED = -1, 1, 2, 3, 4


class HttpError(Exception):
    def __init__(self, status: int, body: str = ""):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class Http:
    """Minimal HTTP client; tests replace it."""

    agent = "Mozilla/5.0 (X11; Linux) LumaBeam/1"

    def request(self, method: str, url: str, data: dict | None = None, timeout: float = 30) -> str:
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": self.agent})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            raise HttpError(err.code, err.read().decode("utf-8", "replace")) from None

    def stream(self, url: str, timeout: float = 90):
        req = urllib.request.Request(url, headers={"User-Agent": self.agent})
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as err:
            raise HttpError(err.code, err.read().decode("utf-8", "replace")) from None
        with resp:
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    return
                yield chunk.decode("utf-8", "replace")


class ChunkParser:
    """BrowserChannel framing: a length line, then a JSON array of [aid, [name, args...]]."""

    def __init__(self):
        self.buf = ""
        self._decoder = json.JSONDecoder()

    def feed(self, text: str) -> list[tuple[int, str, object]]:
        self.buf += text
        out = []
        while True:
            s = self.buf.lstrip()
            if not s:
                self.buf = ""
                break
            if s[0] != "[":
                nl = s.find("\n")
                if nl < 0:
                    self.buf = s
                    break
                self.buf = s[nl + 1:]  # length line (or junk)
                continue
            try:
                obj, end = self._decoder.raw_decode(s)
            except ValueError:
                self.buf = s if len(s) < 1 << 20 else ""
                break
            self.buf = s[end:]
            for entry in obj if isinstance(obj, list) else []:
                try:
                    aid, (name, *args) = entry[0], entry[1]
                except (TypeError, ValueError, IndexError):
                    continue
                payload = args[0] if len(args) == 1 else args
                out.append((int(aid), str(name), payload))
        return out


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def encode_messages(messages: list[tuple[str, dict]], ofs: int) -> dict:
    data = {"count": str(len(messages)), "ofs": str(ofs)}
    for i, (name, payload) in enumerate(messages):
        data[f"req{i}__sc"] = name
        for key, value in (payload or {}).items():
            data[f"req{i}_{key}"] = _value(value)
    return data


def format_code(code: str) -> str:
    digits = "".join(c for c in code if c.isdigit())
    return " ".join(digits[i:i + 3] for i in range(0, len(digits), 3))


class Identity:
    """Screen id, device id and DIAL UUID, kept per admission mode (mode 0600)."""

    def __init__(self, path: Path):
        self.path = path
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        self.screen_id = data.get("screen_id", "")
        self.device_id = data.get("device_id") or str(uuid.uuid4())
        self.dial_uuid = data.get("dial_uuid") or str(uuid.uuid4())

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"screen_id": self.screen_id, "device_id": self.device_id,
                       "dial_uuid": self.dial_uuid}, fh)
        os.replace(tmp, self.path)


class Screen:
    """One lounge screen: token, bind session, long poll and sends."""

    def __init__(self, name: str, identity: Identity, http: Http | None = None, log=print):
        self.name = name
        self.identity = identity
        self.http = http or Http()
        self.log = log
        self.token = ""
        self.token_refresh_at = 0.0
        self.sid = ""
        self.gsessionid = ""
        self.rid = 0
        self.aid = 0
        self.ofs = 0
        self.lock = threading.Lock()

    # Pairing ---------------------------------------------------------------

    def ensure_token(self) -> None:
        if not self.identity.screen_id:
            self.identity.screen_id = self.http.request("GET", f"{BASE}/pairing/generate_screen_id").strip()
            self.identity.save()
            self.log("youtube: new screen identity")
        text = self.http.request("POST", f"{BASE}/pairing/get_lounge_token_batch",
                                 {"screen_ids": self.identity.screen_id})
        screen = (json.loads(text).get("screens") or [{}])[0]
        if not screen.get("loungeToken"):
            raise HttpError(0, "no lounge token")
        self.token = screen["loungeToken"]
        interval = float(screen.get("refreshIntervalInMillis") or 0) / 1000
        if not interval and screen.get("expiration"):
            interval = (float(screen["expiration"]) / 1000 - time.time()) / 2
        self.token_refresh_at = time.time() + max(interval or 86400, 600)

    def pairing_code(self) -> str:
        code = self.http.request("POST", f"{BASE}/pairing/get_pairing_code?ctx=pair", {
            "access_type": "permanent", "app": APP, "lounge_token": self.token,
            "screen_id": self.identity.screen_id, "screen_name": self.name,
            "device_id": self.identity.device_id}).strip()
        if not code.isdigit():
            raise HttpError(0, "no pairing code")
        return code

    def register_pairing_code(self, code: str) -> None:
        self.http.request("POST", f"{BASE}/pairing/register_pairing_code", {
            "access_type": "permanent", "app": APP, "pairing_code": code,
            "screen_id": self.identity.screen_id, "screen_name": self.name,
            "device_id": self.identity.device_id})

    # Bind channel ------------------------------------------------------------

    def _query(self, kind: str) -> str:
        q = {"device": "LOUNGE_SCREEN", "id": self.identity.device_id, "obfuscatedGaiaId": "",
             "name": self.name, "app": APP, "theme": THEME, "capabilities": "dsp,mic,dpa",
             "cst": "m", "mdxVersion": "2", "loungeIdToken": self.token, "VER": "8", "v": "2",
             "zx": secrets.token_hex(6), "t": "1"}
        if kind == "init":
            q.update(deviceInfo=json.dumps(DEVICE_INFO, separators=(",", ":")), RID=str(self.rid), CVER="1")
            self.rid += 1
        elif kind == "send":
            q.update(deviceInfo=json.dumps(DEVICE_INFO, separators=(",", ":")), SID=self.sid,
                     RID=str(self.rid), AID=str(self.aid), gsessionid=self.gsessionid)
            self.rid += 1
        else:
            q.update(RID="rpc", SID=self.sid, CI="0", AID=str(self.aid),
                     gsessionid=self.gsessionid, TYPE="xmlhttp")
        return f"{BASE}/bc/bind?{urllib.parse.urlencode(q)}"

    def bind(self) -> list:
        with self.lock:
            self.rid, self.aid, self.ofs = random.randint(41000, 49999), 0, 0
            self.sid = self.gsessionid = ""
            text = self.http.request("POST", self._query("init"), {"count": "0"})
        messages = ChunkParser().feed(text)
        self._track(messages)
        if not self.sid or not self.gsessionid:
            raise HttpError(0, "bind returned no session")
        return messages

    def _track(self, messages) -> None:
        for aid, name, payload in messages:
            self.aid = max(self.aid, aid)
            if name == "c" and isinstance(payload, list) and payload:
                self.sid = str(payload[0])
            elif name == "S":
                self.gsessionid = str(payload[0] if isinstance(payload, list) else payload)

    def send(self, messages: list[tuple[str, dict]]) -> None:
        if not messages or not self.sid:
            return
        with self.lock:
            data = encode_messages(messages, self.ofs)
            url = self._query("send")
            self.ofs += len(messages)
        try:
            self.http.request("POST", url, data)
        except (OSError, HttpError) as err:
            self.log(f"youtube: send {','.join(m[0] for m in messages)} failed: {err}")

    def poll(self, handle) -> None:
        """One long poll; returns when the server ends the response."""
        parser = ChunkParser()
        for chunk in self.http.stream(self._query("rpc")):
            messages = parser.feed(chunk)
            self._track(messages)
            for aid, name, payload in messages:
                if name not in ("c", "S", "noop"):
                    handle(aid, name, payload)

    def run(self, handle, stop: threading.Event, on_bound=None) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                self.ensure_token()
                for aid, name, payload in self.bind():
                    if name not in ("c", "S", "noop"):
                        handle(aid, name, payload)
                if on_bound:
                    on_bound()
                self.log("youtube: lounge channel open")
                backoff = 1.0
                while not stop.is_set() and time.time() < self.token_refresh_at:
                    try:
                        self.poll(handle)
                    except HttpError as err:
                        if err.status in (400, 401, 404, 410):
                            break  # session gone: bind again
                        raise
                    except TimeoutError:
                        continue
            except (OSError, HttpError, ValueError) as err:
                self.log(f"youtube: lounge error: {err}; retry in {backoff:.0f} s")
                stop.wait(backoff)
                backoff = min(backoff * 2, 120)


class Receiver:
    """Remote commands to the player, player state back to the remotes."""

    def __init__(self, screen, player, emit):
        self.screen = screen
        self.player = player
        self.emit = emit
        self.remotes: dict[str, str] = {}
        self.queue: list[str] = []
        self.index = 0
        self.list_id = ""
        self.cpn = ""
        self.last_state = None
        self.on_last_remote_gone = None

    # Remote -> screen --------------------------------------------------------

    def handle(self, aid: int, name: str, payload) -> None:
        p = payload if isinstance(payload, dict) else {}
        fn = getattr(self, f"_on_{name}", None)
        if fn:
            fn(p)

    def _on_loungeStatus(self, p):
        try:
            devices = json.loads(p.get("devices") or "[]")
        except ValueError:
            devices = []
        remotes = {d.get("id", ""): d.get("name", "") for d in devices if d.get("type") == "REMOTE_CONTROL"}
        for rid in remotes.keys() - self.remotes.keys():
            self._connected(rid, remotes[rid])
        for rid in self.remotes.keys() - remotes.keys():
            self._disconnected(rid)
        self.screen.send([("onHasPreviousNextChanged", self._nav()), ("nowPlaying", self._now_playing())])

    def _on_remoteConnected(self, p):
        if p.get("id") and p["id"] not in self.remotes:
            self._connected(p["id"], p.get("name", ""))

    def _on_remoteDisconnected(self, p):
        if p.get("id") in self.remotes:
            self._disconnected(p["id"])

    def _connected(self, rid, name):
        self.remotes[rid] = name
        self.emit("connect", sender=name or "YouTube")

    def _disconnected(self, rid):
        name = self.remotes.pop(rid, "")
        self.emit("disconnect", sender=name or "YouTube")
        if not self.remotes:
            if self.on_last_remote_gone:
                self.on_last_remote_gone()

    def _on_getNowPlaying(self, p):
        self.screen.send([("nowPlaying", self._now_playing())])

    def _on_setPlaylist(self, p):
        ids = [v for v in str(p.get("videoIds") or p.get("videoId") or "").split(",") if v]
        if not ids:
            return
        self.queue = ids
        self.list_id = p.get("listId", "")
        video = p.get("videoId") or ids[0]
        try:
            self.index = int(p.get("currentIndex", ids.index(video) if video in ids else 0))
        except ValueError:
            self.index = 0
        self.index = min(max(self.index, 0), len(ids) - 1)
        if self.queue[self.index] != video and video in ids:
            self.index = ids.index(video)
        self._load(self._float(p.get("currentTime")))

    def _on_updatePlaylist(self, p):
        current = self.queue[self.index] if self.queue else None
        ids = [v for v in str(p.get("videoIds") or "").split(",") if v]
        self.queue = ids
        self.list_id = p.get("listId", self.list_id)
        if current in ids:
            self.index = ids.index(current)
        elif current is not None:
            self.index = 0
            self.player.stop()
        self.screen.send([("onHasPreviousNextChanged", self._nav())])

    def _on_next(self, p):
        if self.index + 1 < len(self.queue):
            self.index += 1
            self._load(0)

    def _on_previous(self, p):
        if self.index > 0:
            self.index -= 1
            self._load(0)

    def _on_play(self, p):
        self.player.play()

    def _on_pause(self, p):
        self.player.pause()

    def _on_seekTo(self, p):
        self.player.seek(self._float(p.get("newTime")))

    def _on_stopVideo(self, p):
        self.player.stop()

    def _on_setVolume(self, p):
        try:
            volume = int(float(p.get("volume", 100)))
        except ValueError:
            return
        self.player.set_volume(volume, str(p.get("muted", "false")).lower() == "true")

    def _on_getVolume(self, p):
        st = self.player.status()
        self.screen.send([("onVolumeChanged", {"volume": st["volume"], "muted": st["muted"]})])

    def _on_setAutoplayMode(self, p):
        self.screen.send([("onAutoplayModeChanged", {"autoplayMode": "UNSUPPORTED"})])

    # Player -> remotes -------------------------------------------------------

    def _load(self, start: float) -> None:
        self.cpn = secrets.token_urlsafe(12)[:16]
        video = self.queue[self.index]
        self.player.load(video, start)
        self.screen.send([("nowPlaying", self._now_playing(LOADING)),
                          ("onHasPreviousNextChanged", self._nav())])

    def player_event(self, kind: str) -> None:
        """Called by the player: "state" on any change, "ended" at end of file, "error"."""
        if kind == "ended" and self.index + 1 < len(self.queue):
            self.index += 1
            self._load(0)
            return
        st = self.player.status()
        state = st["state"]
        if kind in ("ended", "error"):
            state = IDLE
        if state == IDLE and self.last_state in (PLAYING, PAUSED, LOADING):
            self.emit("idle")
            self.screen.send([("nowPlaying", {}), ("onStateChange", self._state(st, STOPPED))])
        elif state != IDLE:
            if state == PLAYING and self.last_state in (None, IDLE, LOADING, STOPPED):
                self.emit("session", mode="media", video=self.queue[self.index] if self.queue else "")
            if state != self.last_state or kind == "seek":
                self.screen.send([("onStateChange", self._state(st, state))])
        if kind == "volume":
            self.screen.send([("onVolumeChanged", {"volume": st["volume"], "muted": st["muted"]})])
        self.last_state = state

    def _state(self, st, state):
        return {"state": state, "currentTime": st["position"], "duration": st["duration"],
                "loadedTime": st["duration"] if state in (PLAYING, PAUSED, LOADING) else 0,
                "seekableStartTime": 0, "seekableEndTime": st["duration"], "cpn": self.cpn}

    def _now_playing(self, state=None) -> dict:
        if not self.queue:
            return {}
        st = self.player.status()
        out = {"videoId": self.queue[self.index], "currentIndex": self.index, "listId": self.list_id}
        out.update(self._state(st, state if state is not None else st["state"]))
        if not self.list_id:
            del out["listId"]
        return out

    def _nav(self) -> dict:
        return {"hasPrevious": self.index > 0, "hasNext": self.index + 1 < len(self.queue)}

    @staticmethod
    def _float(v) -> float:
        try:
            return max(float(v), 0.0)
        except (TypeError, ValueError):
            return 0.0
