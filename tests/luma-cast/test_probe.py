# SPDX-License-Identifier: MPL-2.0
import tempfile
import unittest
from pathlib import Path

from luma_cast import probe
from luma_cast.devices import Endpoint, Registry

NOW = 1_800_000_000.0
CAST = {"protocol": "googlecast", "name": "Meeting Room TV", "unique-id": "abc", "addresses": ["10.0.0.5"],
        "sources": ["screen", "extend", "display", "app"], "audio": True}
DLNA = {"protocol": "dlna", "name": "Meeting Room TV", "addresses": ["10.0.0.5"], "sources": ["media", "screen"],
        "high-latency": True}
ROKU = {"protocol": "roku", "name": "Lobby Roku", "addresses": ["10.0.0.9"], "sources": ["receiver-app", "media"]}


class BaselineTest(unittest.TestCase):
    def test_streaming_endpoint(self):
        base = probe.baseline("googlecast", CAST, {"video-codecs": ["h264", "vp8"], "audio-codecs": ["opus"]})
        self.assertEqual(base["modes"], ["mirror", "extend", "window"])
        self.assertTrue(base["audio"])
        self.assertEqual(base["video_codecs"], ["h264", "vp8"])
        self.assertEqual(base["latency"], "low")
        self.assertTrue(base["ready"])
        self.assertEqual(base["probed"], "advertised")
        self.assertEqual(base["identifiers"], ["uuid:abc", "ip:10.0.0.5"])

    def test_high_latency_endpoint(self):
        self.assertEqual(probe.baseline("dlna", DLNA)["latency"], "high")

    def test_media_only_endpoint_does_not_claim_mirroring(self):
        base = probe.baseline("roku", ROKU, {"media": True})
        self.assertEqual(base["modes"], ["media"])

    def test_overlay_drops_unknown_keys_and_bad_pairing(self):
        route = probe.overlay(probe.baseline("airplay", CAST), {"pairing": "magic", "secret": "x", "modes": ["media", "teleport"]})
        self.assertEqual(route["pairing"], "none")
        self.assertNotIn("secret", route)
        self.assertEqual(route["modes"], ["media"])
        self.assertEqual(route["probed"], "queried")

    def test_failed_probe_keeps_advertised_modes(self):
        route = probe.overlay(probe.baseline("googlecast", CAST), {"ready": False, "reason": "timeout", "probe_ms": 3000,
                                                                     "modes": []})
        self.assertFalse(route["ready"])
        self.assertEqual(route["reason"], "timeout")
        self.assertEqual(route["probed"], "advertised")
        self.assertEqual(probe.modes_for([route]), ["mirror", "extend", "window"])

    def test_probe_identifiers_add_to_advertised(self):
        route = probe.overlay(probe.baseline("dlna", DLNA), {"identifiers": ["P2P-MAC:aa:bb:cc:dd:ee:ff"]})
        self.assertEqual(route["identifiers"], ["ip:10.0.0.5", "p2p-mac:aa:bb:cc:dd:ee:ff"])


class CacheTest(unittest.TestCase):
    def test_fresh_until_ttl_or_fingerprint_change(self):
        cache = probe.ProbeCache()
        mark = probe.fingerprint(CAST)
        cache.put("googlecast", "abc", mark, {"modes": ["mirror"]}, now=NOW)
        self.assertEqual(cache.fresh("googlecast", "abc", mark, now=NOW + 60), {"modes": ["mirror"]})
        self.assertIsNone(cache.fresh("googlecast", "abc", mark, now=NOW + probe.TTL_SECONDS + 1))
        moved = probe.fingerprint(dict(CAST, addresses=["10.0.0.6"]))
        self.assertIsNone(cache.fresh("googlecast", "abc", moved, now=NOW + 60))

    def test_failures_are_retried_sooner(self):
        cache = probe.ProbeCache()
        cache.put("dlna", "u", "m", {"ready": False, "reason": "timeout"}, now=NOW)
        self.assertIsNone(cache.fresh("dlna", "u", "m", now=NOW + probe.FAILED_TTL_SECONDS + 1))

    def test_persists_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probes.json"
            cache = probe.ProbeCache(path)
            cache.put("googlecast", "abc", "m", {"modes": ["mirror"], "probe_ms": 120})
            cache.save()
            again = probe.ProbeCache(path)
            again.load()
            self.assertEqual(again.fresh("googlecast", "abc", "m"), {"modes": ["mirror"], "probe_ms": 120})


class RoutesTest(unittest.TestCase):
    def test_adr_060_order(self):
        cache = probe.ProbeCache()
        endpoints = [Endpoint("dlna", "u", DLNA), Endpoint("googlecast", "abc", CAST),
                     Endpoint("roku", "r", ROKU)]
        cache.put("roku", "r", "m", {"luma_receiver": True, "modes": ["mirror", "media"], "latency": "normal"})
        routes = probe.routes_for(endpoints, cache, {})
        self.assertEqual([r["protocol"] for r in routes], ["googlecast", "roku", "dlna"])
        self.assertEqual(routes[0]["backend"], "googlecast")
        self.assertEqual([r["endpoint"] for r in routes], ["abc", "r", "u"])
        self.assertEqual(probe.route_variant_types()["endpoint"], "s")
        self.assertEqual(probe.modes_for(routes), ["mirror", "extend", "window", "media"])

    def test_registry_reports_routes_and_modes(self):
        cache = probe.ProbeCache()
        registry = Registry()
        registry.route_provider = lambda group: probe.routes_for(group, cache, {})
        registry.add_endpoint("googlecast", "abc", CAST)
        registry.add_endpoint("dlna", "u", DLNA)
        changed, _ = registry.rebuild(now=NOW)
        (device,) = changed.values()
        self.assertEqual([r["protocol"] for r in device["routes"]], ["googlecast", "dlna"])
        self.assertIn("mirror", device["modes"])


if __name__ == "__main__":
    unittest.main()
