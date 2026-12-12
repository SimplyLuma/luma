# SPDX-License-Identifier: Apache-2.0
"""Husky GNSS daemon: transport framing, fix-to-NMEA and the GeoClue wiring."""
from dataclasses import replace
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
GNSS = ROOT / "scripts/mobile/husky/initramfs/gnss"
sys.path.insert(0, str(GNSS))
import transport  # noqa: E402
from meif import OnChipFix, Packet, PacketStream  # noqa: E402

loader = importlib.machinery.SourceFileLoader("luma_husky_gnssd", str(GNSS / "luma-husky-gnssd"))
spec = importlib.util.spec_from_loader(loader.name, loader)
gnssd = importlib.util.module_from_spec(spec)
loader.exec_module(gnssd)


def fix(**changes):
    base = OnChipFix(0, 0, 0, 0x77, 0, 1797047667250, 12, 4, 10, (-33.5, 151.25, 42))
    return replace(base, **changes)


class TransportTest(unittest.TestCase):
    def test_crc_and_sync_vector(self):
        self.assertEqual(transport.crc8(b"123456789"), 0xC3)
        self.assertEqual(transport.frame(0, 0x300, b"\0\0", b"\0\1"),
                         bytes.fromhex("b000 0002800300000001b1 b001"))

    def test_escape_round_trip(self):
        a, c = os.pipe()
        try:
            encoded = transport.frame(0xB0, 0, payload=bytes((0x11, 0x13, 0xB0)))
            os.write(c, encoded)
            self.assertEqual(transport.Reader(a).packet(time.monotonic() + 1),
                             (0xB0, {}, bytes((0x11, 0x13, 0xB0))))
        finally:
            os.close(a)
            os.close(c)

    def test_rpc_lengths_round_trip(self):
        long = transport.rpc(0x1E, bytes(300))
        self.assertEqual(transport.split_rpcs(transport.rpc(5, b"ab") + long),
                         [(5, b"ab"), (0x1E, bytes(300))])


class StreamTest(unittest.TestCase):
    def test_meif_packet_with_escape(self):
        body = bytearray(b"\x15\x00\x08\x00\x00\x00\xc0\x01\x00\x00")
        body[4:6] = ((sum(body[:4]) + sum(body[6:-2])) & 0xFFFF).to_bytes(2, "little")
        wire = b"\xc0\xc1" + bytes(body).replace(b"\xc0", b"\xc0\xc0") + b"\xc0\xc4"
        packets = list(PacketStream().feed(0, wire))
        self.assertEqual([p.body for p in packets], [bytes(body)])
        self.assertEqual(Packet(0, bytes(body)).command, 0x15)


class NmeaTest(unittest.TestCase):
    def test_checksum(self):
        self.assertEqual(gnssd.nmea("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"),
                         "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n")

    def test_sentences(self):
        gga, rmc = gnssd.sentences(fix())
        self.assertTrue(gga.startswith("$GPGGA,035427.25,3330.00000,S,15115.00000,E,1,12,10.0,42.0,M,"))
        self.assertTrue(rmc.startswith("$GPRMC,035427.25,A,3330.00000,S,15115.00000,E,,,121226,"))

    def test_accuracy_is_never_overstated(self):
        self.assertIn(",1,12,2.0,", gnssd.sentences(fix(horizontal_accuracy_m=1))[0])
        self.assertIn(",1,12,20.0,", gnssd.sentences(fix(horizontal_accuracy_m=51))[0])
        self.assertIn(",1,12,50.0,", gnssd.sentences(fix(horizontal_accuracy_m=400))[0])

    def test_nothing_without_position_or_time(self):
        self.assertEqual(gnssd.sentences(fix(flags=0x74, position=None)), [])
        self.assertEqual(gnssd.sentences(fix(utc_ms=None)), [])


class DaemonTest(unittest.TestCase):
    def test_setup_gaps_are_capped(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as setup:
            setup.write("10.0 1 aa 0 0\n10.5 0 bb 0 1\n14.5 1 cc 872 2\n")
            setup.flush()
            steps = gnssd.read_setup(setup.name)
        self.assertEqual([round(s[0], 3) for s in steps], [0.0, 0.5, 1.5])
        self.assertEqual(steps[2][1:], (True, b"\xcc", (872, 2)))

    def test_receiver_wanted_only_while_a_reader_is_connected(self):
        import pwd
        path = os.path.join(tempfile.mkdtemp(), "nmea.sock")
        server = gnssd.Server(path, pwd.getpwuid(os.getuid()).pw_name)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertFalse(server.wanted.is_set())
        reader = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        reader.connect(path)
        self.assertTrue(server.wanted.wait(2))
        server.send(["$X*00\r\n"])
        self.assertEqual(reader.recv(64), b"$X*00\r\n")
        reader.close()
        deadline = time.monotonic() + 3
        while server.wanted.is_set() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(server.wanted.is_set())

    def test_boot_wiring(self):
        init = (ROOT / "scripts/mobile/husky/initramfs/init").read_text()
        build = (ROOT / "scripts/mobile/husky/build-boot.sh").read_text()
        self.assertIn("for f in luma-husky-gnssd transport.py meif.py geoclue-husky-gnss.conf; do", build)
        self.assertIn("ConditionPathExists=!/var/lib/luma-husky/gnss-off", init)
        self.assertIn("/sysroot/etc/geoclue/conf.d/90-luma-husky-gnss.conf", init)
        self.assertIn("ln -sf ../luma-husky-gnss.service", init)
        conf = (GNSS / "geoclue-husky-gnss.conf").read_text()
        self.assertIn("nmea-socket=/run/luma-gnss/nmea.sock", conf)
        self.assertIn('default="/run/luma-gnss/nmea.sock"', (GNSS / "luma-husky-gnssd").read_text())
        for name in ("transport.py", "meif.py", "luma-husky-gnssd"):
            text = (GNSS / name).read_text()
            self.assertNotIn("LOCAL", text)
            self.assertNotIn("allow_tx", text)


if __name__ == "__main__":
    unittest.main()
