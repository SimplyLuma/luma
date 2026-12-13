# SPDX-License-Identifier: Apache-2.0
"""The long-poll loop (service.Service.poller) with the real worker against the fake Hub: an idle device hears that the
Hub turned its account away, outages change nothing, and no answer makes the loop spin."""
from __future__ import annotations

import os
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
    IDLE = 1

    def setUp(self) -> None:
        super().setUp()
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
                unittest.mock.patch.object(service, "IDLE_WAIT", self.IDLE),
                unittest.mock.patch.object(service, "BURST_SETTLE", 0.3),
                unittest.mock.patch("luma_connect_sync.longpoll.REGISTRY_RETRY", 2.0),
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

    def until(self, check, what: str, seconds: float = 20) -> float:
        started = time.monotonic()
        while not check():
            self.assertLess(time.monotonic() - started, seconds, what)
            time.sleep(0.02)
        return time.monotonic() - started

    def settle(self) -> None:
        """Idle: the worker has nothing left, only waits go out."""
        def others() -> int:
            return len([c for c in list(self.fake.calls) if not c[2].endswith("/wait")])
        seen, since = others(), time.monotonic()
        while time.monotonic() - since < 1.5:
            time.sleep(0.1)
            if others() != seen:
                seen, since = others(), time.monotonic()

    def waits(self) -> int:
        return len([c for c in list(self.fake.calls) if c[0] == self.a.dev.hub.device and c[2].endswith("/wait")])

    def status(self) -> str:
        return self.a.ctx().status

    def told(self) -> int:
        return len([e for e in self.a.api.events if e[:2] == ("store", "StatusChanged")])

    def test_an_idle_device_hears_that_its_account_was_taken_off_and_put_back(self) -> None:
        self.assertEqual(self.status(), "available")
        self.fake.admitted = {"someone-else"}
        self.until(lambda: self.status() == "no-account", "the refusal", 6)
        self.until(self.told, "apps are told")
        time.sleep(1)
        self.assertEqual(self.told(), 1, "once")
        self.fake.admitted = None
        self.until(lambda: self.status() == "available", "taken back", 6)
        self.until(lambda: self.told() == 2, "apps are told again")

    def test_a_long_refusal_is_asked_about_every_minute_at_least(self) -> None:
        self.fake.admitted = {"someone-else"}
        with unittest.mock.patch.object(service, "backoff", lambda _attempt: 300.0), \
                unittest.mock.patch.object(service, "REFUSED_RETRY", 0.5):
            self.until(lambda: self.status() == "no-account", "the refusal", 6)
            before = self.sync.hub.requests
            self.until(lambda: self.sync.hub.requests >= before + 3, "asked again")

    def test_an_idle_device_hears_that_it_was_removed_from_connect(self) -> None:
        token = self.a.dev.hub.registration.token
        self.fake.tokens[token]["revoked"] = True
        self.until(lambda: self.status() == "no-account", "the refusal", 6)
        self.until(self.told, "apps are told")
        self.assertEqual(self.sync.last["state"], "revoked")
        self.assertTrue(self.sync.account.activated(), "nothing was signed out or forgotten")
        self.fake.tokens[token]["revoked"] = False
        self.until(lambda: self.status() == "available", "taken back", 6)

    def test_outages_restarts_and_a_wrong_clock_change_no_status(self) -> None:
        handle, answer = self.fake.handle, [None]

        def broken(*args, **kwargs):
            if answer[0] is not None:
                raise answer[0]
            return handle(*args, **kwargs)
        from fake_hub import Refused
        with unittest.mock.patch.object(self.fake, "handle", broken):
            for refused in (Refused(502, "", ""), Refused(503, "not_enabled"), Refused(403, "", "Blocked by this network"),
                            Refused(401, "signature_required"), Refused(500, "internal")):
                before = self.waits()
                answer[0] = refused
                for _ in range(10):
                    time.sleep(0.1)
                    self.service.wake.set()             # cycles run meanwhile, as they do on a device in use
                    self.assertEqual(self.status(), "available", refused.status)
                answer[0] = None
                self.until(lambda: self.waits() > before, "waits again")
        self.assertEqual(self.told(), 0)
        self.assertFalse(self.sync.hub_refuses())

    def test_an_outage_after_a_refusal_doesnt_open_sync_again(self) -> None:
        self.fake.admitted = {"someone-else"}
        self.until(lambda: self.status() == "no-account", "the refusal", 6)
        self.until(self.told, "apps are told")
        with unittest.mock.patch.object(self.sync.hub, "_exchange", side_effect=Offline("no connection")):
            self.sync.recheck = True
            self.service.wake.set()
            self.until(lambda: self.sync.last["state"] == "offline", "the outage")
            self.assertEqual(self.status(), "no-account")
        self.assertEqual(self.told(), 1)

    def test_a_new_registry_costs_a_few_waits_while_its_fetched(self) -> None:
        """Seen on a device: 548 waits in 11 minutes, about 270 in the 5 s each new registry took to be fetched."""
        slow = self.a.api.registry.refresh
        with unittest.mock.patch.object(self.a.api.registry, "refresh", lambda: (time.sleep(2), slow())[1]):
            before = self.waits()
            self.publish([self.entry(state="suspended")])
            took = self.until(lambda: self.status() == "suspended", "the new registry", 15)
        self.assertLess(took, 10)
        self.assertLess(self.waits() - before, 12)

    def test_a_registry_that_cant_be_taken_yet_costs_no_stream_of_waits_or_cycles(self) -> None:
        """The Hub names a version its download server doesn't serve yet."""
        before, cycles = self.waits(), len(self.fake.calls)
        with self.fake.lock:
            self.fake.registry_version += 1
            self.fake.changed.notify_all()
        time.sleep(4)
        self.assertLess(self.waits() - before, 15)
        self.assertLess(len(self.fake.calls) - cycles, 50)
        with self.fake.lock:
            self.version = self.fake.registry_version - 1
        self.publish([self.entry(state="suspended")])   # served now: the next try takes it
        self.until(lambda: self.status() == "suspended", "the late registry", 25)

    def test_answers_that_make_no_sense_neither_spin_nor_end_the_loop(self) -> None:
        real = self.sync.hub.get
        for value in ({}, {"seq": None}, {"seq": 0, "registry": "x"}, {"seq": "0"}, []):
            count = [0]

            def odd(path, timeout=None, value=value):
                if path.startswith("wait?"):
                    count[0] += 1
                    return value
                return real(path, timeout)
            with unittest.mock.patch.object(self.sync.hub, "get", odd):
                time.sleep(1.5)
            self.assertLess(count[0], 12, value)
        self.assertTrue(self.threads[1].is_alive())

    def test_another_devices_write_arrives_as_fast_as_before(self) -> None:
        for number in range(3):
            name = f"slot{number}"
            self.b.api.save(self.b.ctx(), "saves", [[name, b"1", ""]], {})
            self.b.sync()
            took = self.until(lambda: self.a.api.get(self.a.ctx(), "saves", name) is not None, "the write", 10)
            self.assertLess(took, 5)


if __name__ == "__main__":
    unittest.main()
