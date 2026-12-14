# SPDX-License-Identifier: Apache-2.0
"""The long-poll loop (service.Service.poller) with the real worker against the fake Hub: an idle device hears that the
Hub turned its account away, outages change nothing, and no answer makes the loop spin.

The loop runs on the test's clock: a pause, or a wait the Hub has no news for, takes its seconds there and next to none
here. What it asked for is counted in those seconds, so a busy machine changes nothing; HANGS only ends a test that is stuck."""
from __future__ import annotations

import os
import re
import threading
import time
import unittest
import unittest.mock
from types import SimpleNamespace

from apps_harness import APP, AppsBase
from luma_connect_sync.hub import HubError, Offline, refuses
from luma_connect_sync.longpoll import BURST, REGISTRY_RETRY, LongPoll
from test_service import write_registration

try:
    from luma_connect_sync import service
    from luma_connect_sync.sync import Sync
except (ImportError, ValueError):
    service = None


HANGS = 120


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class PaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.poll = LongPoll(self.clock)

    def waits(self, seconds: float, news: bool, takes: float = 0.02) -> int:
        """Waits sent in this long when every answer takes ``takes`` seconds."""
        count, end = 0, self.clock.now + seconds
        while self.clock.now < end:
            started = self.clock.now
            self.clock.now += takes
            count += 1
            self.clock.now += self.poll.hold(started, 240, news)
        return count

    def test_early_answers_without_news_back_off(self) -> None:
        self.assertLess(self.waits(600, news=False), 20)
        self.assertLess(self.waits(86400, news=False), 2000, "also after a day of them")
        self.assertEqual(self.poll.hold(self.clock.now - 0.02, 240, True), 0.0, "news: the next wait goes out at once")

    def test_news_without_end_stays_under_half_the_hubs_limit(self) -> None:
        self.assertLessEqual(self.waits(3600, news=True), 1800 + BURST)

    def test_news_now_and_then_is_never_held_back(self) -> None:
        for _ in range(200):
            started = self.clock.now
            self.clock.now += 2.5
            self.assertEqual(self.poll.hold(started, 240, True), 0.0)

    def test_a_wait_that_ran_its_time_is_followed_at_once(self) -> None:
        for timeout in (240, 3):
            started = self.clock.now
            self.clock.now += timeout
            self.assertEqual([self.poll.hold(started, timeout, False) for _ in range(3)], [0.0] * 3)

    def test_the_registry_the_hub_told_of(self) -> None:
        self.assertEqual(self.poll.ask(-1, 240), (0, 240, False), "none here: the Hub takes no negative version")
        self.assertTrue(self.poll.told(8))
        self.assertFalse(self.poll.told(8))
        self.assertEqual(self.poll.ask(7, 240), (8, int(REGISTRY_RETRY) + 1, True), "the wait names 8 at once, though 7 is still held")
        self.assertEqual(self.poll.ask(7, 240)[2], False)
        fetches, end = 0, self.clock.now + 3600
        while self.clock.now < end:             # it can't be taken: asked for again, further apart each time
            _version, timeout, fetch = self.poll.ask(7, 240)
            fetches += fetch
            self.clock.now += timeout
        self.assertTrue(5 <= fetches <= 12, fetches)
        self.assertEqual(self.poll.ask(8, 240), (8, 240, False), "taken")
        self.assertFalse(self.poll.told(6), "an older one is not news")
        self.assertEqual(self.poll.ask(8, 240), (6, 240, False))

    def test_what_counts_as_the_hub_turning_a_device_away(self) -> None:
        said = {"error": "no"}
        self.assertEqual(refuses(HubError(403, "", "not_enabled", said)), "not_enabled")
        self.assertEqual(refuses(HubError(401, "", "", said)), "not_enrolled")
        for error in (Offline("x"), HubError(502, ""), HubError(503, "", "not_enabled"), HubError(429, "", "rate_limited", said), HubError(401, ""),
                      HubError(401, "", "signature_required", said), HubError(403, ""), HubError(403, "", "not_member", said)):
            self.assertEqual(refuses(error), "", error.status)


@unittest.skipIf(service is None, "needs GLib")
class LoopTests(AppsBase):
    def setUp(self) -> None:
        super().setUp()
        self.clock, self.sent, self.pauses, self.wakes, self.resting = Clock(), [], [], [], False
        self.ready()
        dev = self.a.dev
        home = self.root / "home-a"
        write_registration(home, self.url, dev.hub.registration.device, dev.hub.registration.token, "Desktop")
        state = home / ".local/state/luma/connect-sync"
        state.mkdir(parents=True)
        (state / dev.hub.device).symlink_to(self.a.root / "state")      # the state the harness joined with
        for patch in (unittest.mock.patch.dict(os.environ, {
                "HOME": str(home), "XDG_DATA_HOME": str(home / ".local/share"), "XDG_STATE_HOME": str(home / ".local/state"),
                "LUMA_CONNECT_SYNC_KEYSTORE": f"file:{self.a.root / 'keys'}", "LUMA_SYNC_NETWORKMANAGER": "off"}),
                unittest.mock.patch.object(service, "LongPoll", lambda: LongPoll(self.clock)),
                unittest.mock.patch.object(service, "BURST_SETTLE", 0.3),
                unittest.mock.patch.object(service, "backoff", lambda attempt: min(0.5, 0.1 * attempt))):
            patch.start()
            self.addCleanup(patch.stop)
        sync = Sync(apps=(self.a.api, self.a.cycle))
        # Only the apps part: nothing of the machine the test runs on.
        sync._setting_categories, sync._parts, sync.sync_apps, sync.sync_appdata = lambda: [], lambda: [], lambda: None, lambda _app=None: None
        sync.local_fingerprint = lambda: "same"
        self.service = service.Service(sync)
        self.service.portal = SimpleNamespace(flush=lambda: None)
        self.service._flush_events = lambda: sync.events.clear()
        self.sync = sync
        self.hub_get, sync.hub.get = sync.hub.get, self.get
        self.service._pause = self.pause
        self.wake_wait, self.service.wake.wait = self.service.wake.wait, self.rest
        self.wake_set, self.service.wake.set = self.service.wake.set, self.woken
        self.a.api.status_seen = {"store": "available"}
        self.threads = [threading.Thread(target=run, daemon=True) for run in (self.service.worker, self.service.poller)]
        for thread in self.threads:
            thread.start()
        self.until(lambda: sync.last.get("state") == "up_to_date" and self.service.seq, "the first cycle")
        self.settle()
        self.a.events()

    def tearDown(self) -> None:
        self.service.stop.set()
        self.service.wake.set()
        with self.fake.lock:
            self.fake.changed.notify_all()
        for thread in self.threads:
            thread.join(10)
        super().tearDown()

    # -- the loop's time
    def get(self, path: str, timeout: float | None = None):
        asked = re.fullmatch(r"(wait\?after=(\d+)(?:&registry=(\d+))?&timeout=)(\d+)", path)
        if asked is None:
            return self.hub_get(path, timeout)
        self.sent.append(self.clock.now)
        with self.fake.lock:
            self.fake.changed.wait(0.02)
        took = 0.02
        try:
            answer = self.hub_get(f"{asked[1]}0", timeout)
            if answer == {"seq": int(asked[2]), "registry": int(asked[3])}:
                took = max(took, int(asked[4]))         # no news: it ran its time
            return answer
        finally:
            self.clock.now += took

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.clock.now += seconds
        self.service.switched.wait(0.01 if seconds else 0)

    def rest(self, timeout: float | None = None) -> bool:
        self.resting = timeout is None or timeout > 5       # not the end of a burst
        try:
            return self.wake_wait(timeout)
        finally:
            self.resting = False

    def woken(self) -> None:
        if threading.current_thread() is self.threads[1]:
            self.wakes.append(self.clock.now)
        self.wake_set()

    def until(self, check, what: str) -> None:
        started = time.monotonic()
        while not check():
            self.assertLess(time.monotonic() - started, HANGS, what)
            time.sleep(0.01)

    def more_waits(self, count: int) -> None:
        before = len(self.sent)
        self.until(lambda: len(self.sent) >= before + count, "waits go out")

    def pass_time(self, seconds: float) -> None:
        end = self.clock.now + seconds
        self.until(lambda: self.clock.now >= end, "the loop goes on")

    def others(self) -> int:
        return len([c for c in list(self.fake.calls) if not c[2].endswith("/wait")])

    def settle(self) -> None:
        """Idle: the worker has nothing left, only waits go out."""
        seen = None
        while seen != (seen := self.others()) or not self.resting or self.service.wake.is_set():
            self.more_waits(3)

    def status(self) -> str:
        return self.a.ctx().status

    def told(self) -> int:
        return len([e for e in self.a.api.events if e[:2] == ("store", "StatusChanged")])

    def test_an_idle_device_hears_that_its_account_was_taken_off_and_put_back(self) -> None:
        self.assertEqual(self.status(), "available")
        self.fake.admitted = {"someone-else"}
        self.until(lambda: self.status() == "no-account", "the refusal")
        self.until(self.told, "apps are told")
        self.more_waits(5)
        self.settle()
        self.assertEqual(self.told(), 1, "once")
        self.fake.admitted = None
        self.until(lambda: self.status() == "available", "taken back")
        self.until(lambda: self.told() == 2, "apps are told again")

    def test_a_long_refusal_is_asked_about_every_minute_at_least(self) -> None:
        self.fake.admitted = {"someone-else"}
        with unittest.mock.patch.object(service, "backoff", lambda _attempt: 300.0):
            self.until(lambda: self.status() == "no-account", "the refusal")
            before = len(self.sent)
            self.more_waits(4)
        gaps = [later - sent for sent, later in zip(self.sent[before:], self.sent[before + 1:])]
        self.assertLessEqual(max(gaps), 61)
        self.assertGreater(min(gaps), 50, "and not more often")

    def test_an_idle_device_hears_that_it_was_removed_from_connect(self) -> None:
        token = self.a.dev.hub.registration.token
        self.fake.tokens[token]["revoked"] = True
        self.until(lambda: self.status() == "no-account", "the refusal")
        self.until(self.told, "apps are told")
        self.assertEqual(self.sync.last["state"], "revoked")
        self.assertTrue(self.sync.account.activated(), "nothing was signed out or forgotten")
        self.fake.tokens[token]["revoked"] = False
        self.until(lambda: self.status() == "available", "taken back")

    def test_outages_restarts_and_a_wrong_clock_change_no_status(self) -> None:
        handle, answer, met = self.fake.handle, [None], [0]

        def broken(method, path, *args, **kwargs):
            if answer[0] is not None:
                met[0] += path.endswith("/wait")
                raise answer[0]
            return handle(method, path, *args, **kwargs)
        from fake_hub import Refused
        with unittest.mock.patch.object(self.fake, "handle", broken):
            for refused in (Refused(502, "", ""), Refused(503, "not_enabled"), Refused(403, "", "Blocked by this network"),
                            Refused(401, "signature_required"), Refused(500, "internal")):
                met[0], answer[0] = 0, refused
                while met[0] < 5:
                    self.more_waits(1)
                    self.service.wake.set()             # cycles run meanwhile, as they do on a device in use
                    self.assertEqual(self.status(), "available", refused.status)
                answer[0] = None
                self.more_waits(2)
        self.assertEqual(self.told(), 0)
        self.assertFalse(self.sync.hub_refuses())

    def test_an_outage_after_a_refusal_doesnt_open_sync_again(self) -> None:
        self.fake.admitted = {"someone-else"}
        self.until(lambda: self.status() == "no-account", "the refusal")
        self.until(self.told, "apps are told")
        with unittest.mock.patch.object(self.sync.hub, "_exchange", side_effect=Offline("no connection")):
            self.sync.recheck = True
            self.service.wake.set()
            self.until(lambda: self.sync.last["state"] == "offline", "the outage")
            self.assertEqual(self.status(), "no-account")
        self.assertEqual(self.told(), 1)

    def test_a_new_registry_costs_a_few_waits_while_its_fetched(self) -> None:
        """Seen on a device: 548 waits in 11 minutes, about 270 in the 5 s each new registry took to be fetched."""
        refresh, fetching, fetched = self.a.api.registry.refresh, threading.Event(), threading.Event()

        def slow():
            fetching.set()
            fetched.wait(HANGS)
            return refresh()
        with unittest.mock.patch.object(self.a.api.registry, "refresh", slow):
            told, paused = self.clock.now, len(self.pauses)
            self.publish([self.entry(state="suspended")])
            self.until(fetching.is_set, "it is fetched")
            self.pass_time(60)
            pauses = self.pauses[paused:]
            fetched.set()
            self.until(lambda: self.status() == "suspended", "the new registry")
        self.assertLess(len([sent for sent in self.sent if told <= sent <= told + 300]), 12)
        self.assertEqual(max(pauses), 0, "a wait names the version the Hub told of: none is answered early")

    def test_a_registry_that_cant_be_taken_yet_costs_no_stream_of_waits_or_cycles(self) -> None:
        """The Hub names a version its download server doesn't serve yet."""
        with self.fake.lock:
            told = self.clock.now
            self.fake.registry_version += 1
            self.fake.changed.notify_all()
        self.pass_time(600)
        for asked, most in ((self.sent, 15), (self.wakes, 10)):
            self.assertLess(len([at for at in asked if told <= at <= told + 600]), most)
        with self.fake.lock:
            self.version = self.fake.registry_version - 1
        self.publish([self.entry(state="suspended")])   # served now: the next try takes it
        self.until(lambda: self.status() == "suspended", "the late registry")

    def test_answers_that_make_no_sense_neither_spin_nor_end_the_loop(self) -> None:
        real = self.sync.hub.get
        for value in ({}, {"seq": None}, {"seq": 0, "registry": "x"}, {"seq": "0"}, []):
            count = [0]

            def odd(path, timeout=None, value=value):
                if path.startswith("wait?"):
                    count[0] += 1
                    self.clock.now += 0.02
                    time.sleep(0.001)
                    return value
                return real(path, timeout)
            self.more_waits(1)
            with unittest.mock.patch.object(self.sync.hub, "get", odd):
                self.until(lambda: count[0], "the odd answer")
                count[0] = 0
                self.pass_time(15)
                self.assertLess(count[0], 50, value)        # every half second at most (backoff, above); 750 if it spins
        self.assertTrue(self.threads[1].is_alive())

    def test_another_devices_write_arrives_as_fast_as_before(self) -> None:
        before = len(self.pauses)
        for number in range(3):
            name = f"slot{number}"
            self.b.api.save(self.b.ctx(), "saves", [[name, b"1", ""]], {})
            self.b.sync()
            self.until(lambda: self.a.api.get(self.a.ctx(), "saves", name) is not None, "the write")
        self.assertEqual(max(self.pauses[before:]), 0, "the next wait goes out at once")


if __name__ == "__main__":
    unittest.main()
