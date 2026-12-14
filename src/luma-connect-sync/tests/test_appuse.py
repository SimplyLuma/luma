# SPDX-License-Identifier: Apache-2.0
"""The order of uses on different devices: made-up devices with wrong clocks, sleeps and long times offline, against
the true order. Nothing here may ever be certain and wrong."""
import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luma_connect_sync import appuse
from luma_connect_sync.appuse import Moment, Use, UseLog, later, parse

S, MINUTE, HOUR, DAY = 1000, 60_000, 3_600_000, 86_400_000
START = 1_797_000_000_000
RUNS = int(os.environ.get("LUMA_USE_RUNS", "400"))


class Store:
    """engine.LocalState's three calls; ``values`` outlives the process."""

    def __init__(self):
        self.values, self.writes = {}, 0

    def get(self, key, default=None):
        return self.values.get(key, default)

    def put(self, key, value):
        self.values[key] = value
        self.writes += 1

    def delete(self, key):
        self.values.pop(key, None)


class World:
    """The true time, which no device knows."""

    def __init__(self, seed=0):
        self.time, self.random = START + seed % 1000, random.Random(seed)


class Device:
    """``counts``: what a sleep adds to the running time (1: right, 0: no real-time clock); ``ppm``: how far off its
    oscillator runs."""

    def __init__(self, world, name, counts=1.0, ppm=0.0):
        self.world, self.name, self.counts, self.rate = world, name, counts, 1 + ppm / 1e6
        self.store, self.boots = Store(), 0
        self.truth = None                   # when the app was really used last
        self.restart()

    def restart(self):
        self.boots += 1
        self.since = self.world.time
        self.slept, self.added = 0, 0.0
        self.log = UseLog(self.store, self.name, now=self.moment)

    def process_restart(self):
        self.log = UseLog(self.store, self.name, now=self.moment)

    def moment(self):
        up = (self.world.time - self.since - self.slept) * self.rate
        return Moment(f"{self.name}-{self.boots}", int(up + self.added), int(up))

    def sleep(self, ms, counts=None):
        self.world.time += ms
        self.slept += ms
        self.added += ms * (self.counts if counts is None else counts)

    def contact(self, rtt=80, at=0.5):
        """A request that takes ``rtt``; the server writes its Date after ``at`` of it, in whole seconds."""
        made = self.world.time + int(rtt * at)
        self.world.time += rtt
        self.log.server_time(made // S * S, rtt)

    def use(self, app="org.example.App"):
        self.truth = self.world.time
        self.log.seen(app, front=True, input=True)

    def last(self, app="org.example.App"):
        return self.log.last(app)


class Order(unittest.TestCase):
    def test_shapes(self):
        a, b = Use("a", 2000, True), Use("b", 1000, True)
        self.assertEqual((later(a, b), later(b, a)), (1, -1))
        self.assertEqual(later(a, Use("a", 9000, True)), 0)
        self.assertEqual(later(a, Use("b", 2000, True)), 0)
        self.assertIsNone(later(a, Use("b", None, True)))
        self.assertIsNone(later(None, None))
        self.assertEqual((later(a, None), later(None, a)), (1, -1))

    def test_bounds_that_touch_have_no_order(self):
        self.assertIsNone(later(Use("a", 10_000, True, 600), Use("b", 11_000, True, 600)))
        self.assertEqual(later(Use("a", 10_000, True, 600), Use("b", 11_500, True, 600)), -1)

    def test_a_possible_use_never_wins(self):
        sure, maybe = Use("a", 10_000, True), Use("b", 20_000, False)
        self.assertIsNone(later(sure, maybe))
        self.assertIsNone(later(maybe, None))
        self.assertIsNone(later(maybe, Use("c", 10_000, False)))
        self.assertEqual(later(Use("a", 30_000, True), maybe), 1)

    def test_what_another_device_wrote(self):
        use = Use("a", START, True, 700)
        self.assertEqual(parse(use.record()), use)
        self.assertIsNone(parse(use.record(), now=START - HOUR).at)                 # it says it was used in the future
        for damaged in (None, 3, [], {}, {"device": ""}, {"device": 4, "at": 1}):
            self.assertIsNone(parse(damaged))
        for at in (None, "5", 1.5, True, -4, 0, 1 << 60):
            self.assertIsNone(parse({"device": "a", "at": at, "sure": True, "near": 0}).at)
        self.assertFalse(parse({"device": "a", "at": 5, "sure": 1, "near": 0}).sure)


class Log(unittest.TestCase):
    def setUp(self):
        self.world = World()
        # The wall clock is never asked: years off, or jumping back, it can't matter.
        self.enterContext(mock.patch.object(appuse.time, "time", side_effect=AssertionError("the wall clock was read")))
        self.enterContext(mock.patch.object(appuse.time, "time_ns", side_effect=AssertionError("the wall clock was read")))

    def right(self, device, within=None):
        use = device.last()
        self.assertIsNotNone(use.at)
        self.assertLessEqual(abs(use.at - device.truth), use.near)
        if within is not None:
            self.assertLessEqual(use.near, within)
        return use

    def test_open_is_not_used(self):
        a = Device(self.world, "a")
        a.contact()
        self.assertFalse(a.log.seen("x", front=True, input=False))
        self.assertFalse(a.log.seen("x", front=False, input=True))
        self.assertFalse(a.log.seen("x", front=False, input=None))
        self.assertIsNone(a.log.last("x"))
        self.assertEqual(a.log.count("x"), 0)

    def test_connected(self):
        a, b = Device(self.world, "a"), Device(self.world, "b")
        a.contact(), b.contact()
        a.use()
        self.assertTrue(a.log.waiting("org.example.App"))
        self.assertIsNone(a.last().at)
        self.world.time += 5 * S
        b.use()
        a.contact(), b.contact()
        self.assertFalse(a.log.waiting("org.example.App"))
        self.assertEqual(later(self.right(a, 1500), self.right(b, 1500)), -1)

    def test_used_before_the_first_contact_of_a_boot(self):
        for shown in (True, False):
            a = Device(self.world, "a")
            a.contact()
            if shown:                       # this device has shown that it counts sleep
                a.sleep(HOUR), a.contact()
            a.restart()
            a.use()
            self.assertIsNone(a.last().at)
            a.sleep(9 * HOUR)
            a.contact()
            self.assertEqual(self.right(a).near < 30 * S, shown)

    def test_months_offline(self):
        a, b = Device(self.world, "a", ppm=40), Device(self.world, "b")
        a.contact()
        self.world.time += 45 * DAY
        a.use()
        self.world.time += DAY
        b.contact(), b.use(), b.contact()
        self.world.time += 45 * DAY
        a.contact()
        self.assertEqual(later(self.right(a, HOUR), self.right(b)), -1)

    def test_a_restart_with_no_connection_in_between(self):
        a, before, during, after = (Device(self.world, name) for name in ("a", "before", "during", "after"))
        before.contact(), before.use(), before.contact()
        self.world.time += HOUR
        a.contact()
        self.world.time += HOUR
        a.restart()
        self.world.time += HOUR
        a.use()
        self.assertIsNone(a.last().at)
        self.world.time += HOUR
        during.contact(), during.use(), during.contact()
        self.world.time += HOUR
        a.restart()
        self.assertIsNone(a.last().at)
        self.world.time += HOUR
        a.contact()
        after.contact()
        self.world.time += MINUTE
        after.use(), after.contact()
        use = self.right(a)
        self.assertIsNone(later(use, during.last()))                # between a's two contacts: no one can know
        self.assertEqual(later(use, before.last()), 1)              # before and after them it is certain
        self.assertEqual(later(use, after.last()), -1)

    def test_never_connected_before(self):
        a = Device(self.world, "a")
        a.use()
        a.restart()
        a.contact()
        self.assertEqual(a.last(), Use("a", None, True, 0))

    def test_sleep_that_is_not_counted(self):
        """No real-time clock: a sleep is missing from the running time."""
        a = Device(self.world, "a", counts=0)
        a.contact()
        self.world.time += MINUTE
        a.sleep(8 * HOUR)
        a.use()
        a.contact()
        self.right(a)
        self.assertFalse(a.store.values[appuse.CLOCK]["sleep"])
        a.restart()                         # a use before the first contact isn't placed by such a sleep
        a.use()
        a.sleep(8 * HOUR)
        a.contact()
        self.right(a)

    def test_another_system_set_the_clock_while_this_one_slept(self):
        a = Device(self.world, "a")
        a.contact(), a.sleep(HOUR), a.contact()
        a.sleep(HOUR, counts=3)
        a.use()
        self.world.time += MINUTE
        a.contact()
        self.right(a)

    def test_a_snapshot_put_back(self):
        """A virtual machine put back in the middle of a boot: its running time goes backwards."""
        a = Device(self.world, "a")
        self.world.time += DAY
        a.contact()
        a.since += DAY - HOUR
        a.use()
        self.world.time += S
        a.contact()
        self.right(a)

    def test_a_long_exchange_measures_nothing(self):
        a = Device(self.world, "a")
        a.contact()
        a.use()
        a.contact(rtt=50 * S, at=1.0)
        self.assertTrue(a.log.waiting("org.example.App"))
        a.contact()
        self.right(a, 1500)

    def test_a_process_that_restarts(self):
        a = Device(self.world, "a")
        a.contact(), a.use()
        a.process_restart()
        a.contact()
        a.process_restart()
        use = self.right(a)
        a.use()
        a.process_restart()
        self.assertTrue(a.log.waiting("org.example.App"))
        a.contact()
        self.right(a, 1500)
        self.assertGreater(a.last().at, use.at)

    def test_possible_uses(self):
        a, b = Device(self.world, "a"), Device(self.world, "b")
        a.contact(), b.contact()
        a.use()
        a.contact()
        self.world.time += HOUR
        b.use(), b.contact()
        self.world.time += HOUR
        a.log.seen("org.example.App", front=True, input=None)
        a.contact()
        self.assertTrue(a.last().sure)
        self.assertIsNone(later(a.last(), b.last()))                # a's last use is anywhere in these two hours
        self.world.time += HOUR
        b.use(), b.contact()
        self.assertEqual(later(a.last(), b.last()), -1)
        b.log.seen("other", front=None, input=None)
        self.assertFalse(b.log.last("other").sure)

    def test_count_needs_no_clock(self):
        a = Device(self.world, "a")
        a.use()
        seen = a.log.count("org.example.App")
        a.restart()
        self.assertEqual(a.log.count("org.example.App"), seen)
        a.use()
        self.assertGreater(a.log.count("org.example.App"), seen)
        a.log.forget("org.example.App")
        self.assertIsNone(a.last())

    def test_damaged_values(self):
        app = "org.example.App"
        for key in (appuse.CLOCK, appuse.USES):
            for value in (3, [], {"boot": 1}, {app: 3}, {app: {"count": 1}}, {app: {"count": 1, "sure": {"lo": 5}}},
                          {app: {"count": 1, "sure": {"lo": 5, "hi": 6, "boot": "x"}}}):
                a = Device(self.world, "a")
                a.store.values[key] = value
                a.process_restart()
                self.assertIsNone(a.last())
                a.contact(), a.use(), a.contact()
                self.right(a)

    def test_contacts_write_little(self):
        a = Device(self.world, "a")
        for _ in range(600):
            a.contact()
            self.world.time += S
        self.assertLessEqual(a.store.writes, 3)


class Histories(unittest.TestCase):
    """Generated: every device's last use lies in its bounds, and an order that is given is the true one."""

    def test_never_certain_and_wrong(self):
        known = asked = 0
        for seed in range(RUNS):
            world = World(seed)
            r = world.random
            devices = [Device(world, f"d{i}", counts=r.choice((1, 1, 1, 0)), ppm=r.uniform(-400, 400)) for i in range(3)]
            online = {d.name: r.random() < .7 for d in devices}
            for step in range(r.randrange(5, 60)):
                d = r.choice(devices)
                what = r.random()
                if what < .55:
                    if what < .30:
                        d.use()
                    if online[d.name]:
                        d.contact(rtt=r.choice((5, 80, 900, 4 * S, 50 * S)), at=r.random())
                elif what < .65:
                    online[d.name] = not online[d.name]
                elif what < .75:
                    d.sleep(int(r.choice((MINUTE, 8 * HOUR, 20 * DAY)) * r.random()))
                elif what < .82:
                    d.restart()
                elif what < .87:
                    d.process_restart()
                else:
                    world.time += int(r.choice((S, 10 * S, MINUTE, HOUR, DAY, 60 * DAY)) * r.random())
                for a in devices:
                    use = a.last()
                    self.assertEqual(use is None, a.truth is None, seed)
                    if use is not None and use.at is not None:
                        self.assertLessEqual(abs(use.at - a.truth), use.near, f"seed {seed} step {step}")
                for a, b in ((devices[0], devices[1]), (devices[1], devices[2]), (devices[2], devices[0])):
                    if a.truth is None or b.truth is None:
                        continue
                    order = later(a.last(), b.last())
                    asked += a.last().at is not None and b.last().at is not None
                    if order is not None:
                        known += 1
                        self.assertEqual(order, (a.truth > b.truth) - (a.truth < b.truth), f"seed {seed} step {step}")
        self.assertGreater(known / asked, .6)                       # and it isn't silent either


class Answers(unittest.TestCase):
    def test_the_hub_says_the_time(self):
        from luma_connect_sync.hub import Hub, Registration
        hub = Hub(Registration("d", "t", "http://127.0.0.1:9", ""))
        told = []
        hub.on_time = lambda ms, rtt: told.append((ms, rtt))
        now = appuse.boottime()
        hub._note_date("Sun, 13 Dec 2026 10:00:00 GMT", now - 300, now)
        self.assertEqual(told[0][0], 1_797_156_000_000)
        self.assertGreaterEqual(told[0][1], 300)
        hub._note_date(None, now, now)
        hub._note_date("no date", now, now)
        self.assertEqual(len(told), 1)
        hub.on_time = mock.Mock(side_effect=OSError("full"))
        with self.assertLogs("luma-connect-sync", "ERROR"):
            hub._note_date("Sun, 13 Dec 2026 10:00:00 GMT", now, now)


if __name__ == "__main__":
    unittest.main()
