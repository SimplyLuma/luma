# SPDX-License-Identifier: Apache-2.0
"""The move from the place older versions of Luma use: whose work is in use afterwards, and that nothing is in neither place.

Older versions run for real (LUMA_43, LUMA_97: review3_rig.py). Each test with a database and with a plain file."""
from __future__ import annotations
import functools
import importlib.util
import os
import unittest
from unittest import mock

from review3_rig import APP, DAY, TREES, World, package


def each(test):
    @functools.wraps(test)
    def run(self):
        for old in ("97", "43", *(["safe"] if "safe" in TREES else [])):
            for self.kind in ("db", "file"):
                with self.subTest(old=old, kind=self.kind):
                    test(self, old)
    return run


@unittest.skipUnless(os.environ.get("LUMA_43") and os.environ.get("LUMA_97"), "needs the older versions' code")
class OldPlace(unittest.TestCase):
    def world(self, **versions) -> World:
        w = World(**versions)
        self.addCleanup(w.close)
        return w

    def lib(self, *words) -> dict:
        return {"lib.db": set(words)} if self.kind == "db" else {"library.json": " ".join(sorted(words))}

    def has(self, *words) -> dict:
        return {"lib.db": tuple(sorted(words))} if self.kind == "db" else self.lib(*words)

    def record(self, w, d) -> dict:
        return w.dev[d].engine.get(w.target(d).zone, "old")[1]

    @each
    def test_the_first_device_only_moved(self, old):
        """What was sent to the old place after another device moved is in use: nobody worked there since."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.sync("Desk")
        w.use("Lap", self.lib("a", "lap")); w.sync("Lap")
        w.start("Lap", "new"); w.round("Lap"); w.round()
        # 45 f: no version of the person's; the new place's "a" that "a, lap" replaced is kept automatically (45 a)
        self.assertEqual([w.now("Desk"), w.now("Lap"), w.kept("Desk", automatic=False)], [self.has("a", "lap")] * 2 + [[]])

    @each
    def test_the_app_wrote_by_itself_on_the_first_device(self, old):
        """The person used the older Luma only: a file the app wrote elsewhere doesn't win."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.sync("Desk"); w.put("Desk", self.lib("a", "by itself")); w.sync("Desk")
        w.use("Lap", self.lib("a", "lap")); w.sync("Lap")
        w.start("Lap", "new"); w.round("Lap"); w.round()
        self.assertEqual([w.now("Desk"), w.now("Lap")], [self.has("a", "lap")] * 2)

    @each
    def test_the_app_wrote_by_itself_on_both(self, old):
        """Used on neither side: the account's state stays, whoever sent last (decision 2)."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round(); w.t += 100
        w.start("Desk", "new"); w.sync("Desk"); w.put("Desk", self.lib("a", "itself on desk")); w.sync("Desk")
        w.t += 100; w.put("Lap", self.lib("a", "itself on lap")); w.sync("Lap")
        w.round("Desk"); w.start("Lap", "new"); w.round()
        self.assertEqual([w.now("Desk"), w.now("Lap")], [self.has("a", "itself on desk")] * 2)

    @each
    def test_separate_documents_sent_to_both_places(self, old):
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", {**self.lib("a")}); w.round()
        w.start("Desk", "new"); w.use("Desk", {"desk.txt": "1"}); w.sync("Desk")
        w.use("Lap", {"lap.txt": "2"}); w.sync("Lap")
        w.start("Lap", "new"); w.round("Lap"); w.round()
        for d in ("Desk", "Lap"):
            self.assertEqual(w.now(d), {**self.has("a"), "desk.txt": "1", "lap.txt": "2"})

    @each
    def test_a_third_device_goes_on_from_what_was_settled(self, old):
        """Tab comes from a later old state than the one Lap settled; each evening is somewhere, and only once."""
        w = self.world(Desk=old, Lap=old, Tab=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.use("Desk", self.lib("a", "desk")); w.sync("Desk")
        w.use("Lap", self.lib("a", "lap")); w.sync("Lap"); w.sync("Tab")
        w.start("Lap", "new"); w.round("Lap")
        w.use("Tab", self.lib("a", "lap", "tab")); w.sync("Tab")
        w.start("Tab", "new"); w.round()
        self.assertEqual(w.now("Tab"), w.now("Desk")); self.assertEqual(w.now("Lap"), w.now("Desk"))
        every = [w.now("Desk"), *w.kept("Desk")]
        self.assertIn(self.has("a", "desk"), every)
        self.assertIn(self.has("a", "lap", "tab"), every)
        self.assertEqual(len(every), len({repr(one) for one in every}))

    @each
    def test_a_device_far_behind_is_no_side(self, old):
        """Lap was off while three old states came and went and changed nothing: no version of it, no notice."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        for word in "bcd":
            w.use("Desk", self.lib("a", word)); w.sync("Desk")
        w.open.add("Lap"); w.sync("Lap"); w.open.discard("Lap")             # it saw the newest, the app was open
        w.start("Desk", "new"); w.use("Desk", self.lib("a", "new")); w.sync("Desk")
        w.start("Lap", "new"); w.round()
        # 45 f: no version of the person's, no notice; what "a, new" replaced is kept automatically (45 a, h)
        self.assertEqual([w.now("Lap"), w.kept("Lap", automatic=False)], [self.has("a", "new"), []])

    @each
    def test_an_old_place_made_again_replaces_nothing(self, old):
        """Lap, with the older Luma, comes back after the old place was emptied and makes it again, from a state before
        the account's: what the account has, unchanged since the move, stays in use."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.use("Desk", self.lib("a", "b")); w.sync("Desk")                   # Lap never saw it
        w.start("Desk", "new"); w.use("Lap", self.lib("a", "late"))
        for _ in range(100):
            w.t += DAY; w.sync("Desk")
        self.assertIsNone(w.dev["Desk"].engine.zone(w.target("Desk").old_zone, create=False))
        for _ in range(2):
            try:
                w.sync("Lap")
            except AttributeError:          # the older code's own, once
                pass
        w.round("Desk")
        self.assertEqual(w.now("Desk"), self.has("a", "b"))
        w.start("Lap", "new"); w.round()
        self.assertEqual([w.now("Desk"), w.now("Lap")], [self.has("a", "b")] * 2)
        self.assertIn(self.has("a", "late"), w.kept("Desk"))

    @each
    def test_an_older_luma_for_a_while_leaves_no_version_twice(self, old):
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.start("Lap", "new"); w.use("Desk", self.lib("a", "b")); w.round()
        w.start("Desk", old); w.round("Desk", times=2)
        w.use("Desk", self.lib("a", "b", "back")); w.sync("Desk")
        w.use("Lap", self.lib("a", "b", "lap")); w.sync("Lap")
        w.start("Desk", "new"); w.round()
        every = [w.now("Desk"), *w.kept("Desk")]
        self.assertIn(self.has("a", "b", "back"), every); self.assertIn(self.has("a", "b", "lap"), every)
        self.assertEqual(len(every), len({repr(one) for one in every}))

    @each
    def test_an_older_luma_for_a_while_and_another_device_settled_it(self, old):
        """What Lap sent with the older Luma gave way on Desk: Lap goes on from the account's state, too."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Lap", "new"); w.use("Lap", self.lib("a", "b")); w.sync("Lap")
        w.start("Lap", "97"); w.use("Lap", self.lib("a", "b", "c")); w.round("Lap", "Desk")
        w.start("Desk", "new"); w.sync("Desk"); w.start("Lap", "new"); w.round()
        self.assertEqual(w.now("Desk"), w.now("Lap"))
        self.assertIn(self.has("a", "b", "c"), [w.now("Desk"), *w.kept("Desk")])

    @each
    def test_stopped_before_the_account_is_told(self, old):
        """The first device stops for good right after it sent its state: the second one's evening is still somewhere."""
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.use("Desk", self.lib("a", "desk"))
        with mock.patch.object(package("").appdata.AppData, "_tell_old", lambda *_a: None):
            w.sync("Desk")
        self.assertIsNone(self.record(w, "Desk"))
        w.use("Lap", self.lib("a", "lap")); w.sync("Lap"); w.start("Lap", "new"); w.round("Lap")
        every = [w.now("Lap"), *w.kept("Lap")]
        self.assertIn(self.has("a", "lap"), every); self.assertIn(self.has("a", "desk"), every)

    @each
    def test_a_sweep_leaves_the_old_list_of_files(self, old):
        w = self.world(Desk=old, Lap=old)
        w.use("Desk", self.lib("a")); w.round()
        w.start("Desk", "new"); w.sync("Desk")
        data, record = w.dev["Desk"].data, self.record(w, "Desk")
        w.use("Desk", {"more": "x"}); w.sync("Desk"); data.sweep(w.target("Desk"), force=True)
        self.assertEqual(set(data._files_then(w.target("Desk"), record)["files"]), {"lib.db" if self.kind == "db" else "library.json"})


@unittest.skipUnless(os.environ.get("LUMA_97") and importlib.util.find_spec("gi"), "needs the older version's code and gi")
class Accounts(unittest.TestCase):
    def test_changed_under_another_account_before_the_update(self):
        """The folder isn't as the own account left it, and no device of it has moved: its state in the old place comes back,
        what was made meanwhile is a kept copy, and the app syncs."""
        import test_review3_accounts as accounts
        u = accounts.Update("setUp"); self.addCleanup(u.doCleanups); u.setUp()
        u.case.file("f1", "a1"); u.case.sign_in(u.A); u.cycle()
        u.case.sign_in(u.B); u.cycle(); u.case.file("f1", "b")
        u.to(u.new); u.cycle = lambda: accounts.Update.cycle(u, 1)
        u.case.sign_in(u.A); u.cycle()
        self.assertEqual((u.row()["state"], u.case.file("f1")), ("synced", "a1"))
        self.assertIn("b", [path.read_text() for path in u.case.sync.appdata.versions_root.rglob("*") if path.is_file()])
        u.case.file("f1", "a2"); u.cycle(); u.cycle()
        self.assertEqual(u.row()["state"], "synced")
        self.assertIsNotNone(u.case.sync.engine.get(u.case.sync.appdata._target(accounts.APP).zone, "head")[1])

    def test_signed_in_anew_before_the_update(self):
        """The row handed to a new sign-in of the same account says "old:" already, with the older Luma, too: the account
        still hears which old state is settled."""
        import test_review3_accounts as accounts
        u = accounts.Update("setUp"); self.addCleanup(u.doCleanups); u.setUp()
        u.case.file("f1", "a1"); u.case.sign_in(u.A); u.cycle(); u.case.sign_in(u.A)
        u.to(u.new); u.case.sign_in(u.A); u.cycle(); u.cycle()
        data = u.case.sync.appdata
        target = data._target(accounts.APP)
        record, head = (data.engine.get(target.zone, name)[1] for name in ("old", "head"))
        self.assertEqual(record["old"], data.engine.get(target.old_zone, "head")[1]["snapshot"])
        self.assertEqual(head["old"], record["old"])
        self.assertEqual(set(data._files_then(target, record)["files"]), {"data", "data/f1"})


if __name__ == "__main__":
    unittest.main()
