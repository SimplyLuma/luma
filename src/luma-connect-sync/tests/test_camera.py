# SPDX-License-Identifier: Apache-2.0
"""Continuity Camera (ADR-061): the camera zone, the media framing and the pipeline choice."""
import io
import json
import os
import socket
import ssl
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from test_sync import Base

from luma_connect_sync import camera, camera_media
from luma_connect_sync.crypto import CryptoError

FRONT = [{"id": "libcamera_input.front", "name": "Built-in Front Camera", "facing": "front"}]


class Zone(Base):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = tempfile.TemporaryDirectory()
        patcher = unittest.mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.runtime.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.runtime.cleanup)
        self.dell, self.surface, self.tv = (self.device(n) for n in ("Dell", "Surface", "Living room"))
        pending = self.dell.account.begin_setup()
        self.dell.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(self.dell, self.surface)
        self.joined(self.dell, self.tv)
        classes = {self.dell.hub.device: "computer", self.surface.hub.device: "handheld", self.tv.hub.device: "tv"}
        for d in (self.dell, self.surface, self.tv):
            d.account.refresh()
            d.account.device_class = classes[d.hub.device]
            d.cameras = camera.Cameras(
                d.engine, d.account, d.local, d.hub.device,
                lambda d=d: [{**row, "class": classes.get(row["device"], "computer")} for row in d.account.state()["devices"]],
                d.keystore, cameras=lambda: FRONT, addresses=lambda: ["192.0.2.10"])

    def test_handheld_offers_to_computers_not_tvs(self) -> None:
        self.assertEqual(self.surface.cameras.publish_offer(), "published")
        self.assertEqual(self.surface.cameras.publish_offer(), "current", "an unchanged offer is not written again")
        listed = self.dell.cameras.list()
        self.assertEqual([o["device"] for o in listed], [self.surface.hub.device])
        self.assertEqual(listed[0]["cameras"][0]["facing"], "front")
        self.assertEqual(listed[0]["state"], "idle")
        self.assertTrue(listed[0]["node"].startswith(camera_media.NODE_PREFIX))
        self.assertEqual(self.tv.cameras.list(), [], "a TV is never a reader")
        self.assertEqual(self.dell.cameras.publish_offer(), "off", "a computer offers only when turned on")

    def test_hub_sees_no_certificate_or_address(self) -> None:
        self.need_fake()
        self.surface.cameras.publish_offer()
        stored = json.dumps(self.fake.__dict__, default=str)
        self.assertNotIn("192.0.2.10", stored)
        self.assertNotIn("Built-in Front Camera", stored)

    def _record(self, d, payload, **kw):
        members = {k: v for k, v in d.account.members().items() if k != d.hub.device}
        from luma_connect_sync.crypto import unb64
        readers = {k: unb64(v["box"]) for k, v in members.items()}
        return camera.seal(payload, kind=kw.get("kind", "offer"), name=kw.get("name", camera.offer_name(d.hub.device)),
                           account=d.account.account, writer=d.hub.device, to=kw.get("to"), readers=readers,
                           sign=d.account.keys().sign, ttl=kw.get("ttl", 600), now=kw.get("now"))

    def _open(self, d, record, name, **kw):
        return camera.unseal(record, name, account=d.account.account, reader=d.hub.device, private=d.account.keys().box,
                             members=d.account.members(), **kw)

    def test_seal_unseal_and_tampering(self) -> None:
        name = camera.offer_name(self.surface.hub.device)
        record = self._record(self.surface, {"device": self.surface.hub.device, "cameras": FRONT})
        self.assertEqual(self._open(self.dell, record, name)["cameras"], FRONT)
        with self.assertRaises(CryptoError):
            self._open(self.dell, record, camera.offer_name(self.dell.hub.device))    # moved under another name
        forged = dict(record, expires=record["expires"] + 86400)
        with self.assertRaises(CryptoError):
            self._open(self.dell, forged, name)                                     # signature covers the lifetime
        with self.assertRaises(CryptoError):
            self._open(self.surface, record, name)                                  # the writer did not seal it to itself

    def test_non_member_rejected(self) -> None:
        stranger = self.device("Stranger")
        stranger.account.keys()
        members = self.dell.account.members()
        self.assertNotIn(stranger.hub.device, members)
        from luma_connect_sync.crypto import unb64
        record = camera.seal({"device": stranger.hub.device}, kind="offer", name=camera.offer_name(stranger.hub.device),
                             account=self.dell.account.account, writer=stranger.hub.device, to=None,
                             readers={self.dell.hub.device: unb64(members[self.dell.hub.device]["box"])},
                             sign=stranger.account.keys().sign, ttl=600)
        with self.assertRaisesRegex(CryptoError, "not a member"):
            self._open(self.dell, record, camera.offer_name(stranger.hub.device))
        # A member's name with a stranger's signature fails too.
        impostor = dict(record, device=self.surface.hub.device)
        with self.assertRaises(CryptoError):
            self._open(self.dell, impostor, camera.offer_name(self.surface.hub.device))

    def test_expiry(self) -> None:
        name = camera.offer_name(self.surface.hub.device)
        old = self._record(self.surface, {"device": self.surface.hub.device}, ttl=60, now=int(time.time()) - 120)
        with self.assertRaisesRegex(CryptoError, "expired"):
            self._open(self.dell, old, name)
        self.assertEqual(self._open(self.dell, old, name, running=True)["device"], self.surface.hub.device,
                         "a stream already running outlives the answer window")

    def test_ask_starts_a_sender_and_delete_stops_it(self) -> None:
        self.surface.cameras.publish_offer()
        started = []

        class Process:
            def __init__(self, argv, **_kw):
                self.argv, self.code = argv, None
                self.stdout = io.StringIO(json.dumps({"port": 40123, "decoder": "openh264dec"}) + "\n")
                started.append(self)

            def poll(self):
                return self.code

            def wait(self, timeout=None):
                while self.code is None:
                    time.sleep(0.01)
                return self.code

            def send_signal(self, _sig):
                self.code = 0

            def kill(self):
                self.code = -9

        with unittest.mock.patch.object(camera.subprocess, "Popen", Process), \
                unittest.mock.patch.object(camera.select, "select", lambda r, *_: (r, [], [])):
            asked = self.dell.cameras.use(self.surface.hub.device)
            self.assertEqual(asked["state"], "waiting")
            receive = started[0].argv
            self.assertIn("receive", receive)
            self.assertIn(f"--session={asked['session']}", receive, "a session that starts with - is not an option")
            self.assertNotIn(self.tv.hub.device, json.dumps(self.dell.engine.get(camera.ZONE, camera.ask_name(
                self.dell.hub.device, self.surface.hub.device))[1]["keys"]))
            self.tv.cameras.cycle()
            self.assertEqual(self.tv.cameras.senders, {}, "an ask for another device is not answered")
            self.surface.cameras.cycle()
            self.assertEqual(len(self.surface.cameras.senders), 1)
            send = started[1].argv
            self.assertIn("--port=40123", send)
            self.assertIn(f"--target={FRONT[0]['id']}", send)
            self.assertIn(f"--session={asked['session']}", send)
            self.surface.cameras.cycle()
            self.assertEqual(len(started), 2, "one ask, one stream")
            self.assertEqual(self.dell.cameras.stop(self.surface.hub.device), 1)
            self.surface.cameras.cycle()
            self.assertIsNotNone(started[1].code, "the stream stops when the computer withdraws the ask")
            self.assertEqual(self.surface.cameras.senders, {})

    def test_turning_the_offer_off_withdraws_it(self) -> None:
        self.surface.cameras.publish_offer()
        self.surface.cameras.set_offering(False)
        self.assertEqual(self.surface.cameras.publish_offer(), "withdrawn")
        self.assertEqual(self.dell.cameras.list(), [])


class Framing(unittest.TestCase):
    def stream(self, data: bytes):
        a, b = socket.socketpair()
        a.sendall(data)
        a.close()
        return b

    def test_round_trip(self) -> None:
        header = {"session": "s1", "kind": "camera", "codec": "h264", "width": 1280, "height": 720, "fps": 30,
                  "rotation": 0, "audio": None}
        data = camera_media.encode_frame(header) + camera_media.encode_packet(camera_media.VIDEO_KEY_FRAME, 1234, b"\0\0\0\1abc") \
            + camera_media.encode_packet(camera_media.END_OF_STREAM, 0, b"")
        s = self.stream(data)
        self.assertEqual(camera_media.validate_header(camera_media.read_header(s), "s1"), header)
        self.assertEqual(camera_media.read_packet(s), (camera_media.VIDEO_KEY_FRAME, 1234, b"\0\0\0\1abc"))
        self.assertIsNone(camera_media.read_packet(s))

    def test_rejections(self) -> None:
        header = {"session": "s1", "kind": "camera", "codec": "h264", "width": 1280, "height": 720, "fps": 30,
                  "rotation": 0, "audio": None}
        for bad, code in (({**header, "session": "s2"}, "wrong-session"), ({**header, "codec": "vp8"}, "invalid-header"),
                          ({**header, "extra": 1}, "invalid-header"), ({**header, "audio": "opus"}, "invalid-header")):
            with self.assertRaises(camera_media.StreamError) as caught:
                camera_media.validate_header(bad, "s1")
            self.assertEqual(caught.exception.code, code)
        for data, code in ((camera_media.PACKET.pack(0x42, 0, 1) + b"x", "unknown-packet"),
                           (camera_media.PACKET.pack(camera_media.VIDEO_FRAME, 0, camera_media.MAX_PACKET + 1), "oversized-packet"),
                           (camera_media.PACKET.pack(camera_media.VIDEO_FRAME, 0, 10) + b"abc", "truncated"),
                           (camera_media.PACKET.pack(camera_media.AUDIO_FRAME, 0, 1) + b"x", "unexpected-audio")):
            with self.assertRaises(camera_media.StreamError) as caught:
                camera_media.read_packet(self.stream(data))
            self.assertEqual(caught.exception.code, code)


class Plans(unittest.TestCase):
    def test_hardware_encoder_first_then_software(self) -> None:
        everything = lambda f: True
        encoder, steps = camera_media.sender_plan("cam", everything)
        self.assertEqual(encoder, "v4l2h264enc")
        controls = dict(steps)["v4l2h264enc"]["extra-controls"]
        self.assertIn("video_b_frames=0", controls)
        self.assertIn(f"video_gop_size={camera_media.GOP}", controls)
        self.assertEqual(dict(steps)["h264parse"]["config-interval"], -1, "SPS/PPS in-band before every IDR")
        self.assertIn("width=1280,height=720,framerate=30/1", json.dumps(steps))
        encoder, steps = camera_media.sender_plan("cam", lambda f: f != "v4l2h264enc")
        self.assertEqual(encoder, "openh264enc")
        encoder, steps = camera_media.sender_plan("cam", lambda f: f not in ("v4l2h264enc", "openh264enc"))
        self.assertEqual((encoder, dict(steps)["x264enc"]["bframes"]), ("x264enc", 0))
        with self.assertRaises(camera_media.Unavailable):
            camera_media.sender_plan("cam", lambda f: not f.endswith("enc"))

    def test_receiver_is_a_pipewire_camera(self) -> None:
        decoder, steps = camera_media.receiver_plan("Robin's\x07 Surface", "ab" * 32, lambda f: f != "vah264dec")
        self.assertEqual(decoder, "openh264dec")
        props = dict(steps)["pipewiresink"]["stream-properties"]
        self.assertEqual((props["media.class"], props["media.role"]), ("Video/Source", "Camera"))
        self.assertEqual(props["node.description"], "Robin's Surface Camera")
        self.assertNotIn("ab" * 8, props["node.name"], "the node name does not show the pin")
        with self.assertRaisesRegex(camera_media.Unavailable, "camera-sink"):
            camera_media.receiver_plan("x", "y", lambda f: f != "pipewiresink")
        with self.assertRaisesRegex(camera_media.Unavailable, "decoder"):
            camera_media.receiver_plan("x", "y", lambda f: f not in camera_media.DECODERS)

    def test_local_cameras_and_addresses(self) -> None:
        dump = [{"info": {"props": {"media.class": "Video/Source", "media.role": "Camera", "node.name": "back",
                                    "node.description": "Built-in Back Camera", "api.libcamera.location": "back"}}},
                {"info": {"props": {"media.class": "Video/Source", "media.role": "Camera", "node.name": "front",
                                    "node.description": "Built-in Front Camera", "api.libcamera.location": "front"}}},
                {"info": {"props": {"media.class": "Video/Source", "media.role": "Camera",
                                    "node.name": camera_media.NODE_PREFIX + "abc"}}},
                {"info": {"props": {"media.class": "Audio/Source", "node.name": "mic"}}}]
        self.assertEqual([c["id"] for c in camera.local_cameras(dump)], ["front", "back"])
        rows = [{"ifname": "lo", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "127.0.0.1", "scope": "host"}]},
                {"ifname": "waydroid0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "192.168.240.1", "scope": "global"}]},
                {"ifname": "wlan0", "flags": ["UP"], "addr_info": [{"family": "inet6", "local": "2001:db8::1", "scope": "global"},
                                                                  {"family": "inet", "local": "192.168.10.68", "scope": "global"}]}]
        self.assertEqual(camera.local_addresses(rows), ["192.168.10.68", "2001:db8::1"])
        # A phone on Wi-Fi with USB networking and cellular data up (seen on the Fairphone 6): only Wi-Fi is offered.
        phone = [{"ifname": "usb0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "172.16.42.1", "prefixlen": 16, "scope": "global"}]},
                 {"ifname": "qmapmux0.0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "192.0.0.2", "prefixlen": 27, "scope": "global"},
                                                                       {"family": "inet6", "local": "2607:fb91::1", "prefixlen": 64, "scope": "global"}]},
                 {"ifname": "rmnet_data0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "10.20.30.40", "prefixlen": 30, "scope": "global"}]},
                 {"ifname": "br0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "100.80.1.2", "prefixlen": 10, "scope": "global"},
                                                                {"family": "inet", "local": "10.0.0.5", "prefixlen": 24, "scope": "global"}]},
                 {"ifname": "wlan0", "flags": ["UP"], "addr_info": [{"family": "inet6", "local": "2001:db8:1::5", "prefixlen": 64, "scope": "global"},
                                                                  {"family": "inet", "local": "192.168.1.166", "prefixlen": 24, "scope": "global"}]}]
        self.assertEqual(camera.local_addresses(phone), ["192.168.1.166", "10.0.0.5", "2001:db8:1::5"])
        networks = camera.local_networks(phone)
        self.assertTrue(camera.on_my_networks(["172.16.42.2", "192.168.1.71"], networks))
        self.assertTrue(camera.on_my_networks(["2001:db8:1::9"], networks))
        self.assertFalse(camera.on_my_networks(["172.16.42.2", "192.168.2.71", "bogus"], networks))


class PinnedTls(unittest.TestCase):
    def test_only_the_pinned_peer_connects(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            files = {}
            for who in ("computer", "handheld", "stranger"):
                cert, key = camera_media.make_certificate(1)
                Path(root, who + ".pem").write_bytes(cert)
                Path(root, who + ".key").write_bytes(key)
                files[who] = (str(Path(root, who + ".pem")), str(Path(root, who + ".key")), camera_media.der_of(cert))
            server = camera_media.context(True, *files["computer"][:2], files["handheld"][2])
            listener = socket.create_server(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            outcome = []

            def accept_one():
                raw, _ = listener.accept()
                try:
                    stream = server.wrap_socket(raw, server_side=True)
                    camera_media.check_peer(stream, files["handheld"][2])
                    outcome.append(stream.version())
                    stream.close()
                except (ssl.SSLError, OSError, camera_media.StreamError) as error:
                    outcome.append(type(error).__name__)
                    raw.close()

            for client, expected in (("stranger", "SSLCertVerificationError"), ("handheld", "TLSv1.3")):
                thread = threading.Thread(target=accept_one)
                thread.start()
                tls = camera_media.context(False, *files[client][:2], files["computer"][2])
                try:
                    with tls.wrap_socket(socket.create_connection(("127.0.0.1", port))) as stream:
                        stream.recv(1)
                except (ssl.SSLError, OSError):
                    pass
                thread.join(5)
                self.assertEqual(outcome.pop(), expected)
            listener.close()


if __name__ == "__main__":
    unittest.main()
