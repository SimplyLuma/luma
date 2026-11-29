#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Phone's recent calls from paired Android phones (Luma Connect `calls.read`)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prairie_apps.phone_data import companion_call_records, companion_call_rows  # noqa: E402

PIN = "ab" * 32


def row(uid, started, outcome="answered", direction="incoming", duration=30):
    return {"uid": uid, "address": "+15551230000", "display_name": "", "direction": direction,
            "started": started, "duration": duration, "outcome": outcome}


class CompanionCallsTest(unittest.TestCase):
    def test_outcomes_map_to_phone_words(self):
        answer = {"calls": [row("a", 3), row("b", 2, "declined"), row("c", 1, "unanswered", "outgoing", 0),
                            row("d", 0, "something-new")], "truncated": False}
        records = companion_call_rows(PIN, answer)
        self.assertEqual([r.outcome for r in records], ["completed", "rejected", "cancelled"])
        self.assertEqual(records[0].uid, f"companion:{PIN[:16]}:a")
        self.assertEqual(records[2].direction, "outgoing")

    def test_reads_only_phones_that_granted_call_history(self):
        asked = []

        def call(method, *values):
            if method == "CompanionDevices":
                return [{"fingerprint": PIN, "outgoing": ["calls.read"], "revoked": False},
                        {"fingerprint": "cd" * 32, "outgoing": ["messages.read"], "revoked": False},
                        {"fingerprint": "ef" * 32, "outgoing": ["calls.read"], "revoked": True}]
            asked.append(values)
            return {"calls": [row("x", 10), row("y", 20)], "truncated": False}

        records = companion_call_records(call=call)
        self.assertEqual(asked, [(PIN, "calls.read", json.dumps({"operation": "history", "limit": 100}))])
        self.assertEqual([r.started for r in records], [20, 10])

    def test_unreachable_connect_or_phone_reads_nothing(self):
        def down(method, *values):
            raise OSError("no daemon")
        self.assertEqual(companion_call_records(call=down), ())

        def phone_off(method, *values):
            if method == "CompanionDevices":
                return [{"fingerprint": PIN, "outgoing": ["calls.read"], "revoked": False}]
            raise TimeoutError()
        self.assertEqual(companion_call_records(call=phone_off), ())


if __name__ == "__main__":
    unittest.main()
