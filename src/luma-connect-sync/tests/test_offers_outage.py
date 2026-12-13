# SPDX-License-Identifier: Apache-2.0
"""The Hub doesn't answer for an hour: the person's devices stay on the Glide, Hop and Nearby lists, although every offer
is older than its ten minutes and none can be renewed. A device that was removed goes as soon as the Hub says so."""
from __future__ import annotations

import contextlib
import ipaddress
import json
import shutil
import socket
import time
import unittest
from unittest import mock

from fake_hub import serve
from test_sync import Base

from luma_connect_sync import glide, hop, hub as hub_module, nearby
from luma_connect_sync.hub import HubError, Offline

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import GLib
    import test_service
except (ImportError, ValueError):
    GLib = None

KEY = bytes(range(32))
HOUR = 3600


class OutageTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.need_fake()
        self.desk, self.laptop = self.device("Desk"), self.device("Laptop")
        pending = self.desk.account.begin_setup()
        self.desk.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(self.desk, self.laptop)
        self.clock = 0.0
        real = time.time
        patch = mock.patch("time.time", lambda: real() + self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        sleep = mock.patch.object(hub_module.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        for d in (self.desk, self.laptop):
            d.account.refresh()
            lan = {"networks": lambda: [ipaddress.ip_interface("192.0.2.10/24")]}
            d.offers = [kind(d.engine, d.account, d.hub.device, self.listed(d), **lan) for kind in (glide.Glide, hop.Hop, nearby.Nearby)]
        self.offer()
        self.assertEqual(self.seen(), [True] * 3)

    def listed(self, d):
        """Sync.devices: the Hub's list, or the last one it gave."""
        def devices():
            try:
                return d.account.state()["devices"]
            except (Offline, HubError):
                return d.account.known_state()["devices"]
        return devices

    def offer(self) -> None:
        for offers in self.laptop.offers:
            offers.publish(47120, KEY, **({"token": KEY} if offers.EXTRA else {}))

    def seen(self) -> list[bool]:
        """Desk has Laptop on its Glide, Hop and Nearby lists, as the service answers (Service._peers)."""
        out = []
        for offers in self.desk.offers:
            try:
                rows = offers.peers()
            except (Offline, HubError) as error:
                self.assertNotEqual(error.status, 401)
                rows = offers.peers(fetch=False)
            out.append([r["device"] for r in rows] == [self.laptop.hub.device])
        return out

    def hub_goes(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def hub_comes(self) -> None:
        self.server = serve(self.fake, self.server.server_address[1])

    def test_the_devices_stay_for_the_outage_and_not_for_ever(self) -> None:
        self.hub_goes()
        for after in (5 * 60, 11 * 60, HOUR, 3 * HOUR):
            self.clock = after
            self.assertEqual(self.seen(), [True] * 3, f"{after} s without the Hub")
        self.clock = glide.AWAY_HOLD + 60
        self.assertEqual(self.seen(), [False] * 3)

    def test_an_offer_that_ran_out_before_the_outage_stays_out(self) -> None:
        self.clock = 11 * 60
        self.assertEqual(self.seen(), [False] * 3, "Laptop went off without a word")
        self.hub_goes()
        self.clock = HOUR
        self.assertEqual(self.seen(), [False] * 3)

    def test_a_hub_that_answers_with_errors_is_an_outage_too(self) -> None:
        self.clock = HOUR
        for status in (503, 429):
            with mock.patch.object(hub_module.Hub, "_exchange", lambda *a, status=status: (status, b"busy", {})):
                self.assertEqual(self.seen(), [True] * 3, status)

    def test_the_hub_is_back_before_the_others_have_renewed(self) -> None:
        self.hub_goes()
        self.clock = HOUR
        self.assertEqual(self.seen(), [True] * 3)
        self.hub_comes()
        self.assertEqual(self.seen(), [True] * 3, "Laptop offers itself again within five minutes")
        self.clock += 4 * 60
        self.assertEqual(self.seen(), [True] * 3)
        self.hub_goes()
        self.clock += 60
        self.assertEqual(self.seen(), [True] * 3, "away again")
        self.hub_comes()
        self.assertEqual(self.seen(), [True] * 3)
        self.clock += 11 * 60
        self.assertEqual(self.seen(), [False] * 3, "it doesn't: it is off")
        self.offer()
        self.assertEqual(self.seen(), [True] * 3)

    def test_removed_during_the_outage(self) -> None:
        self.hub_goes()
        self.clock = HOUR
        self.assertEqual(self.seen(), [True] * 3, "nothing can say so yet")
        self.fake.acct(self.account)["devices"][self.laptop.hub.device]["state"] = "revoked"
        self.hub_comes()
        self.assertEqual(self.seen(), [False] * 3, "the Hub's first answer does")

    def test_an_older_account_view_says_nothing(self) -> None:
        """An answer from before Laptop joined, after one that has it: Laptop isn't removed."""
        names = lambda: {d["device"] for d in self.desk.account.state()["devices"]}
        now = self.desk.account.state()
        before = {**now, "seq": now["seq"] - 1, "devices": [d for d in now["devices"] if d["device"] == self.desk.hub.device]}
        with mock.patch.object(self.desk.hub, "get", return_value=before):
            self.assertIn(self.laptop.hub.device, names())
            self.assertIn(self.laptop.hub.device, {d["device"] for d in self.desk.account.known_state()["devices"]})
            self.desk.account._older_since -= 11 * 60
            self.assertNotIn(self.laptop.hub.device, names(), "the Hub itself was set back")
        self.fake.acct(self.account)["devices"][self.laptop.hub.device]["state"] = "revoked"
        self.assertEqual(self.seen(), [False] * 3, "a newer one counts at once")


CLOCK = r"""
import os, time as _time
_real = _time.time


def _shifted():
    try:
        return _real() + float(open(os.environ.get("LCS_TEST_CLOCK", "")).read() or 0)
    except (OSError, ValueError):
        return _real()


_time.time = _shifted
"""


@unittest.skipIf(GLib is None or not shutil.which("dbus-daemon"), "needs GLib and a D-Bus daemon")
class ServiceOutageTests(unittest.TestCase):
    """The same with the real service on its bus, and a service that starts during the outage."""

    def test_an_hour_without_the_hub(self) -> None:
        lab = test_service.ServiceTests("call")
        lab.setUp()
        self.addCleanup(lab.tearDown)
        sockets, take = [], lab.server.process_request
        lab.server.process_request = lambda request, address: (sockets.append(request), take(request, address))
        clock = lab.root / "clock"
        clock.write_text("0")
        with mock.patch.object(test_service, "CHILD", CLOCK + test_service.CHILD):
            desk, _ = lab.device("Desk", env={"LCS_TEST_CLOCK": str(clock)})
            words, check = lab.call(desk, "BeginSetup", None, "(asai)")
            lab.call(desk, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
            laptop, laptop_id = lab.device("Laptop")
            lab.call(laptop, "JoinWithRecoveryKey", GLib.Variant("(s)", (" ".join(words),)))

        def ask(method):
            return [d["device"] for d in json.loads(lab.call(desk, method, None, "(s)")[0]) if not d.get("this_device")]
        lists = ("ListDevices", "GlidePeers", "HopPeers", "NearbyPeers")
        offers = (("PublishGlideOffer", "(uay)", (47120, KEY)), ("PublishHopOffer", "(uay)", (47130, KEY)), ("PublishNearbyOffer", "(uayay)", (47140, KEY, KEY)))
        deadline = time.monotonic() + 120
        while any(ask(name) != [laptop_id] for name in lists):
            self.assertLess(time.monotonic(), deadline)
            for name, kind, values in offers:
                lab.call(laptop, name, GLib.Variant(kind, values), "(s)")
            time.sleep(1)

        lab.server.shutdown()
        lab.server.server_close()
        for sock in sockets:                    # the open long-polls too
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        lab.children[1].kill()                  # or it would offer itself again
        with self.assertRaises(GLib.Error):     # it has noticed: the clock below moves faster than its long-poll
            lab.call(desk, "ListJoinRequests", None, "(s)")
        for after in (60, 11 * 60, HOUR):
            clock.write_text(str(after))
            self.assertEqual({name: ask(name) for name in lists}, {name: [laptop_id] for name in lists}, f"{after} s without the Hub")
        self.assertTrue(json.loads(lab.call(desk, "GetState", None, "(s)")[0])["this_device"])


if __name__ == "__main__":
    unittest.main()
