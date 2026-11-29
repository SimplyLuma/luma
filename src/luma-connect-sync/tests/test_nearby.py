# SPDX-License-Identifier: Apache-2.0
"""Nearby (ADR-059/060): the nearby zone's offers decide which devices luma-nearbyd treats as "my devices"."""
import hashlib
import ipaddress
import itertools
import struct
import unittest

from test_sync import Base

from luma_connect_sync import camera, glide, hop, nearby
from luma_connect_sync.crypto import CryptoError, unb64

ZONES = (glide.Glide, hop.Hop, nearby.Nearby)

KEY = bytes(range(32))
TOKEN = bytes(range(32, 64))


class NearbyZone(Base):
    def setUp(self) -> None:
        super().setUp()
        self.dell, self.surface = (self.device(n) for n in ("Dell", "Surface"))
        pending = self.dell.account.begin_setup()
        self.dell.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(self.dell, self.surface)
        for d in (self.dell, self.surface):
            d.account.refresh()
            rows = lambda d=d: d.account.state()["devices"]
            nets = lambda: [ipaddress.ip_interface("192.0.2.10/24")]
            d.nearby = nearby.Nearby(d.engine, d.account, d.hub.device, rows, networks=nets)
            d.glide = glide.Glide(d.engine, d.account, d.hub.device, rows, networks=nets)
            d.hop = hop.Hop(d.engine, d.account, d.hub.device, rows, networks=nets)

    def test_offer_carries_transport_and_token_keys(self) -> None:
        self.assertEqual(self.surface.nearby.publish(47130, KEY, token=TOKEN), "published")
        peers = self.dell.nearby.peers()
        self.assertEqual([p["device"] for p in peers], [self.surface.hub.device])
        self.assertEqual((unb64(peers[0]["key"]), unb64(peers[0]["token"]), peers[0]["port"]), (KEY, TOKEN, 47130))
        self.assertEqual(self.surface.nearby.publish(47130, KEY, token=TOKEN), "unchanged")

    def test_zones_stay_apart(self) -> None:
        self.surface.nearby.publish(47130, KEY, token=TOKEN)
        self.assertEqual(self.dell.glide.peers(), [])
        self.surface.glide.publish(47120, KEY)
        self.assertEqual([p["port"] for p in self.dell.nearby.peers()], [47130])

    def test_hop_and_nearby_stay_apart(self) -> None:
        self.surface.nearby.publish(47130, KEY, token=TOKEN)
        self.assertEqual(self.dell.hop.peers(), [])
        self.surface.hop.publish(47140, KEY)
        self.assertEqual([p["port"] for p in self.dell.nearby.peers()], [47130])
        self.assertEqual([p["port"] for p in self.dell.hop.peers()], [47140])

    def test_a_record_opens_only_in_its_own_zone(self) -> None:
        readers = {k: unb64(v["box"]) for k, v in self.surface.account.members().items() if k != self.surface.hub.device}
        name = glide.offer_name(self.surface.hub.device)
        opened = dict(account=self.dell.account.account, reader=self.dell.hub.device, private=self.dell.account.keys().box,
                      members=self.dell.account.members())
        for sealed_in, opened_in in itertools.product(ZONES, ZONES):
            record = glide.seal({"device": self.surface.hub.device, "key": "x"}, name=name, account=self.surface.account.account,
                                writer=self.surface.hub.device, readers=readers, sign=self.surface.account.keys().sign,
                                domain=sealed_in.DOMAIN)
            with self.subTest(sealed_in=sealed_in.__name__, opened_in=opened_in.__name__):
                if sealed_in is opened_in:
                    self.assertEqual(glide.unseal(record, name, domain=opened_in.DOMAIN, **opened)["key"], "x")
                else:
                    with self.assertRaises(CryptoError):
                        glide.unseal(record, name, domain=opened_in.DOMAIN, **opened)
                    # The signature is checked first; the key wrap and the payload are domain-separated as well.
                    with self.assertRaises(CryptoError):
                        glide.unseal({**record, "sig": glide.b64(self.surface.account.keys().sign.sign(
                            glide._signed(self.surface.account.account, name, record, opened_in.DOMAIN)))},
                            name, domain=opened_in.DOMAIN, **opened)

    def test_needs_the_token_key(self) -> None:
        with self.assertRaises(ValueError):
            self.surface.nearby.publish(47130, KEY)
        with self.assertRaises(ValueError):
            self.surface.nearby.publish(47130, KEY, token=b"short")
        with self.assertRaises(ValueError):
            self.surface.glide.publish(47120, KEY, token=TOKEN)

    def test_withdraw(self) -> None:
        self.surface.nearby.publish(47130, KEY, token=TOKEN)
        self.surface.nearby.withdraw()
        self.assertEqual(self.dell.nearby.peers(), [])


def _label(data: bytes) -> str:
    (n,) = struct.unpack(">I", data[:4])
    return data[4:4 + n].decode()


class Labels(unittest.TestCase):
    RECORD = {"v": 1, "kind": "offer", "device": "d1", "taken": 1700000000, "expires": 1700000600, "nonce": "n",
              "sealed": "s", "keys": {"d2": "k"}}

    def _labels(self, domain: str) -> list[str]:
        return [_label(glide._info("acct", "offer.d1", "d2", 1, domain)), _label(glide._aad("acct", "offer.d1", "d1", 1, domain)),
                _label(glide._signed("acct", "offer.d1", self.RECORD, domain))]

    def test_glide_vectors_unchanged(self) -> None:
        # Computed with glide.py before zones had a domain: existing Glide offers keep opening.
        for domain in ((), (glide.DOMAIN,), (glide.Glide.DOMAIN,)):
            with self.subTest(domain=domain):
                self.assertEqual(hashlib.sha256(glide._info("acct", "offer.d1", "d2", 1700000000, *domain)).hexdigest(),
                                 "d52244339cb9f440fd50734ab8e256fb8e6b710eb754036cd419f7941addc123")
                self.assertEqual(hashlib.sha256(glide._aad("acct", "offer.d1", "d1", 1700000000, *domain)).hexdigest(),
                                 "53b3548d58fc7391ff3d737e7f815614b18e41d9d512ace568414fc969c12f7a")
                self.assertEqual(hashlib.sha256(glide._signed("acct", "offer.d1", self.RECORD, *domain)).hexdigest(),
                                 "19bfc24623ca35574e8a313f830800d5e4f982a89d3e3705ecf74bebb508699c")

    def test_labels(self) -> None:
        self.assertEqual(self._labels(glide.Glide.DOMAIN), ["luma-glide-key-v1", "luma-glide-v1", "luma-glide-sig-v1"])
        self.assertEqual(self._labels(hop.Hop.DOMAIN), ["luma-hop-key-v1", "luma-hop-v1", "luma-hop-sig-v1"])
        self.assertEqual(self._labels(nearby.Nearby.DOMAIN), ["luma-nearby-key-v1", "luma-nearby-v1", "luma-nearby-sig-v1"])

    def test_no_two_zones_share_a_label(self) -> None:
        zones = {z.ZONE for z in ZONES}
        self.assertEqual(len(zones), len(ZONES))
        cam = [_label(camera._info("a", "n", "r", 1)), _label(camera._aad("a", "n", "w", 1)), _label(camera._signed("a", "n", {}))]
        labels = [label for z in ZONES for label in self._labels(z.DOMAIN)] + cam
        self.assertEqual(len(labels), len(set(labels)), labels)
