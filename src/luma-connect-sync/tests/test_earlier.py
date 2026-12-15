# SPDX-License-Identifier: Apache-2.0
"""A state that another one took the place of is found in the account, in either place, and becomes a kept version."""
from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from unittest import mock

import test_oldplace
from luma_connect_sync import appdata, cli, earlier
from luma_connect_sync.account import SyncStateError
from review3_rig import APP, World


class NewPlace(unittest.TestCase):
    def setUp(self) -> None:
        self.w = World(Desk="new", Lap="new")
        self.addCleanup(self.w.close)
        for text in ("one", "two", "three"):
            self.w.use("Desk", {"note": text, "other": "same"})
            self.w.round()
        self.automatic_swept()

    def automatic_swept(self) -> None:
        """Each state another one replaced is an automatic version first (45 a); here the sweep of 45 d took their records, and
        their pieces stay until the next sweep: the states the account has in its pieces alone, which most of this file is about."""
        data, target = self.w.dev["Desk"].data, self.w.target("Desk")
        for state, row in list(data._versions(target).items()):
            if row.get("auto"):
                data._forget_version(target, state)
        for d in ("Desk", "Lap"):
            self.w.dev[d].engine.refresh_zones(), self.w.dev[d].engine.fetch(self.w.target(d).zone)

    def account(self, d: str = "Lap") -> earlier.Earlier:
        os.environ["HOME"] = str(self.w.root / d / "home")
        return earlier.Earlier(self.w.dev[d].data, self.w.target(d))

    def names(self, d: str = "Lap") -> dict[str, str]:
        return {self.w.dev[one].hub.device: one for one in self.w.version}

    def test_found_fetched_used(self) -> None:
        w, account = self.w, self.account()
        rows = account.rows(self.names())
        self.assertEqual([(row["from"], row["files"], row["bytes"]) for row in rows], [("Desk", 2, 7)] * 2)
        state = rows[1]["state"]
        self.assertEqual(account.keep(state, self.names()), state)
        self.assertEqual(account.keep(state, self.names()), state)
        self.assertEqual([row["state"] for row in account.rows({})], [rows[0]["state"]], "what is kept isn't listed")
        self.assertEqual((w.now("Lap")["note"], w.kept("Desk"), w.kept("Lap")), ("three", *[[{"note": "one", "other": "same"}]] * 2))
        row, = w.dev["Lap"].data.versions(w.target("Lap"))
        self.assertEqual((row["device"], row["seen"]), ("Desk", True))
        self.assertIsNone(w.dev["Desk"].data._notice(w.target("Desk"), w.dev["Desk"].data._versions(w.target("Desk"))))
        self.assertIsNone(w.dev["Desk"].data.other_state(w.target("Desk")), "no app merges it by itself")
        w.dev["Lap"].data.use_version(w.target("Lap"), state)
        w.round()
        self.assertEqual((w.now("Desk")["note"], w.now("Lap")["note"]), ("one", "one"))
        self.assertIn({"note": "three", "other": "same"}, w.kept("Lap"))

    def test_automatic_ones_are_listed(self) -> None:
        """45 i: the automatic versions are listed with the states in the account's pieces alone, each with its kind; one that
        is fetched is the person's from then on (picked), so the sweep of 45 d no longer has a time for it."""
        w, account = self.w, self.account()
        w.use("Desk", {"note": "four", "other": "same"}), w.round()
        rows = account.rows(self.names())
        self.assertEqual([(row["kind"], row["from"]) for row in rows], [("automatic", "Desk"), ("earlier", "Desk"), ("earlier", "Desk")])
        auto = rows[0]["state"]
        row, = w.dev["Lap"].data.versions(w.target("Lap"))
        self.assertEqual((row["id"], row["automatic"], row["until"] is not None), (auto, True, True))
        self.assertEqual(account.keep(auto, self.names()), auto)
        self.assertEqual([row["kind"] for row in account.rows({})], ["earlier"] * 2, "what is the person's isn't listed")
        for d in ("Desk", "Lap"):
            w.dev[d].engine.fetch(w.target(d).zone)
            row, = w.dev[d].data.versions(w.target(d))
            self.assertEqual((row["automatic"], row["until"], w.dev[d].data._versions(w.target(d))[auto]["picked"]), (False, None, True))
        self.assertEqual(w.kept("Desk"), [{"note": "three", "other": "same"}])

    def test_the_command(self) -> None:
        dev, said = self.w.dev["Lap"], io.StringIO()
        sync = mock.Mock(hub=dev.hub, appdata=dev.data, exclusive=contextlib.nullcontext, devices=lambda: [{"device": one, "name": name} for one, name in self.names().items()])
        with mock.patch("luma_connect_sync.sync.Sync", lambda *_a, **_k: sync), mock.patch.object(appdata, "targets", lambda _device="": {APP: self.w.target("Lap")}), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            self.assertEqual(cli.main(["earlier", APP]), 0)
            listed = json.loads(said.getvalue())
            self.assertEqual(([row["from"] for row in listed["states"]], listed["too_large_to_list"], listed["incomplete"]), (["Desk"] * 2, 0, 0))
            self.assertEqual([cli.main(["earlier", APP, listed["states"][1]["state"]]), cli.main(["earlier", APP, "0" * 32]), cli.main(["earlier", "org.example.Other"])], [0, 2, 2])
        self.assertIn("App data", said.getvalue())
        self.assertEqual(self.w.kept("Desk"), [{"note": "one", "other": "same"}])

    def test_kept_through_a_sweep(self) -> None:
        account = self.account()
        state = account.rows({})[0]["state"]
        account.keep(state, {})
        data, target = self.w.dev["Desk"].data, self.w.target("Desk")
        data.engine.fetch(target.zone)
        self.assertGreater(data.sweep(target, force=True), 0)
        self.assertEqual((self.w.kept("Lap"), self.account().rows({})), ([{"note": "two", "other": "same"}], []))

    def test_a_sweep_meanwhile(self) -> None:
        """Another device sweeps while the state is being kept: whole, or not kept and said."""
        for at in range(2):
            with self.subTest(at):
                account, data = self.account(), self.w.dev["Desk"].data
                state = account.states()[-1]["state"]
                keep, calls = account._keep, []

                def swept(*arguments, at=at, keep=keep, calls=calls, data=data):
                    first = not calls
                    calls.append(1)
                    if first and not at:
                        data.engine.fetch(self.w.target("Desk").zone), data.sweep(self.w.target("Desk"), force=True)
                    keep(*arguments)
                    if first and at:
                        data.engine.fetch(self.w.target("Desk").zone), data.sweep(self.w.target("Desk"), force=True)
                with mock.patch.object(account, "_keep", swept):
                    if at:
                        account.keep(state, {})
                    else:
                        with self.assertRaisesRegex(SyncStateError, "doesn't have all"):
                            account.keep(state, {})
                self.assertEqual(len(self.w.kept("Lap")), at)
                self.assertEqual(len(self.w.dev["Lap"].data._versions(self.w.target("Lap"))), at)
                for text in ("four", "five"):
                    self.w.use("Desk", {"note": text}), self.w.round()
                self.automatic_swept()

    def test_another_device_is_sweeping(self) -> None:
        account, desk = self.account(), self.w.dev["Desk"].data
        state = account.states()[0]["state"]
        head = desk._head(self.w.target("Desk").zone)[1]
        desk.engine.save(self.w.target("Desk").zone, "head", {**head, "sweep": {"device": desk.device, "at": desk.use_log.now()}})
        with self.assertRaisesRegex(SyncStateError, "busy"):
            account.keep(state, {})
        self.assertEqual(self.w.dev["Lap"].data._versions(self.w.target("Lap")), {})

    def test_a_piece_is_gone(self) -> None:
        account = self.account()
        manifest = account.states()[-1]
        account.engine.delete_blobs(account.engine.zone_id(account.target.zone), [manifest["files"]["note"]["p"][0][0]])
        with self.assertRaisesRegex(SyncStateError, "doesn't have all"):
            account.keep(manifest["state"], {})
        with self.assertRaisesRegex(SyncStateError, "doesn't have that state"):
            account.keep("0" * 32, {})
        self.assertEqual(self.w.kept("Lap"), [])

    def test_what_isnt_a_state(self) -> None:
        """An app's own file that looks like one can name no other app, no place outside, and nothing that isn't there."""
        account = self.account()
        good = json.loads(b"".join(account.states()[0]["_parts"]))

        def read(manifest: object) -> dict | None:
            return account._manifest(json.dumps(manifest, sort_keys=True).encode())
        self.assertIsNotNone(read(good))
        for bad in ({**good, "app": "org.example.Other"}, {**good, "owner": "x"}, {**good, "files": {"../x": {"t": "d"}}}, {**good, "files": 1}, {**good, "state": "0" * 32}, [good], 1):
            self.assertIsNone(read(bad))
        self.assertIsNone(account._manifest(json.dumps(good, sort_keys=True, indent=1).encode()))

    def test_a_list_of_two_pieces(self) -> None:
        account = self.account()
        size = max(len(b"".join(one["_parts"])) for one in account.states())
        with mock.patch.object(self.w.dev["Desk"].pkg.appdata, "MANIFEST_PIECE", size * 2 // 3), mock.patch.object(earlier, "MANIFEST_PIECE", size * 2 // 3):
            self.w.use("Desk", {"note": "in two"}), self.w.round()
            self.w.use("Desk", {"note": "after it"}), self.w.round()
            self.automatic_swept()
            two = account.states()[0]
            self.assertEqual(len(two["_parts"]), 2)
            account.keep(two["state"], {})
            self.assertEqual(self.w.kept("Desk"), [{"note": "in two", "other": "same"}])


@unittest.skipUnless(os.environ.get("LUMA_43") and os.environ.get("LUMA_97"), "needs the older versions' code")
class OldPlace(test_oldplace.OldPlace):
    @test_oldplace.each
    def test_found_in_the_old_place(self, old: str) -> None:
        """What older versions sent and replaced is found after the update, before and after the first sync in the new place."""
        for first in (True, False):
            w = self.world(Desk=old, Lap=old)
            for words in (("a",), ("a", "b"), ("a", "b", "c")):
                w.use("Desk", self.lib(*words)); w.round()
            for d in ("Desk", "Lap"):
                w.start(d, "new")
                if first:
                    w.sync(d)
            os.environ["HOME"] = str(w.root / "Lap/home")
            account, names = earlier.Earlier(w.dev["Lap"].data, w.target("Lap")), {w.dev["Desk"].hub.device: "Desk"}
            rows = account.rows(names)
            self.assertEqual({(row["from"], row["files"]) for row in rows}, {("Desk", 1)})
            for row in rows:
                self.assertEqual(account.keep(row["state"], names), row["state"])
            w.round()
            kept = w.kept("Desk")
            self.assertIn(self.has("a"), kept); self.assertIn(self.has("a", "b"), kept)
            self.assertEqual([w.now("Desk"), w.now("Lap")], [self.has("a", "b", "c")] * 2)
            for d in ("Desk", "Lap"):
                self.assertIsNone(w.dev[d].data._notice(w.target(d), w.dev[d].data._versions(w.target(d))))
            mine = {next(iter(one.values())): row["id"] for row, one in zip(w.dev["Lap"].data.versions(w.target("Lap")), w.kept("Lap"), strict=True)}
            w.dev["Lap"].data.use_version(w.target("Lap"), mine[next(iter(self.has("a").values()))]); w.round()
            self.assertEqual([w.now("Desk"), w.now("Lap")], [self.has("a")] * 2)


# Only this file's own tests, not those of the class they build on.
for _name in [name for name in dir(test_oldplace.OldPlace) if name.startswith("test_")]:
    if _name not in vars(OldPlace):
        setattr(OldPlace, _name, None)


if __name__ == "__main__":
    unittest.main()
