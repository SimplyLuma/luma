# SPDX-License-Identifier: MPL-2.0
import contextlib
import io
import json
import os
import queue
import stat
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_beam_in import policy, settings  # noqa: E402
from luma_beam_in.bridges import jellyfin as bridge  # noqa: E402
from luma_beam_in.media import jellyfin, mpv  # noqa: E402


def load(text: str) -> settings.ReceiverSettings:
    os.environ["LUMA_POSTURE"] = "desktop"
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as fh:
        fh.write(text)
    try:
        return settings.load([Path(fh.name)])
    finally:
        os.unlink(fh.name)


def events(output: str) -> list[dict]:
    return [bridge.watch(line) for line in output.splitlines() if bridge.watch(line)]


class BridgeTest(unittest.TestCase):
    def test_room_mode_discovers_fullscreen(self):
        s = load("[receiver]\nroom-mode=true\nname=Den\n")
        argv = bridge.command(s, policy.decide("jellyfin", s), Path("/state"))
        self.assertEqual(argv[1:4], ["-s", "-m", "luma_beam_in.media.jellyfin"])
        self.assertIn("--discover", argv)
        self.assertIn("--fullscreen", argv)
        self.assertEqual(argv[argv.index("--name") + 1], "Den")

    def test_own_account_never_discovers(self):
        s = load("[receiver]\nreach=my-devices\n[jellyfin]\nserver=https://media.example\n")
        d = policy.decide("jellyfin", s)
        self.assertTrue(d.run)
        argv = bridge.command(s, d, Path("/state"))
        self.assertNotIn("--discover", argv)
        self.assertNotIn("--fullscreen", argv)
        self.assertEqual(argv[argv.index("--server") + 1], "https://media.example")
        s = load("[receiver]\nroom-mode=true\nroom-code=1234\n")
        self.assertNotIn("--discover", bridge.command(s, policy.decide("jellyfin", s), Path("/s")))

    def test_environment_finds_package(self):
        env = bridge.environment(None, None, None)
        self.assertTrue((Path(env["PYTHONPATH"]) / "luma_beam_in" / "media" / "jellyfin.py").is_file())

    def test_watch(self):
        self.assertEqual(bridge.watch('beam-event {"code": "123456", "kind": "code", "label": "Jellyfin"}'),
                         {"kind": "code", "code": "123456", "label": "Jellyfin"})
        self.assertIsNone(bridge.watch("jellyfin: socket closed"))
        self.assertIsNone(bridge.watch("beam-event {broken"))
        self.assertIsNone(bridge.watch('beam-event ["code"]'))


class ProtocolTest(unittest.TestCase):
    def test_discovery_reply(self):
        reply = b'{"Address":"http://10.0.0.5:8096/","Id":"abc","Name":"Home","EndpointAddress":null}'
        self.assertEqual(jellyfin.parse_discovery(reply),
                         {"Id": "abc", "Name": "Home", "Address": "http://10.0.0.5:8096"})
        self.assertIsNone(jellyfin.parse_discovery(b'{"Address":"file:///etc","Id":"x"}'))
        self.assertIsNone(jellyfin.parse_discovery(b"nope"))

    def test_authorization(self):
        header = jellyfin.authorization("dev1", 'Living "Room"', "tok")
        self.assertTrue(header.startswith('MediaBrowser Client="Luma Beam", Device="Living %22Room%22"'))
        self.assertIn('DeviceId="dev1"', header)
        self.assertTrue(header.endswith('Token="tok"'))
        self.assertNotIn("Token", jellyfin.authorization("dev1", "TV"))

    def test_socket_url(self):
        api = jellyfin.Api("https://example.org/jf/", "d1", "TV", "t")
        self.assertEqual(api.socket_url(), "wss://example.org/jf/socket?deviceId=d1")
        self.assertEqual(jellyfin.Api("http://h:8096", "d", "TV").socket_url(), "ws://h:8096/socket?deviceId=d")

    def test_stream_url(self):
        self.assertEqual(jellyfin.stream_url("http://h", {"Id": "i1", "MediaType": "Video"}, "s1"),
                         "http://h/Videos/i1/stream?static=true&mediaSourceId=s1")
        self.assertTrue(jellyfin.stream_url("http://h", {"Id": "a", "MediaType": "Audio"}, None)
                        .startswith("http://h/Audio/a/stream?"))

    def test_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = jellyfin.Store(tmp)
            dev = store.data["device_id"]
            store.set_credentials({"server": "http://a", "token": "t", "user_id": "u"})
            self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
            again = jellyfin.Store(tmp)
            self.assertEqual(again.data["device_id"], dev)
            self.assertEqual(again.credentials("http://a")["token"], "t")
            self.assertIsNone(again.credentials("http://b"))


class FakeApi:
    server = "http://srv"

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def request(self, method, path, query=None, body=None, timeout=15.0):
        self.calls.append((method, path, query, body))
        reply = self.replies.get((method, path))
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(query)
        return reply


class FakePlayer:
    def __init__(self):
        self.props = {"pause": False, "volume": 100, "mute": False}
        self.log = []
        self.pos = 0.0

    def load(self, url, start=0.0, title=""):
        self.log.append(("load", url, start, title))

    def pause(self, paused=True):
        self.props["pause"] = paused
        self.log.append(("pause", paused))

    def seek(self, seconds):
        self.log.append(("seek", seconds))

    def stop(self):
        self.log.append(("stop",))

    def set_volume(self, v):
        self.props["volume"] = v
        self.log.append(("volume", v))

    def set_mute(self, m):
        self.log.append(("mute", m))

    def show_text(self, text, ms=4000):
        self.log.append(("text", text))

    def position(self):
        return self.pos


def item(query, kind="Video"):
    return {"Id": "x", "Name": "Clip", "MediaType": kind, "MediaSources": [{"Id": "src"}]}


class QuickConnectTest(unittest.TestCase):
    def test_sign_in_renews_expired_code(self):
        expired = urllib.error.HTTPError("u", 404, "gone", {}, None)
        api = FakeApi({
            ("GET", "/QuickConnect/Enabled"): True,
            ("POST", "/QuickConnect/Initiate"): [{"Secret": "s1", "Code": "111111"},
                                                {"Secret": "s2", "Code": "222222"}],
            ("GET", "/QuickConnect/Connect"): [{"Authenticated": False}, expired, {"Authenticated": True}],
            ("POST", "/Users/AuthenticateWithQuickConnect"):
                {"AccessToken": "tok", "User": {"Id": "u1", "Name": "sam"}, "ServerId": "sv"},
        })
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cred = jellyfin.quick_connect(api, sleep=lambda _s: None)
        self.assertEqual(cred, {"server": "http://srv", "token": "tok", "user_id": "u1",
                                "user": "sam", "server_id": "sv"})
        codes = [e["code"] for e in events(out.getvalue()) if e["kind"] == "code"]
        self.assertEqual(codes, ["111111", "222222"])
        self.assertEqual(api.calls[-1][3], {"Secret": "s2"})

    def test_quick_connect_off(self):
        with self.assertRaises(jellyfin.AuthError):
            jellyfin.quick_connect(FakeApi({("GET", "/QuickConnect/Enabled"): False}))


class TargetTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi({("GET", "/Items/i1"): item, ("GET", "/Items/i2"): lambda q: item(q, "Audio")})
        self.player = FakePlayer()
        self.target = jellyfin.Target(self.api, {"user_id": "u1"}, self.player, queue.Queue())
        self.out = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.out)
        self.redirect.__enter__()

    def tearDown(self):
        self.redirect.__exit__(None, None, None)

    def paths(self):
        return [c[1] for c in self.api.calls if c[0] == "POST"]

    def test_play_pause_seek_stop(self):
        t = self.target
        t.handle({"MessageType": "ForceKeepAlive", "Data": 60})
        self.assertEqual(t.keepalive, 30)
        t.handle({"MessageType": "Play", "Data": {"ItemIds": ["i1", "i2"], "StartPositionTicks": 50_000_000,
                                                   "PlayCommand": "PlayNow"}})
        self.assertEqual(self.player.log[0], ("load", "http://srv/Videos/x/stream?static=true&mediaSourceId=src",
                                              5.0, "Clip"))
        self.assertEqual(self.api.calls[0][2], {"userId": "u1"})
        self.assertEqual(self.paths(), ["/Sessions/Playing"])
        t.handle({"MessageType": "Playstate", "Data": {"Command": "Pause"}})
        t.handle({"MessageType": "Playstate", "Data": {"Command": "Seek", "SeekPositionTicks": 300_000_000}})
        self.assertIn(("pause", True), self.player.log)
        self.assertIn(("seek", 30.0), self.player.log)
        t.on_player("property", "pause", True)
        self.assertEqual(self.api.calls[-1][3]["EventName"], "pause")
        self.assertTrue(self.api.calls[-1][3]["IsPaused"])
        t.handle({"MessageType": "Playstate", "Data": {"Command": "Stop"}})
        self.assertEqual(self.paths()[-1], "/Sessions/Playing/Stopped")
        self.assertIn(("stop",), self.player.log)
        t.on_player("end-file", "stop", None)  # the stop we asked for: no next item
        self.assertIsNone(t.item)
        kinds = [e["kind"] for e in events(self.out.getvalue())]
        self.assertEqual(kinds, ["session", "idle"])

    def test_queue_advances_on_eof(self):
        t = self.target
        t.handle({"MessageType": "Play", "Data": {"ItemIds": ["i1"]}})
        t.handle({"MessageType": "Play", "Data": {"ItemIds": ["i2"], "PlayCommand": "PlayNext"}})
        self.assertEqual(t.playlist, ["i1", "i2"])
        t.on_player("end-file", "eof", None)
        self.assertTrue(self.player.log[-2][1].startswith("http://srv/Audio/x/stream"))
        self.assertEqual(t.index, 1)
        t.on_player("end-file", "eof", None)
        self.assertIsNone(t.item)
        self.assertEqual(self.paths().count("/Sessions/Playing/Stopped"), 2)

    def test_general_commands(self):
        t = self.target
        t.handle({"MessageType": "GeneralCommand", "Data": {"Name": "SetVolume", "Arguments": {"Volume": "40"}}})
        t.handle({"MessageType": "GeneralCommand", "Data": {"Name": "VolumeUp"}})
        t.handle({"MessageType": "GeneralCommand", "Data": {"Name": "Mute"}})
        t.handle({"MessageType": "GeneralCommand",
                  "Data": {"Name": "DisplayMessage", "Arguments": {"Header": "Hi", "Text": "there"}}})
        self.assertEqual(self.player.log, [("volume", 40), ("volume", 45), ("mute", True), ("text", "Hi - there")])

    def test_media_source_choice(self):
        self.api.replies[("GET", "/Items/i1")] = lambda q: dict(item(q), MediaSources=[{"Id": "a"}, {"Id": "b"}])
        self.target.handle({"MessageType": "Play", "Data": {"ItemIds": ["i1"], "MediaSourceId": "b"}})
        self.assertTrue(self.player.log[0][1].endswith("mediaSourceId=b"))


class MpvTest(unittest.TestCase):
    def test_argv(self):
        argv = mpv.argv("/s/mpv.sock", True, ["--ao=null"])
        self.assertIn("--input-ipc-server=/s/mpv.sock", argv)
        self.assertIn("--idle=yes", argv)
        self.assertIn("--fullscreen", argv)
        self.assertEqual(argv[-1], "--ao=null")
        self.assertNotIn("--fullscreen", mpv.argv("/s", False))

    def test_dispatch(self):
        p = mpv.Player("/nonexistent")
        q = queue.Queue()
        p._replies[7] = q
        p.dispatch(b'{"request_id":7,"error":"success","data":3}')
        self.assertEqual(q.get_nowait()["data"], 3)
        p.dispatch(b'{"event":"property-change","id":1,"name":"pause","data":true}')
        p.dispatch(b'{"event":"end-file","reason":"eof"}')
        p.dispatch(b"garbage")
        self.assertTrue(p.props["pause"])
        self.assertEqual(p.events.get_nowait()[:3], ("property", "pause", True))
        self.assertEqual(p.events.get_nowait()[:2], ("end-file", "eof"))

    def test_load_quotes_title(self):
        p = mpv.Player("/nonexistent")
        sent = []
        p.command = lambda *a, **k: sent.append(a)
        p.load("http://h/v", 12.5, "A, B")
        self.assertEqual(sent, [("loadfile", "http://h/v", "replace", -1, "start=12.500,force-media-title=%4%A, B")])


if __name__ == "__main__":
    unittest.main()
