# SPDX-License-Identifier: Apache-2.0
"""Other versions of an app's data: the only copy of a large file, what another device merged without having it, settings
that come with a folder, files beside a lock (contract 31b, 31c, 32, 33)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_appdata_one_state as one  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402
from luma_connect_sync.appstate import Act, Entry, State, decide  # noqa: E402

APP, DAY = one.APP, 86400


class KeptTests(one.OneStateTests):
    def replaced(self) -> dict:
        """B's state with a game too large to travel gives way to A's."""
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.b, "data/game", b"g" * 5000), self.put(self.b, "data/doc", b"of b"), self.used(self.b)
        self.put(self.a, "data/doc", b"of a"), self.used(self.a)
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.sync(self.b, self.a, self.b)
        row, = (row for row in self.b.appdata.versions(self.b.target(APP)) if not row["automatic"])     # 45 f: the person's; "1" is automatic (45 a)
        return row

    def test_a_copy_an_earlier_version_kept_of_a_whole_state(self) -> None:
        """Files, a database without its log, and the settings beside them: listed, used whole, and what it replaces is kept."""
        self.put(self.a, "data/lib.db", b"now"), self.put(self.a, "data/lib.db-wal", b"log of now"), self.sync(self.a)
        target, label = self.a.target(APP), "20261214-1200 A (replaced by another device)"
        kept = self.a.appdata.versions_root / APP / label
        (kept / "data").mkdir(parents=True)
        (kept / "data/lib.db").write_bytes(b"then"), (kept / ".luma-settings.json").write_text('{"/org/example/Boxes/": "[/]\\nkey=1\\n", "/other/": "x"}')
        row, = self.a.appdata.kept_versions(APP)
        self.assertEqual((row["label"], row["files"]), (label, ["data/lib.db", "settings"]))
        loaded = []
        with mock.patch.object(appdata, "dconf_paths", lambda _app: ["/org/example/Boxes/"]), mock.patch.object(appdata, "dconf_dump", lambda _path: "[/]\nkey=2\n"), \
                mock.patch.object(appdata, "dconf_load", lambda *row: loaded.append(row)):
            self.a.appdata.use_copy(target, label)
        self.assertEqual((self.files(self.a), loaded), ({"data/lib.db": b"then"}, [("/org/example/Boxes/", "[/]\nkey=1\n")]))
        self.assertEqual(sorted(name for row in self.a.appdata.kept_versions(APP) for name in row["files"]), ["data/lib.db", "data/lib.db-wal", "settings"])

    def test_the_only_copy_of_a_large_file_stays(self) -> None:
        row = self.replaced()
        target = self.b.target(APP)
        self.assertEqual((row["only"], row["until"]), (1, None))
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.b.appdata.seen(target, row["id"])
            for number in range(2):                     # newer versions of the same device
                self.put(self.b, "data/doc", b"b %d" % number), self.used(self.b)
                self.put(self.a, "data/doc", b"a %d" % number), self.used(self.a)
                self.sync(self.b, self.a, self.b)
            later = self.b.appdata.now() + 400 * DAY
            for device in (self.a, self.b):
                with mock.patch.object(device.appdata, "now", lambda: later), mock.patch.object(device.appdata, "_aged", lambda: True), \
                        mock.patch.object(appdata, "targets", lambda _d="", device=device: {APP: device.target(APP)}):
                    device.engine.refresh_zones(), device.engine.fetch(target.zone)
                    device.appdata.prune_versions()
            self.assertIn(row["id"], [one["id"] for one in self.b.appdata.versions(target)])
            place = self.b.appdata._large_place(target)
            self.assertEqual([path.read_bytes() for path in place.glob("*")], [b"g" * 5000])
            self.b.appdata.delete_version(target, row["id"])        # the person
            self.assertEqual(list(place.glob("*")) if place.is_dir() else [], [])

    def test_merged_elsewhere_without_the_large_file(self) -> None:
        row = self.replaced()
        other, target = self.a.target(APP), self.b.target(APP)
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            offered = self.a.appdata.other_state(other)
            self.assertEqual(offered["id"], row["id"])
            self.put(self.a, "data/doc", b"of both"), self.used(self.a)
            self.a.appdata.merged(other, row["id"])
            self.sync(self.a, self.b)
            self.assertIn(row["id"], self.b.appdata.base_manifest(target)["merged"])
            again = self.b.appdata.other_state(target)
            self.assertEqual((again or {}).get("id"), row["id"], "only this device can bring the game back")
            place = self.b.appdata.open_version(target, again["id"])
            self.assertEqual((place / "data/game").read_bytes(), b"g" * 5000)
            self.b.appdata.merged(target, row["id"])
            self.assertIsNone(self.b.appdata.other_state(target))
            self.assertIsNone(self.a.appdata.other_state(other))

    def test_settings_come_with_the_folder(self) -> None:
        """Stopped right after the swap: the settings are there before the folder is read."""
        store, here = {"a": "[/]\nk=0\n"}, [""]
        path = "/" + APP.replace(".", "/") + "/"

        class Killed(BaseException):
            pass

        def load(_path, text):
            if fail:
                raise Killed
            store[here[0]] = text
        fail: list[int] = []
        with mock.patch.object(appdata, "dconf_paths", lambda _a: [path]), mock.patch.object(appdata, "dconf_load", load), \
                mock.patch.object(appdata, "dconf_dump", lambda p: store.get(here[0], "")), \
                mock.patch.object(appdata, "dconf_state", lambda p: store.get(here[0], "")):
            def sync(name: str) -> None:
                here[:] = [name]
                self.sync(getattr(self, name))
            self.put(self.a, "data/doc", b"1"), sync("a"), sync("b")
            store["a"] = "[/]\nk=1\n"
            self.put(self.a, "data/doc", b"2"), self.used(self.a), sync("a")
            fail.append(1)
            with self.assertRaises(Killed):
                sync("b")
            self.assertIn("k=0", store["b"])
            fail.clear()
            sync("b")
            self.assertIn("k=1", store["b"])
            # 45 f: the stop leaves no version of the person's; "1", which A's send replaced, is an automatic one (45 a)
            self.assertEqual((self.files(self.b), [row for row in self.b.appdata.versions(self.b.target(APP)) if not row["automatic"]]), ({"data/doc": b"2"}, []))
            sync("a")
            self.assertIn("k=1", store["a"])

    def test_a_folder_with_too_much_in_it_holds_its_app(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.a, "/".join("d" * 70), b"deep")
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=True), "held")
        self.assertEqual(self.a.appdata.info(APP)["reason"], "too-much")
        self.assertEqual(self.files(self.b), {"data/doc": b"1"})

    def test_a_name_this_file_system_refuses_holds_the_app(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.a, "data/doc", b"2"), self.sync(self.a)
        with mock.patch.object(appdata.digests, "refused_name", lambda _folder, _rels: "data/a\udcff"):
            self.b.engine.refresh_zones(), self.b.engine.fetch(self.b.target(APP).zone)
            self.assertEqual(self.b.appdata.sync_app(self.b.target(APP), quiet=True), "held")
        self.assertEqual(self.b.appdata.info(APP)["detail"], {"what": "data/a\ufffd"})
        self.assertEqual(self.files(self.b), {"data/doc": b"1"})
        self.sync(self.b)
        self.assertEqual(self.files(self.b), {"data/doc": b"2"})

    def test_what_is_known_is_not_read_again(self) -> None:
        self.put(self.a, "data/big", b"x" * 100_000), self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/doc", b"2"), self.sync(self.a, self.b)
        read = self.b.appdata.digests.read_bytes
        self.put(self.a, "data/doc", b"3"), self.sync(self.a, self.b, self.b)
        self.assertLess(self.b.appdata.digests.read_bytes - read, 150_000 if sys.platform != "linux" else 110_000)     # at most the copy itself

    def test_files_beside_a_lock_are_not_combined(self) -> None:
        base = State("0", files={"db/data": Entry("1", 1, 0o600), "db/index": Entry("1", 1, 0o600)})
        ours = State("1", files={**base.files, "db/data": Entry("2", 1, 0o600)})
        theirs = State("2", files={**base.files, "db/index": Entry("2", 1, 0o600)})
        self.assertIs(decide(base, ours, theirs, app_open=False).act, Act.COMBINE)
        tied = State("2", files=theirs.files, tied=frozenset({"db"}))
        self.assertIsNot(decide(base, ours, tied, app_open=False).act, Act.COMBINE)
        self.put(self.a, "db/data", b"1"), self.put(self.a, "db/LOCK", b""), self.put(self.a, "doc", b"1")
        self.assertEqual(self.a.appdata.look(self.a.target(APP), None)["tied"], ["db"])


if __name__ == "__main__":
    unittest.main()
