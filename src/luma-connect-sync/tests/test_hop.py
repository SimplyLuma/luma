# SPDX-License-Identifier: Apache-2.0
import unittest

from luma_connect_sync import camera, hop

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


if __name__ == "__main__":
    unittest.main()
