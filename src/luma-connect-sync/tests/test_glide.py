# SPDX-License-Identifier: Apache-2.0
"""Glide (ADR-063): the glide zone's offers decide which devices may control one another."""
import json
import os
import time

from test_sync import Base

from luma_connect_sync import camera, glide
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
                                  addresses=lambda: ["192.0.2.10"])

    def test_offer_reaches_every_member_tv_included(self) -> None:
        self.assertEqual(self.surface.glide.publish(47120, KEY), "published")
        for reader in (self.dell, self.tv):
            peers = reader.glide.peers()
            self.assertEqual([p["device"] for p in peers], [self.surface.hub.device])
            self.assertEqual(unb64(peers[0]["key"]), KEY)
            self.assertEqual(peers[0]["port"], 47120)
            self.assertEqual(peers[0]["addresses"], ["192.0.2.10"])
        self.assertEqual(self.surface.glide.peers(), [], "a device never lists itself")

    def test_hub_sees_no_key_or_address(self) -> None:
        self.need_fake()
        self.surface.glide.publish(47120, KEY)
        stored = json.dumps(self.fake.__dict__, default=str)
        self.assertNotIn("192.0.2.10", stored)
        self.assertNotIn(KEY.hex(), stored)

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
        self.dell.account.members = lambda: members
        self.assertEqual(self.dell.glide.peers(), [], "an offer from a device that is no longer a member is ignored")
