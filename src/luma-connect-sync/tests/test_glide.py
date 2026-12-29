# SPDX-License-Identifier: Apache-2.0
"""Glide (ADR-063): the glide zone's offers decide which devices may control one another."""
import ipaddress
import json
import os
import tempfile
import time
from pathlib import Path

from test_sync import Base

from luma_connect_sync import camera, glide, hop
from luma_connect_sync.crypto import CryptoError, unb64

KEY = bytes(range(32))


class GlideZone(Base):
    def setUp(self) -> None:
        super().setUp()
        self.dell, self.surface, self.tv = (self.device(n) for n in ("Dell", "Surface", "Living room"))
        pending = self.dell.account.begin_setup()
        self.dell.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(self.dell, self.surface)
        self.joined(self.dell, self.tv)
        classes = {self.dell.hub.device: "computer", self.surface.hub.device: "computer", self.tv.hub.device: "tv"}
        for d in (self.dell, self.surface, self.tv):
            d.account.refresh()
            d.glide = glide.Glide(d.engine, d.account, d.hub.device,
                                  lambda d=d: [{**row, "class": classes.get(row["device"], "computer")} for row in d.account.state()["devices"]],
                                  networks=lambda: [ipaddress.ip_interface("192.0.2.10/24")])

    def test_offer_reaches_every_member_tv_included(self) -> None:
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")
        for reader in (self.dell, self.tv):
            peers = reader.glide.peers()
            self.assertEqual([p["device"] for p in peers], [self.surface.hub.device])
            self.assertEqual(unb64(peers[0]["key"]), KEY)
            self.assertEqual(peers[0]["port"], 47120)
            self.assertEqual(peers[0]["addresses"], ["192.0.2.10"])
            self.assertTrue(peers[0]["same_network"])
        self.assertEqual(self.surface.glide.peers(), [], "a device never lists itself")

    def test_hub_sees_no_key_or_address(self) -> None:
        self.need_fake()
        self.surface.glide.publish(47120, KEY)
        stored = json.dumps(self.fake.__dict__, default=str)
        self.assertNotIn("192.0.2.10", stored)
        self.assertNotIn(KEY.hex(), stored)

    def test_hop_zone_is_separate(self) -> None:
        for d in (self.dell, self.surface):
            d.hop = hop.Hop(d.engine, d.account, d.hub.device, d.glide.devices, networks=d.glide.networks)
        self.assertEqual(self.surface.hop.publish(47130, KEY), "published")
        peers = self.dell.hop.peers()
        self.assertEqual([(p["device"], p["port"], unb64(p["key"])) for p in peers], [(self.surface.hub.device, 47130, KEY)])
        self.assertEqual(self.dell.glide.peers(), [], "a Hop offer is not a Glide offer")
        # A Glide record copied into the hop zone does not open there (domain separation).
        payload = {"device": self.surface.hub.device, "name": "Surface", "class": "computer", "addresses": [], "port": 1, "key": "AA=="}
        record = self._record(self.surface, payload)
        with self.assertRaises(CryptoError):
            glide.unseal(record, glide.offer_name(self.surface.hub.device), account=self.dell.account.account, reader=self.dell.hub.device,
                         private=self.dell.account.keys().box, members=self.dell.account.members(), domain=hop.Hop.DOMAIN)
        self.surface.hop.withdraw()
        self.assertEqual(self.dell.hop.peers(), [])

    def test_borrow_zone_is_separate(self) -> None:
        from luma_connect_sync import borrow
        for d in (self.dell, self.surface):
            d.hop = hop.Hop(d.engine, d.account, d.hub.device, d.glide.devices, networks=d.glide.networks)
            d.borrow = borrow.Borrow(d.engine, d.account, d.hub.device, d.glide.devices, networks=d.glide.networks)
        self.assertEqual(self.surface.borrow.publish(47190, KEY), "published")
        self.assertEqual([(p["device"], p["port"], unb64(p["key"])) for p in self.dell.borrow.peers()], [(self.surface.hub.device, 47190, KEY)])
        self.assertEqual((self.dell.hop.peers(), self.dell.glide.peers()), ([], []))
        self.surface.borrow.withdraw()
        self.assertEqual(self.dell.borrow.peers(), [])

    def test_the_files_zone_says_who_shares(self) -> None:
        from luma_connect_sync import files
        for d in (self.surface, self.dell):
            d.files = files.Files(d.engine, d.account, d.hub.device, d.glide.devices, networks=d.glide.networks)
        for shares in (b"\1", b"\0"):
            self.assertEqual(self.surface.files.publish(47191, KEY, shares=shares), "published")
            self.assertEqual([(p["device"], p["port"], unb64(p["shares"])) for p in self.dell.files.peers()], [(self.surface.hub.device, 47191, shares)])
        with self.assertRaises(ValueError):
            self.surface.files.publish(47191, KEY)
        self.assertEqual(self.dell.glide.peers(), [])

    def test_withdraw(self) -> None:
        self.surface.glide.publish(47120, KEY)
        self.surface.glide.withdraw()
        self.assertEqual(self.dell.glide.peers(), [])

    def _record(self, d, payload, **kw):
        readers = {k: unb64(v["box"]) for k, v in d.account.members().items() if k != d.hub.device}
        return glide.seal(payload, name=kw.get("name", glide.offer_name(d.hub.device)), account=d.account.account,
                          writer=d.hub.device, readers=readers, sign=d.account.keys().sign, ttl=kw.get("ttl", 600), now=kw.get("now"))

    def _open(self, d, record, name, **kw):
        return glide.unseal(record, name, account=d.account.account, reader=d.hub.device, private=d.account.keys().box,
                            members=d.account.members(), **kw)

    def test_tampering_renaming_expiry(self) -> None:
        name = glide.offer_name(self.surface.hub.device)
        record = self._record(self.surface, {"device": self.surface.hub.device, "key": "x"})
        self.assertEqual(self._open(self.dell, record, name)["key"], "x")
        with self.assertRaises(CryptoError):
            self._open(self.dell, record, glide.offer_name(self.dell.hub.device))
        bad = {**record, "expires": record["expires"] + 3600}
        with self.assertRaises(CryptoError):
            self._open(self.dell, bad, name)
        old = self._record(self.surface, {"device": self.surface.hub.device}, now=int(time.time()) - 7200)
        with self.assertRaises(CryptoError):
            self._open(self.dell, old, name)

    def test_a_camera_offer_never_opens_as_a_glide_offer(self) -> None:
        readers = {k: unb64(v["box"]) for k, v in self.surface.account.members().items() if k != self.surface.hub.device}
        name = camera.offer_name(self.surface.hub.device)
        record = camera.seal({"device": self.surface.hub.device}, kind="offer", name=name, account=self.surface.account.account,
                             writer=self.surface.hub.device, to=None, readers=readers, sign=self.surface.account.keys().sign, ttl=600)
        with self.assertRaises(CryptoError):
            self._open(self.dell, record, name)

    def test_removed_device_drops_out(self) -> None:
        self.surface.glide.publish(47120, KEY)
        self.assertEqual(len(self.dell.glide.peers()), 1)
        members = dict(self.dell.account.members())
        members.pop(self.surface.hub.device)
        self.dell.account.members = lambda **_: members
        self.assertEqual(self.dell.glide.peers(), [], "an offer from a device that is no longer a member is ignored")

    def test_a_device_that_joins_can_read_the_offers_at_once(self) -> None:
        """An offer is sealed for the members of its time. A device that joins could read none until each client
        renewed its offer (up to five minutes): the A16 showed every device offline. Sync seals it again itself."""
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")
        self.assertIsNone(self.surface.glide.reseal(), "the same members: nothing written")
        a16 = self.device("A16")
        self.joined(self.dell, a16)
        a16.account.refresh()
        a16.glide = glide.Glide(a16.engine, a16.account, a16.hub.device, lambda: a16.account.state()["devices"],
                                networks=lambda: [ipaddress.ip_interface("192.0.2.11/24")])
        self.assertEqual(a16.glide.peers(), [], "sealed for the members before it joined")
        self.assertEqual(self.surface.glide.reseal(), "published")
        self.assertEqual([p["device"] for p in a16.glide.peers()], [self.surface.hub.device])
        self.assertEqual(unb64(a16.glide.peers()[0]["key"]), KEY)
        self.assertIsNone(self.surface.glide.reseal())
        self.surface.glide.withdraw()
        self.assertIsNone(self.surface.glide.reseal(), "a withdrawn offer is not sealed again")

    def test_the_asked_offer_goes_out_again_when_the_network_is_back(self) -> None:
        """After a sleep the offer on the Hub has lapsed: Sync offers it again itself, without waiting for luma-glide."""
        self.assertIsNone(self.surface.glide.republish(), "nothing asked")
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")
        self.assertEqual(self.surface.glide.republish(), "unchanged", "still current: no Hub write")
        self.surface.glide._offered = (self.surface.glide._offered[0], time.time() - 1)
        self.assertEqual(self.surface.glide.republish(), "published")
        self.assertEqual(unb64(self.dell.glide.peers()[0]["key"]), KEY)
        self.surface.glide.withdraw()
        self.assertIsNone(self.surface.glide.republish(), "withdrawn: not offered again")

    def test_same_network_flag(self) -> None:
        self.surface.glide.networks = lambda: [ipaddress.ip_interface("10.1.2.3/24")]
        self.surface.glide.publish(47120, KEY)
        self.assertFalse(self.dell.glide.peers()[0]["same_network"], "a peer with no address in one of my subnets")
        self.dell.glide.networks = lambda: [ipaddress.ip_interface("10.1.2.99/24")]
        self.assertTrue(self.dell.glide.peers()[0]["same_network"])

    def test_same_offer_is_not_written_again(self) -> None:
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")
        self.assertEqual(self.surface.glide.publish(47120, KEY), "unchanged")
        self.surface.glide.networks = lambda: [ipaddress.ip_interface("192.168.1.71/24")]
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published", "a new address is offered at once")
        self.assertEqual(self.dell.glide.peers()[0]["addresses"], ["192.168.1.71"])
        self.surface.glide._offered = (self.surface.glide._offered[0], time.time() + glide.OFFER_TTL / 2)
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published", "renewed past half its lifetime")
        self.surface.glide.withdraw()
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")

    def test_default_host_name_is_offered_as_the_model(self) -> None:
        hub_name = self.dell.glide._listed()[self.surface.hub.device]["name"]
        self.surface.glide.name = lambda connect: "Fairphone (Gen. 6)"
        self.surface.glide.publish(47120, KEY)
        self.assertEqual(self.dell.glide.peers()[0]["name"], "Fairphone (Gen. 6)")
        renamed = lambda: [{**row, "name": "Robin's phone"} if row["device"] == self.surface.hub.device else row
                           for row in self.dell.account.state()["devices"]]
        self.dell.glide.devices = renamed
        self.assertEqual(self.dell.glide.peers()[0]["name"], "Robin's phone", "a rename on the Hub shows at once")
        self.assertTrue(hub_name)

    def test_display_name(self) -> None:
        none = lambda: ""
        self.assertEqual(glide.display_name("robins-surface", model=lambda: "Surface", pretty=none), "robins-surface")
        self.assertEqual(glide.display_name("lumas-computer", model=lambda: "Fairphone (Gen. 6)",
                                            pretty=lambda: "Luma\u2019s Computer"), "Fairphone (Gen. 6)")
        self.assertEqual(glide.display_name("", model=lambda: "Fairphone (Gen. 6)", pretty=lambda: "Kitchen phone"), "Kitchen phone")
        self.assertEqual(glide.display_name("localhost", model=none, pretty=none, hostname="h"), "localhost")
        self.assertEqual(glide.display_name("", model=none, pretty=none, hostname="h"), "h")
        # The Zenbook A16 signed in as "1.0" (its DMI product_version): offered under its pretty host name.
        self.assertEqual(glide.display_name("1.0", model=lambda: "Zenbook A16 UX3607OA", pretty=lambda: "Robin's A16"),
                         "Robin's A16")
        self.assertEqual(glide.display_name("V1.0", model=lambda: "Zenbook A16 UX3607OA", pretty=none),
                         "Zenbook A16 UX3607OA")
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "model").write_bytes(b"The Fairphone (Gen. 6)\x00")
            self.assertEqual(glide.model_name(root / "model", root), "Fairphone (Gen. 6)")
            (root / "model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\x00")
            self.assertEqual(glide.model_name(root / "model", root), "Raspberry Pi 5 Model B")
            for f, v in (("sys_vendor", "Dell Inc."), ("product_name", "XPS 14 9440"), ("product_version", "")):
                (root / f).write_text(v + "\n")
            self.assertEqual(glide.model_name(root / "none", root), "Dell XPS 14 9440")
            for f, v in (("sys_vendor", "LENOVO"), ("product_name", "21HM0042US"), ("product_version", "ThinkPad X1 Carbon Gen 11")):
                (root / f).write_text(v + "\n")
            self.assertEqual(glide.model_name(root / "none", root), "Lenovo ThinkPad X1 Carbon Gen 11")
            (root / "product_name").write_text("To Be Filled By O.E.M.\n")
            (root / "sys_vendor").write_text("ACME\n")
            self.assertEqual(glide.model_name(root / "none", root), "")
