# SPDX-License-Identifier: MPL-2.0
"""Google Cast backend: mDNS records to endpoints (no network, no bus)."""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
# The backend is built on the shared helper (luma-cast-backend-common). In the source tree it lives in
# backends/common; in the RPM %check it is installed by BuildRequires.
_COMMON = os.path.join(HERE, "..", "..", "src", "luma-cast", "backends", "common")
if os.path.isdir(_COMMON):
    sys.path.insert(0, _COMMON)
    os.environ.setdefault("LUMA_CAST_BACKEND_XML", os.path.join(HERE, "..", "..", "src", "luma-cast", "data", "dbus",
                                                                "org.projectluma.Cast1.Backend.xml"))
CANDIDATES = [os.path.join(HERE, "..", "..", "src", "luma-cast", "backends", "googlecast", "luma_cast_googlecast.py"),
              os.path.join(HERE, "..", "backends", "googlecast", "luma_cast_googlecast.py"),
              os.path.join(HERE, "..", "luma_cast_googlecast.py")]  # luma-cast-googlecast RPM %check layout
PATH = next((p for p in CANDIDATES if os.path.exists(p)), CANDIDATES[0])
spec = importlib.util.spec_from_file_location("luma_cast_googlecast", PATH)
googlecast = importlib.util.module_from_spec(spec)
sys.modules["luma_cast_googlecast"] = googlecast
spec.loader.exec_module(googlecast)

# Shapes of real TXT records seen passively on the office network (names changed).
CHROMECAST = {"id": "0DA81174D5DA5E0D39EE218780AB0E5A", "fn": "Buzz Room TV", "md": "Chromecast",
              "ca": "465413", "st": "0", "ve": "05", "rs": ""}
VIZIO = {"id": "b19b7e88c627f6ca8076c95c4d749015", "fn": "MUA", "md": "D32f-G1", "ca": "198661"}
GROUP = {"id": "aa" * 16, "fn": "Office speakers", "md": "Google Cast Group", "ca": "4133"}
SPEAKER = {"id": "bb" * 16, "fn": "Kitchen speaker", "md": "Google Home", "ca": "199172"}
HUB = {"id": "cc" * 16, "fn": "Front desk", "md": "Google Nest Hub", "ca": "465413"}


class EndpointTests(unittest.TestCase):
    def test_chromecast(self):
        endpoint_id, info = googlecast.endpoint_from_txt(CHROMECAST, ["192.168.11.113", "fe80::1"], "cc.local", 8009)
        self.assertEqual(endpoint_id, "0da81174d5da5e0d39ee218780ab0e5a")
        self.assertEqual(info["protocol"], "googlecast")
        self.assertEqual(info["name"], "Buzz Room TV")
        self.assertEqual(info["kind"], "tv")
        self.assertEqual(info["manufacturer"], "Google")
        self.assertEqual(info["sources"], ["screen", "extend", "display", "app"])
        self.assertEqual(info["latency-class"], "realtime")
        self.assertTrue(info["audio"])
        self.assertIn("192.168.11.113", info["addresses"])

    def test_tv_with_builtin_cast_has_no_invented_manufacturer(self):
        _, info = googlecast.endpoint_from_txt(VIZIO, ["192.168.10.239"], "", 8009)
        self.assertEqual(info["kind"], "tv")
        self.assertEqual(info["manufacturer"], "")
        self.assertEqual(info["model"], "D32f-G1")

    def test_groups_and_audio_only_speakers_are_skipped(self):
        self.assertIsNone(googlecast.endpoint_from_txt(GROUP, ["10.0.0.2"], "", 8009))
        self.assertIsNone(googlecast.endpoint_from_txt(SPEAKER, ["10.0.0.3"], "", 8009))

    def test_smart_display(self):
        _, info = googlecast.endpoint_from_txt(HUB, ["10.0.0.4"], "", 8009)
        self.assertEqual(info["kind"], "speaker-display")

    def test_records_without_id_or_name_are_skipped(self):
        self.assertIsNone(googlecast.endpoint_from_txt({"fn": "x", "ca": "5"}, ["10.0.0.5"], "", 8009))
        self.assertIsNone(googlecast.endpoint_from_txt({"id": "dd" * 16, "ca": "5"}, ["10.0.0.5"], "", 8009))
        self.assertIsNone(googlecast.endpoint_from_txt({"id": "dd" * 16, "fn": "x", "ca": "zz"}, ["10.0.0.5"], "", 8009))


class ControlChannelTests(unittest.TestCase):
    """The stream command carries the frame socket to the sender with SCM_RIGHTS."""

    def test_stream_command_passes_a_working_descriptor(self):
        import array
        import json
        import socket as socketlib

        ours, theirs = socketlib.socketpair(socketlib.AF_UNIX, socketlib.SOCK_STREAM)
        frame_core, frame_backend = socketlib.socketpair(socketlib.AF_UNIX, socketlib.SOCK_STREAM)
        session = googlecast.Session.__new__(googlecast.Session)
        session.control = ours
        session.number = 1
        try:
            self.assertTrue(session.send({"cmd": "stream", "codec": "h264"}, [frame_backend.fileno()]))
            message, fds, _flags, _addr = socketlib.recv_fds(theirs, 65536, 4)
            self.assertEqual(json.loads(message.decode().strip()), {"cmd": "stream", "codec": "h264"})
            self.assertEqual(len(fds), 1)
            received = socketlib.socket(fileno=fds[0])
            frame_core.sendall(b"LCF1")
            self.assertEqual(received.recv(4), b"LCF1")
            received.close()
            self.assertTrue(session.send({"cmd": "stop"}))
            self.assertEqual(json.loads(theirs.recv(1024).decode().strip()), {"cmd": "stop"})
        finally:
            for sock in (ours, theirs, frame_core, frame_backend):
                sock.close()
        del array


if __name__ == "__main__":
    unittest.main()
