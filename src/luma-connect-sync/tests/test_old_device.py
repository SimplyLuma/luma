# SPDX-License-Identifier: Apache-2.0
"""Next to a device that stays on an older Luma, which can't say whether its app began anew, and after that one's update.
The older version runs for real (LUMA_97: review3_rig.py). Each test with a database and with plain files."""
from __future__ import annotations

import os
import shutil
import unittest
from unittest import mock

from luma_connect_sync import appdata, sync
from review3_rig import World


@unittest.skipUnless(os.environ.get("LUMA_43") and os.environ.get("LUMA_97"), "needs the older versions' code")
class OldDevice(unittest.TestCase):
    def world(self, kind: str) -> World:
        self.kind, w = kind, World(Old="97", New="new")
        self.addCleanup(w.close)
        w.use("Old", self.lib(*"abcdefgh")); w.round(); w.round()
        self.assertEqual(w.now("New"), self.has(*"abcdefgh"))
        return w

    def lib(self, *words) -> dict:
        return {"lib.db": set(words)} if self.kind == "db" else {**{f"{word}.txt": word for word in words}, "library.json": " ".join(sorted(words))}

    def has(self, *words) -> dict:
        return {"lib.db": tuple(sorted(words))} if self.kind == "db" else self.lib(*words)

    def test_what_it_sends_is_taken(self):
        for kind in ("db", "file"):
            with self.subTest(kind=kind):
                w = self.world(kind)
                for more in ("i", "ij", "ijk"):
                    w.use("Old", self.lib(*"abcdefgh", *more)); w.round()
                    self.assertEqual(w.now("New"), self.has(*"abcdefgh", *more))

    def test_a_library_that_is_another_one_is_taken_and_stays(self):
        """Most of it is others now, in one that goes on: taken, not mistaken here for an app that began anew. What was here is a version."""
        w = self.world("db")
        w.use("Old", self.lib(*"ijklmnopq", *"abcdefgh")); w.use("Old", self.lib(*"ijklmnopq")); w.round(); w.round()
        self.assertEqual(w.now("New"), self.has(*"ijklmnopq"))

    def test_started_over_there_and_updated_later(self):
        for kind in ("db", "file"):
            with self.subTest(kind=kind):
                w = self.world(kind)
                w.use("Old", self.lib(*"abcdefgh", "i")); w.round()      # how the app writes is known by one change
                shutil.rmtree(w.target("Old").folder)
                w.use("Old", self.lib("z")); w.round(); w.round()
                self.assertEqual(w.now("New"), self.has(*"abcdefgh", "i"), "an app that began anew takes nothing away here")
                self.assertIn(self.has("z"), w.kept("New"), "and what it has is a version")
                w.use("Old", self.lib("z", "y")); w.round()
                w.use("New", self.lib(*"abcdefgh", "i", "n")); w.round()
                self.assertEqual(w.now("New"), self.has(*"abcdefgh", "i", "n"))
                told = [row for row in w.dev["New"].data._versions(w.target("New")).values() if not row["seen"]]
                self.assertEqual(len(told), 1, "said once")
                w.start("Old", "new"); w.round("Old"); w.round()
                self.assertEqual([w.now("Old"), w.now("New")], [self.has(*"abcdefgh", "i", "n")] * 2)

    def test_a_new_database_beside_files_that_stayed(self):
        """The database was made new there, settings and cookies are as they were: not taken, what it holds is a version."""
        w, many = self.world("db"), [f"{n} {'made up ' * 20}" for n in range(200)]
        for n in range(3):
            w.use("Old", {"lib.db": set(many[:150 + n]), "settings": "size=3", "cookies": "cookies"}); w.round()
        for had in (many[:152], [*many[:152], "n"]):
            w.use("New", {"lib.db": set(had)}); w.round(); w.round()
        before = w.now("New")
        (w.target("Old").folder / "lib.db").unlink()
        w.use("Old", self.lib("z")); w.round(); w.round()
        self.assertEqual(w.now("New"), before)
        self.assertIn({**before, **self.has("z")}, w.kept("New"))
        w.start("Old", "new"); w.round("Old"); w.round()
        self.assertEqual([w.now("Old"), w.now("New")], [before] * 2)

    def test_an_app_that_writes_its_database_as_a_new_file(self):
        """Used here, the database is another file with other rows, as some apps save: that is a change, not an app that began
        anew. It goes out, nothing is taken back and nobody is asked."""
        w = self.world("db")
        w.use("New", {**self.lib(*"abcdefgh"), "doc": "doc", "more": "more"}); w.round()
        (w.target("New").folder / "lib.db").rename(w.root / "before")
        w.use("New", self.lib(*"stuvwxyz")); w.round()
        self.assertEqual(w.now("New"), {**self.has(*"stuvwxyz"), "doc": "doc", "more": "more"})

    def test_said_once_for_the_device(self):
        """State() names the device, whatever number of apps it has; one that says it has the new version isn't named."""
        rows = [{"device": f"d-{name}", "name": name, "state": "member", "last_seen_at": 0} for name in ("Here", "Dell", "Tablet")]
        said = {f"{sync.PRESENCE}d-Dell": (1, {"apps": ["a:1", "b:1", "c:1"]}, ""), f"{sync.PRESENCE}d-Tablet": (1, {"apps": ["a:1"], "app_data": appdata.PLACE}, "")}
        one = mock.Mock(hub=mock.Mock(device="d-Here"), settings=lambda: {"categories": {}}, **{
            "account.state.return_value": {"devices": rows}, "account.known_state.return_value": {}, "engine.all.return_value": said, "appdata.now.return_value": 10 ** 9})
        for name in ("_member_devices", "_older_luma", "_older_devices"):
            setattr(one, name, getattr(sync.Sync, name).__get__(one))
        self.assertEqual(sync.Sync._older_names(one), ["Dell"])
        said[f"{sync.PRESENCE}d-Dell"][1]["app_data"] = appdata.PLACE
        self.assertEqual(sync.Sync._older_names(one), [])

    def test_nobody_says_synced_for_it(self):
        w = self.world("file")
        data, target = w.dev["New"].data, w.target("New")
        data.older_devices = lambda: ["Old"]
        self.assertEqual(data._words(target, data.info(target.app)), ("held", "older-device", {"device": "Old", "devices": ["Old"]}))
        data.older_devices = lambda: []
        self.assertEqual(data._words(target, data.info(target.app))[0], "synced")


if __name__ == "__main__":
    unittest.main()
