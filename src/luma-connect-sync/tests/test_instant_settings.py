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
        self.watcher.watch_settings({URI[0]: {URI[1], "picture-uri-dark"}})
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

    def test_a_burst_is_one_send_after_300_ms_of_quiet(self) -> None:
        start = time.monotonic()
        for n in range(5):
            self.write("picture-uri", f"'file:///home/me/{n}.jpg'")
            self.wait(0.1)
        last = time.monotonic()
        self.wait(0.6)
        self.assertEqual(len(self.calls), 1, self.calls)
        at, names = self.calls[0]
        self.assertEqual(names, {NAME})
        self.assertGreaterEqual(at - last, Watcher.SETTLE - 0.15)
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
        self.wait(0.6)
        self.assertEqual(self.calls, [], "the echo of an apply never goes back out")
        self.write("picture-uri", "'file:///home/me/mine.jpg'")
        self.wait(0.6)
        self.assertEqual([names for _at, names in self.calls], [{NAME}])

    def test_same_value_and_unlisted_keys_are_no_change(self) -> None:
        self.write("picture-uri", "'file:///usr/share/backgrounds/luma/default.jxl'")
        self.write("not-synced", "7")
        self.wait(0.6)
        self.assertEqual(self.calls, [])

    def test_a_flapping_key_is_held_then_sent_once(self) -> None:
        self.watcher.FLAP_HOLD = 3.0
        for n in range(8):
            self.write("picture-uri", f"'file:///home/me/{n % 2}.jpg'")
            self.wait(0.45)                    # each change settles on its own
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
