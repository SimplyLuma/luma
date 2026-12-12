# SPDX-License-Identifier: Apache-2.0
"""Nothing is removed that the app was never given, and no change token hides that a zone was reset (ADR-057 §3.4, §3.5)."""
from __future__ import annotations

import dataclasses
import shutil
import time
import unittest

from apps_harness import APP, AppsBase
from luma_connect_sync.apps_api import given, model
from luma_connect_sync.apps_api.store import DELETE_DROPPED, QUEUED, AppStore

RESET = {"records": [], "token": "", "more": True}


class Unseen(AppsBase):
    def setUp(self) -> None:
        super().setUp()
        self.ready()

    @staticmethod
    def window(device, number: int):
        """A call from another connection of the app: a second window's process, or the app started again."""
        ctx = device.ctx()
        ctx.caller = dataclasses.replace(ctx.caller, sender=f":1.{900 + number}")
        return ctx

    def save(self, device, name: str, value: bytes, base: str = "", ctx=None) -> dict:
        return device.api.save(ctx or device.ctx(), "saves", [[name, value, base]], {})[0]

    def resolve(self, device, name: str, keep: str, ctx=None) -> dict:
        return device.api.resolve_siblings(ctx or device.ctx(), "saves", name, keep)

    def get(self, device, name: str, ctx=None) -> dict:
        return device.api.get(ctx or device.ctx(), "saves", name)

    def changes(self, device, token: str, ctx=None, limit: int = 200) -> dict:
        return device.api.fetch_changes(ctx or device.ctx(), "saves", token, limit)

    @staticmethod
    def values(record: dict | None) -> list[bytes]:
        return sorted(r["value"] for r in [record, *record["siblings"]]) if record else []

    def live(self, device, name: str) -> list[bytes]:
        """Every version on the device, without the app being given any."""
        return sorted(model.unb64(v["v"]) for v in AppStore.view(device.ctx().store.row("saves", name)))

    def restart(self, device) -> None:
        for store in device.api.stores.values():
            store.close()
        device.api.stores.clear()

    def two_versions(self, name: str = "slot") -> dict:
        """The computer and the TV wrote over one base; the computer's service has both, its app was given its own."""
        base = self.save(self.a, name, b"base")["record"]["version"]
        self.a.sync(), self.b.sync()
        self.save(self.b, name, b"tv", base)
        mine = self.save(self.a, name, b"desk", base)["record"]
        self.b.sync(), self.a.sync()
        self.assertEqual(self.live(self.a, name), [b"desk", b"tv"])
        return mine


class Resolve(Unseen):
    def refused(self, device, name: str, keep: str, live: list[bytes], ctx=None) -> dict:
        answer = self.resolve(device, name, keep, ctx)
        self.assertEqual((answer["outcome"], self.values(answer["record"])), ("conflict", live))
        self.assertEqual(self.live(device, name), live, "nothing is gone")
        return answer["record"]

    def test_a_sibling_the_app_never_saw_stays(self):
        mine = self.two_versions()
        self.refused(self.a, "slot", mine["version"], [b"desk", b"tv"])
        # Now the app has both, so the person can decide.
        self.assertEqual(self.resolve(self.a, "slot", mine["version"])["outcome"], "saved")
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([b"desk"], [b"desk"]))

    def test_a_version_that_arrived_while_the_person_chose_stays(self):
        self.two_versions()
        shown = self.get(self.a, "slot")
        tv = next(s for s in shown["siblings"] if s["value"] == b"tv")["version"] if shown["value"] == b"desk" else shown["version"]
        self.b.sync()
        desk = next(v for v in AppStore.view(self.b.ctx().store.row("saves", "slot")) if v["i"] != tv)["i"]
        # The TV goes on from the computer's save: what the app showed as that one is replaced by one it hasn't seen.
        self.save(self.b, "slot", b"tv 2", desk)
        self.b.sync(), self.a.sync()
        live = self.live(self.a, "slot")
        self.assertIn(b"tv 2", live)
        record = self.refused(self.a, "slot", tv, live)
        newest = next(r["version"] for r in [record, *record["siblings"]] if r["value"] == b"tv 2")
        self.assertEqual(self.resolve(self.a, "slot", newest)["outcome"], "saved")
        self.assertEqual(self.live(self.a, "slot"), [b"tv 2"])

    def test_every_answer_that_carries_the_record_counts(self):
        answers = {"get": lambda n, ctx: self.get(self.a, n, ctx),
                   "list": lambda n, ctx: self.a.api.list(ctx, "saves", "", 100),
                   "changes": lambda n, ctx: self.changes(self.a, "", ctx),
                   "save": lambda n, ctx: self.save(self.a, n, b"third", "0" * 32, ctx),
                   "delete": lambda n, ctx: self.a.api.delete(ctx, "saves", [(n, "0" * 32)])}
        for number, (name, answer) in enumerate(answers.items()):
            with self.subTest(name):
                mine = self.two_versions(name)
                ctx = self.window(self.a, number)
                answer(name, ctx)
                self.assertEqual(self.resolve(self.a, name, mine["version"], ctx)["outcome"], "saved")
                self.assertEqual(self.live(self.a, name), [b"desk"])

    def test_a_restart_of_the_service_forgets_what_was_shown(self):
        mine = self.two_versions()
        self.get(self.a, "slot")
        self.restart(self.a)
        self.refused(self.a, "slot", mine["version"], [b"desk", b"tv"])
        self.assertEqual(self.resolve(self.a, "slot", mine["version"])["outcome"], "saved")

    def test_a_token_says_what_the_app_has_over_restarts_of_both(self):
        mine = self.two_versions()
        self.a.sync()
        token = self.changes(self.a, "")["token"]
        self.restart(self.a)
        app = self.window(self.a, 1)                        # it kept the siblings itself, and asks only for what is new
        self.assertEqual(self.changes(self.a, token, app)["records"], [])
        self.save(self.b, "other", b"x")
        self.b.sync(), self.a.sync()
        self.assertEqual(self.resolve(self.a, "slot", mine["version"], app)["outcome"], "saved")

    def test_a_token_from_before_the_version_doesnt_say_so(self):
        token = self.changes(self.a, "")["token"]
        mine = self.two_versions()
        self.get(self.a, "slot")
        app = self.window(self.a, 1)
        self.changes(self.a, token, app, limit=1)
        base = self.save(self.a, "slot", b"unsaved copy", "0" * 32, self.window(self.a, 2))
        self.assertEqual(base["outcome"], "kept_both")
        self.refused(self.a, "slot", mine["version"], [b"desk", b"tv", b"unsaved copy"], app)

    def test_one_window_doesnt_decide_over_anothers_save(self):
        mine = self.two_versions()
        one, two = self.window(self.a, 1), self.window(self.a, 2)
        shown = self.get(self.a, "slot", one)
        sibling = next(r["version"] for r in [shown, *shown["siblings"]] if r["version"] != mine["version"])
        self.save(self.a, "slot", b"desk 2", shown["version"], two)
        record = self.refused(self.a, "slot", sibling, self.live(self.a, "slot"), one)
        self.assertIn(b"desk 2", self.values(record))

    def test_a_queued_resolve_keeps_what_the_hub_got_meanwhile(self):
        mine = self.two_versions()
        self.get(self.a, "slot")
        self.assertEqual(self.resolve(self.a, "slot", mine["version"])["outcome"], "saved")
        self.b.sync()
        tv = next(v["i"] for v in AppStore.view(self.b.ctx().store.row("saves", "slot")) if model.unb64(v["v"]) == b"tv")
        self.save(self.b, "slot", b"tv 2", tv)
        self.b.sync(), self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([b"desk", b"tv 2"],) * 2)

    def test_what_was_given_is_bounded_and_goes_with_the_connection(self):
        kept = given.Given()
        row = {"name": "0", "seq": 9}
        for i in range(given.MAX_RECORDS + 1):
            kept.record(":1.1", "saves", str(i), frozenset("ab"))
        for i in range(given.MAX_TOKENS + 1):
            kept.token(":1.1", f"zone{i}", 9)
        self.assertEqual((len(kept.records), len(kept.tokens)), (given.MAX_RECORDS, given.MAX_TOKENS))
        self.assertFalse(kept.has(":1.1", "saves", row, {"a"}), "the oldest is forgotten")
        self.assertTrue(kept.has(":1.1", "saves", {**row, "name": "1"}, {"a"}))
        self.assertFalse(kept.has(":1.1", "saves", {**row, "name": "1"}, {"a", "c"}))
        self.assertFalse(kept.has(":1.2", "saves", {**row, "name": "1"}, {"a"}))
        self.assertTrue(kept.has(":1.1", "zone9", row, {"a"}))
        kept.forget(":1.1")
        self.assertEqual((len(kept.records), len(kept.tokens)), (0, 0))


class Delete(Unseen):
    def delete(self, device, name: str, base: str, ctx=None) -> dict:
        return device.api.delete(ctx or device.ctx(), "saves", [[name, base]])[0]

    def tv_first(self, name: str = "slot") -> str:
        """The TV wrote first and hasn't synced, the computer over the same base after it and has: the computer's
        version is the current one, also when the TV's arrives."""
        base = self.save(self.a, name, b"base")["record"]["version"]
        self.a.sync(), self.b.sync()
        self.save(self.b, name, b"tv", base)
        time.sleep(0.005)
        mine = self.save(self.a, name, b"desk", base)["record"]["version"]
        self.a.sync()
        return mine

    def newer_here(self, name: str = "slot") -> str:
        mine = self.tv_first(name)
        self.b.sync(), self.a.sync()
        self.assertEqual(model.current(AppStore.view(self.a.ctx().store.row("saves", name)))["i"], mine)
        self.assertEqual(self.live(self.a, name), [b"desk", b"tv"])
        return mine

    def dropped(self, live: list[bytes]) -> None:
        self.a.events()
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), (live, live))
        self.assertEqual(self.get(self.a, "slot")["flags"] & (DELETE_DROPPED | QUEUED), DELETE_DROPPED)
        self.assertTrue([e for e in self.a.events() if e[1] == "Changed"])

    def test_a_sibling_the_app_never_saw_stays(self):
        mine = self.newer_here()
        answer = self.delete(self.a, "slot", mine)
        self.assertEqual((answer["outcome"], self.values(answer["record"])), ("conflict", [b"desk", b"tv"]))
        self.assertEqual(self.live(self.a, "slot"), [b"desk", b"tv"], "nothing is gone")
        # Now the app has both, so the person can decide.
        self.assertEqual(self.delete(self.a, "slot", mine)["outcome"], "saved")
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([], []))

    def test_one_window_doesnt_delete_anothers_save(self):
        one, two = self.window(self.a, 1), self.window(self.a, 2)
        self.save(self.a, "slot", b"1", ctx=one)
        time.sleep(0.005)
        self.save(self.a, "slot", b"2", "0" * 32, two)
        top = model.current(AppStore.view(self.a.ctx().store.row("saves", "slot")))["i"]
        self.assertEqual(self.delete(self.a, "slot", top, one)["outcome"], "conflict", "also before anything left")
        self.assertEqual(self.live(self.a, "slot"), [b"1", b"2"])

    def test_a_queued_delete_keeps_a_version_that_was_on_its_way(self):
        mine = self.tv_first()
        self.a.settings["enabled"] = False
        self.assertEqual(self.delete(self.a, "slot", mine)["outcome"], "queued")
        self.b.sync()
        self.a.settings["enabled"] = True
        self.dropped([b"desk", b"tv"])

    def test_a_delete_that_loses_the_race_to_the_hub_keeps_the_other_version(self):
        mine = self.tv_first()
        self.assertEqual(self.delete(self.a, "slot", mine)["outcome"], "saved")
        write, raced = self.a.cycle.engine.write, []

        def late(*args, **options):
            if not raced:
                raced.append(True)
                self.b.sync()
            return write(*args, **options)

        self.a.cycle.engine.write = late
        self.addCleanup(setattr, self.a.cycle.engine, "write", write)
        self.dropped([b"desk", b"tv"])
        self.assertTrue(raced)

    def test_a_queued_delete_over_every_version_takes_them_all(self):
        mine = self.newer_here()
        self.get(self.a, "slot")
        self.a.settings["enabled"] = False
        self.assertEqual(self.delete(self.a, "slot", mine)["outcome"], "queued")
        op = self.a.ctx().store.row("saves", "slot")["pending"]
        hub = {v["i"] for v in self.a.ctx().store.row("saves", "slot")["hub"]}
        self.assertEqual((len(hub), {op["base"], *op["x"]} >= hub), (2, True))
        self.a.settings["enabled"] = True
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([], []))

    def test_a_queued_delete_over_unsent_siblings_takes_what_they_replaced(self):
        base = self.save(self.a, "slot", b"base")["record"]["version"]
        self.a.sync(), self.b.sync()
        self.a.settings["enabled"] = False
        self.save(self.a, "slot", b"1", base)
        self.save(self.a, "slot", b"2", "0" * 32)
        top = self.get(self.a, "slot")["version"]
        self.assertEqual(self.delete(self.a, "slot", top)["outcome"], "queued")
        self.a.settings["enabled"] = True
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([], []))

    def test_a_save_after_a_queued_delete_replaces_only_what_was_deleted(self):
        mine = self.newer_here()
        self.get(self.a, "slot")
        self.a.settings["enabled"] = False
        self.delete(self.a, "slot", mine)
        self.save(self.a, "slot", b"new")
        self.save(self.b, "slot", b"tv 2", mine)
        self.b.sync()
        self.a.settings["enabled"] = True
        self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, "slot"), self.live(self.b, "slot")), ([b"new", b"tv 2"],) * 2)

    def test_a_delete_queued_by_the_version_before(self):
        """Its row doesn't name the siblings: with one on the Hub it loses, without one it goes through."""
        for name, siblings in (("slot", True), ("alone", False)):
            mine = self.newer_here(name) if siblings else self.save(self.a, name, b"desk")["record"]["version"]
            self.a.sync()
            store = self.a.ctx().store
            store.put_row("saves", name, flags=QUEUED, size=0,
                          pending={"op": "delete", "base": mine, "x": [], "local": False, "answered": "queued"})
        self.dropped([b"desk", b"tv"])
        self.assertEqual((self.live(self.a, "alone"), self.live(self.b, "alone")), ([], []))
        self.assertEqual(self.delete(self.a, "slot", self.get(self.a, "slot")["version"])["outcome"], "saved")
        self.a.sync(), self.b.sync()
        self.assertEqual(self.live(self.b, "slot"), [])

    def test_a_zone_is_deleted_with_what_nobody_saw_and_comes_back_with_it(self):
        self.newer_here()
        self.a.api.delete_zone(self.window(self.a, 1), "saves")
        self.a.sync(), self.b.sync()
        self.assertEqual(self.live(self.b, "slot"), [])
        self.a.cycle.restore_zone(self.keys.owner, APP, "saves", 0)
        self.a.sync(), self.b.sync()
        self.assertEqual(self.live(self.b, "slot"), [b"desk", b"tv"])


class Tokens(Unseen):
    """An app that was closed when its zone was reset, with the token it saved."""

    def synced(self) -> str:
        self.save(self.b, "slot", b"1")
        self.b.sync(), self.a.sync()
        out = self.changes(self.a, "")
        self.assertEqual([r["value"] for r in out["records"]], [b"1"])
        return out["token"]

    def starts_over(self, token: str, live: list[bytes], device=None) -> str:
        device = device or self.a
        self.assertEqual(self.changes(device, token), RESET)
        out = self.changes(device, "")
        self.assertEqual([r["value"] for r in out["records"] if r["version"]], live)
        self.assertEqual(self.changes(device, out["token"]), {"records": [], "token": out["token"], "more": False}, "once")
        return out["token"]

    def test_a_zone_deleted_elsewhere(self):
        token = self.synced()
        self.b.api.delete_zone(self.b.ctx(), "saves")
        self.b.sync(), self.a.sync()
        self.starts_over(token, [])

    def test_a_zone_deleted_and_made_again_elsewhere(self):
        token = self.synced()
        self.b.api.delete_zone(self.b.ctx(), "saves")
        self.save(self.b, "new", b"2")
        self.b.sync(), self.a.sync()
        token = self.starts_over(token, [b"2"])
        self.save(self.b, "newer", b"3")
        self.b.sync(), self.a.sync()
        self.assertEqual([r["value"] for r in self.changes(self.a, token)["records"]], [b"3"])

    def test_a_zone_the_app_deleted_here(self):
        token = self.synced()
        self.a.api.delete_zone(self.window(self.a, 1), "saves")
        self.save(self.a, "new", b"2", ctx=self.window(self.a, 1))
        token = self.starts_over(token, [b"2"])
        self.a.sync(), self.a.sync()
        self.assertFalse(self.changes(self.a, token)["more"], "this device's own deletion resets once")

    def test_a_zone_restored_from_settings(self):
        token = self.synced()
        self.b.api.delete_zone(self.b.ctx(), "saves")
        self.b.sync(), self.a.sync()
        token = self.starts_over(token, [])
        self.b.cycle.restore_zone(self.keys.owner, APP, "saves", 0)
        self.b.sync(), self.a.sync()
        self.starts_over(token, [b"1"])

    def test_synced_data_deleted_from_settings(self):
        token, theirs = self.synced(), self.changes(self.b, "")["token"]
        self.a.cycle.delete_synced(self.keys.owner, APP)
        self.b.sync(), self.a.sync()
        self.starts_over(token, [])
        self.starts_over(theirs, [], self.b)

    def test_a_removed_app_installed_again(self):
        token = self.synced()
        self.a.installed.clear()
        self.a.sync(), self.a.sync()
        self.a.install(APP)
        self.a.ctx()
        self.a.sync()
        self.starts_over(token, [b"1"])

    def test_a_lost_store_and_one_from_a_backup(self):
        token = self.synced()
        folder = self.a.ctx().store.folder
        self.restart(self.a)
        shutil.copytree(folder, self.root / "backup")
        self.save(self.a, "later", b"2")
        ahead = self.changes(self.a, token)["token"]
        self.restart(self.a)
        shutil.rmtree(folder)
        shutil.copytree(self.root / "backup", folder)
        self.assertEqual(self.changes(self.a, ahead), RESET, "the store doesn't have what the app had already")
        self.assertEqual(self.changes(self.a, token)["records"], [])
        self.restart(self.a)
        shutil.rmtree(folder)
        self.a.sync()
        self.starts_over(token, [b"1"])

    def test_turning_the_app_off_and_on_resets_nothing(self):
        token = self.synced()
        self.a.cycle.set_enabled(self.keys.owner, APP, False)
        self.save(self.b, "slot 2", b"2")
        self.a.sync(), self.b.sync(), self.a.sync()
        self.assertEqual(self.changes(self.a, token), {"records": [], "token": token, "more": False})
        self.a.cycle.set_enabled(self.keys.owner, APP, True)
        self.b.sync(), self.a.sync()
        self.assertEqual([r["value"] for r in self.changes(self.a, token)["records"]], [b"2"])

    def test_a_reset_between_two_pages(self):
        self.save(self.b, "another", b"0")
        self.save(self.b, "slot", b"1")
        self.b.sync(), self.a.sync()
        page = self.changes(self.a, "", limit=1)
        self.assertTrue(page["more"])
        self.b.api.delete_zone(self.b.ctx(), "saves")
        self.b.sync(), self.a.sync()
        self.starts_over(page["token"], [])

    def test_a_store_of_the_version_before_starts_over_once(self):
        token = self.synced()
        self.a.ctx().store.db.execute("DROP TABLE resets")
        self.restart(self.a)
        token = self.starts_over(token, [b"1"])
        self.restart(self.a)
        self.assertEqual(self.changes(self.a, token), {"records": [], "token": token, "more": False})

    def test_other_zones_go_on(self):
        self.synced()
        library = self.a.api.fetch_changes(self.a.ctx(), "library", "")["token"]
        self.a.api.delete_zone(self.a.ctx(), "saves")
        self.assertEqual(self.a.api.fetch_changes(self.a.ctx(), "library", library)["more"], False)


if __name__ == "__main__":
    unittest.main()
