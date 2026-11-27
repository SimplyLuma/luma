# SPDX-License-Identifier: Apache-2.0
"""Wi-Fi networks between devices (ADR-054 §3, hazard review row 23), against the fake Hub and a fake NetworkManager."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager
from test_sync import Base

from luma_connect_sync import wifi
from luma_connect_sync.sync import PHASE_ONE, Sync

NOTHING = {"sent": 0, "applied": 0, "added": 0, "removed": 0, "kept": 0, "skipped": 0}
HOME = "HomeWifi"
DEVICE_BITS = {"connection": {"interface-name": "wlp0s20f3", "permissions": ["user:nick:"]},
               wifi.WIRELESS: {"mac-address": b"\x8c\xed\xe1\xdc\x82\x44", "cloned-mac-address": "random",
                               "seen-bssids": ["8C:ED:E1:DC:82:42"]},
               "ipv4": {"method": "manual", "addresses": [[16820416, 24, 16820416]]}}


class WifiTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.tv = self.device("Desktop"), self.device("Laptop"), self.device("Television")
        pending = self.a.account.begin_setup()
        self.a.account.setup(pending.entropy)
        self.joined(self.a, self.b)
        self.joined(self.a, self.tv)
        self.nm = {name: FakeNetworkManager() for name in ("a", "b", "tv")}
        self.keyrings = {name: FakeKeyring() for name in ("a", "b", "tv")}
        self.w = {name: self.wifi(device, name) for name, device in (("a", self.a), ("b", self.b), ("tv", self.tv))}

    def wifi(self, device, name: str) -> wifi.Wifi:
        part = wifi.Wifi(device.engine, device.local, device.hub.device, backend=self.nm[name], keyring=self.keyrings[name])
        part.user = "nick"
        return part

    def run_all(self, *names: str) -> dict[str, dict]:
        return {name: self.w[name].run() for name in names or ("a", "b", "tv")}

    def record(self, device, ssid: str = HOME, family: str = "psk"):
        device.engine.fetch(wifi.ZONE)
        return device.engine.get(wifi.ZONE, f"wifi:{ssid.encode().hex()}:{family}")[1]

    def quiet(self) -> None:
        """Every device has settled: another pass on each sends, applies and writes nothing."""
        self.run_all()                          # anything still on its way arrives
        writes = {name: len(nm.writes) for name, nm in self.nm.items()}
        for name in ("a", "b", "tv", "a", "b", "tv"):
            self.assertEqual(self.w[name].run(), NOTHING, f"{name} keeps changing")
        self.assertEqual({name: len(nm.writes) for name, nm in self.nm.items()}, writes)

    # -------------------------------------------------------------- following
    def test_a_network_follows_with_its_password_and_never_this_devices_hardware(self) -> None:
        self.nm["a"].make(HOME, psk="correct horse", extra={**DEVICE_BITS, "connection": {"interface-name": "wlp0s20f3",
                                                                                          "permissions": ["user:nick:"], "metered": 1}})
        self.assertEqual(self.w["a"].run()["sent"], 1)
        record = self.record(self.a)
        text = json.dumps(record)
        for forbidden in ("wlp0s20f3", "permissions", "interface-name", "mac-address", "cloned", "seen-bssids", "manual",
                          "addresses", "uuid", "timestamp", "8ced"):
            self.assertNotIn(forbidden, text)
        self.assertEqual((record["secret"], record["ip"]), ({"802-11-wireless-security/psk": "correct horse"}, {"ipv6": "auto"}))
        self.assertEqual(self.w["b"].run()["added"], 1)
        self.assertEqual(self.w["tv"].run()["added"], 1, "a TV gets Wi-Fi too")
        made = self.nm["b"].one(HOME)
        self.assertEqual(made["secrets"], {wifi.SECURITY: {"psk": "correct horse"}})
        self.assertEqual(made["settings"]["connection"]["metered"], 1)
        self.assertEqual(made["settings"]["user"]["data"], {wifi.ORIGIN: "account"})
        for setting, key in (("connection", "interface-name"), ("connection", "permissions"), (wifi.WIRELESS, "mac-address")):
            self.assertNotIn(key, made["settings"].get(setting, {}))
        self.quiet()

    def test_an_edit_follows_and_keeps_the_network_in_use_and_this_devices_own_settings(self) -> None:
        path_a = self.nm["a"].make(HOME, psk="old password")
        self.w["a"].run()
        path_b = self.nm["b"].make(HOME, psk="old password", key_mgmt="sae", extra=DEVICE_BITS)   # b had it already
        self.assertEqual(self.w["b"].run(), NOTHING, "the same network on both: nothing to write")
        self.assertEqual(self.nm["b"].writes, [])
        self.nm["b"].active.add(self.nm["b"].profiles[path_b]["settings"]["connection"]["uuid"])
        self.nm["a"].profiles[path_a]["secrets"][wifi.SECURITY]["psk"] = "new password"
        self.nm["a"].profiles[path_a]["settings"][wifi.WIRELESS]["hidden"] = True
        self.assertEqual(self.w["a"].run()["sent"], 1)
        self.assertEqual(self.w["b"].run()["applied"], 1)
        mine = self.nm["b"].profiles[path_b]
        self.assertEqual(self.nm["b"].writes, [("update", path_b)], "changed in place, never removed and added")
        self.assertEqual((mine["secrets"][wifi.SECURITY]["psk"], mine["settings"][wifi.WIRELESS]["hidden"]), ("new password", True))
        self.assertEqual(mine["settings"][wifi.SECURITY]["key-mgmt"], "sae", "WPA3 here stays: it depends on this card")
        self.assertEqual(mine["settings"]["ipv4"], DEVICE_BITS["ipv4"], "a static address here is this device's")
        self.assertEqual(mine["settings"]["connection"]["interface-name"], "wlp0s20f3")
        self.assertEqual(mine["settings"][wifi.WIRELESS]["mac-address"], DEVICE_BITS[wifi.WIRELESS]["mac-address"])
        self.quiet()

    def test_newest_edit_wins(self) -> None:
        self.nm["a"].make(HOME, psk="first")
        self.run_all()
        self.nm["a"].one(HOME)["secrets"][wifi.SECURITY]["psk"] = "from a"
        self.nm["b"].one(HOME)["secrets"][wifi.SECURITY]["psk"] = "from b"
        self.w["a"].run()
        self.w["b"].run()                       # b saw a's, and its own change came later
        self.run_all()
        self.assertEqual({n: self.nm[n].one(HOME)["secrets"][wifi.SECURITY]["psk"] for n in self.nm}, dict.fromkeys(self.nm, "from b"))
        self.quiet()

    def test_secrets_kept_by_the_session_agent_stay_there(self) -> None:
        path = self.nm["a"].make(HOME, psk=None, extra={wifi.SECURITY: {"psk-flags": wifi.AGENT_OWNED}})
        uuid = self.nm["a"].profiles[path]["settings"]["connection"]["uuid"]
        self.keyrings["a"].store_nm_secret(uuid, HOME, wifi.SECURITY, "psk", "in the keyring")
        self.w["a"].run()
        self.assertEqual(self.w["b"].run()["added"], 1)
        made = self.nm["b"].one(HOME)
        self.assertEqual((made["secrets"], made["settings"][wifi.SECURITY]["psk-flags"]), ({}, wifi.AGENT_OWNED))
        self.assertEqual(self.keyrings["b"].nm_secret(made["settings"]["connection"]["uuid"], wifi.SECURITY, "psk"), "in the keyring")
        self.quiet()

    def test_a_network_this_device_asks_for_every_time_keeps_asking(self) -> None:
        self.nm["a"].make(HOME, psk="pw")
        self.w["a"].run()
        self.nm["b"].make(HOME, psk=None, extra={wifi.SECURITY: {"psk-flags": wifi.NOT_SAVED}})
        self.w["b"].run()
        self.assertEqual(self.nm["b"].one(HOME)["secrets"], {})
        self.assertEqual(self.nm["b"].writes, [])

    def test_without_the_right_to_add_for_everyone_it_is_added_for_this_person(self) -> None:
        self.nm["a"].make(HOME)
        self.w["a"].run()
        self.nm["b"].allow_system = False
        self.assertEqual(self.w["b"].run()["added"], 1)
        self.assertEqual(self.nm["b"].one(HOME)["settings"]["connection"]["permissions"], ["user:nick"])

    # -------------------------------------------------------------- staying on the device
    def test_this_device_only_is_honoured_by_sender_and_receiver(self) -> None:
        self.nm["a"].make("Studio", extra={"user": {"data": {wifi.MARK: wifi.DEVICE_ONLY}}})
        self.nm["a"].make("Hotspot", extra={wifi.WIRELESS: {"mode": "ap"}})
        self.nm["a"].make("Volatile", flags=wifi.FLAG_VOLATILE)
        self.nm["a"].make("Eduroam", key_mgmt="wpa-eap", psk=None,
                          extra={wifi.EAP: {"eap": ["peap"], "identity": "me", "ca-cert": b"file:///home/me/ca.pem\0"}},
                          secrets={wifi.EAP: {"password": "pw"}})
        self.assertEqual(self.w["a"].run()["kept"], 4)
        self.a.engine.fetch(wifi.ZONE)
        self.assertEqual(self.a.engine.all(wifi.ZONE), {}, "nothing left the device")
        # b marks its own copy: a's version (from a device that knows nothing of b's mark) doesn't change it.
        path = self.nm["a"].make(HOME, psk="shared")
        self.w["a"].run()
        mine = self.nm["b"].make(HOME, psk="b's own", extra={"user": {"data": {wifi.MARK: wifi.DEVICE_ONLY}}})
        self.assertEqual(self.w["b"].run()["kept"], 1)
        self.assertEqual((self.nm["b"].profiles[mine]["secrets"][wifi.SECURITY]["psk"], self.nm["b"].writes), ("b's own", []))
        # Deleting it on a removes it everywhere it followed, never b's own.
        del self.nm["a"].profiles[path]
        self.w["a"].run()
        self.w["b"].run()
        self.assertIn(mine, self.nm["b"].profiles)
        # Marked here, then deleted here: that isn't a delete for the others.
        self.nm["a"].make("Cafe")
        self.run_all()
        self.assertEqual(len(self.nm["b"].by_ssid("Cafe")), 1)
        self.w["a"].set_device_only("Cafe", True)
        self.assertEqual(self.nm["a"].one("Cafe")["settings"]["user"]["data"], {wifi.MARK: wifi.DEVICE_ONLY})
        self.w["a"].run()
        del self.nm["a"].profiles[self.nm["a"].one("Cafe")["path"]]
        self.run_all()
        self.assertEqual(len(self.nm["b"].by_ssid("Cafe")), 1)
        self.assertEqual(self.nm["a"].by_ssid("Cafe"), [], "and the account's copy isn't added back here")

    def test_an_older_senders_record_marked_device_only_is_never_applied(self) -> None:
        name = f"wifi:{HOME.encode().hex()}:psk"
        self.a.engine.save(wifi.ZONE, name, {"c": [1, 0, "x"], "ssid": HOME.encode().hex(), "sec": "psk", "s": {}, "device_only": True})
        self.assertEqual(self.w["b"].run()["added"], 0)
        self.assertEqual(self.nm["b"].profiles, {})

    # -------------------------------------------------------------- deletes
    def test_a_delete_removes_synced_copies_and_keeps_networks_that_were_there_first(self) -> None:
        path = self.nm["a"].make(HOME)
        self.nm["tv"].make(HOME)                                   # the TV had it before Sync started there
        self.run_all()
        self.assertEqual(len(self.nm["b"].by_ssid(HOME)), 1)
        b_uuid = self.nm["b"].one(HOME)["settings"]["connection"]["uuid"]
        self.nm["b"].active.add(b_uuid)                            # b is on it right now
        del self.nm["a"].profiles[path]
        self.assertEqual(self.w["a"].run()["sent"], 1)
        self.assertTrue(self.record(self.a)["gone"])
        self.assertEqual(self.w["b"].run()["kept"], 1, "the network in use isn't removed")
        self.assertEqual(len(self.nm["b"].by_ssid(HOME)), 1)
        self.nm["b"].active.clear()
        self.assertEqual(self.w["b"].run()["removed"], 1, "removed once it isn't in use")
        self.assertEqual(self.w["tv"].run()["kept"], 1)
        self.assertEqual(len(self.nm["tv"].by_ssid(HOME)), 1, "it was there before Sync: it stays")
        self.quiet()
        self.assertEqual(len(self.nm["tv"].by_ssid(HOME)), 1)

    def test_a_network_read_as_gone_all_at_once_isnt_deleted_everywhere(self) -> None:
        self.nm["a"].make(HOME)
        self.nm["a"].make("Office")
        self.run_all()
        self.nm["a"].running = False
        self.assertEqual(self.w["a"].run(), NOTHING)
        self.nm["a"].running = True
        self.nm["a"].unreadable = True
        self.assertEqual(self.w["a"].run(), NOTHING)
        self.w["b"].run()
        self.assertEqual(len(self.nm["b"].by_ssid("Office")), 1)
        self.assertFalse(self.record(self.a).get("gone"))
        # Still nothing 5 minutes later: this device started over, and takes the account's networks again.
        self.nm["a"].unreadable = False
        self.nm["a"].profiles.clear()
        self.a.local.put("wifi_empty_since", self.a.local.get("wifi_empty_since") - 301)
        self.assertEqual(self.w["a"].run()["added"], 2)
        self.quiet()

    def test_an_edit_elsewhere_wins_over_a_delete_here_made_before_seeing_it(self) -> None:
        path = self.nm["a"].make(HOME, psk="one")
        self.run_all()
        self.nm["b"].one(HOME)["secrets"][wifi.SECURITY]["psk"] = "two"
        self.w["b"].run()
        del self.nm["a"].profiles[path]
        self.assertEqual(self.w["a"].run()["added"], 1)
        self.assertEqual(self.nm["a"].one(HOME)["secrets"][wifi.SECURITY]["psk"], "two")

    # -------------------------------------------------------------- the category in Sync
    def test_wifi_is_on_everywhere_and_runs_in_the_cycle(self) -> None:
        self.assertIn("wifi", PHASE_ONE)
        for klass in ("computer", "handheld", "tv"):
            fake = SimpleNamespace(local=self.a.local, device_class=klass)
            self.assertTrue(Sync.settings(fake)["categories"]["wifi"], klass)
        ran = []
        fake = SimpleNamespace(local=self.a.local, device_class="computer", wifi=SimpleNamespace(run=lambda: ran.append(1) or NOTHING),
                               passwords=SimpleNamespace(run=lambda: (_ for _ in ()).throw(ImportError("no libsecret"))))
        fake.settings = lambda: Sync.settings(fake)
        for name, part in Sync._parts(fake):
            Sync._run_part(fake, name, part)    # a part that can't load doesn't stop the other
        self.assertEqual(ran, [1])
        self.assertEqual(self.a.local.get("wifi_last")["sent"], 0)


if __name__ == "__main__":
    unittest.main()
