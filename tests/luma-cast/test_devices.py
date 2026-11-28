# SPDX-License-Identifier: MPL-2.0
import unittest

from luma_cast.devices import Registry, Remembered, normalize_mac, normalize_name

NOW = 1_800_000_000.0


class NormalizeTest(unittest.TestCase):
    def test_protocol_words_are_stripped(self):
        self.assertEqual(normalize_name("Living Room TV (AirPlay)"), "living room tv")
        self.assertEqual(normalize_name("Living-Room TV Chromecast"), "living room tv")
        self.assertEqual(normalize_name("Conference Room B"), "conference room b")

    def test_wifi_direct_address_matches_lan_mac(self):
        self.assertEqual(normalize_mac("02:11:22:33:44:55"), normalize_mac("00:11:22:33:44:55"))
        self.assertIsNone(normalize_mac("nonsense"))


class MergeTest(unittest.TestCase):
    def test_one_tv_three_protocols_is_one_device(self):
        r = Registry()
        r.add_endpoint("airplay", "a", {"protocol": "airplay", "name": "Living Room TV", "mac-addresses": ["AA:BB:CC:00:11:22"]})
        r.add_endpoint("googlecast", "g", {"protocol": "googlecast", "name": "Living Room TV", "addresses": ["10.0.0.5"]})
        r.add_endpoint("miracast", "m", {"protocol": "miracast", "name": "Living Room TV [LG]",
                                         "mac-addresses": ["aa:bb:cc:00:11:22"], "wifi-direct": True})
        changed, _removed = r.rebuild(NOW)
        self.assertEqual(len(r.devices), 1)
        device = next(iter(r.devices.values()))
        self.assertEqual(device.protocols[0], "googlecast")
        self.assertEqual(device.choose_endpoint("screen", NOW).protocol, "googlecast")
        self.assertFalse(device.direct)

    def test_same_name_same_backend_stays_two_devices(self):
        r = Registry()
        r.add_endpoint("googlecast", "1", {"protocol": "googlecast", "name": "TV"})
        r.add_endpoint("googlecast", "2", {"protocol": "googlecast", "name": "TV"})
        r.rebuild(NOW)
        self.assertEqual(len(r.devices), 2)

    def test_same_name_different_mac_is_not_merged(self):
        r = Registry()
        r.add_endpoint("airplay", "a", {"protocol": "airplay", "name": "TV", "mac-addresses": ["00:00:00:00:00:01"]})
        r.add_endpoint("miracast", "m", {"protocol": "miracast", "name": "TV", "mac-addresses": ["00:00:00:00:00:09"]})
        r.rebuild(NOW)
        self.assertEqual(len(r.devices), 2)

    def test_ip_on_same_interface_merges(self):
        r = Registry()
        r.add_endpoint("dlna", "d", {"protocol": "dlna", "name": "Samsung 55", "addresses": ["10.0.0.9"], "interface": "wlan0",
                                     "high-latency": True})
        r.add_endpoint("googlecast", "g", {"protocol": "googlecast", "name": "Bedroom TV", "addresses": ["10.0.0.9"],
                                           "interface": "wlan0"})
        r.rebuild(NOW)
        self.assertEqual(len(r.devices), 1)
        device = next(iter(r.devices.values()))
        self.assertEqual(device.name, "Bedroom TV")
        self.assertFalse(device.higher_delay)

    def test_device_id_is_stable_across_protocol_changes(self):
        r = Registry()
        r.add_endpoint("airplay", "a", {"protocol": "airplay", "name": "Office", "mac-addresses": ["aa:aa:aa:aa:aa:aa"]})
        r.rebuild(NOW)
        device_id = next(iter(r.devices))
        r.remember_cast(device_id, {"source": "app", "optimize": "local", "audio": "receiver", "app-id": "x"}, "airplay", NOW)
        remembered = {k: Remembered.from_json(k, v.to_json()) for k, v in r.remembered.items()}
        r2 = Registry(remembered)
        r2.add_endpoint("miracast", "m", {"protocol": "miracast", "name": "Office Screen", "mac-addresses": ["aa:aa:aa:aa:aa:aa"]})
        r2.rebuild(NOW)
        self.assertIn(device_id, r2.devices)
        self.assertEqual(r2.devices[device_id].memory.last_choices["source"], "app")

    def test_buffered_airplay_ranks_below_miracast(self):
        r = Registry()
        r.add_endpoint("airplay", "a", {"protocol": "airplay", "name": "Den", "mac-addresses": ["aa:aa:aa:aa:aa:01"],
                                        "mirror-class": "buffered"})
        r.add_endpoint("miracast", "m", {"protocol": "miracast", "name": "Den", "mac-addresses": ["aa:aa:aa:aa:aa:01"]})
        r.rebuild(NOW)
        device = next(iter(r.devices.values()))
        self.assertEqual(device.choose_endpoint("screen", NOW).protocol, "miracast")
        only_airplay = Registry()
        only_airplay.add_endpoint("airplay", "a", {"protocol": "airplay", "name": "Den", "mirror-class": "buffered"})
        only_airplay.rebuild(NOW)
        d = next(iter(only_airplay.devices.values())).to_dict(NOW)
        self.assertEqual(d["latency-class"], "buffered")
        self.assertTrue(d["higher-delay"])

    def test_failed_protocol_is_demoted_for_ten_minutes(self):
        r = Registry()
        r.add_endpoint("googlecast", "g", {"protocol": "googlecast", "name": "Den", "unique-id": "u1"})
        r.add_endpoint("miracast", "m", {"protocol": "miracast", "name": "Den", "unique-id": "u1"})
        r.rebuild(NOW)
        device = next(iter(r.devices.values()))
        r.remember_cast(device.id, {"source": "screen"}, "miracast", NOW - 100)
        r.remember_failure(device.id, "googlecast", NOW)
        self.assertEqual(device.choose_endpoint("screen", NOW + 60).protocol, "miracast")
        self.assertEqual(device.choose_endpoint("screen", NOW + 700).protocol, "googlecast")

    def test_order_pinned_recent_nearby(self):
        r = Registry()
        for name, mac in (("Zeta", "01"), ("Alpha", "02"), ("Beta", "03"), ("Gamma", "04")):
            r.add_endpoint("googlecast", name, {"protocol": "googlecast", "name": name,
                                                "mac-addresses": [f"aa:aa:aa:aa:aa:{mac}"]})
        r.rebuild(NOW)
        ids = {d.name: d.id for d in r.devices.values()}
        r.set_pinned(ids["Zeta"], True)
        r.remember_cast(ids["Gamma"], {"source": "screen"}, "googlecast", NOW - 10)
        r.remember_cast(ids["Beta"], {"source": "screen"}, "googlecast", NOW - 5)
        r.rebuild(NOW)
        order = [d.name for d in r.devices.values()]
        self.assertEqual(order, ["Zeta", "Beta", "Gamma", "Alpha"])
        self.assertEqual([r.devices[i].to_dict(NOW)["rank"] for i in r.devices], [0, 1, 2, 3])

    def test_removed_endpoint_removes_device(self):
        r = Registry()
        r.add_endpoint("googlecast", "g", {"protocol": "googlecast", "name": "Den"})
        r.rebuild(NOW)
        r.remove_backend("googlecast")
        _changed, removed = r.rebuild(NOW)
        self.assertEqual(len(removed), 1)
        self.assertEqual(r.devices, {})


if __name__ == "__main__":
    unittest.main()
