# SPDX-License-Identifier: MPL-2.0
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_beam_in import policy, settings  # noqa: E402
from luma_beam_in.bridges import youtube  # noqa: E402
from luma_beam_in.ytlounge import dial, lounge  # noqa: E402
from luma_beam_in.ytlounge.lounge import IDLE, LOADING, PAUSED, PLAYING, STOPPED  # noqa: E402
from luma_beam_in.ytlounge.player import Mpv, mpv_argv  # noqa: E402


def load(text: str, tv: bool = False) -> settings.ReceiverSettings:
    os.environ["LUMA_POSTURE"] = "tv" if tv else "desktop"
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as fh:
        fh.write(text)
    try:
        return settings.load([Path(fh.name)])
    finally:
        os.unlink(fh.name)


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def request(self, method, url, data=None, timeout=30):
        self.calls.append((method, url, data))
        path = urllib.parse.urlsplit(url).path
        return self.responses[path]


class FakeScreen:
    def __init__(self):
        self.sent = []

    def send(self, messages):
        self.sent.extend(messages)

    def names(self):
        return [m[0] for m in self.sent]


class FakePlayer:
    def __init__(self):
        self.calls = []
        self.st = {"state": IDLE, "position": 0.0, "duration": 0.0, "volume": 100, "muted": False}

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name, *a))

    def status(self):
        return dict(self.st)


class ParserTest(unittest.TestCase):
    def test_bind_response(self):
        text = ('113\n[[0,["c","SID123","",8]],[1,["S","gs-1"]],'
                '[2,["loungeStatus",{"devices":"[]"}]]]\n')
        msgs = lounge.ChunkParser().feed(text)
        self.assertEqual(msgs[0], (0, "c", ["SID123", "", 8]))
        self.assertEqual(msgs[1], (1, "S", "gs-1"))
        self.assertEqual(msgs[2], (2, "loungeStatus", {"devices": "[]"}))

    def test_split_chunks(self):
        p = lounge.ChunkParser()
        body = '[[7,["setPlaylist",{"videoId":"abc","currentTime":"12"}]]]'
        self.assertEqual(p.feed("5"), [])
        self.assertEqual(p.feed("9\n" + body[:20]), [])
        self.assertEqual(p.feed(body[20:] + "\n"), [(7, "setPlaylist", {"videoId": "abc", "currentTime": "12"})])
        self.assertEqual(p.feed('21\n[[8,["noop"]]]\n'), [(8, "noop", [])])

    def test_encode_messages(self):
        data = lounge.encode_messages([("onStateChange", {"state": 1, "currentTime": 1.5}),
                                       ("onVolumeChanged", {"volume": 40, "muted": False})], 3)
        self.assertEqual(data["count"], "2")
        self.assertEqual(data["ofs"], "3")
        self.assertEqual(data["req0__sc"], "onStateChange")
        self.assertEqual(data["req0_currentTime"], "1.500")
        self.assertEqual(data["req1_muted"], "false")

    def test_format_code(self):
        self.assertEqual(lounge.format_code("123456789012"), "123 456 789 012")


class ScreenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.identity = lounge.Identity(Path(self.tmp.name) / "screen-code.json")
        self.http = FakeHttp({
            "/api/lounge/pairing/generate_screen_id": "screen-1\n",
            "/api/lounge/pairing/get_lounge_token_batch": json.dumps(
                {"screens": [{"screenId": "screen-1", "loungeToken": "tok", "refreshIntervalInMillis": 1209600000}]}),
            "/api/lounge/pairing/get_pairing_code": "123456789012",
            "/api/lounge/bc/bind": '[[0,["c","SID9","",8]],[1,["S","gs"]]]',
        })
        self.screen = lounge.Screen("Living room", self.identity, http=self.http, log=lambda m: None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_identity_persists_private(self):
        self.screen.ensure_token()
        path = Path(self.tmp.name) / "screen-code.json"
        self.assertEqual(json.loads(path.read_text())["screen_id"], "screen-1")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        again = lounge.Identity(path)
        self.assertEqual((again.screen_id, again.device_id), ("screen-1", self.identity.device_id))

    def test_pairing_code_request(self):
        self.screen.ensure_token()
        self.assertEqual(self.screen.pairing_code(), "123456789012")
        method, url, data = self.http.calls[-1]
        self.assertEqual(data["lounge_token"], "tok")
        self.assertEqual(data["app"], "luma-beam")
        self.assertEqual(data["screen_name"], "Living room")

    def test_bind_and_send(self):
        self.screen.ensure_token()
        self.screen.bind()
        self.assertEqual((self.screen.sid, self.screen.gsessionid), ("SID9", "gs"))
        _, url, _ = self.http.calls[-1]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(q["device"], ["LOUNGE_SCREEN"])
        self.assertEqual(json.loads(q["deviceInfo"][0])["brand"], "Project Luma")
        self.screen.send([("nowPlaying", {})])
        _, url, data = self.http.calls[-1]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual((q["SID"], q["gsessionid"]), (["SID9"], ["gs"]))
        self.assertEqual(data["req0__sc"], "nowPlaying")
        self.assertEqual(self.screen.ofs, 1)


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.screen, self.player, self.events = FakeScreen(), FakePlayer(), []
        self.r = lounge.Receiver(self.screen, self.player, lambda kind, **f: self.events.append((kind, f)))

    def test_remote_connect_and_leave(self):
        gone = []
        self.r.on_last_remote_gone = lambda: gone.append(1)
        devices = json.dumps([{"id": "r1", "name": "Pixel", "type": "REMOTE_CONTROL"},
                              {"id": "s", "name": "TV", "type": "LOUNGE_SCREEN"}])
        self.r.handle(1, "loungeStatus", {"devices": devices})
        self.assertEqual(self.events, [("connect", {"sender": "Pixel"})])
        self.r.handle(2, "remoteDisconnected", {"id": "r1"})
        self.assertEqual(self.events[-1], ("disconnect", {"sender": "Pixel"}))
        self.assertEqual(gone, [1])

    def test_set_playlist_loads_current_video(self):
        self.r.handle(3, "setPlaylist", {"videoId": "b", "videoIds": "a,b,c", "currentIndex": "1",
                                         "currentTime": "42", "listId": "PL1"})
        self.assertEqual(self.player.calls[-1], ("load", "b", 42.0))
        np = dict(self.screen.sent)["nowPlaying"]
        self.assertEqual((np["videoId"], np["currentIndex"], np["state"], np["listId"]), ("b", 1, LOADING, "PL1"))
        self.assertEqual(dict(self.screen.sent)["onHasPreviousNextChanged"], {"hasPrevious": True, "hasNext": True})

    def test_transport_commands(self):
        self.r.handle(3, "setPlaylist", {"videoId": "a", "videoIds": "a"})
        for name, payload, call in [("pause", {}, ("pause",)), ("play", {}, ("play",)),
                                    ("seekTo", {"newTime": "61.5"}, ("seek", 61.5)),
                                    ("setVolume", {"volume": "40", "muted": "false"}, ("set_volume", 40, False)),
                                    ("stopVideo", {}, ("stop",))]:
            self.r.handle(4, name, payload)
            self.assertEqual(self.player.calls[-1], call)

    def test_player_events_report_state_and_advance(self):
        self.r.handle(3, "setPlaylist", {"videoId": "a", "videoIds": "a,b"})
        self.player.st.update(state=PLAYING, duration=100.0)
        self.r.player_event("state")
        self.assertEqual(self.events[-1], ("session", {"mode": "media", "video": "a"}))
        self.assertEqual(self.screen.sent[-1][0], "onStateChange")
        self.player.st.update(state=PAUSED)
        self.r.player_event("state")
        self.assertEqual(self.screen.sent[-1][1]["state"], PAUSED)
        self.r.player_event("ended")
        self.assertEqual(self.player.calls[-1], ("load", "b", 0))
        self.player.st.update(state=PLAYING)
        self.r.player_event("state")
        self.player.st.update(state=IDLE)
        self.r.player_event("ended")
        self.assertEqual(self.events[-1], ("idle", {}))
        self.assertIn(("nowPlaying", {}), self.screen.sent)
        self.assertEqual(self.screen.sent[-1][1]["state"], STOPPED)


class MpvTest(unittest.TestCase):
    def test_argv(self):
        argv = mpv_argv(Path("/s/mpv.sock"), True, "", ["--ao=pcm"])
        self.assertIn("--input-ipc-server=/s/mpv.sock", argv)
        self.assertIn("--fs", argv)
        self.assertIn("--idle=yes", argv)
        self.assertEqual(argv[-1], "--ao=pcm")

    def test_ipc_events_and_commands(self):
        events, sent = [], []
        m = Mpv([], Path("/nonexistent"), on_event=events.append, log=lambda s: None)
        m._send = sent.append
        m.load("vid", 30)
        cmd = sent[0]["command"]
        self.assertEqual((cmd["name"], cmd["url"], cmd["options"]),
                         ("loadfile", "https://www.youtube.com/watch?v=vid", {"start": "30.000"}))
        self.assertEqual(m.status()["state"], LOADING)
        m._event({"event": "playback-restart"})
        self.assertEqual(m.status()["state"], PLAYING)
        m._event({"event": "property-change", "name": "pause", "data": True})
        self.assertEqual(m.status()["state"], PAUSED)
        m._event({"event": "end-file", "reason": "stop"})
        m._event({"event": "end-file", "reason": "eof"})
        self.assertEqual(events, ["state", "state", "ended"])


class DialTest(unittest.TestCase):
    def setUp(self):
        self.codes = []
        self.d = dial.Dial("Living room", "uuid-1", launch=lambda c: self.codes.append(c) or True,
                           log=lambda s: None)
        threading.Thread(target=self.d.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.d.port}"

    def tearDown(self):
        self.d.stop()
        self.d.httpd.server_close()

    def test_description_and_launch(self):
        with urllib.request.urlopen(self.base + "/dd.xml") as resp:
            body = resp.read().decode()
            self.assertEqual(resp.headers["Application-URL"], self.base + "/apps/")
        self.assertIn("<manufacturer>Project Luma</manufacturer>", body)
        self.assertIn("<friendlyName>Living room</friendlyName>", body)
        with urllib.request.urlopen(self.base + "/apps/YouTube") as resp:
            self.assertIn("<state>stopped</state>", resp.read().decode())
        req = urllib.request.Request(self.base + "/apps/YouTube", data=b"pairingCode=abc-123&theme=cl")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)
            self.assertEqual(resp.headers["Location"], self.base + "/apps/YouTube/run")
        self.assertEqual(self.codes, ["abc-123"])
        with urllib.request.urlopen(self.base + "/apps/YouTube") as resp:
            self.assertIn("<state>running</state>", resp.read().decode())

    def test_only_youtube(self):
        for path in ("/apps/Netflix", "/apps/ChromeCast", "/setup/eureka_info"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(self.base + path)
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()

    def test_msearch(self):
        q = b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 3\r\n"
        self.assertEqual(dial.parse_msearch(q + b"ST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n"),
                         (dial.DIAL_ST, 1.0))
        self.assertIsNone(dial.parse_msearch(q + b"ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n"))
        resp = dial.ssdp_response("http://10.0.0.2:5000/dd.xml", "uuid-1", dial.DIAL_ST).decode()
        self.assertIn("LOCATION: http://10.0.0.2:5000/dd.xml\r\n", resp)
        self.assertIn("USN: uuid:uuid-1::urn:dial-multiscreen-org:service:dial:1\r\n", resp)


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_admission_modes(self):
        sd = Path(self.tmp.name) / "state"
        room = load("", tv=True)
        argv = youtube.command(room, policy.decide("youtube", room), sd)
        self.assertEqual(argv[argv.index("--mode") + 1], "open")
        self.assertIn("--fullscreen", argv)
        coded = load("[receiver]\nroom-code=4821\n", tv=True)
        d = policy.decide("youtube", coded)
        self.assertTrue(d.run and not d.open_lan)
        self.assertEqual(youtube.command(coded, d, sd)[youtube.command(coded, d, sd).index("--mode") + 1], "code")
        desk = load("[receiver]\nreach=contacts\n[youtube]\nmpv-args=--ao=pcm --vo=null\n")
        argv = youtube.command(desk, policy.decide("youtube", desk), sd)
        self.assertEqual(argv[argv.index("--mode") + 1], "code")
        self.assertNotIn("--fullscreen", argv)
        self.assertEqual(argv[-2:], ["--mpv-arg=--ao=pcm", "--mpv-arg=--vo=null"])
        self.assertFalse(policy.decide("youtube", load("")).run)

    def test_environment_finds_package(self):
        env = youtube.environment(load(""), None, Path(self.tmp.name))
        root = env["PYTHONPATH"].split(os.pathsep)[0]
        self.assertTrue((Path(root) / "luma_beam_in" / "ytlounge" / "__main__.py").exists())
        self.assertEqual(env["XDG_CACHE_HOME"], str(Path(self.tmp.name) / "cache"))

    def test_watch_code_event_and_state(self):
        line = '@beam {"kind": "code", "code": "123 456 789 012", "label": "YouTube"}'
        self.assertEqual(youtube.watch(line), {"kind": "code", "code": "123 456 789 012", "label": "YouTube"})
        st = json.loads((Path(self.tmp.name) / "luma-beam-in" / "youtube.json").read_text())
        self.assertEqual(st["code"], "123 456 789 012")
        self.assertIsNone(youtube.watch('@beam {"kind": "code-refresh", "code": "999 999 999 999"}'))
        st = json.loads((Path(self.tmp.name) / "luma-beam-in" / "youtube.json").read_text())
        self.assertEqual(st["code"], "999 999 999 999")
        self.assertIsNone(youtube.watch("youtube: lounge channel open"))
        self.assertEqual(youtube.watch('@beam {"kind": "idle"}'), {"kind": "idle"})


if __name__ == "__main__":
    unittest.main()
