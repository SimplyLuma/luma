# SPDX-License-Identifier: Apache-2.0
"""A device whose clock is wrong signs with the Hub's time; the system's clock stays as it is."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sync  # noqa: E402
from luma_connect_sync.hub import HubError, refuses  # noqa: E402


class ClockTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.need_fake()
        self.a = self.device("Desktop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.hub, self.sent = self.a.hub, 0
        real = self.hub._exchange

        def exchange(*args):
            self.sent += 1
            return real(*args)
        self.enterContext(mock.patch.object(self.hub, "_exchange", exchange))

    def save(self, value: str) -> int:
        """Writes a record; how many requests that took."""
        self.a.engine.zone("test")
        before = self.sent
        self.assertTrue(self.a.engine.save("test", "one", value)[0])
        return self.sent - before

    def test_years_off(self) -> None:
        self.save("0")
        for hours in (5, -24 * 800, 24 * 4000):
            with self.subTest(hours=hours):
                self.fake.ahead = hours * 3600_000
                self.assertEqual(self.save(f"first {hours}"), 2, "refused once, then signed with the time of that answer")
                self.assertEqual(self.save(f"next {hours}"), 1)

    def test_the_very_first_request(self) -> None:
        self.save("0")
        self.fake.ahead = 5 * 3600_000
        self.hub._date = None                   # just started: nothing is known of the Hub's time
        self.assertEqual(self.save("1"), 2)

    def test_a_hub_that_still_refuses(self) -> None:
        self.save("0")
        self.fake.ahead = 5 * 3600_000
        self.hub._date = None
        self.enterContext(mock.patch.object(self.hub, "signer", lambda _message: b"x" * 64))
        before = self.sent
        with self.assertRaises(HubError) as caught:
            self.a.engine.save("test", "one", "1")
        self.assertEqual((caught.exception.code, str(caught.exception), self.sent - before), ("clock", "This device's clock is wrong.", 2))
        self.assertEqual(refuses(caught.exception), "", "not that this device was removed")

    def test_a_wrong_signature_at_the_right_time_isn_t_the_clock(self) -> None:
        self.save("0")
        self.enterContext(mock.patch.object(self.hub, "signer", lambda _message: b"x" * 64))
        before = self.sent
        with self.assertRaises(HubError) as caught:
            self.a.engine.save("test", "one", "1")
        self.assertEqual((caught.exception.code, self.sent - before), ("signature_required", 1))


if __name__ == "__main__":
    unittest.main()
