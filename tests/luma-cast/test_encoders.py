# SPDX-License-Identifier: MPL-2.0
"""Encoder probing runs in a child process and still finds working encoders."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "luma-cast"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    from luma_cast import encoders
    HAVE_VP8 = Gst.ElementFactory.find("vp8enc") is not None
except (ImportError, ValueError):
    HAVE_VP8 = False


@unittest.skipUnless(HAVE_VP8, "GStreamer vp8enc not installed")
class ProbeTests(unittest.TestCase):
    def setUp(self):
        encoders._probe_cache.clear()

    def test_software_vp8_is_found_through_the_child_probe(self):
        chosen = encoders.choose(["vp8"], allow_hardware=False)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.element, "vp8enc")
        self.assertTrue(encoders._probe_cache["vp8enc"])

    def test_probing_stops_at_the_first_working_encoder(self):
        encoders.choose(["vp8", "vp9", "av1"], allow_hardware=False)
        self.assertNotIn("svtav1enc", encoders._probe_cache)
        self.assertNotIn("vp9enc", encoders._probe_cache)

    def test_a_missing_element_is_unavailable_without_a_child(self):
        fake = encoders.VideoEncoder("vp8", "lumacastnosuchenc", False, None, "video/x-vp8", "videoconvert")
        self.assertFalse(encoders._works(fake))

    def test_no_accepted_codec(self):
        self.assertIsNone(encoders.choose(["mjpeg"], allow_hardware=False))
        self.assertIn("accepts no codec", encoders.last_choice["reason"])

    def test_choice_is_explained_for_the_journal(self):
        encoders.choose(["h264", "vp8"], allow_hardware=True)
        choice = encoders.last_choice
        self.assertEqual(choice["chosen"], "vp8enc" if not choice["hardware"] else choice["chosen"])
        self.assertTrue(choice["reason"])
        self.assertTrue(choice["tried"])
        for tried in choice["tried"]:
            self.assertTrue(tried["reason"], tried)
        sentence = encoders.describe_choice()
        self.assertIn(choice["chosen"], sentence)
        if not choice["hardware"]:
            self.assertIn("software fallback", sentence)
            self.assertIn("Skipped:", sentence)


if __name__ == "__main__":
    unittest.main()
