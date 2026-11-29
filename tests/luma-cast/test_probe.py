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
ROKU = {"protocol": "roku", "name": "Lobby Roku", "addresses": ["10.0.0.9"], "sources": ["app", "media"]}


class BaselineTest(unittest.TestCase):
    def test_streaming_endpoint(self):
        base = probe.baseline("googlecast", CAST, {"video-codecs": ["h264", "vp8"], "audio-codecs": ["opus"]})
        self.assertTrue(base["mirror"])
        self.assertTrue(base["extend"])
        self.assertTrue(base["audio"])
        self.assertEqual(base["video-codecs"], ["h264", "vp8"])
        self.assertEqual(base["probed"], "advertised")
        self.assertEqual(base["addresses"], ["10.0.0.5"])

    def test_media_only_endpoint_does_not_claim_mirroring(self):
        base = probe.baseline("roku", ROKU, {"media": True})
        self.assertFalse(base["extend"])
        self.assertTrue(base["media"])

    def test_overlay_drops_unknown_keys_and_bad_pairing(self):
        route = probe.overlay(probe.baseline("airplay", CAST), {"pairing": "magic", "secret": "x", "mirror": False})
        self.assertEqual(route["pairing"], "none")
        self.assertNotIn("secret", route)
        self.assertFalse(route["mirror"])
        self.assertEqual(route["probed"], "queried")

    def test_failed_probe_keeps_advertised_modes(self):
        route = probe.overlay(probe.baseline("googlecast", CAST), {"error": "timeout", "probe-ms": 2000})
        self.assertEqual(route["error"], "timeout")
        self.assertEqual(route["probed"], "advertised")
        self.assertEqual(probe.modes_for([route]), ["mirror", "extend"])


class CacheTest(unittest.TestCase):
    def test_fresh_until_ttl_or_fingerprint_change(self):
        cache = probe.ProbeCache()
        mark = probe.fingerprint(CAST)
        cache.put("googlecast", "abc", mark, {"mirror": True}, now=NOW)
        self.assertEqual(cache.fresh("googlecast", "abc", mark, now=NOW + 60), {"mirror": True})
        self.assertIsNone(cache.fresh("googlecast", "abc", mark, now=NOW + probe.TTL_SECONDS + 1))
        moved = probe.fingerprint(dict(CAST, addresses=["10.0.0.6"]))
        self.assertIsNone(cache.fresh("googlecast", "abc", moved, now=NOW + 60))

    def test_failures_are_retried_sooner(self):
        cache = probe.ProbeCache()
        cache.put("dlna", "u", "m", {"error": "timeout"}, now=NOW)
        self.assertIsNone(cache.fresh("dlna", "u", "m", now=NOW + probe.FAILED_TTL_SECONDS + 1))

    def test_persists_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probes.json"
            cache = probe.ProbeCache(path)
            cache.put("googlecast", "abc", "m", {"mirror": True, "probe-ms": 120})
            cache.save()
            again = probe.ProbeCache(path)
            again.load()
            self.assertEqual(again.fresh("googlecast", "abc", "m"), {"mirror": True, "probe-ms": 120})


class RoutesTest(unittest.TestCase):
    def test_adr_060_order(self):
        cache = probe.ProbeCache()
        endpoints = [Endpoint("dlna", "u", DLNA), Endpoint("googlecast", "abc", CAST),
                     Endpoint("roku", "r", ROKU)]
        cache.put("roku", "r", "m", {"app": True, "luma-receiver": True, "media": True, "mirror": False})
        routes = probe.routes_for(endpoints, cache, {})
        self.assertEqual([r["protocol"] for r in routes], ["googlecast", "roku", "dlna"])
        self.assertEqual(routes[0]["backend"], "googlecast")
        self.assertEqual(probe.modes_for(routes), ["mirror", "extend", "app", "media"])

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
