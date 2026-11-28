# SPDX-License-Identifier: MPL-2.0
import unittest

try:
    from luma_cast import session
except (ImportError, ValueError):  # GStreamer introspection is not available here
    session = None


@unittest.skipIf(session is None, "needs GStreamer introspection")
class SessionRulesTest(unittest.TestCase):
    def test_software_encoding_caps_size_and_rate(self):
        self.assertEqual(session.output_size({"preferred-mode": (3840, 2160, 60.0)}, {}, hardware=False), (1920, 1080, 30))
        self.assertEqual(session.output_size({"preferred-mode": (3840, 2160, 60.0)}, {}, hardware=True), (3840, 2160, 60))
        self.assertEqual(session.output_size({}, {}, hardware=True), (1920, 1080, 60))

    def test_messages_say_what_to_do(self):
        self.assertIn("Make sure it's on", session.message_for("no-answer", "Living Room TV"))
        self.assertEqual(session.message_for("", "TV"), "")
        self.assertIn("stopped", session.message_for("something-new", "TV"))

    def test_bitrate_is_clamped_to_receiver(self):
        self.assertEqual(session.initial_bitrate(1920, 1080, 60, {"max-bitrate": 5_000_000}), 5_000_000)


if __name__ == "__main__":
    unittest.main()
