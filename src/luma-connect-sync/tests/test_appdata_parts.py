# SPDX-License-Identifier: Apache-2.0
"""What a kept version decides about: the parts it names (the folder, each CPU's own files, the settings). What it doesn't
name stays as it is, whoever uses versions: use, offer, expiry. And every field of a record is one the checks know."""
from __future__ import annotations

import json
import sys
import typing
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_appdata_one_state as one  # noqa: E402
from luma_connect_sync import appdata, appdata_records as records  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402
from luma_connect_sync.appstate import Act, decide, Entry, State  # noqa: E402
from luma_connect_sync.appfiles import decided, names_files, part_of, passed_on, state_of  # noqa: E402

APP, DAY = one.APP, 86400
JUNK = (7, -1, 1.5, True, None, "x" * 40, "\udc80", [], [7], [None], [[]], ["/etc"], {}, {"a": 7})


def state(files=(), dconf=None, arch_files=None, **more) -> dict:
    out = {"v": 3, "app": APP, "owner": "o", "device": "d", "files": {rel: {"t": "f", "s": 1, "h": digest * 64, "m": 0o600, "mt": 1} for rel, digest in dict(files).items()},
           "arch_files": {cpu: {rel: {"t": "f", "s": 1, "h": digest * 64, "m": 0o700, "mt": 1, "arch": cpu} for rel, digest in rows.items()}
                          for cpu, rows in (arch_files or {}).items()}, "left_out": {}, "tied": [], "dconf": dconf or {}, "emptied": False, **more}
    return {**out, "state": state_of({**out, "state": ""}, None).id}


class Decided(unittest.TestCase):
    def test_a_folder_is_one_part(self) -> None:
        now = state({"doc": "a", "more": "b"}, {"/p/": "k=1"})
        out = decided(state({"doc": "c"}), now, now, "x86_64")
        self.assertEqual((set(out["files"]), out["dconf"]), ({"doc"}, {}))

    def test_settings_alone_say_nothing_about_files(self) -> None:
        now, version = state({"doc": "a"}, {"/p/": "k=1"}), state((), {"/p/": "k=2"})
        self.assertFalse(names_files(version))
        out = decided(version, now, now, "x86_64")
        self.assertEqual((out["files"], out["dconf"]), (now["files"], {"/p/": "k=2"}))
        gone = state((), {"/p/": "k=1"})        # the folder is missing here: as the account has it
        self.assertEqual(decided(version, gone, now, "x86_64")["files"], now["files"])

    def test_a_folder_the_person_emptied_is_named(self) -> None:
        now = state({"doc": "a"})
        self.assertEqual(decided(state(emptied=True), now, now, "x86_64")["files"], {})

    def test_emptied_isnt_not_held(self) -> None:
        """40: both without files and with the same settings, yet two states, also in their records."""
        settings = {"/p/": "k=1"}
        emptied, alone, now = state((), settings, emptied=True), state((), settings), state({"doc": "a"})
        self.assertNotEqual(emptied["state"], alone["state"])
        self.assertEqual([part_of(one) for one in (emptied, alone, now)], ["emptied", "settings", ""])
        self.assertEqual(decided(emptied, now, now, "x86_64")["files"], {})
        self.assertEqual(decided(alone, now, now, "x86_64")["files"], now["files"])
        unmarked = {key: one for key, one in alone.items() if key != "emptied"}         # no mark: not held
        self.assertEqual((part_of(unmarked), decided(unmarked, now, now, "x86_64")["files"]), ("settings", now["files"]))
        row = {"state": "a" * 32, "snapshot": "b" * 32, "manifest": [["c" * 64, 1]], "device": "d", "time": 1, "kept": 1, "winner": ""}
        self.assertEqual([records.read_version({**row, "size": size})["part"] for size in (0, 5)], ["settings", ""])

    def test_files_gone_while_the_settings_stay(self) -> None:
        """8: a folder emptied from outside is no change, whatever settings lie elsewhere."""
        one_, settings = Entry("x", 1, 0o600, "file"), {"dconf:/p/": Entry("k", 1, 0, "settings")}
        base = State("1", "", "a", None, {"doc": one_, **settings}, {})
        found = decide(base, State("2", "1", "b", None, settings, {}), base, app_open=False)
        self.assertEqual((found.act, found.reason), (Act.NOTHING, "missing-folder"))
        found = decide(base, State("2", "1", "b", None, settings, {}, True), base, app_open=False)
        self.assertEqual(found.act, Act.SEND)

    def test_the_files_of_a_cpu_it_never_knew(self) -> None:
        now = state({"doc": "a"}, arch_files={"aarch64": {"plugin.so": "b", "doc/in": "c"}, "x86_64": {"plugin.so": "d"}})
        out = decided(state({"doc": "e"}, arch_files={"x86_64": {"plugin.so": "f"}}), now, now, "x86_64")
        self.assertEqual({cpu: {rel: row["h"][0] for rel, row in rows.items()} for cpu, rows in out["arch_files"].items()},
                         {"x86_64": {"plugin.so": "f"}, "aarch64": {"plugin.so": "b"}})

    def test_what_it_says_it_left_out(self) -> None:
        now = state({"doc": "a", "here/only": "b"})
        self.assertIn("here/only", decided(state({"doc": "c"}, left_out={"here/only": "device"}), now, now, "x86_64")["files"])

    def large(self, digest: str, holder: str, rel: str = "big", **more) -> dict:
        """A state of ``d`` with a large file that is on ``holder``."""
        out = state({"doc": "a", rel: digest}, **more)
        out["files"][rel]["large"] = holder
        return out

    def test_a_large_file_it_never_had_stays_as_it_is(self) -> None:
        """40a: nothing but the version names the one it knows of."""
        version, none = {**self.large("b", "other"), "device": "maker"}, state({"doc": "c"})

        def big(here, account, held=()):
            row = decided(version, here, account, "x86_64", {digest * 64 for digest in held})["files"].get("big")
            return row and (row["h"][0], row.get("large"))
        mine, theirs, passed = self.large("e", "d"), self.large("f", "other"), self.large("b", "other")
        for name, here, account, held, want in (
                ("saved here, not sent yet", mine, none, "e", ("e", "d")),
                ("saved here, the account has another", mine, theirs, "e", ("e", "d")),
                ("on another device", theirs, theirs, "", ("f", "other")),
                ("another one since, not taken yet", passed, theirs, "", ("f", "other")),
                ("the very one", passed, passed, "", ("b", "other")),
                ("deleted since, not taken yet", passed, none, "", None),
                ("deleted since", none, none, "", None),
                ("deleted here, not sent yet", none, mine, "", None),
                ("small by now", state({"big": "e"}), state({"big": "e"}), "", ("e", None)),
                ("kept here for a version", mine, mine, "eb", ("b", "d")),
                ("the folder is missing", state(), theirs, "", ("f", "other"))):
            with self.subTest(name):
                self.assertEqual(big(here, account, held), want)
        renamed = self.large("b", "other", "disc")
        out = decided(version, renamed, renamed, "x86_64")["files"]
        self.assertEqual((out.get("big", {}).get("large"), "disc" in out), ("other", False))

    def test_a_large_file_it_had_or_left_out(self) -> None:
        now, theirs = self.large("e", "d"), {**self.large("b", "other"), "device": "other"}
        self.assertEqual(decided(theirs, now, now, "x86_64", {"e" * 64})["files"]["big"], theirs["files"]["big"])
        for why in ("unreadable", "device", "excluded"):
            for version in ({**theirs, "left_out": {"big": why}}, state({"doc": "c"}, left_out={"big": why})):
                with self.subTest(why, named="big" in version["files"]):
                    self.assertEqual(decided(version, now, state({"doc": "a"}), "x86_64", {"e" * 64})["files"]["big"], now["files"]["big"])

    def test_settings_alone_name_no_large_file_that_is_gone(self) -> None:
        version, here = state((), {"/p/": "k=2"}), self.large("b", "other")
        before = json.dumps(here)
        self.assertEqual(set(decided(version, here, state({"doc": "a"}), "x86_64")["files"]), {"doc"})
        self.assertEqual(json.dumps(here), before)

    def test_a_large_database_and_its_log_stay_together(self) -> None:
        version, now = {**self.large("b", "other", "x.db"), "device": "maker"}, self.large("e", "d", "x.db")
        now["files"]["x.db-wal"] = {**now["files"]["x.db"], "h": "f" * 64}
        out = decided(version, now, now, "x86_64", {"e" * 64, "f" * 64})["files"]
        self.assertEqual((out["x.db"]["h"][0], out["x.db-wal"]["h"][0]), ("e", "f"))

    def test_settings_before_version_3(self) -> None:
        now = state({"doc": "a"}, {"/p/": "k=1"})
        self.assertEqual(decided({**state({"doc": "c"}), "v": 2}, now, now, "x86_64")["dconf"], {"/p/": "k=1"})


class Versions(one.OneStateTests):
    def keep(self, device, files: dict, **more) -> str:
        """A version of ``device`` in the account."""
        target = device.target(APP)
        made = {**state({}, **more), "owner": target.owner, "app": APP, "device": device.name, "created": 1}
        for rel, data in files.items():
            made["files"][rel] = data
        made["state"] = state_of({**made, "state": ""}, None).id
        zone = device.engine.zone(target.zone)["zone"]
        device.appdata._keep_state(target, device.appdata.store_manifest(zone, made, None), winner="x", notice=False)
        return made["state"]

    def settings_alone(self, device) -> str:
        path = "/" + APP.replace(".", "/") + "/"
        return self.keep(device, {}, dconf={path: "[/]\nk=1\n"})

    def test_used_it_leaves_the_files(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        target, ident = self.a.target(APP), self.settings_alone(self.a)
        row, = self.a.appdata.versions(target)
        self.assertEqual((row["id"], row["part"]), (ident, "settings"))
        self.assertIsNone(self.a.appdata.other_state(target), "an app can't merge settings")
        with mock.patch.object(appdata, "dconf_load"):
            self.a.appdata.use_version(target, ident)
        self.assertEqual((target.folder / "data/doc").read_bytes(), b"1")
        self.sync(self.a, self.b)
        self.assertEqual((self.b.target(APP).folder / "data/doc").read_bytes(), b"1")

    def test_used_one_that_was_emptied_empties(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        target = self.a.target(APP)
        ident = self.keep(self.a, {}, dconf={"/" + APP.replace(".", "/") + "/": "[/]\nk=1\n"}, emptied=True)
        self.assertEqual([row["part"] for row in self.a.appdata.versions(target)], ["emptied"])
        self.assertIsNone(self.a.appdata.other_state(target))
        with mock.patch.object(appdata, "dconf_load"):
            self.a.appdata.use_version(target, ident)
            self.sync(self.a, self.b, self.a)
        self.assertEqual([path for device in (self.a, self.b) for path in device.target(APP).folder.rglob("*") if path.is_file()], [])

    def test_it_takes_no_place_of_one_with_files(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.b, "data/doc", b"of b"), self.used(self.b)
        self.put(self.a, "data/doc", b"of a"), self.used(self.a)
        self.sync(self.b, self.a, self.b)
        target = self.b.target(APP)
        whole = next(row["id"] for row in self.b.appdata.versions(target) if not row["part"])
        self.settings_alone(self.b)
        for row in self.b.appdata.versions(target):
            self.b.appdata.seen(target, row["id"])
        self.assertIsNone(next(row for row in self.b.appdata.versions(target) if row["id"] == whole)["until"])

    def test_a_large_file_the_chosen_version_lacks(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
            self.put(self.b, "data/doc", b"of b"), self.used(self.b)
            self.put(self.a, "data/game", b"g" * 5000), self.put(self.a, "data/doc", b"of a"), self.used(self.a)
            self.sync(self.b, self.a, self.b)
            target = self.b.target(APP)
            row = next(row for row in self.b.appdata.versions(target))
            self.b.appdata.use_version(target, row["id"])
            self.assertEqual(self.b.appdata.only_elsewhere(target), [])
            self.assertTrue(self.b.appdata.local_changed(target, self.b.appdata.base_manifest(target)))
            self.sync(self.b)
            head = self.b.appdata._head(target.zone)[1]
            self.assertNotIn("data/game", self.b.appdata.remote_manifest(target, head)["files"])
            self.assertNotIn("chosen", self.b.appdata.base_manifest(target))
            self.sync(self.a, self.b)
            self.assertEqual((self.a.target(APP).folder / "data/doc").read_bytes(), b"of b")
            self.assertTrue(any(row["only"] == 1 for row in self.a.appdata.versions(self.a.target(APP))), "the game is in the version that gave way")

    def test_a_version_while_a_file_cant_be_read(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.b, "data/doc", b"of b"), self.used(self.b)
        self.put(self.a, "data/doc", b"of a"), self.used(self.a)
        self.sync(self.b, self.a, self.b)
        target = self.b.target(APP)
        row = next(iter(self.b.appdata.versions(target)))
        self.put(self.b, "data/closed", b"x")
        (target.folder / "data/closed").chmod(0)
        with self.assertRaises(SyncStateError) as caught:
            self.b.appdata.use_version(target, row["id"])
        self.assertIn("data/closed", str(caught.exception))
        self.assertEqual(self.b.appdata.sync_app(target, quiet=True), "held")
        self.assertEqual((self.b.appdata.info(APP)["reason"], self.b.appdata.info(APP)["detail"]), ("unreadable", {"path": "data/closed"}))
        (target.folder / "data/closed").chmod(0o600)
        self.assertEqual(self.b.appdata.sync_app(target, quiet=True), "synced")


class Fields(one.OneStateTests):
    def test_each_field_has_its_rule(self) -> None:
        """Every field this version writes or names, of every record: none goes by its shape alone."""
        for shape, rules in ((records.StateRecord, records._STATE_FIELDS), (records.Head, records._HEAD), (records.VersionRecord, records._VERSION),
                             (records.OldRecord, records._OLD), (records.FileEntry, {**records._FILE_RULES, "t": 0, "to": 0, "p": 0, "pad": 0})):
            self.assertEqual(set(typing.get_type_hints(shape)) ^ set(rules), set(), shape.__name__)
        self.put(self.a, "data/doc", b"1"), self.sync(self.a, self.b)
        self.put(self.b, "data/doc", b"of b"), self.used(self.b)
        self.put(self.a, "data/doc", b"of a"), self.used(self.a)
        self.sync(self.b, self.a, self.b)
        zone = self.a.appdata._zone(self.a.target(APP))
        self.assertFalse(set(zone.head) - set(records._HEAD))
        for row in zone.versions.values():
            self.assertFalse(set(row) - set(records._VERSION))
        manifest = self.a.appdata.remote_manifest(self.a.target(APP), zone.head)
        self.assertFalse({key for key in manifest if not key.startswith("_")} - set(records._STATE_FIELDS))

    def test_junk_in_any_field_of_a_state(self) -> None:
        """It is refused, or it is something the rest can work with."""
        good = {**state({}), "tied": ["", "data"], "merged": ["a" * 32], "used": {"device": "d", "at": 1}, "parent": "", "created": 1}
        for name in {*records._STATE_FIELDS, "chosen", "_blobs", "_rows"}:
            for junk in JUNK:
                made = {**good, name: junk}
                try:
                    made["state"] = state_of({**made, "state": ""}, None).id if name != "state" else junk
                except Exception:           # nothing a device could have sent  # noqa: BLE001
                    made["state"] = good["state"]
                with self.subTest(name=name, junk=junk):
                    try:
                        out = records.read_state(json.dumps(made).encode(), app=APP, owner="o")
                    except records.BadRecord:
                        continue
                    self.assertIs(passed_on(out), out)
                    self.assertFalse([key for key in out if key.startswith("_")])
                    self.assertTrue(all(type(one) is str for key in ("tied", "merged") for one in out.get(key) or []))
                    state_of(out, None), decided(out, good, good, "x86_64"), records.write_state(out)

    def test_a_folder_whose_name_is_no_text(self) -> None:
        made = {**state({}), "tied": ["d\udcff"]}
        body = records.write_state(made)
        self.assertNotIn(b"udcff", body)
        self.assertEqual(records.read_state(body, app=APP, owner="o")["tied"], ["d\udcff"])

    def test_the_lists_of_the_hub(self) -> None:
        self.put(self.a, "data/doc", b"1"), self.sync(self.a)
        target = self.a.target(APP)
        for junk in ({"devices": 7}, {"devices": [7]}, {"devices": [{"device": "d", "last_seen_at": "x"}]}, {"usage": 7}, {"usage": {"quota_bytes": "x", "bytes": 1}}):
            with self.subTest(junk=junk), mock.patch.object(self.a.appdata, "account_state", lambda junk=junk: junk):
                self.assertIsNone(records.read_room(junk))
                self.assertEqual(self.a.appdata._devices(), {})
        with mock.patch.object(self.a.engine, "list_blobs", lambda _zone: [{"id": 7}]), self.assertRaises(appdata.SnapshotAborted):
            self.a.appdata.sweep(target, force=True)


if __name__ == "__main__":
    unittest.main()
