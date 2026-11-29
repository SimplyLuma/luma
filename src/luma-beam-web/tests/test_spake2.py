# SPDX-License-Identifier: MPL-2.0
import unittest

from luma_beam_web import spake2
from tests.vectors import RFC9382


class Rfc9382Vectors(unittest.TestCase):
    def test_vectors(self):
        for v in RFC9382:
            w = int(v["w"], 16)
            a = spake2.Party("A", w, v["A"], v["B"], scalar=int(v["x"], 16))
            b = spake2.Party("B", w, v["A"], v["B"], scalar=int(v["y"], 16))
            self.assertEqual(a.message.hex(), v["pA"])
            self.assertEqual(b.message.hex(), v["pB"])
            ka, kb = a.finish(b.message), b.finish(a.message)
            for keys in (ka, kb):
                self.assertEqual(keys.ke.hex(), v["Ke"])
                self.assertEqual(keys.kc_a.hex(), v["KcA"])
                self.assertEqual(keys.kc_b.hex(), v["KcB"])
                self.assertEqual(keys.confirmation("A").hex(), v["cA"])
                self.assertEqual(keys.confirmation("B").hex(), v["cB"])


class Exchange(unittest.TestCase):
    def test_same_code_agrees(self):
        w = spake2.password_scalar("482 913")
        a = spake2.Party("A", w, b"a", b"b")
        b = spake2.Party("B", spake2.password_scalar("482913"), b"a", b"b")
        self.assertEqual(a.finish(b.message).ke, b.finish(a.message).ke)

    def test_wrong_code_disagrees(self):
        a = spake2.Party("A", spake2.password_scalar("111111"), b"a", b"b")
        b = spake2.Party("B", spake2.password_scalar("111112"), b"a", b"b")
        self.assertNotEqual(a.finish(b.message).confirmation("B"), b.finish(a.message).confirmation("B"))

    def test_rejects_off_curve_points(self):
        b = spake2.Party("B", 5, b"", b"")
        bad = bytearray(b.message)
        bad[-1] ^= 1
        with self.assertRaises(spake2.Spake2Error):
            b.finish(bytes(bad))
        with self.assertRaises(spake2.Spake2Error):
            b.finish(b"\x00" * 65)


if __name__ == "__main__":
    unittest.main()
