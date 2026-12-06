# SPDX-License-Identifier: Apache-2.0
"""detect_timezone keeps every GClueSimple it made and stops its client.

libgeoclue's GClueSimple starts an async location proxy for each
LocationUpdated; the callback uses the GClueSimple without holding a
reference, so finalizing it while one is in flight crashes the process.
"""
import gc
import os
import unittest
import weakref
from unittest import mock

os.environ.setdefault("LUMA_SETUP_FIXTURE", "1")

try:
    from gi.repository import GLib
    from luma_setup import system
except ImportError:  # no PyGObject in this build root
    system = None


class Client:
    def __init__(self):
        self.stops = 0

    def call_stop(self, cancellable, callback):
        self.stops += 1


class Simple:
    def __init__(self, client=None, lat=41.88, lon=-87.63):
        self.client = client
        self.lat, self.lon = lat, lon

    def get_client(self):
        return self.client

    def get_location(self):
        location = mock.Mock()
        location.get_property.side_effect = {"latitude": self.lat, "longitude": self.lon}.get
        return location


class Geoclue:
    """Stands in for gi.repository.Geoclue: records the async start."""
    AccuracyLevel = mock.Mock(CITY=4)

    def __init__(self):
        self.started = []
        self.finish = None

    @property
    def Simple(self):
        outer = self

        class _Simple:
            @staticmethod
            def new(desktop_id, level, cancellable, callback):
                outer.started.append(callback)

            @staticmethod
            def new_finish(result):
                return outer.finish(result)
        return _Simple


class GWeather:
    class Location:
        @staticmethod
        def get_world():
            zone = mock.Mock()
            zone.get_identifier.return_value = "America/Chicago"
            city = mock.Mock()
            city.get_timezone.return_value = zone
            world = mock.Mock()
            world.find_nearest_city.return_value = city
            return world


@unittest.skipUnless(system, "needs PyGObject")
class DetectTimezone(unittest.TestCase):
    def setUp(self):
        self.geoclue = Geoclue()
        patches = (mock.patch.dict(os.environ, {"LUMA_SETUP_FIXTURE": ""}),
                   mock.patch.object(system, "_settings", lambda _schema: None),
                   mock.patch.object(system, "_location_modules", lambda: (self.geoclue, GWeather)),
                   mock.patch.object(system, "_LOCATORS", []),
                   mock.patch.object(GLib, "timeout_add_seconds", self._timeout))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.timeouts = []
        self.answers = []

    def _timeout(self, seconds, callback):
        self.timeouts.append(callback)
        return 1

    def _located(self, source, finish):
        self.geoclue.finish = finish
        callback = self.geoclue.started.pop()
        callback(source, object())

    def test_the_simple_outlives_the_answer_and_stops_locating(self):
        system.detect_timezone(self.answers.append)
        client = Client()
        source = Simple(client)
        alive = weakref.ref(source)
        self._located(source, lambda _result: source)
        del source
        gc.collect()
        self.assertEqual(self.answers, ["America/Chicago"])
        self.assertIsNotNone(alive(), "the GClueSimple was released while GeoClue may still call it")
        self.assertEqual(client.stops, 1)

    def test_a_failed_start_is_kept_too(self):
        system.detect_timezone(self.answers.append)
        source = Simple(Client())
        alive = weakref.ref(source)

        def fail(_result):
            raise GLib.Error("no location")
        self._located(source, fail)
        del source
        gc.collect()
        self.assertEqual(self.answers, [None])
        self.assertIsNotNone(alive())

    def test_a_late_location_after_the_timeout_is_kept_and_answers_once(self):
        system.detect_timezone(self.answers.append)
        self.timeouts.pop()()
        source = Simple(None)   # through the portal: no client to stop
        alive = weakref.ref(source)
        self._located(source, lambda _result: source)
        del source
        gc.collect()
        self.assertEqual(self.answers, [None])
        self.assertIsNotNone(alive())


if __name__ == "__main__":
    unittest.main()
