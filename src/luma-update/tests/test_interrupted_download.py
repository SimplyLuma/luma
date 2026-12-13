# SPDX-License-Identifier: Apache-2.0
"""An interrupted system download goes on by itself, and progress counts bytes."""

import threading
import unittest

import fakes
from fakes import graph_doc, release
from luma_update.engine import DOWNLOAD_SLOW_STOPS, classify_error
from luma_update.errors import StalledError, TransactionError

TIMEOUT = ("While pulling 6c4f: While fetching https://dl.simplyluma.com/os/repo/objects/c3/95.filez: "
           "[28] Timeout was reached")
MB = 1_000_000


class Interrupted(unittest.TestCase):
    def setUp(self):
        self.rig = fakes.Rig()
        self.rig.publish(graph_doc([release("1.0.0", 1), release("1.0.1", 2)]))
        self.engine = self.rig.engine()
        self.engine.download_retry_waits = (0.0,)
        self.engine.check()
        self.shown, self.watched = [], []
        self.plan = []
        real = self.rig.backend.update_deployment

        def update(*, progress=None, watch_speed=False, **options):
            self.watched.append(watch_speed)
            if self.plan:
                received, total, error = self.plan.pop(0)
                progress(received / total, received, total)
                self.shown.append(self.engine.status().progress)
                if error is not None:
                    raise error
            return real(**options)
        self.rig.backend.update_deployment = update

    def tearDown(self):
        self.rig.close()

    def test_a_dropped_connection_goes_on_until_staged(self):
        self.plan = [(400 * MB, 800 * MB, TransactionError(TIMEOUT)),
                     (200 * MB, 800 * MB, TransactionError(TIMEOUT)),
                     (100 * MB, 800 * MB, None)]
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.engine.status().state, "staged")
        self.assertEqual(self.shown, [0.5, 0.75, 0.875])  # never backwards

    def test_a_server_out_of_reach_from_the_start_fails_at_once(self):
        self.plan = [(0, 800 * MB, TransactionError(TIMEOUT))] * 2
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual(len(self.plan), 1)
        self.assertEqual(self.engine.status().last_error_class, "network")

    def test_another_failure_is_not_retried(self):
        self.plan = [(400 * MB, 800 * MB, TransactionError("No space left on device"))] * 2
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual(len(self.plan), 1)

    def test_cancel_ends_the_wait(self):
        self.engine.download_retry_waits = (3600.0,)
        self.plan = [(400 * MB, 800 * MB, TransactionError(TIMEOUT))]
        threading.Timer(0.2, self.engine.cancel_download).start()
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual((self.engine.status().state, self.engine.status().last_error), ("available", ""))

    def test_a_line_that_is_always_slow_is_left_alone(self):
        self.plan = [(2 * MB, 800 * MB, StalledError("too slow"))] * DOWNLOAD_SLOW_STOPS
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.watched, [True] * DOWNLOAD_SLOW_STOPS + [False])

    def test_the_size_is_known_once_the_delta_is(self):
        sizes = []
        self.plan = [(1 * MB, 800 * MB, None)]
        self.rig.backend.during_download = None
        real = self.engine._set
        self.engine._set = lambda **kw: (sizes.append(kw.get("download_bytes")), real(**kw))[1]
        self.engine.download(user_initiated=True)
        self.assertIn(800 * MB, sizes)

    def test_interrupted_pulls_are_network_errors(self):
        for text, expected in (
                (TIMEOUT, "network"),
                ("While fetching https://dl/x: [6] Could not resolve hostname", "network"),
                ("While fetching https://dl/x: Server returned HTTP 503", "network"),
                ("While fetching https://dl/x: Server returned HTTP 404", "transaction"),
                ("While fetching https://dl/x: [23] Failed writing received data", "transaction")):
            self.assertEqual(classify_error(TransactionError(text)), expected, text)


if __name__ == "__main__":
    unittest.main()
