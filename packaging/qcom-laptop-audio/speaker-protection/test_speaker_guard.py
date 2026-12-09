# SPDX-License-Identifier: BSD-3-Clause
"""Tests for luma-speaker-guard and luma-speaker-cal with fake ALSA and
synthetic data only (no hardware, no vendor data)."""

import importlib.machinery
import importlib.util
import json
import math
import os
import struct
import subprocess
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
_loader = importlib.machinery.SourceFileLoader("guard", os.path.join(HERE, "luma-speaker-guard"))
_spec = importlib.util.spec_from_loader("guard", _loader)
guard = importlib.util.module_from_spec(_spec)
_loader.exec_module(guard)

ROW = {"board": "TEST-BOARD", "source": "x/TEST-BOARD.m4", "firmware": "qcom/x/TEST-BOARD-tplg.bin",
       "speakers": "validating", "amps": "4", "acdb_path": "a.acdb", "acdb_sha256": "ab" * 32,
       "sp_subgraph": "0xb0000001", "sp_map": "0x411a:0x070010e2:0x6052,0x4121:0x070010e3:0x61b2",
       "sp_tags": "", "vi_rate": "48000"}
RATE, CH = 48000, 8


def vi_frames(seconds=0.1, amp=0x00100000, stuck=None, pinned=None):
    n = int(RATE * seconds)
    out = []
    for i in range(n):
        for ch in range(CH):
            if ch == stuck:
                out.append(0x80008000 - (1 << 32))
            elif ch == pinned:
                out.append(0x7FFFFFFF if i % 2 else -0x7FFFFFFF)
            else:
                out.append(int(amp * math.sin(2 * math.pi * 40 * i / RATE + ch)))
    return struct.pack(f"<{len(out)}i", *out)


class FakeTap:
    def __init__(self):
        self.alive, self.queue = True, b""

    def feed(self, data):
        self.queue += data

    def poll(self):
        return None if self.alive else 1

    def terminate(self):
        self.alive = False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class FakeAlsa:
    def __init__(self):
        self.values = {"WSA WSA_RX0 Digital Volume": "84", "WSA WSA_RX1 Digital Volume": "84",
                       "WSA2 WSA_RX0 Digital Volume": "84", "WSA2 WSA_RX1 Digital Volume": "84",
                       "WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1": "on",
                       "WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia3": "off",
                       "MultiMedia8 Mixer WSA_CODEC_DMA_TX_0": "off",
                       "SP VI 000061b2 R0T0": "", "SP VI 000061b2 Mode": "Normal",
                       "SP VI 000061b2 Calib Result": ""}
        for p in ("WSA", "WSA2"):
            for n in (1, 2):
                self.values[f"{p} WSA_AIF_VI Mixer WSA_SPKR_VI_{n}"] = "off"
        for a in ("WooferLeft", "TweeterLeft", "WooferRight", "TweeterRight"):
            self.values[f"{a} VISENSE Switch"] = "off"
        self.playing = ["MultiMedia1"]
        self.taps, self.bytes = [], {}

    def controls(self):
        return list(self.values)

    def get(self, name):
        return self.values[name]

    def set(self, name, value):
        self.values[name] = str(value)

    def set_bytes(self, name, data):
        self.bytes[name] = data

    def running_playback(self):
        return list(self.playing)

    def capture_device(self, fe):
        return 7

    def open_tap(self, device, channels, rate):
        assert (device, channels, rate) == (7, CH, RATE)
        self.taps.append(FakeTap())
        return self.taps[-1]

    def read_tap(self, tap):
        if not tap.alive:
            return None
        data, tap.queue = tap.queue, b""
        return data


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.alsa, self.clock = FakeAlsa(), Clock()
        self.g = guard.Guard(self.alsa, dict(ROW), {}, clock=self.clock, run_dir=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        with open(os.path.join(self.tmp.name, "state")) as f:
            return json.load(f)

    def test_analyze(self):
        self.assertEqual(guard.analyze(vi_frames(), CH), [])
        self.assertEqual(guard.analyze(b"", CH), ["no VI data"])
        self.assertIn("I2 stuck at 0x80008000", guard.analyze(vi_frames(stuck=3), CH))
        self.assertTrue(any("V3 at full scale" in f for f in guard.analyze(vi_frames(pinned=4), CH)))
        zeros = struct.pack(f"<{RATE // 10 * CH}i", *([0] * (RATE // 10 * CH)))
        self.assertEqual(len(guard.analyze(zeros, CH)), CH)

    def test_impedance_check_only_with_measured_scales(self):
        scales = {"v_volts_per_lsb": 1e-6, "i_amps_per_lsb": 1e-6, "ohm_min": 4, "ohm_max": 12,
                  "v_floor_volts": 0.01}
        self.assertTrue(guard.analyze(vi_frames(), CH, scales))  # V/I = 1 ohm: implausible
        quiet = vi_frames(amp=100)  # below the floor: not judged
        self.assertEqual(guard.analyze(quiet, CH, scales), [])

    def test_starts_tap_and_routes_vi_on_wsa_playback(self):
        self.g.step()
        self.assertEqual(len(self.alsa.taps), 1)
        self.assertEqual(self.alsa.values["MultiMedia8 Mixer WSA_CODEC_DMA_TX_0"], "1")
        self.assertEqual(self.alsa.values["WooferLeft VISENSE Switch"], "1")
        self.assertEqual(self.state()["state"], "watching")

    def test_no_tap_without_wsa_route(self):
        self.alsa.values["WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"] = "off"
        self.g.step()
        self.assertEqual(self.alsa.taps, [])
        self.alsa.playing = ["MultiMedia5"]
        self.alsa.values["WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"] = "on"
        self.g.step()
        self.assertEqual(self.alsa.taps, [])

    def test_good_vi_keeps_playing(self):
        self.g.step()
        for _ in range(5):
            self.alsa.taps[0].feed(vi_frames())
            self.clock.t += 0.1
            self.g.step()
        self.assertEqual(self.g.state, "watching")
        self.assertEqual(self.alsa.values["WSA WSA_RX0 Digital Volume"], "84")

    def test_no_vi_within_200ms_mutes(self):
        self.g.step()
        self.clock.t += 0.25
        self.g.step()
        self.assertEqual(self.g.state, "fault")
        for name in ("WSA WSA_RX0 Digital Volume", "WSA2 WSA_RX1 Digital Volume",
                     "WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"):
            self.assertEqual(self.alsa.values[name], "0")
        self.assertEqual(self.alsa.values["MultiMedia8 Mixer WSA_CODEC_DMA_TX_0"], "0")
        self.assertFalse(self.alsa.taps[0].alive)

    def test_fault_retry_once_then_hold_until_boot(self):
        self.g.step()
        self.alsa.taps[0].feed(vi_frames(stuck=1))
        self.g.step()
        self.assertEqual(self.g.state, "fault")
        self.clock.t += 4
        self.g.step()
        self.assertEqual(self.alsa.values["WSA WSA_RX0 Digital Volume"], "0")  # still waiting
        self.clock.t += 1.1
        self.g.step()  # retry: restore what was muted
        self.assertEqual(self.alsa.values["WSA WSA_RX0 Digital Volume"], "84")
        self.assertEqual(self.alsa.values["WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"], "on")
        self.g.step()  # playback still runs: tap again
        self.assertEqual(len(self.alsa.taps), 2)
        self.alsa.taps[1].feed(vi_frames(pinned=0))
        self.g.step()
        self.assertEqual(self.state()["state"], "held")
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "held")))
        # someone turns the route back on: forced off again, no new tap
        self.alsa.values["WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"] = "on"
        self.clock.t += 60
        self.g.step()
        self.assertEqual(self.alsa.values["WSA_CODEC_DMA_RX_0 Audio Mixer MultiMedia1"], "0")
        self.assertEqual(len(self.alsa.taps), 2)
        # a restarted guard keeps holding (run dir survives until reboot)
        g2 = guard.Guard(self.alsa, dict(ROW), {}, clock=self.clock, run_dir=self.tmp.name)
        self.assertEqual(g2.state, "held")

    def test_tap_death_is_a_fault(self):
        self.g.step()
        self.alsa.taps[0].alive = False
        self.g.step()
        self.assertEqual(self.g.state, "fault")

    def test_playback_end_closes_tap(self):
        self.g.step()
        self.alsa.taps[0].feed(vi_frames())
        self.alsa.playing = []
        self.clock.t += 0.3
        self.g.step()
        self.assertEqual(self.g.state, "inactive")
        self.assertFalse(self.alsa.taps[0].alive)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "last-playback")))

    def test_missing_controls_refused(self):
        del self.alsa.values["TweeterRight VISENSE Switch"]
        with self.assertRaises(guard.GuardError):
            guard.Guard(self.alsa, dict(ROW), {}, clock=self.clock, run_dir=self.tmp.name)
        self.alsa = FakeAlsa()
        del self.alsa.values["SP VI 000061b2 R0T0"]
        with self.assertRaises(guard.GuardError):
            guard.Guard(self.alsa, dict(ROW), {}, clock=self.clock, run_dir=self.tmp.name)


class CalibrationTest(unittest.TestCase):
    def test_r0t0_encoding(self):
        data = guard.encode_r0t0([(6.5, 25.0), (6.25, 24.5)])
        self.assertEqual(len(data), 36)
        self.assertEqual(struct.unpack_from("<Iihh", data), (2, int(6.5 * (1 << 24)), 25 * 64, 0))
        self.assertEqual(data[20:], b"\0" * 16)
        self.assertEqual(guard.encode_r0t0([]), b"\0" * 36)
        for bad in ([(0, 25)], [(64, 25)], [(6, -31)], [(6, 81)], [(6, 25)] * 5):
            with self.assertRaises(guard.GuardError):
                guard.encode_r0t0(bad)

    def test_calib_result(self):
        data = struct.pack("<II4i", 4, 3, *(int(x * (1 << 24)) for x in (6, 6.5, 7, 7.5)))
        self.assertEqual(guard.decode_calib_result(data, 4), (3, [6, 6.5, 7, 7.5]))
        with self.assertRaises(guard.GuardError):
            guard.decode_calib_result(data, 2)

    def test_stored_calibration_validation(self):
        with tempfile.TemporaryDirectory() as d:
            old = guard.LIB_DIR
            guard.LIB_DIR = d
            try:
                self.assertIsNone(guard.stored_calibration(ROW))
                guard.store_calibration(ROW, [6.5] * 4, [25.0] * 4, "k1", lib_dir=d)
                self.assertEqual(guard.stored_calibration(ROW, kernel="k1"), [(6.5, 25.0)] * 4)
                self.assertIsNone(guard.stored_calibration(ROW, kernel="k2"))
                self.assertIsNone(guard.stored_calibration(dict(ROW, acdb_sha256="cd" * 32)))
                self.assertIsNone(guard.stored_calibration(ROW, now=time.time() + 91 * 86400))
                self.assertIsNone(guard.stored_calibration(dict(ROW, amps="2")))
            finally:
                guard.LIB_DIR = old

    def test_apply_clears_without_valid_calibration(self):
        alsa = FakeAlsa()
        with tempfile.TemporaryDirectory() as d:
            g = guard.Guard(alsa, dict(ROW), {}, run_dir=d)
            g.apply_calibration(kernel="k")
        self.assertEqual(alsa.bytes["SP VI 000061b2 R0T0"], b"\0" * 36)
        self.assertFalse(g.calibrated)

    def test_calibration_refused_until_measured_and_proven(self):
        conf = {"calibration": {"seconds": None, "done_state": None, "r0_safe_ohm": None}}
        bad = guard.calibration_ready(ROW, conf, [25.0] * 4, 600)
        self.assertTrue(any("board state validating" in b for b in bad))
        self.assertTrue(any("not measured" in b for b in bad))
        ok = {"calibration": {"seconds": 10, "done_state": 3, "r0_safe_ohm": 5.0}}
        self.assertEqual(guard.calibration_ready(dict(ROW, speakers="on"), ok, [25.0, 26, 27, 25], 600), [])
        self.assertTrue(guard.calibration_ready(dict(ROW, speakers="on"), ok, [25.0, 30, 25, 25], 600))
        self.assertTrue(guard.calibration_ready(dict(ROW, speakers="on"), ok, [45.0] * 4, 600))
        self.assertTrue(guard.calibration_ready(dict(ROW, speakers="on"), ok, [25.0] * 3, 600))
        self.assertTrue(guard.calibration_ready(dict(ROW, speakers="on"), ok, [25.0] * 4, 100))

    def test_accept_calibration(self):
        conf = {"calibration": {"r0_safe_ohm": 5.0}}
        self.assertTrue(guard.accept_calibration(ROW, conf, [6.0] * 4, [6.1] * 4))
        self.assertFalse(guard.accept_calibration(ROW, conf, [6.0] * 4, [6.3] * 4))
        self.assertFalse(guard.accept_calibration(ROW, conf, [4.9] * 4, [4.9] * 4))
        self.assertFalse(guard.accept_calibration(ROW, conf, [6.6] * 4, [6.6] * 4))
        self.assertFalse(guard.accept_calibration(ROW, conf, [6.0] * 3, [6.0] * 3))


class CalServiceTest(unittest.TestCase):
    """luma-speaker-cal: no ACDB or a refused build leaves no calibration file."""

    def run_cal(self, store, boards, extract_rc):
        fake = os.path.join(store, "fake-extract")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nwhile [ $# -gt 0 ]; do [ \"$1\" = --out ] && out=$2; shift; done\n"
                    f"[ {extract_rc} = 0 ] && echo cal > \"$out\"\nexit {extract_rc}\n")
        os.chmod(fake, 0o755)
        env = dict(os.environ, LUMA_ACDB_EXTRACT=fake)
        return subprocess.run([os.path.join(HERE, "luma-speaker-cal"), boards, store], env=env,
                              capture_output=True, text=True)

    def test_cal_service(self):
        with tempfile.TemporaryDirectory() as store:
            boards = os.path.join(store, "boards.tsv")
            cols = [ROW[k] for k in guard.BOARD_COLUMNS]
            off = list(cols)
            off[0], off[1], off[2], off[4] = "x/OFF.m4", "qcom/x/OFF-tplg.bin", "off", "b.acdb"
            with open(boards, "w") as f:
                f.write("# comment\n" + "\t".join(cols) + "\n" + "\t".join(off) + "\n")
            cal = os.path.join(store, "qcom/x/TEST-BOARD-cal.bin")
            off_cal = os.path.join(store, "qcom/x/OFF-cal.bin")
            os.makedirs(os.path.dirname(cal))
            for p in (cal, off_cal, os.path.join(store, "b.acdb")):
                open(p, "w").close()
            r = self.run_cal(store, boards, 0)  # no ACDB for TEST-BOARD
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.exists(cal))
            self.assertFalse(os.path.exists(off_cal))
            open(os.path.join(store, "a.acdb"), "w").close()
            self.assertEqual(self.run_cal(store, boards, 0).returncode, 0)
            self.assertTrue(os.path.exists(cal))
            r = self.run_cal(store, boards, 1)  # extractor refuses: stale file removed
            self.assertEqual(r.returncode, 1)
            self.assertFalse(os.path.exists(cal))
            self.assertFalse(os.path.exists(off_cal))


if __name__ == "__main__":
    unittest.main()
