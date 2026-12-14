# SPDX-License-Identifier: Apache-2.0
"""A device with the safety release (LUMA_SAFE: its real code) updates: the versions it kept on the disk are listed and can be
put back, and a state it refused because the app had begun anew there stays refused."""
from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from review3_rig import APP, DAY, TREES, World, package

PATH = "/org/example/App/"
LIBRARY = {"lib.db": set("abcdef"), "doc/one": "1" * 400, "doc/two": "2" * 400, "doc/three": "3" * 400, "note": "note"}
HAS = {**LIBRARY, "lib.db": tuple("abcdef")}
SIZE, OTHER = "[/]\nsize=12\ntheme='dark'\nfont='a'\n", "[/]\nsize=10\n"


@unittest.skipUnless("safe" in TREES and os.environ.get("LUMA_97"), "LUMA_SAFE isn't given")
class Update(unittest.TestCase):
    def setUp(self) -> None:
        self.again(LIBRARY)

    def again(self, files: dict, **more: str) -> None:
        self.settings: dict[str, str] = {}
        self.w = w = World(Desk="97", Lap="safe", **more)
        self.addCleanup(w.close)

        def load(path: str, dump: str) -> None:
            if path == PATH:
                self.settings[os.environ["HOME"]] = dump
        for tree in TREES.values():
            module = package(tree).appdata
            for name, value in (("dconf_dump", lambda path: self.settings.get(os.environ["HOME"], "") if path == PATH else ""), ("dconf_load", load),
                                ("dconf_paths", lambda _app: [PATH] if self.settings.get(os.environ["HOME"]) else [])):
                patch = mock.patch.object(module, name, value)
                patch.start(), self.addCleanup(patch.stop)
        self.set("Desk", SIZE)
        w.use("Desk", files), w.round()
        self.assertEqual((w.now("Lap"), self.get("Lap")), (w.now("Desk"), SIZE))

    def home(self, d: str) -> str:
        return str(self.w.root / d / "home")

    def set(self, d: str, dump: str) -> None:
        self.settings[self.home(d)] = dump

    def get(self, d: str) -> str:
        return self.settings.get(self.home(d), "")

    def anew(self, d: str, files: dict, dump: str = "") -> None:
        """The app is installed again and started."""
        shutil.rmtree(self.w.folder(d)), self.w.folder(d).mkdir()
        self.set(d, dump)
        self.w.use(d, files)

    def copies(self, d: str) -> dict[str, dict]:
        os.environ["HOME"] = self.home(d)
        data, root = self.w.dev[d].data, self.w.root / d / "versions" / APP
        rows = data.listed(self.w.target(d)) if self.w.version[d] == "new" else [{**row, "id": row["label"], "here": True} for row in data.kept_versions(APP)]
        return {row["id"]: {"settings" if rel == ".luma-settings.json" else rel: text for rel, text in self.w.read(root / row["id"]).items()} for row in rows if row.get("here")}

    def put_back(self, d: str, label: str) -> None:
        os.environ["HOME"] = self.home(d)
        self.w.dev[d].data.use_version(self.w.target(d), label)

    def notice(self, d: str) -> dict | None:
        os.environ["HOME"] = self.home(d)
        data, target = self.w.dev[d].data, self.w.target(d)
        return data._notice(target, data._versions(target))

    def everywhere(self, d: str) -> list[str]:
        """Every text that is in the app's folder, a kept version or a copy on this device."""
        w = self.w
        return [repr(one) for one in (w.now(d), *w.kept(d), *self.copies(d).values())] + [self.get(d)]

    def refused(self) -> None:
        self.anew("Desk", {"lib.db": {"new"}, "doc/begun": "begun"}, OTHER)
        self.w.sync("Desk"), self.w.sync("Lap")
        self.assertEqual((self.w.now("Lap"), self.get("Lap")), (HAS, SIZE))

    def test_what_was_kept_is_listed_and_put_back(self) -> None:
        w = self.w
        self.refused()
        before = self.copies("Lap")
        self.assertEqual(sorted(map(str, next(iter(before.values())).keys())), ["doc/begun", "lib.db", "settings"])
        w.start("Lap", "new")
        self.assertEqual(self.copies("Lap"), before)
        w.sync("Lap")
        self.assertEqual((self.copies("Lap"), w.now("Lap"), self.get("Lap")), (before, HAS, SIZE))
        with mock.patch.object(w.dev["Lap"].pkg.appdata, "targets", lambda *_a: {APP: w.target("Lap")}):
            row, = w.dev["Lap"].data.overview()
            w.dev["Lap"].data.prune_versions()
        self.assertEqual((row["versions"], self.copies("Lap")), (len(w.dev["Lap"].data.listed(w.target("Lap"))), before))
        label, = before
        self.assertTrue((Path(w.dev["Lap"].data.open_version(w.target("Lap"), label)) / "doc/begun").is_file())
        self.put_back("Lap", label)
        self.assertEqual((w.now("Lap"), self.get("Lap")), ({**HAS, "lib.db": ("new",), "doc/begun": "begun"}, OTHER))
        self.assertNotIn(label, self.copies("Lap"))
        replaced = [one for one in self.copies("Lap").values()]
        self.assertIn(("a", "b", "c", "d", "e", "f"), [one.get("lib.db") for one in replaced])
        self.assertTrue(any("settings" in one for one in replaced))
        w.round("Lap"), w.start("Desk", "new"), w.round()
        self.assertEqual([(w.now(d), self.get(d)) for d in ("Desk", "Lap")], [({**HAS, "lib.db": ("new",), "doc/begun": "begun"}, OTHER)] * 2)

    def test_settings_come_back_where_there_are_none(self) -> None:
        w = self.w
        self.refused()
        w.start("Lap", "new"), w.sync("Lap")
        label, = self.copies("Lap")
        self.set("Lap", "")
        self.put_back("Lap", label)
        self.assertEqual(self.get("Lap"), OTHER)

    def test_what_another_device_replaced(self) -> None:
        w = self.w
        w.start("Desk", "safe")                 # it says that it was changed in the folder that held it
        w.use("Desk", {"doc/one": "x", "doc/two": "y", "doc/three": None}), w.sync("Desk"), w.sync("Lap")
        before = self.copies("Lap")
        self.assertIn("3" * 400, repr(before))
        for d in ("Lap", "Desk"):
            w.start(d, "new")
        w.round()
        self.assertEqual(self.copies("Lap"), before)
        self.assertNotIn("doc/three", w.now("Lap"))
        label = next(label for label, files in before.items() if "doc/three" in files)
        self.put_back("Lap", label), w.round()
        for d in ("Desk", "Lap"):
            self.assertEqual(w.now(d)["doc/three"], "3" * 400)
        self.assertIn("'doc/one': 'x'", repr([*w.kept("Desk"), *self.copies("Lap").values()]))

    def test_delete_one(self) -> None:
        w = self.w
        self.refused(), w.start("Lap", "new"), w.sync("Lap")
        label, = self.copies("Lap")
        os.environ["HOME"] = self.home("Lap")
        w.dev["Lap"].data.delete_version(w.target("Lap"), label)
        self.assertEqual(self.copies("Lap"), {})

    def test_refused_before_the_update(self) -> None:
        """Lap sent its data again; Desk, in any version, hasn't got it yet, or has."""
        for first in ("Lap", "Desk"):
            for got in (False, True):
                for used in (False, True):
                    with self.subTest(first=first, got=got, used=used):
                        self.doCleanups(), self.setUp()
                        w = self.w
                        self.refused()
                        if got:
                            w.sync("Desk")
                        if used:
                            w.use("Desk", {"doc/more": "more"})
                        for d in (first, *({"Lap", "Desk"} - {first})):
                            w.start(d, "new"), w.sync(d), w.sync(d)
                        w.round()
                        self.assertEqual(w.now("Desk"), w.now("Lap"))
                        self.assertEqual({rel: text for rel, text in w.now("Lap").items() if rel in HAS}, HAS)
                        self.assertEqual((self.get("Desk"), self.get("Lap")), (SIZE, SIZE))
                        for text in ("begun", *(["more"] if used else [])):
                            self.assertIn(text, " ".join(self.everywhere("Lap") + self.everywhere("Desk")), "gone")

    def test_begun_anew_and_not_judged_yet(self) -> None:
        """The state was sent, and Lap updates before it looked at it."""
        for used in (False, True):
            with self.subTest(used):
                self.doCleanups(), self.setUp()
                w = self.w
                self.anew("Desk", {"lib.db": {"new"}, "doc/begun": "begun"}, OTHER)
                w.sync("Desk")
                if used:
                    w.use("Lap", {"note": "note 2"})
                w.start("Lap", "new"), w.round("Lap")
                want = {**HAS, **({"note": "note 2"} if used else {})}
                self.assertEqual((w.now("Lap"), self.get("Lap")), (want, SIZE))
                self.assertIn("begun", repr(w.kept("Lap")))
                w.use("Desk", {"doc/more": "more"}), w.sync("Desk"), w.round("Lap")
                self.assertEqual(w.now("Lap"), want)
                w.start("Desk", "new"), w.round()
                self.assertEqual([w.now("Desk"), w.now("Lap")], [want] * 2)
                self.assertIn("more", repr(w.kept("Lap")))

    def test_what_was_made_after_it_began_anew_is_added(self) -> None:
        """Lap has the new version and left it apart, and goes on. Desk gets the account's data; its own new file is added where
        nothing conflicts, else what is there is kept as a version."""
        text = {"lib.txt": "library " * 99, **{rel: one for rel, one in LIBRARY.items() if rel != "lib.db"}}
        for conflict in (False, True):
            with self.subTest(conflict):
                self.doCleanups(), self.again(text)
                w = self.w
                w.t += 3 * DAY
                w.use("Desk", {"note": "note 1"}), w.round()        # the other files lasted
                w.start("Lap", "new"), w.sync("Lap")
                self.anew("Desk", {"lib.txt": "new", "doc/begun": "begun"}), w.sync("Desk"), w.round("Lap")
                w.use("Lap", {"note": "note 2"}), w.round("Lap")
                w.use("Desk", {"doc/more": "more", **({"lib.txt": "new and newer"} if conflict else {})})
                if conflict:
                    w.sync("Desk"), w.round("Lap")
                has = {**text, "note": "note 2"}
                self.assertEqual(w.now("Lap"), has)
                w.start("Desk", "new"), w.round()
                want = {**has, **({} if conflict else {"doc/more": "more"})}
                self.assertEqual([w.now("Desk"), w.now("Lap"), self.get("Desk"), self.get("Lap")], [want, want, SIZE, SIZE])
                self.assertIn("begun", repr(w.kept("Lap")))
                self.assertIn("more", repr([w.now("Lap"), *w.kept("Lap")]))

    def test_data_sent_again_is_the_accounts(self) -> None:
        """Tab has the new version and left apart what Desk began anew with. Lap, not updated yet, gave the account its data
        again and goes on: that arrives on Tab, and from then on as before."""
        self.doCleanups(), self.again(LIBRARY, Tab="safe")
        w = self.w
        w.start("Tab", "new"), w.sync("Tab")
        self.anew("Desk", {"lib.db": {"new"}}), w.sync("Desk"), w.round("Tab")
        w.sync("Lap"), w.round("Tab")
        self.assertEqual((w.now("Tab"), self.get("Tab")), (HAS, SIZE))
        for text in ("2", "3"):
            w.use("Lap", {"note": text}), w.sync("Lap"), w.round("Tab")
            self.assertEqual(w.now("Tab"), {**HAS, "note": text})
        self.assertIsNone(self.notice("Tab"))
        w.use("Lap", {"note": "4"}), w.start("Lap", "new"), w.round("Lap", "Tab")
        self.assertEqual([w.now("Lap"), w.now("Tab")], [{**HAS, "note": "4"}] * 2)
        w.start("Desk", "new"), w.round()
        self.assertEqual([w.now("Desk"), self.get("Desk")], [{**HAS, "note": "4"}, SIZE])

    def test_what_it_sent_before_it_began_anew_and_nobody_saw(self) -> None:
        """Desk sent its work, then the app began anew there and that was sent, once or twice, before Lap looked: the work is a
        version, and there is one notice for it."""
        for first in (True, False):                     # whether Lap has a state in the new place already
            for more in (False, True):
                with self.subTest(first=first, more=more):
                    self.doCleanups(), self.setUp()
                    w = self.w
                    w.start("Lap", "new")
                    if first:
                        w.sync("Lap")
                    w.use("Desk", {"doc/work": "never seen"}), w.sync("Desk")
                    self.anew("Desk", {"lib.db": {"new"}, "doc/begun": "begun"}), w.sync("Desk")
                    if more:
                        w.use("Desk", {"doc/begun": "begun more"}), w.sync("Desk")
                    w.round("Lap")
                    self.assertEqual(w.now("Lap"), HAS)
                    self.assertIn({**HAS, "doc/work": "never seen"}, w.kept("Lap"))
                    self.assertIn("begun", repr(w.kept("Lap")))
                    rows = w.dev["Lap"].data._versions(w.target("Lap")).values()
                    self.assertEqual(sum(not row["seen"] for row in rows), 1)
                    w.start("Desk", "new"), w.round()
                    self.assertEqual([w.now("Desk"), w.now("Lap")], [HAS] * 2)

    def test_the_update_stopped_half_a_copy(self) -> None:
        w = self.w
        half = w.root / "Lap/versions" / APP / ".new-0badcafe"
        half.mkdir(parents=True), (half / "x").write_text("x")
        w.start("Lap", "new")
        self.assertEqual(self.copies("Lap"), {})
        with mock.patch.object(w.dev["Lap"].pkg.appdata, "targets", lambda *_a: {APP: w.target("Lap")}):
            w.dev["Lap"].data.prune_versions()
            self.assertTrue(half.is_dir())
            w.t = half.stat().st_ctime + 2 * 86400
            w.dev["Lap"].data.prune_versions()
        self.assertFalse(half.exists())


if __name__ == "__main__":
    unittest.main()
