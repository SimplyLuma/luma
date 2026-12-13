# SPDX-License-Identifier: Apache-2.0
"""An interrupted system download goes on by itself, and progress counts bytes."""

import threading
import unittest

import fakes
from fakes import graph_doc, release
from luma_update.engine import (DOWNLOAD_EMPTY_TRIES, DOWNLOAD_FRUITLESS_TRIES, DOWNLOAD_RETRY_WAITS,
                                DOWNLOAD_SHARE, DOWNLOAD_SLOW_STOPS, Bar, classify_error, retry_wait)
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
                received, total, error, *files = self.plan.pop(0)
                progress(received / total, received, total, *(files or [3]))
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
        self.assertEqual(self.shown, sorted(self.shown))
        self.assertEqual(self.shown[0], 0.475)  # half of the part the download has
        self.assertLess(self.shown[-1], DOWNLOAD_SHARE)

    def test_the_same_bytes_again_do_not_move_the_bar(self):
        self.plan = [(400 * MB, 800 * MB, TransactionError(TIMEOUT), 0),
                     (300 * MB, 800 * MB, TransactionError(TIMEOUT), 0),
                     (600 * MB, 800 * MB, None, 0)]
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.shown, [0.475, 0.475, 0.712])

    def test_a_file_that_never_arrives_ends_the_tries(self):
        self.plan = [(400 * MB, 800 * MB, TransactionError(TIMEOUT), 0)] * 20
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual(len(self.plan), 20 - DOWNLOAD_FRUITLESS_TRIES)

    def test_a_server_that_stays_away_ends_the_tries(self):
        some, nothing = [(n * MB, 800 * MB, TransactionError(TIMEOUT), n) for n in (3, 0)]
        self.plan = [some] + [nothing] * 20
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual(len(self.plan), 20 - DOWNLOAD_EMPTY_TRIES)

    def test_finished_files_start_the_count_again(self):
        none, one = [(400 * MB, 800 * MB, TransactionError(TIMEOUT), n) for n in (0, 1)]
        self.plan = [none, none, none, none, one, none, none, none, none]
        self.assertTrue(self.engine.download(user_initiated=True))

    def test_waits_are_spread_and_longer_for_a_busy_server(self):
        dropped = TransactionError(TIMEOUT)
        busy = TransactionError("While fetching https://dl/x: Server returned HTTP 503")
        first = [retry_wait(DOWNLOAD_RETRY_WAITS, 0, dropped) for _ in range(200)]
        self.assertTrue(2.5 <= min(first) < 4 and 6 < max(first) <= 7.5)
        self.assertGreaterEqual(min(retry_wait(DOWNLOAD_RETRY_WAITS, 0, busy) for _ in range(50)), 30)
        self.assertLessEqual(max(retry_wait(DOWNLOAD_RETRY_WAITS, 99, busy) for _ in range(50)), 450)

    def test_one_bar_for_download_and_writing(self):
        bar = Bar()
        seen = [bar.downloaded(0.5), bar.downloaded(1.0), bar.written(0.0), bar.written(1.0), bar.written(0.2)]
        self.assertEqual(seen, [0.475, 0.95, 0.95, 0.99, 0.99])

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
