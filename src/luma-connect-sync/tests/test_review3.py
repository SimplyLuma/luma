# SPDX-License-Identifier: Apache-2.0
"""Review 3 of app data sync. A red test is a finding; its docstring says what the person would lose or see."""
from __future__ import annotations
import contextlib
import unittest
from review3_rig import APP, DAY, TREES, World


class Move(unittest.TestCase):
    OLD = "97"

    def world(self, **versions):
        w = World(**versions)
        self.addCleanup(w.close)
        return w

    def test_control_update_both_one_changed(self):
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}, "doc": "1"}); w.round()
        self.assertEqual(w.now("Lap"), {"lib.db": ("a",), "doc": "1"})
        w.start("Desk", "new"); w.start("Lap", "new")
        w.use("Desk", {"lib.db": {"a", "b"}}); w.round()
        self.assertEqual(w.now("Lap"), w.now("Desk"))

    def test_work_sent_to_the_old_place_before_the_update_is_kept(self):
        """Lap's last evening before its update: in no folder, in no version, on no device."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.sync("Desk")
        w.use("Desk", {"lib.db": {"a", "desk"}}); w.sync("Desk")        # in the new place; Desk is switched off now
        w.use("Lap", {"lib.db": {"a", "lap"}}); self.assertEqual(w.sync("Lap"), "synced")      # in the old place
        w.start("Lap", "new"); w.round("Lap")
        w.round()
        everything = [w.now("Desk"), w.now("Lap"), *w.kept("Desk")]
        self.assertIn({"lib.db": ("a", "lap")}, everything)

    def test_second_change_of_an_old_device_is_taken_whoever_sees_it(self):
        """Only Lap (not updated yet) is used, but its second evening isn't in use anywhere: it sits in Other Versions."""
        w = self.world(Desk=self.OLD, Tab=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.start("Tab", "new"); w.round("Desk", "Tab")
        w.use("Lap", {"lib.db": {"a", "b"}}); w.sync("Lap"); w.sync("Desk"); w.sync("Tab"); w.round("Desk", "Tab")
        self.assertEqual(w.now("Tab"), {"lib.db": ("a", "b")})
        w.use("Lap", {"lib.db": {"a", "b", "c"}}); w.sync("Lap"); w.sync("Tab"); w.round("Desk", "Tab")
        self.assertEqual(w.now("Desk"), {"lib.db": ("a", "b", "c")})
        self.assertEqual(w.now("Tab"), {"lib.db": ("a", "b", "c")})

    def test_downgrade_and_forward_again(self):
        """Work done after going back to the older Luma is gone after the next update."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.start("Lap", "new")
        w.use("Desk", {"lib.db": {"a", "b"}}); w.round()
        w.start("Desk", self.OLD); w.round("Desk", times=2)
        self.assertEqual(w.now("Desk"), {"lib.db": ("a", "b")})
        w.use("Desk", {"lib.db": {"a", "b", "back"}}); w.sync("Desk"); w.round("Lap")
        w.start("Desk", "new"); w.round()
        self.assertIn({"lib.db": ("a", "b", "back")}, [w.now("Desk"), w.now("Lap"), *w.kept("Desk")])
        self.assertEqual(w.now("Desk"), w.now("Lap"))

    def test_work_in_plain_files_sent_to_the_old_place_before_the_update(self):
        """An app that keeps its library in a plain file: Lap's last evening before its update is in no folder and no version."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"library.json": "a"}); w.round()
        w.start("Desk", "new"); w.sync("Desk")
        w.use("Desk", {"library.json": "a desk"}); w.sync("Desk")                          # new place; then it's switched off
        w.use("Lap", {"library.json": "a lap"}); self.assertEqual(w.sync("Lap"), "synced")  # old place, "synced"
        w.start("Lap", "new"); w.round("Lap"); w.round()
        self.assertIn({"library.json": "a lap"}, [w.now("Desk"), w.now("Lap"), *w.kept("Desk")])

    def test_unchanged_database_is_no_change_after_the_update(self):
        """Lap, where nothing changed, says "now matches Desk, this device's version is kept", for every app with a database."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.use("Desk", {"lib.db": {"a", "desk"}}); w.sync("Desk")
        w.start("Lap", "new"); w.round()
        # 45 f: no version of the person's; the old place's "a" that Desk's first send replaced is kept automatically (45 a, h)
        self.assertEqual((w.kept("Lap", automatic=False), w.kept("Lap")), ([], [{"lib.db": ("a",)}]))

    def test_new_documents_beside_an_unchanged_database_are_combined(self):
        """Each device has one new document: Lap's vanishes from the app, it is only in Other Versions."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.use("Desk", {"desk.txt": "1"}); w.sync("Desk")
        w.start("Lap", "new"); w.use("Lap", {"lap.txt": "2"}); w.round()
        self.assertEqual(w.now("Desk"), {"lib.db": ("a",), "desk.txt": "1", "lap.txt": "2"})

    def test_old_device_alone_changed_is_taken_though_the_app_was_opened_here(self):
        """Desk only looked at the app. What Lap (older Luma) adds never reaches Desk: it goes to Other Versions."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.sync("Desk"); w.use("Desk", {}); w.sync("Desk")
        w.use("Lap", {"lib.db": {"a", "lap"}}); w.sync("Lap"); w.round("Desk")
        self.assertEqual(w.now("Desk"), {"lib.db": ("a", "lap")})

    def test_plain_second_change_of_an_old_device(self):
        """As above with a plain file and the app opened on Tab."""
        w = self.world(Desk=self.OLD, Tab=self.OLD, Lap=self.OLD)
        w.use("Desk", {"library.json": "a"}); w.round()
        w.start("Desk", "new"); w.start("Tab", "new"); w.round("Desk", "Tab")
        w.use("Tab", {}); w.sync("Tab")
        w.use("Lap", {"library.json": "a b"}); w.sync("Lap"); w.sync("Desk"); w.sync("Tab"); w.round("Desk", "Tab")
        self.assertEqual(w.now("Tab"), {"library.json": "a b"})
        w.use("Lap", {"library.json": "a b c"}); w.sync("Lap"); w.sync("Tab"); w.round("Desk", "Tab")
        self.assertEqual(w.now("Tab"), {"library.json": "a b c"})
        self.assertEqual(w.now("Desk"), {"library.json": "a b c"})

    def test_downgrade_plain(self):
        """Work done after going back to the older Luma, in a plain file."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"library.json": "a"}); w.round()
        w.start("Desk", "new"); w.start("Lap", "new")
        w.use("Desk", {"library.json": "a b"}); w.round()
        w.start("Desk", self.OLD); w.round("Desk", times=2)
        self.assertEqual(w.now("Desk"), {"library.json": "a b"})
        w.use("Desk", {"library.json": "a b back"}); w.sync("Desk")
        w.use("Lap", {"library.json": "a b lap"}); w.sync("Lap")        # Lap only knows the new place's state
        w.start("Desk", "new"); w.sync("Desk"); w.round()
        self.assertIn({"library.json": "a b back"}, [w.now("Desk"), w.now("Lap"), *w.kept("Desk")])
        self.assertEqual(w.now("Desk"), w.now("Lap"))

    def test_late_device_syncs(self):
        """A late device's first sync after the old place was emptied: the released code it runs stops once (AttributeError, can't
        be changed any more), and the next pass goes on."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.use("Desk", {"lib.db": {"a", "b"}}); w.sync("Desk")
        w.use("Lap", {"lib.db": {"a", "late"}})
        for _ in range(100):
            w.t += DAY; w.sync("Desk")
        self.assertIsNone(w.dev["Desk"].engine.zone(w.target("Desk").old_zone, create=False))
        with self.assertRaises(AttributeError):
            w.sync("Lap")
        w.sync("Lap"); w.start("Lap", "new"); w.round()
        self.assertEqual(w.now("Lap"), w.now("Desk"))
        self.assertIn({"lib.db": ("a", "late")}, [w.now("Desk"), *w.kept("Desk")])

    def test_late_device_replaces_nothing_newer(self):
        """Work of three months ago replaces what the person did today on the updated computer (that goes to Other Versions)."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.sync("Desk")
        w.use("Lap", {"lib.db": {"a", "three months ago"}})                 # offline then
        w.t += 80 * DAY
        w.sync("Desk"); w.use("Desk", {"lib.db": {"a", "today"}}); w.sync("Desk")
        self.assertIsNotNone(w.dev["Desk"].data.use_log.last(APP).at)       # its time is known
        w.sync("Lap"); w.round("Desk")                                      # Lap comes online, not updated yet
        self.assertEqual(w.now("Desk"), {"lib.db": ("a", "today")})

    def test_late_device_updated_after_the_old_place_was_emptied(self):
        """A device away for over 90 days: after its update this app and all after it never sync again, and the row says synced."""
        w = self.world(Desk=self.OLD, Tab=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.use("Desk", {"lib.db": {"a", "b"}}); w.round("Desk", "Tab")       # Lap is away from here on
        w.start("Desk", "new"); w.start("Tab", "new"); w.round("Desk", "Tab")
        for _ in range(100):
            w.t += DAY; w.sync("Desk")
        self.assertIsNone(w.dev["Desk"].engine.zone(w.target("Desk").old_zone, create=False))
        w.start("Lap", "new")
        errors = []
        for _ in range(4):
            try:
                w.sync("Lap")
            except Exception as error:
                errors.append(repr(error))
        self.assertEqual(errors, [], w.dev["Lap"].data.info(APP)["state"])

    def test_unsent_work_at_the_update(self):
        """What the person did on Lap right before its update is replaced by Desk's older state, where nothing changed; no notice."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.sync("Desk")                  # Desk only updates
        w.use("Lap", {"lib.db": {"a", "lap"}})                  # the app was open until the restart: not sent yet
        w.start("Lap", "new"); w.round()
        self.assertEqual(w.now("Lap"), {"lib.db": ("a", "lap")})

    def test_control_unsent_work_if_the_kind_is_not_compared(self):
        from unittest import mock
        with mock.patch("luma_connect_sync.appstate._same", lambda a, b: a is b if a is None or b is None else (a.digest, a.mode) == (b.digest, b.mode)):
            self.test_unsent_work_at_the_update()

    def test_old_place_emptied_then_a_late_device(self):
        """The late device's own work of the last evening before it was put away."""
        w = self.world(Desk=self.OLD, Lap=self.OLD)
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.start("Desk", "new"); w.use("Desk", {"lib.db": {"a", "b"}}); w.sync("Desk")
        w.use("Lap", {"lib.db": {"a", "late"}})      # never sent
        for _ in range(100):
            w.t += DAY; w.sync("Desk")
        w.use("Desk", {"lib.db": {"a", "b", "c"}}); w.sync("Desk")
        self.assertIsNone(w.dev["Desk"].engine.zone(w.target("Desk").old_zone, create=False))
        for _ in range(2):
            with contextlib.suppress(AttributeError):       # see test_late_device_syncs
                w.sync("Lap")
        w.round("Desk")
        w.start("Lap", "new"); w.round()
        self.assertIn({"lib.db": ("a", "late")}, [w.now("Desk"), w.now("Lap"), *w.kept("Desk")])
        self.assertEqual(w.now("Desk"), {"lib.db": ("a", "b", "c")})
        self.assertEqual(w.now("Desk"), w.now("Lap"))


class MoveFrom43(Move):
    OLD = "43"


@unittest.skipUnless("safe" in TREES, "LUMA_SAFE isn't given")
class MoveFromSafe(Move):
    OLD = "safe"


class LeftOut(unittest.TestCase):
    world = Move.world

    def test_device_files_taken_back(self):
        """A file the app kept on this device for a while and then syncs again: the other device's newer one is replaced."""
        w = self.world(Desk="new", Lap="new")
        w.use("Desk", {"notes.txt": "1", "doc": "x"}); w.round()
        w.globs["Desk"] = ["notes.txt"]; w.round()
        w.use("Lap", {"notes.txt": "lap, newer"}); w.round()
        w.globs["Desk"] = []; w.round()
        self.assertEqual(w.now("Lap")["notes.txt"], "lap, newer")

    def test_device_files_elsewhere_stay(self):
        """SetDeviceFiles on one device, on a file the other syncs: deletes nothing there."""
        w = self.world(Desk="new", Lap="new")
        w.use("Desk", {"notes.txt": "1", "doc": "x"}); w.round()
        w.globs["Desk"] = ["notes.txt"]; w.use("Desk", {"notes.txt": None, "doc": "y"}); w.round()
        self.assertEqual(w.now("Lap"), {"notes.txt": "1", "doc": "y"})

    def test_database_grows_too_large_and_shrinks(self):
        """A database over the limit for a while (the old place left it out): nothing of it is lost on either side."""
        for old in ("97", "43"):
            with self.subTest(old):
                w = self.world(Desk=old, Lap=old)
                w.use("Desk", {"lib.db": {"a"}, "cover1": "x"}); w.round()
                w.use("Desk", {"lib.db": {"a", *("g" * 900 + str(n) for n in range(300))}, "cover2": "y"}); w.round()
                big, small = w.now("Desk")["lib.db"], w.now("Lap").get("lib.db")
                self.assertEqual(small, None if old == "43" else ("a",))        # 43 itself deletes there what the other leaves out
                w.start("Desk", "new"); w.start("Lap", "new"); w.round()
                self.assertEqual(w.now("Desk")["lib.db"], big)
                self.assertEqual(w.now("Lap").get("lib.db"), small)
                w.use("Desk", {"lib.db": {"a", "small again"}})
                w.put("Desk", {"lib.db": None}); w.put("Desk", {"lib.db": {"a", "small again"}}); w.round()
                self.assertEqual(w.now("Lap")["lib.db"], ("a", "small again"))

    def test_open_version_twice_at_once(self):
        """Show Files pressed twice: both answers name the folder."""
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock
        w = self.world(Desk="new", Lap="new")
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.use("Lap", {"lib.db": {"a", "l"}}); w.use("Desk", {"lib.db": {"a", "d"}}); w.round()
        data = w.dev["Desk"].data
        with mock.patch.object(w.dev["Desk"].pkg.appdata, "targets", lambda *_a: {APP: w.target("Desk")}):
            ident = data.versions(APP)[0]["id"]
            with ThreadPoolExecutor(4) as pool:
                places = [job.result() for job in [pool.submit(data.open_version, APP, ident) for _ in range(4)]]
        self.assertEqual(len(set(places)), 1)

    def test_use_version_while_the_other_device_sent(self):
        """Use This Version on Desk before it heard of Lap's newest: Lap's is kept, the chosen one is everywhere."""
        from unittest import mock
        w = self.world(Desk="new", Lap="new")
        w.use("Desk", {"lib.db": {"a"}}); w.round()
        w.use("Lap", {"lib.db": {"a", "l"}}); w.use("Desk", {"lib.db": {"a", "d"}}); w.round()
        data = w.dev["Desk"].data
        w.use("Lap", {"lib.db": {"a", "d", "newest"}}); w.sync("Lap")
        w.t += 600
        with mock.patch.object(w.dev["Desk"].pkg.appdata, "targets", lambda *_a: {APP: w.target("Desk")}):
            data.use_version(APP, data.versions(APP)[0]["id"])
            w.round()
        self.assertEqual(w.now("Lap"), {"lib.db": ("a", "l")})
        self.assertEqual(w.now("Desk"), w.now("Lap"))
        self.assertIn({"lib.db": ("a", "d", "newest")}, w.kept("Desk"))


if __name__ == "__main__":
    unittest.main()
