# SPDX-License-Identifier: Apache-2.0
"""A synced setting changed here goes out on its own, at once (quiet.Watcher): one call per burst after a short
quiet window, never for this service's own writes, and a key that keeps flipping is held. Idle costs nothing."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    gi = None

from luma_connect_sync.quiet import Watcher  # noqa: E402

SCHEMAS = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.desktop.background" path="/org/gnome/desktop/background/">
    <key name="picture-uri" type="s"><default>'file:///usr/share/backgrounds/luma/default.jxl'</default></key>
    <key name="picture-uri-dark" type="s"><default>'file:///usr/share/backgrounds/luma/default.jxl'</default></key>
    <key name="not-synced" type="i"><default>0</default></key>
  </schema>
  <schema id="org.gnome.desktop.screensaver" path="/org/gnome/desktop/screensaver/">
    <key name="picture-uri" type="s"><default>''</default></key>
  </schema>
</schemalist>
"""
URI = ("org.gnome.desktop.background", "picture-uri")
NAME = "org.gnome.desktop.background/picture-uri"


@unittest.skipIf(gi is None or not shutil.which("glib-compile-schemas"), "needs PyGObject and glib-compile-schemas")
class InstantSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = Path(tempfile.mkdtemp(prefix="lcs-instant-"))
        (cls.schemas / "test.gschema.xml").write_text(SCHEMAS)
        subprocess.run(["glib-compile-schemas", str(cls.schemas)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.schemas, ignore_errors=True)

    def setUp(self) -> None:
        self.calls: list[tuple[float, set[str]]] = []
        self.watcher = Watcher(on_settings=lambda names: self.calls.append((time.monotonic(), set(names))), interval=3600)
        source = Gio.SettingsSchemaSource.new_from_directory(str(self.schemas), None, True)
        backend = Gio.memory_settings_backend_new()
        self.watcher.settings_source, self.watcher.settings_backend = source, backend
        self.watcher.watch_settings({URI[0]: {URI[1], "picture-uri-dark"}, "org.gnome.desktop.screensaver": {"picture-uri"}})
        self.lock = Gio.Settings.new_full(source.lookup("org.gnome.desktop.screensaver", False), backend, None)
        self.settings = Gio.Settings.new_full(source.lookup(URI[0], False), backend, None)
        self.thread = threading.Thread(target=self.watcher.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.watcher._watched and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.watcher._watched, "the watcher reads its keys")

    def tearDown(self) -> None:
        self.watcher.stop()
        self.thread.join(5)

    def write(self, key: str, text: str) -> None:
        self.settings.set_value(key, GLib.Variant.parse(None, text, None, None))

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)

    def test_a_background_and_lock_screen_pick_is_one_send(self) -> None:
        """Settings writes the background, then the lock screen ~0.6 s later: one pick, one send."""
        self.write("picture-uri", "'file:///home/me/a.jpg'")
        self.wait(0.6)
        self.lock.set_value("picture-uri", GLib.Variant.parse(None, "'file:///home/me/a.jpg'", None, None))
        self.wait(1.1)
        self.assertEqual(len(self.calls), 1, self.calls)
        self.assertEqual(self.calls[0][1], {NAME, "org.gnome.desktop.screensaver/picture-uri"})

    def test_a_burst_is_one_send_after_300_ms_of_quiet(self) -> None:
        start = time.monotonic()
        for n in range(5):
            self.write("picture-uri", f"'file:///home/me/{n}.jpg'")
            self.wait(0.1)
        last = time.monotonic()
        self.wait(1.1)
        self.assertEqual(len(self.calls), 1, self.calls)
        at, names = self.calls[0]
        self.assertEqual(names, {NAME})
        self.assertGreaterEqual(at - last, Watcher.SETTLE_GROUPED - 0.15)
        self.assertLess(at - start, 1.5)

    def test_a_steady_stream_still_goes_out_within_2_s(self) -> None:
        start = time.monotonic()
        n = 0
        while time.monotonic() - start < 3.0:
            self.write("picture-uri", f"'file:///home/me/{n}.jpg'")
            n += 1
            self.wait(0.1)
        self.assertTrue(self.calls, "never sent while the person kept going")
        self.assertLess(self.calls[0][0] - start, Watcher.SETTLE_MAX + 0.3)

    def test_its_own_write_is_no_change_but_the_next_one_is(self) -> None:
        self.watcher.expect(*URI, "'file:///home/me/from-the-laptop.jpg'")
        self.write("picture-uri", "'file:///home/me/from-the-laptop.jpg'")
        self.wait(1.1)
        self.assertEqual(self.calls, [], "the echo of an apply never goes back out")
        self.write("picture-uri", "'file:///home/me/mine.jpg'")
        self.wait(1.1)
        self.assertEqual([names for _at, names in self.calls], [{NAME}])

    def test_same_value_and_unlisted_keys_are_no_change(self) -> None:
        self.write("picture-uri", "'file:///usr/share/backgrounds/luma/default.jxl'")
        self.write("not-synced", "7")
        self.wait(1.1)
        self.assertEqual(self.calls, [])

    def test_a_flapping_key_is_held_then_sent_once(self) -> None:
        self.watcher.FLAP_HOLD = 3.0
        for n in range(8):
            self.write("picture-uri", f"'file:///home/me/{n % 2}.jpg'")
            self.wait(1.0)                     # each change settles on its own
        sent = len(self.calls)
        self.assertEqual(sent, Watcher.FLAP_COUNT, "held after five changes in a minute")
        self.wait(2.4)
        self.assertEqual(len(self.calls), sent + 1, "its newest value goes out once the hold is over")

    def test_a_change_with_the_persons_input_is_theirs(self) -> None:
        idle = [60000]
        self.watcher.idle_time = lambda: idle[0]
        self.write("picture-uri", "'file:///home/me/a.jpg'")
        self.wait(0.1)
        self.assertFalse(self.watcher.by_person(NAME), "a minute without input: a program")
        idle[0] = 300
        self.write("picture-uri", "'file:///home/me/b.jpg'")
        self.wait(0.1)
        self.assertTrue(self.watcher.by_person(NAME))

    def test_idle_costs_nothing(self) -> None:
        self.wait(0.3)
        before = time.process_time()
        self.wait(2.0)
        used = time.process_time() - before
        self.assertLess(used, 0.05, f"{used:.3f} s of CPU in 2 s with nothing changing")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()


class PaceTests(unittest.TestCase):
    """Hub wakes are paced once this device used half its hourly allowance, so a busy hour never reaches the Hub's
    limit (a wallpaper demo with four devices paused the Dell for half an hour on 2026-11-27)."""

    def test_pace_rises_with_the_hour_and_is_capped(self) -> None:
        from luma_connect_sync import hub as hub_module
        h = hub_module.Hub(hub_module.Registration("d", "t" * 43, "https://hub.example", "x"))
        now = time.monotonic()
        for used, low, high in ((0, 0, 0), (hub_module.PACE_FROM - 1, 0, 0), (hub_module.PACE_FROM, 1.9, 2.1),
                                (2400, 20, 40), (3000, 59.9, 60), (3599, 60, 60)):
            h._recent.clear()
            h._recent.extend([now] * used)
            self.assertTrue(low <= h.pace() <= high, (used, h.pace()))
        h._recent.clear()
        h._recent.extend([now - 3700] * 3000)
        self.assertEqual(h.pace(), 0, "requests older than an hour don't count")


class ListedWakeTests(unittest.TestCase):
    """A Hub wake whose listing shows only Continue or settings zones moved costs no account or zone request."""

    def make(self):
        from unittest import mock
        from luma_connect_sync import sync as sync_module
        s = object.__new__(sync_module.Sync)
        s.hub = mock.Mock(requests=0)
        s.account = mock.Mock()
        s.account.activated.return_value = True
        s.engine = mock.Mock(_zones={"z-settings": {"seq": 9}})
        s.sessions = mock.Mock()
        s.sessions.take_arrived.return_value = False
        s.local = mock.Mock()
        s.events = []
        s.last = {"state": "up_to_date"}
        s.listed_seq = None
        s._listing = {"z-settings": 8}
        s.settings = lambda: {"enabled": True, "categories": {}}
        s.idle = lambda seq: False
        s.exclusive = mock.MagicMock()
        s._only_light_zones_changed = lambda: True
        s._record = lambda state, detail, **extra: {"state": state, **extra}
        return s

    def test_a_listed_light_wake_asks_nothing_more(self) -> None:
        s = self.make()
        s.list_zones(42)
        s.engine.refresh_zones.reset_mock()
        self.assertEqual(s.cycle(remote_seq=42)["state"], "up_to_date")
        s.account.refresh.assert_not_called()
        s.engine.refresh_zones.assert_not_called()
        s.sessions.refresh.assert_called_once()
        s.local.put.assert_any_call("cycle_seq", 42)

    def test_an_unlisted_wake_refreshes_the_account_first(self) -> None:
        s = self.make()
        s.account.refresh.side_effect = RuntimeError("asked")
        with self.assertRaises(RuntimeError):
            s.cycle(remote_seq=43)


class PeersChangedTests(ListedWakeTests):
    """Every finished cycle, light or full, tells Glide, Hop and Nearby when their zone moved. A device that restarts
    writes its offers in a full cycle: luma-hop kept the old key and refused that device until its own reload."""

    def full(self, before: dict, after: dict) -> list:
        s = self.make()
        s.engine.zone_id = lambda label: "z-" + label
        s.engine._zones = {zone: {"seq": seq} for zone, seq in after.items()}
        s._listing = dict(before)
        s._only_light_zones_changed = lambda: False
        s.account.refresh.return_value = "member"
        s.account.state.return_value = {"seq": 50}
        s.local.get.return_value = time.time()
        s.apps_cycle = None
        s._joins = s._cameras = s._publish_profile = lambda: None
        s.glide = s.hop = s.nearby = s.borrow = s.files = __import__("unittest.mock").mock.Mock()
        s._setting_categories = lambda: set()
        s._parts = lambda: []
        s.clipboard_on = lambda: False
        s.settings = lambda: {"enabled": True, "categories": {"apps": False, "app_data": False}}
        self.assertEqual(s.cycle(remote_seq=50)["state"], "up_to_date")
        self.assertEqual(s._listing, after)
        return [name for name, _args in s.events]

    def test_a_full_cycle_signals_the_zones_that_moved(self) -> None:
        from luma_connect_sync import borrow, files, glide, hop, nearby
        z = {"borrow": "z-" + borrow.ZONE, "files": "z-" + files.ZONE, "glide": "z-" + glide.ZONE, "hop": "z-" + hop.ZONE, "nearby": "z-" + nearby.ZONE}
        before = {z["borrow"]: 1, z["files"]: 1, z["glide"]: 1, z["hop"]: 1, z["nearby"]: 1, "z-apps": 1}
        self.assertEqual(self.full(before, {**before, z["hop"]: 2, "z-apps": 2}), ["HopPeersChanged"])
        self.assertEqual(self.full(before, {**before, z["glide"]: 2}), ["GlidePeersChanged"])
        self.assertEqual(self.full(before, {**before, z["nearby"]: 3}), ["NearbyPeersChanged"])
        self.assertEqual(self.full(before, {**before, z["borrow"]: 3}), ["BorrowPeersChanged"])
        self.assertEqual(self.full(before, {**before, z["files"]: 3}), ["FilesPeersChanged"])
        self.assertEqual(self.full(before, {**before, "z-apps": 2}), [], "other zones say nothing to the peer services")
        gone = dict(before)
        del gone[z["hop"]]
        self.assertEqual(self.full(before, gone), ["HopPeersChanged"], "a zone that went away moved too")

    def test_the_light_path_still_signals(self) -> None:
        from luma_connect_sync import hop
        s = self.make()
        s.engine.zone_id = lambda label: "z-" + label
        s._listing = {"z-" + hop.ZONE: 1}
        s.engine._zones = {"z-" + hop.ZONE: {"seq": 2}}
        s.list_zones(42)
        s.cycle(remote_seq=42)
        self.assertEqual([name for name, _args in s.events], ["HopPeersChanged"])


class OffersHeardTests(ListedWakeTests):
    """The long-poll tells Glide, Hop and Nearby of an offer that moved without waiting for a cycle: on a device that
    just joined, the first cycle installs apps for minutes, and luma-hop (SignedOut at its start) waited for it."""

    def setUp(self) -> None:
        from luma_connect_sync import glide, hop, nearby
        self.s = self.make()
        self.s.engine.zone_id = lambda label: "z-" + label
        self.s.engine.hub_seq = 60
        self.s.engine.listed_for = None
        self.s._signalled = None
        self.ids = {"z-" + glide.ZONE, "z-" + hop.ZONE, "z-" + nearby.ZONE}
        self.hop = "z-" + hop.ZONE

    def test_mid_cycle_the_offer_zones_are_listed_and_handed_to_the_reads(self) -> None:
        s = self.s
        s._listing = None                       # the first cycle of this process is still running
        s.last = {"state": "syncing"}
        s.engine._zones = {"z-settings": {"zone": "z-settings", "seq": 9}, self.hop: {"zone": self.hop, "seq": 3}}
        s.hub.get.return_value = {"zones": [{"zone": self.hop, "seq": 7}, {"zone": "z-settings", "seq": 12}]}
        s.offers_heard()
        s.hub.get.assert_called_once_with("zones")
        self.assertEqual(s.engine._zones[self.hop]["seq"], 7, "HopPeers fetches the new offer")
        self.assertEqual(s.engine._zones["z-settings"]["seq"], 9, "the cycle's own listing is left as it was")
        self.assertEqual([name for name, _ in s.events], ["HopPeersChanged"])
        s.events.clear()
        s.offers_heard()
        self.assertEqual(s.events, [], "told once")
        s._peers_changed({self.hop: 3})
        self.assertEqual(s.events, [], "the cycle's older listing says nothing new")

    def test_a_listing_for_this_sequence_is_not_asked_again(self) -> None:
        s = self.s
        s.engine.listed_for = 60
        s.engine._zones = {self.hop: {"zone": self.hop, "seq": 7}}
        s.offers_heard()
        s.hub.get.assert_not_called()
        self.assertEqual([name for name, _ in s.events], ["HopPeersChanged"], "first sight after the start: told")


class KeptConnectionTests(unittest.TestCase):
    """Requests on one thread share a connection; one the Hub closed while idle is replaced once, unseen."""

    def test_reuse_and_reconnect(self) -> None:
        import http.server
        from luma_connect_sync import hub as hub_module
        peers: list[tuple] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):  # noqa: N802
                peers.append(self.client_address)
                body = b'{"seq": 1}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                if len(peers) == 2:
                    self.close_connection = True      # the Hub drops it, unannounced, after the second answer

            def log_message(self, *_a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            h = hub_module.Hub(hub_module.Registration("d", "t" * 43, f"http://127.0.0.1:{server.server_address[1]}", "x"))
            h.get("account")
            h.get("account")
            self.assertEqual(len(peers), 2)
            self.assertEqual(peers[0], peers[1], "one connection for both")
            time.sleep(0.2)
            self.assertEqual(h.get("account"), {"seq": 1}, "sent again on a new connection")
            self.assertEqual(len(peers), 3)
            self.assertNotEqual(peers[2], peers[1])
        finally:
            server.shutdown()
            server.server_close()


class SlowLinkTests(unittest.TestCase):
    """A poor link (15 % loss, a ~14 s TLS handshake): one lost exchange is sent again, every failure is logged with
    its reason at most once a minute, and the status says the server can't be reached."""

    def serve(self, drop_first: int):
        import http.server
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):  # noqa: N802
                seen.append(self.path)
                if len(seen) <= drop_first:
                    import socket as _socket
                    self.connection.shutdown(_socket.SHUT_RDWR)   # the exchange is lost
                    self.close_connection = True
                    return
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, seen

    def hub(self, server):
        from luma_connect_sync import hub as hub_module
        return hub_module.Hub(hub_module.Registration("d", "t" * 43, f"http://127.0.0.1:{server.server_address[1]}", "x"))

    def test_a_lost_get_is_sent_again(self) -> None:
        from unittest import mock
        server, seen = self.serve(drop_first=1)
        with mock.patch("luma_connect_sync.hub.time.sleep"):
            self.assertEqual(self.hub(server).get("account"), {"ok": True})
        self.assertEqual(len(seen), 2)

    def test_failures_warn_with_a_reason_once_a_minute(self) -> None:
        from unittest import mock
        from luma_connect_sync.hub import Offline
        server, seen = self.serve(drop_first=100)
        h = self.hub(server)
        with mock.patch("luma_connect_sync.hub.time.sleep"), self.assertLogs("luma-connect-sync", "WARNING") as logs:
            for _ in range(3):
                with self.assertRaises(Offline) as raised:
                    h.get("account")
        self.assertIn("Can't reach Luma's server", str(raised.exception))
        self.assertEqual(len(logs.records), 1, "once a minute, not per failure")
        self.assertIn("GET /api/sync/v1/account", logs.output[0])
