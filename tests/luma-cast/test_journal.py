# SPDX-License-Identifier: MPL-2.0
"""The Vitals journal line that says which video encoder a cast uses, and why."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "luma-cast"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

try:
    from luma_cast import journal
    HAVE_GST = True
except (ImportError, ValueError):
    HAVE_GST = False


@unittest.skipUnless(HAVE_GST, "GStreamer Python bindings not installed")
class EncoderChosenTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self._original = journal._send
        journal._send = lambda message, priority=6, **fields: self.sent.append((message, priority, fields))
        self.session = SimpleNamespace(token="abc123", device_name="Buzz Room TV",
                                       endpoint=SimpleNamespace(protocol="googlecast"),
                                       options={"source": "screen"})

    def tearDown(self):
        journal._send = self._original

    def test_hardware_choice(self):
        journal.encoder_chosen(self.session, {
            "receiver-codecs": ["h264", "vp8"], "hardware-allowed": True, "chosen": "vah264lpenc", "codec": "h264",
            "hardware": True, "reason": "hardware H264 encoder works and the receiver accepts it",
            "tried": [{"element": "vah264lpenc", "works": True, "reason": "trial encode succeeded"}]})
        message, priority, fields = self.sent[0]
        self.assertIn("Video encoder for Buzz Room TV: vah264lpenc (hardware)", message)
        self.assertEqual(priority, 6)
        self.assertEqual(fields["LUMA_CAST_ENCODER"], "vah264lpenc")
        self.assertEqual(fields["LUMA_CAST_HARDWARE"], "1")
        self.assertEqual(fields["LUMA_CAST_ENCODERS_TRIED"], "vah264lpenc=ok")
        self.assertEqual(fields["LUMA_CAST_RECEIVER_CODECS"], "h264,vp8")
        self.assertEqual(fields["LUMA_CAST_PROTOCOL"], "googlecast")

    def test_software_fallback_is_a_notice_with_the_reasons(self):
        journal.encoder_chosen(self.session, {
            "receiver-codecs": ["h264", "vp8"], "hardware-allowed": True, "chosen": "vp8enc", "codec": "vp8",
            "hardware": False,
            "reason": "software fallback: no hardware encoder for the receiver's codecs works on this computer",
            "tried": [{"element": "vah264lpenc", "works": False,
                       "reason": "element not installed (VA-API plugin or driver missing)"},
                      {"element": "vp8enc", "works": True, "reason": "trial encode succeeded"}]})
        message, priority, fields = self.sent[0]
        self.assertEqual(priority, 5)  # a notice, so it stands out in Vitals
        self.assertIn("software fallback", message)
        self.assertIn("vah264lpenc: element not installed (VA-API plugin or driver missing)", message)
        self.assertEqual(fields["LUMA_CAST_HARDWARE"], "0")
        self.assertEqual(fields["LUMA_CAST_ENCODERS_TRIED"], "vah264lpenc=no,vp8enc=ok")


if __name__ == "__main__":
    unittest.main()
