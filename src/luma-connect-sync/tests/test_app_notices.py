# SPDX-License-Identifier: Apache-2.0
"""The notice when an app opens on the device whose state was replaced (app_notices.py), and who may answer it."""
from __future__ import annotations

import time
import types
import unittest
import unittest.mock as mock
from contextlib import nullcontext

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import GLib
    from luma_connect_sync import service as service_module
except (ImportError, ValueError):
    GLib = None

from luma_connect_sync import quiet
from luma_connect_sync.app_notices import AppNotices, words
from luma_connect_sync.appdata_fake import DAY, FakeAppData

NOW = int(time.time())
GAME, SKETCHES = "com.openlator.OpenLator", "org.example.Sketches"


class Words(unittest.TestCase):
    def test_the_design_s_sentences(self):
        at = time.mktime((2026, 12, 10, 15, 0, 0, 0, 0, -1))
        row = {"app": GAME, "name": "OpenLator", "notice": {"kind": "replaced", "id": "v", "device": "Zenbook", "time": at}}
        self.assertEqual(words(row, at + 3 * DAY), ("OpenLator now matches Zenbook", "This device’s version from 10 December is kept."))
        self.assertIn("from yesterday is", words(row, at + DAY)[1])
        self.assertIn("from earlier today is", words(row, at - 60)[1])
        row["notice"] = {"kind": "both-open", "id": "b", "devices": ["Zenbook", "Surface"]}
        self.assertEqual(words(row), ("OpenLator is open on both Zenbook and Surface.", ""))
        for unknown in (None, {"kind": "later", "id": "x"}):
            self.assertIsNone(words({**row, "notice": unknown}))


class Notices(unittest.TestCase):
    def setUp(self):
        self.data, self.open, self.shown, self.hidden, self.opened = FakeAppData(now=NOW), {GAME}, [], [], []
        self.signed_in = True

        def show(app, title, body, actions, replaces):
            self.shown.append((app, title, [key for key, _word in actions]))
            return len(self.shown)
        self.notices = AppNotices(lambda: self.data if self.signed_in else None, self.data.use_version, self.data.seen, show,
                                  self.hidden.append, self.opened.append, lambda app: app in self.open)

    def answer(self, notification, action):
        self.notices.answered(*self.notices.take(notification), action)

    def test_ok_is_seen_and_never_shown_again(self):
        self.notices.opened({GAME})
        self.assertEqual(self.shown, [(GAME, "OpenLator now matches Zenbook", ["use", "ok"])])
        self.notices.opened({GAME})
        self.assertEqual(len(self.shown), 1)            # it is still on the screen
        self.answer(1, "ok")
        self.assertEqual(self.data.calls, [("seen", GAME, "v-games-1")])
        self.notices.opened({GAME})
        self.assertEqual(len(self.shown), 1)

    def test_one_that_went_by_comes_back_the_next_time(self):
        self.notices.opened({GAME})
        self.notices.closed_notice(1)
        self.assertIsNone(self.notices.take(1))
        self.assertEqual(self.data.calls, [])
        self.notices.opened({GAME})
        self.assertEqual(len(self.shown), 2)

    def test_the_version_is_used_once_the_open_app_is_closed(self):
        self.notices.opened({GAME})
        self.answer(1, "use")
        self.assertEqual(self.data.calls, [])
        self.assertEqual(self.shown[-1], (GAME, "Close OpenLator to use this version", []))
        self.notices.changed(GAME)
        self.assertEqual(len(self.shown), 2)            # no second question meanwhile
        self.open.clear()
        self.notices.closed({GAME, "org.projectluma.Tide"})
        self.assertEqual(self.data.calls, [("use", GAME, "v-games-1")])
        self.notices.closed({GAME})
        self.assertEqual(len(self.data.calls), 1)

    def test_a_version_that_is_gone_by_then_says_so(self):
        self.notices.opened({GAME})
        self.answer(1, "use")
        self.data.delete_version(GAME, "v-games-1")
        self.open.clear()
        self.notices.closed({GAME})
        self.assertEqual(self.shown[-1][1], "OpenLator wasn’t changed")

    def test_answered_elsewhere_leaves_the_screen(self):
        self.notices.opened({GAME})
        self.data.seen(GAME, "v-games-1")
        self.notices.changed(SKETCHES)
        self.assertEqual(self.hidden, [])
        self.notices.changed(GAME)
        self.assertEqual(self.hidden, [1])

    def test_two_devices_is_said_while_the_app_is_open(self):
        self.notices.changed(SKETCHES)
        self.assertEqual(self.shown, [])
        self.open.add(SKETCHES)
        self.notices.changed(SKETCHES)
        self.assertEqual(self.shown, [(SKETCHES, "Sketches is open on both Zenbook and Surface.", ["ok"])])

    def test_a_click_opens_connect_and_signed_out_shows_nothing(self):
        self.notices.opened({GAME})
        self.answer(1, "default")
        self.assertEqual((self.opened, self.data.calls), ([GAME], []))
        self.signed_in = False
        self.notices.opened({GAME, SKETCHES})
        self.assertEqual(len(self.shown), 1)


class Opening(unittest.TestCase):
    def test_the_watcher_says_once_that_an_app_opened(self):
        opened, native = [], {"org.projectluma.Notes"}
        watcher = quiet.Watcher(on_opened=lambda apps: opened.append(set(apps)))
        with mock.patch.object(quiet, "running_native", lambda: set(native)), mock.patch.object(quiet, "running_store_apps", set), \
                mock.patch.object(quiet, "installed_stamp", lambda: watcher._installed), \
                mock.patch.object(quiet, "runtime_dir", lambda: quiet.Path("/nonexistent")):
            for now in ({"org.projectluma.Notes"}, {"org.projectluma.Notes", "x"}, set(), {"x"}):
                native.clear()
                native.update(now)
                watcher.poll()
                watcher.poll()
        self.assertEqual(opened, [{"org.projectluma.Notes"}, {"x"}, {"x"}])


@unittest.skipIf(GLib is None, "needs GLib")
class Answers(unittest.TestCase):
    def test_only_the_notification_server_answers(self):
        patch = mock.patch.object(service_module, "make_apps", lambda: (None, None))
        patch.start()
        self.addCleanup(patch.stop)
        service, data = service_module.Service(), FakeAppData(now=NOW)
        service._sync = types.SimpleNamespace(appdata=data, exclusive=nullcontext, events=[], apps_binding=None, emit=lambda *_a: None)
        service.pool = types.SimpleNamespace(submit=lambda call, *args: call(*args))
        notified = []

        def call_sync(_bus, _path, _interface, method, values, *_rest):
            if method == "Notify":
                notified.append(values.unpack())
                return GLib.Variant("(u)", (7,))
            return GLib.Variant("(s)", (":1.5",))
        service.connection = types.SimpleNamespace(call_sync=call_sync, call=lambda *_a: None)
        service.watcher.on_opened({GAME})
        self.assertEqual(notified[0][5], ["default", "", "use", "Use This Version", "ok", "OK"])
        answer = GLib.Variant("(us)", (7, "ok"))
        service._offer_answered(None, ":1.9", "", "", "", answer)
        self.assertEqual(data.calls, [])
        service._offer_answered(None, ":1.5", "", "", "", answer)
        self.assertEqual(data.calls, [("seen", GAME, "v-games-1")])


if __name__ == "__main__":
    unittest.main()
