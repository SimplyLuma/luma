# SPDX-License-Identifier: Apache-2.0
"""A device that wakes is listed on the others within seconds: its Glide, Hop and Nearby offers go out first, on their
own thread, the moment the network is back. The Surface took 35 s: each Hub call before Wi-Fi was up waited on the
resolver and was tried three times, and its offer then queued behind a Continue snapshot and a camera offer."""
from __future__ import annotations

import socket
import threading
import time
import types
import unittest
from unittest import mock

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio  # noqa: F401
except (ImportError, ValueError):
    gi = None

from luma_connect_sync import hub as hub_module
from luma_connect_sync import sync as sync_module
from luma_connect_sync.hub import HubError, Offline


class NoNameTests(unittest.TestCase):
    def test_a_hub_name_that_does_not_resolve_is_offline_at_once(self) -> None:
        h = hub_module.Hub(hub_module.Registration("d", "t" * 43, "https://hub.example.test", "x"))
        asked = []

        def no_dns(*args, **_kwargs):
            asked.append(args[0])
            raise socket.gaierror(-3, "Temporary failure in name resolution")

        with mock.patch("socket.getaddrinfo", no_dns), mock.patch.object(hub_module.time, "sleep") as sleep:
            with self.assertRaises(Offline):
                h.get("account")
        self.assertEqual(len(asked), 1, "asked the resolver once, not three times")
        sleep.assert_not_called()

    def test_a_lost_connection_is_still_tried_again(self) -> None:
        h = hub_module.Hub(hub_module.Registration("d", "t" * 43, "https://hub.example.test", "x"))
        tries = []

        def refused(*args, **_kwargs):
            tries.append(args)
            raise ConnectionRefusedError(111, "Connection refused")

        with mock.patch("socket.create_connection", refused), mock.patch.object(hub_module.time, "sleep"):
            with self.assertRaises(Offline):
                h.get("account")
        self.assertEqual(len(tries), 3, "a lossy link keeps its retries")


class RefreshOffersTests(unittest.TestCase):
    def sync(self, glide, hop, nearby) -> sync_module.Sync:
        s = sync_module.Sync.__new__(sync_module.Sync)
        s.glide, s.hop, s.nearby = (mock.Mock(ZONE=zone) for zone in ("glide", "hop", "nearby"))
        s.borrow = mock.Mock(ZONE="borrow", **{"republish.return_value": None})
        s.files = mock.Mock(ZONE="files", **{"republish.return_value": None})
        for offers, outcome in ((s.glide, glide), (s.hop, hop), (s.nearby, nearby)):
            if isinstance(outcome, Exception):
                offers.republish.side_effect = outcome
            else:
                offers.republish.return_value = outcome
        return s

    def test_each_asked_offer_goes_out_again(self) -> None:
        s = self.sync("published", Offline("no network"), None)
        self.assertEqual(s.refresh_offers(), {"glide": "published", "hop": "offline"}, "nothing asked: not listed")
        s = self.sync("unchanged", HubError(429, "Sync paused"), HubError(500, "broken"))
        self.assertEqual(s.refresh_offers(), {"glide": "unchanged", "hop": "paused", "nearby": "failed"})


@unittest.skipIf(gi is None, "needs GLib")
class OffersBackTests(unittest.TestCase):
    """service.Service._offers_try: tries again while the Hub can't be reached, and a newer round replaces it."""

    def service(self, outcomes: list[dict]):
        from luma_connect_sync import service
        network = threading.Event()
        network.set()
        sync = mock.Mock()
        sync.refresh_offers.side_effect = outcomes
        fake = types.SimpleNamespace(_offers_round=1, network=network, sync=sync, _flush_events=lambda: None)
        fake.offers_pool = types.SimpleNamespace(submit=lambda fn, *args: fn(*args))
        fake._offers_try = lambda *args: service.Service._offers_try(fake, *args)
        return service, fake

    def test_tries_again_until_the_hub_answers(self) -> None:
        service, fake = self.service([{"glide": "offline", "hop": "offline"}, {"glide": "offline", "hop": "published"},
                                      {"glide": "published", "hop": "unchanged"}])
        waits = []
        with mock.patch.object(service.GLib, "timeout_add", lambda ms, fn: (waits.append(ms), fn())):
            fake._offers_try("resume", 1, 0, time.monotonic())
        self.assertEqual(fake.sync.refresh_offers.call_count, 3)
        self.assertEqual(waits, [1000, 2000], "a second, then two: Wi-Fi is up a moment before DNS")

    def test_gives_up_to_the_clients_after_about_a_minute(self) -> None:
        service, fake = self.service([{"glide": "offline"}] * (len(service_module().OFFER_RETRY) + 1))
        with mock.patch.object(service.GLib, "timeout_add", lambda ms, fn: fn()):
            fake._offers_try("network", 1, 0, time.monotonic())
        self.assertEqual(fake.sync.refresh_offers.call_count, len(service.OFFER_RETRY) + 1)
        self.assertLessEqual(sum(service.OFFER_RETRY), 90)

    def test_a_newer_round_or_no_network_stops_it(self) -> None:
        _service, fake = self.service([{"glide": "published"}])
        fake._offers_try("resume", 0, 0, time.monotonic())
        fake.network.clear()
        fake._offers_try("resume", 1, 0, time.monotonic())
        fake.sync.refresh_offers.assert_not_called()

    def test_offer_calls_have_their_own_thread(self) -> None:
        service = service_module()
        offers = {name[2:] for name in dir(service.Service)
                  if name.startswith("m_") and name.endswith("Offer") and name[2:].startswith(("Publish", "Withdraw"))}
        self.assertEqual(offers, service.OFFER_METHODS)


def service_module():
    from luma_connect_sync import service
    return service


if __name__ == "__main__":
    unittest.main()
