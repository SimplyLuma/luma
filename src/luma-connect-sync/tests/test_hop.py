# SPDX-License-Identifier: Apache-2.0
import unittest

from test_sync import Base

from luma_connect_sync import camera, glide, hop

PHONE = [{"ifname": "usb0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "172.16.42.1", "prefixlen": 16, "scope": "global"},
                                                         {"family": "inet6", "local": "fe80::1", "prefixlen": 64, "scope": "link"}]},
         {"ifname": "rmnet_data0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "10.20.30.40", "prefixlen": 30, "scope": "global"}]},
         {"ifname": "wlan0", "flags": ["UP"], "addr_info": [{"family": "inet", "local": "192.168.11.42", "prefixlen": 23, "scope": "global"}]}]


class Addresses(unittest.TestCase):
    def test_usb_link_follows_the_lan_addresses(self) -> None:
        self.assertEqual([str(n.ip) for n in hop.networks(PHONE)], ["192.168.11.42", "172.16.42.1"])
        # Camera and Glide still leave it out.
        self.assertEqual(camera.local_addresses(PHONE), ["192.168.11.42"])

    def test_a_down_link_or_a_full_lan_list_keeps_the_usb_slot_right(self) -> None:
        down = [dict(PHONE[0], flags=[])] + PHONE[1:]
        self.assertEqual([str(n.ip) for n in hop.networks(down)], ["192.168.11.42"])
        many = [{"ifname": f"wlan{i}", "flags": ["UP"],
                 "addr_info": [{"family": "inet", "local": f"192.168.{i}.2", "prefixlen": 24, "scope": "global"}]} for i in range(8)]
        got = [str(n.ip) for n in hop.networks(many + PHONE[:1])]
        self.assertEqual(len(got), 6)
        self.assertEqual(got[-1], "172.16.42.1")


class KeyOnly(Base):
    """A device that lets nobody in is still known by its key where it Hops to."""

    def test_port_0_is_a_key_and_nowhere_to_go(self) -> None:
        a, b = self.device("Desktop"), self.device("Laptop")
        a.account.setup(a.account.begin_setup().entropy)
        self.joined(a, b)
        made = [hop.Hop(d.engine, d.account, d.hub.device, lambda d=d: d.account.state()["devices"], name=lambda n: n,
                        networks=lambda: hop.networks(PHONE)) for d in (a, b)]
        self.assertEqual(made[1].publish(0, b"k" * 32), "published")
        told = made[0].peers()
        self.assertEqual([(p["name"], p["port"], p["addresses"], p["same_network"]) for p in told], [("Laptop", 0, [], False)])
        self.assertEqual(made[1].publish(47130, b"k" * 32), "published", "incoming Hop turned on: a place to go")
        self.assertEqual([(p["port"], len(p["addresses"])) for p in made[0].peers()], [(47130, 2)])
        with self.assertRaises(ValueError):
            glide.Glide(a.engine, a.account, a.hub.device, lambda: []).publish(0, b"k" * 32)


if __name__ == "__main__":
    unittest.main()
