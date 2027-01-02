# SPDX-License-Identifier: Apache-2.0
"""Back on its own account (device_data.py): stores that answer late, sign-ins left unfinished, kills, the claim."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
import test_service  # noqa: E402
from fakes_wifi_passwords import FakeKeyring  # noqa: E402
from luma_connect_sync import appdata, device_data, passwords  # noqa: E402


class ReturnTests(base.DeviceDataTests):
    def a_then_b_then_a(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        self.changes_under_the_other()
        self.cycles()

    def a_holds(self) -> str:
        return json.dumps(self.held_by(self.account))

    # -- an absent store counts as compared
    def test_networkmanager_lists_nothing_at_the_first_pass_back(self) -> None:
        self.a_then_b_then_a()
        self.nm.unreadable = True               # wifi.py's own words: "NetworkManager not answering properly (still starting)"
        self.sign_in(self.account)
        self.cycles(1)
        self.nm.unreadable = False
        self.cycles()
        self.assertNotIn("Cafe of B".encode().hex(), self.a_holds())

    def test_one_network_unreadable_once_long_after_the_return(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertNotIn("Cafe of B".encode().hex(), self.a_holds())
        path = self.nm.one("Cafe of B")["path"]
        profile = self.nm.profiles.pop(path)    # NetworkManager.connections skips a profile whose GetSettings failed
        self.cycles(1)
        self.nm.profiles[path] = profile
        self.cycles()
        self.assertNotIn("Cafe of B".encode().hex(), self.a_holds())

    def test_the_keyring_locks_between_the_check_and_the_search(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        with mock.patch.object(self.keyring, "search", lambda _a: []), mock.patch.object(self.keyring, "store", side_effect=OSError("locked")):
            self.cycles(1)
        self.cycles()
        self.assertNotIn("under B", self.a_holds())

    def test_flatpak_lists_nothing_at_the_first_pass_back(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        with mock.patch.object(appdata, "targets", lambda _d="": {}):
            self.cycles(1)                      # installed_flatpaks() failed, or the app was removed and is added again later
        self.cycles()
        text = self.a_holds()
        self.assertNotIn("sign-in of B", text)
        self.assertNotIn("under B", text)

    def test_killed_after_the_accounts_folder_went_in(self) -> None:
        self.first_account()
        member = self.members[self.account]
        self.sign_in(self.other)
        self.cycles()
        self.file("note.txt", "note changed under B")
        member.account.refresh()
        saved, self.portal = self.portal, []
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        (member.root / "home/.var/app" / base.APP / "data/note.txt").write_text("note 2 of A, elsewhere")
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        self.portal = saved
        self.sign_in(self.account)

        class Killed(BaseException):
            pass
        minute = time.strftime("%Y%m%d-%H%M")
        with mock.patch.object(self.sync.appdata, "_keep_base", side_effect=Killed), self.assertRaises(Killed):
            self.sync.cycle()
        self.sync = self.start()                # systemd starts it again at once
        self.cycles()
        if time.strftime("%Y%m%d-%H%M") != minute:
            self.skipTest("the minute changed")
        kept = [p.read_text() for p in self.sync.appdata.versions_root.rglob("note.txt")]
        self.assertIn("note changed under B", kept)

    # -- one account
    def one_account_sign_in_left_unfinished(self) -> None:
        self.first_account()
        self.sign_in(self.account, join=False)  # signed in to Connect, Sync not finished here (no approval yet)
        self.keyring.add("new", secret_item("new"), "new one")
        self.edit("edit", "edited")
        self.file("note.txt", "a day's work")
        self.look("prefer-light")
        self.nm.make("Cafe")
        self.sign("new sign-in")
        self.sign_in(self.account)              # signed in again, and this time approved
        self.cycles(3)

    def test_one_account_passwords_after_an_unfinished_sign_in(self) -> None:
        self.one_account_sign_in_left_unfinished()
        self.assertIn('"new one"', self.a_holds())

    def test_one_account_networks_after_an_unfinished_sign_in(self) -> None:
        self.one_account_sign_in_left_unfinished()
        self.assertIn("Cafe".encode().hex(), self.a_holds())

    def test_one_account_files_after_an_unfinished_sign_in(self) -> None:
        self.one_account_sign_in_left_unfinished()
        self.assertEqual(self.file("note.txt"), "a day's work")
        self.assertIn("a day's work", self.a_holds())

    def one_account_app_sign_ins(self, change) -> tuple[dict, dict]:
        """What the account and this device have after ``change`` was made to the app's keyring between two sign-ins."""
        ring = ["one", 1]
        with mock.patch.object(base.portal_secrets, "_ring", lambda _a: ring if self.portal else None):
            self.first_account()
            self.portal.append({**self.portal[0], "attributes": {"service": "other"}, "secret": "second"})
            self.cycles()
            change(ring)
            self.sign_in(self.account)
            self.cycles()
        record = next(row for name, row in self.held_by(self.account)["keychain"].items() if name.startswith("portal:"))
        return tuple({e["attributes"]["service"]: e["secret"] for e in items} for items in (record["items"], self.portal))

    def test_one_account_app_renews_its_sign_in_before_the_next(self) -> None:
        def renew(ring) -> None:
            self.portal[0]["secret"], ring[1] = "renewed", 2
        here = {"editor": "renewed", "other": "second"}
        self.assertEqual(self.one_account_app_sign_ins(renew), (here, here))

    def test_one_account_app_sign_in_removed_before_the_next(self) -> None:
        self.assertEqual(self.one_account_app_sign_ins(lambda _ring: self.portal.pop()), ({"editor": "sign-in of A"},) * 2)

    def test_one_account_new_keyring_before_the_next_sign_in(self) -> None:
        def anew(ring) -> None:
            self.portal.pop()
            ring[:] = ["two", 5]
        whole = {"editor": "sign-in of A", "other": "second"}
        self.assertEqual(self.one_account_app_sign_ins(anew), (whole, whole))

    def test_one_account_settings_after_an_unfinished_sign_in(self) -> None:
        self.one_account_sign_in_left_unfinished()
        self.assertEqual(self.sync.device_only_settings(), [])

    def test_one_account_updates_after_synced_data_was_deleted_and_set_up_again(self) -> None:
        self.first_account()
        self.sign_in(self.account)
        self.cycles()
        # Settings > Delete synced data, then Sync set up again: new keys, so new zone ids
        with self.fake.lock:
            self.fake.accounts.pop(self.account)
        self.members.pop(self.account)
        self.sign_in(self.account)
        self.cycles()
        self.forget_owners()
        self.sync = self.start()                # the update
        self.cycles()
        self.assertEqual(self.sync.state()["other_account"], {})

    def test_one_account_updates_with_an_empty_state_left_by_a_kill(self) -> None:
        self.first_account()
        odd = self.home / ".local/state/luma/connect-sync/old-device/state.sqlite"
        odd.parent.mkdir()
        odd.touch()                             # sqlite3.connect made the file, the process ended before CREATE TABLE
        self.forget_owners()
        self.sync = self.start()
        self.cycles()
        self.assertEqual(self.sync.state()["other_account"], {})

    # -- what stayed here
    def test_work_done_on_a_after_the_return(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        self.cycles(3)
        self.edit("edit", "chosen on A, after the return")
        self.cycles()
        self.assertIn("chosen on A, after the return", self.a_holds())

    def test_what_was_never_sent_is_said(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.sync.state()["only_here"], {"apps": 1, "sign_ins": 1, "passwords": 2, "wifi": 1, "settings": 1})
        self.edit("mine-b", "edited on A")
        self.nm.profiles[self.nm.one("Cafe of B")["path"]]["secrets"]["802-11-wireless-security"]["psk"] = "set again on A"
        self.look("default")
        self.cycles()
        self.assertEqual(self.sync.state()["only_here"], {"apps": 1, "sign_ins": 1, "passwords": 1})
        text = self.a_holds()
        for word in ("edited on A", "set again on A", "'default'"):
            self.assertIn(word, text)
        self.edit("edit", "changed under B")        # what B had, put back: still not the account's
        self.cycles()
        self.assertNotIn("changed under B", self.a_holds())

    def test_the_same_account_again_keeps_apart_what_was(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        self.cycles(3)
        kept = self.sync.state()["only_here"]
        self.sign_in(self.account, join=False)
        self.keyring.add("later", secret_item("later"), "later on A")
        self.sign_in(self.account)
        self.cycles()
        self.assertEqual(self.sync.state()["only_here"], kept)
        self.assertIn("later on A", self.a_holds())
        self.assertNotIn("under B", self.a_holds())

    # -- stores that are there later
    def unmounted(self, folder: Path):
        away = self.home / "elsewhere"
        folder.rename(away)
        folder.mkdir()
        return away

    def test_an_app_folder_on_a_disk_that_comes_back(self) -> None:
        for name in (base.APP, ""):
            with self.subTest(name):
                self.setUp() if not name else None
                folder = self.home / ".var/app" / name
                self.a_then_b_then_a()
                away = self.unmounted(folder)
                self.sign_in(self.account)
                self.cycles(2)
                shutil.rmtree(folder)
                away.rename(folder)
                self.cycles(3)
                self.assertNotIn("under B", self.a_holds())
                self.assertNotIn("sign-in of B", self.a_holds())
                kept = [p.read_text() for p in self.sync.appdata.versions_root.rglob("note.txt")]
                self.assertIn("note changed under B", kept)
                self.assertEqual(self.file("note.txt"), "note of A")

    def test_what_does_not_sync_stays_in_the_folder_and_the_rest_goes_to_the_kept_versions(self) -> None:
        """Back on its own account: an update takes away only what is kept elsewhere, and nothing of the other account is sent."""
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.first_account()
            self.sign_in(self.other)
            self.cycles()
            self.changes_under_the_other()
            self.file("film.mp4", "film under B " * 100)
            self.cycles()
            self.sign_in(self.account)
            self.cycles(3)
            self.assertEqual(self.file("note.txt"), "note of A")
            self.assertEqual(self.file("film.mp4"), "film under B " * 100)
            kept = [p.read_text() for p in self.sync.appdata.versions_root.rglob("*") if p.is_file()]
            self.assertIn("note changed under B", kept)
            self.assertNotIn("under B", self.a_holds())

    # -- files that couldn't sync when they were compared
    def data(self, name: str) -> Path:
        return self.home / ".var/app" / base.APP / "data" / name

    def files_of(self, account: str) -> dict:
        return self.held_by(account).get(f"appdata:{base.OWNER}:{base.APP}", {}).get("files", {})

    def left_here(self) -> list[str]:
        here = self.sync.app_list()[0]["only_here"]
        self.assertEqual(self.sync.state()["only_here"].get("app_data", 0), 1 if here else 0)
        return here

    def test_a_file_too_large_at_the_return_that_shrinks_is_not_sent(self) -> None:
        for changed in (False, True):           # the rest of the folder: as this account left it, or not
            with self.subTest(changed=changed), mock.patch.object(appdata, "MAX_FILE", 1000):
                self.setUp()
                self.first_account()
                self.sign_in(self.other)
                self.cycles()
                if changed:
                    self.file("note.txt", "note changed under B")
                self.file("film.mp4", "film under B " * 100)
                self.file("base.db", "rows under B " * 100)
                self.file("base.db-wal", "a row under B")
                self.cycles()
                self.sign_in(self.account)
                self.cycles(3)
                os.truncate(self.data("film.mp4"), 130)
                self.data("base.db-wal").unlink()
                os.truncate(self.data("base.db"), 130)
                self.cycles(3)
                self.assertNotIn("under B", self.a_holds())
                self.assertEqual(self.file("film.mp4"), "film under B " * 10)
                self.assertEqual(self.left_here(), ["data/base.db", "data/film.mp4"])
                self.data("film.mp4").rename(self.data("old film.mp4"))
                self.cycles()
                self.assertNotIn("under B", self.a_holds())
                self.sign_in(self.account)      # the same account, a new registration
                self.cycles()
                self.sign_in(self.other)
                self.cycles()
                self.assertNotIn("under B", json.dumps(self.files_of(self.other)))
                self.sign_in(self.account)
                self.cycles(3)
                self.assertNotIn("under B", self.a_holds())
                self.assertEqual(self.left_here(), ["data/base.db", "data/old film.mp4"])
                self.file("new", "base of A")   # as apps save: written beside it, then renamed
                self.data("new").rename(self.data("base.db"))
                self.data("old film.mp4").unlink()
                self.cycles()
                self.assertEqual(self.files_of(self.account).get("data/base.db"), "base of A")
                self.assertEqual(self.left_here(), [])

    def test_the_accounts_own_large_file_is_its_own_again(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.first_account()
            self.file("film.mp4", "film of A " * 101)
            self.file("grows.mp4", "film of A " * 101)
            self.cycles(1)
            for _ in range(2):
                self.file("note.txt", "note of A")
                self.sign_in(self.other)
                self.cycles()
                with self.data("grows.mp4").open("a") as file:
                    file.write("more under B")
                self.sign_in(self.account)
                self.cycles()
            os.truncate(self.data("film.mp4"), 10)
            os.truncate(self.data("grows.mp4"), 10)
            self.cycles()
            files = self.files_of(self.account)
            self.assertEqual(files.get("data/film.mp4"), "film of A ")
            self.assertNotIn("data/grows.mp4", files, "it can't be told whose it is")
            self.assertEqual(self.left_here(), ["data/grows.mp4"])

    def test_a_synced_file_that_grew_under_the_other_account(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.first_account()
            self.sign_in(self.other)
            with self.data("note.txt").open("a") as file:
                file.write("more under B" * 100)
            self.cycles()
            self.sign_in(self.account)
            self.cycles()
            os.truncate(self.data("note.txt"), 30)
            self.cycles()
            self.file("gone.txt", "changed by A")
            self.cycles()
            files = self.files_of(self.account)
            self.assertEqual((files["data/note.txt"], files["data/gone.txt"]), ("note of A", "changed by A"))
            self.data("note.txt").unlink()
            self.cycles(3)
            self.assertEqual(self.file("note.txt"), "note of A", "only the other account's file was deleted here")

    def test_what_was_behind_a_link_or_in_an_unreadable_folder(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        away = self.home / "other drive"
        away.mkdir()
        (away / "film.mp4").write_text("film under B")
        self.data("films").symlink_to(away)
        if os.geteuid():                        # root reads every folder
            self.file("closed/film.mp4", "film under B")
            self.data("closed").chmod(0)
            self.addCleanup(lambda: self.data("closed").exists() and self.data("closed").chmod(0o700))
        self.sign_in(self.account)
        for note in ("note of A", "note 2 of A"):       # an update can't keep a folder it can't read: it waits
            self.file("note.txt", note)
            self.cycles()
        self.data("films").unlink()
        away.rename(self.data("films"))
        if os.geteuid():
            self.data("closed").chmod(0o700)
        self.cycles(3)
        self.assertNotIn("under B", self.a_holds())
        self.file("films/second.mp4", "film of A")
        self.cycles()
        self.assertNotIn("under B", self.a_holds())
        self.assertEqual(self.files_of(self.account).get("data/films/second.mp4"), "film of A")
        self.assertIn("data/films/film.mp4", self.left_here())

    def test_a_large_file_on_a_disk_that_is_away_for_a_while(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.first_account()
            self.sign_in(self.other)
            self.file("film.mp4", "film under B " * 100)
            self.cycles()
            self.sign_in(self.account)
            self.cycles()
            film = self.data("film.mp4")
            film.rename(self.home / "film")
            self.cycles()
            self.assertEqual(self.left_here(), [])
            (self.home / "film").rename(film)
            self.cycles()
            os.truncate(film, 130)
            self.cycles()
            self.assertNotIn("under B", self.a_holds())

    def test_an_app_the_account_installs_after_the_return_syncs(self) -> None:
        self.a_then_b_then_a()
        folder = self.home / ".var/app" / base.APP
        shutil.rmtree(folder)
        self.portal = []
        (self.home / ".var/app/org.example.Other").mkdir()
        self.members.pop(self.account)
        with self.fake.lock:
            self.fake.accounts.pop(self.account)
        with mock.patch.object(appdata, "targets", lambda _d="": {}):
            self.sign_in(self.account)
            self.cycles()
        self.file("note.txt", "first note in a new app")
        self.sign("first sign-in in it")
        self.cycles()
        self.assertIn("first note in a new app", self.a_holds())
        self.assertIn("first sign-in in it", self.a_holds())

    def test_a_list_of_apps_that_could_not_be_read_at_the_return(self) -> None:
        self.a_then_b_then_a()
        self.sign_in(self.account)
        installed, self.installed = self.installed, set()
        self.cycles(1)
        self.installed = installed
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.installed.add("flatpak:org.example.Later")
        self.cycles()
        self.assertIn("org.example.Later", self.a_holds())

    def test_a_key_or_a_kind_of_password_that_syncs_only_since_an_update(self) -> None:
        table = [t for t in base.TABLES if t.get("schema") != base.LOOK]
        with mock.patch.object(base, "TABLES", table):
            self.keyring.add("new kind", {"xdg:schema": "org.example.Later", "account": "x"}, "new kind under B")
            self.a_then_b_then_a()
            self.sign_in(self.account)
            self.cycles()
        self.sync = self.start()
        self.sync.passwords._entries = [passwords.Entry("org.example.Later", "", ("computer",), ())]
        self.cycles()
        self.assertNotIn("under B", self.a_holds())
        self.assertNotIn("prefer-light", self.a_holds())

    # -- who is signed in
    def test_nothing_is_sent_until_the_hub_says_whose_the_sign_in_is(self) -> None:
        a = self.first_account()
        self.sign_in(self.other, join=False)
        self.fake.nameless = True
        self.enter(self.other)
        self.cycles()
        state = self.sync.state()
        self.assertEqual({row["held_reason"] for row in state["held"].values()}, {"checking"})
        self.assertEqual(state["other_account"]["passwords"], "Luma Connect is still checking these passwords, so they aren't syncing.")
        self.assertEqual(set(self.held_by(self.other, live=True)), {"device-profiles"})
        self.fake.nameless = False
        seq = self.fake.accounts[self.other]["seq"]
        self.sync.cycle(remote_seq=seq)             # not idle: it asks again
        state = self.sync.state()
        self.assertEqual({row["held_reason"] for row in state["held"].values()}, {"other-account"})
        self.assertEqual(state["held"]["app_data"]["local_count"], 1)
        self.assertEqual(state["held"]["passwords"], {"held": state["other_account"]["passwords"], "held_reason": "other-account",
                                                      "local_count": 3})
        self.assertEqual({kind: row.get("local_count") for kind, row in state["held"].items()},
                         {"apps": 1, "app_data": 1, "passwords": 3, "wifi": 1, "settings": 1, "continue": None})
        self.keyring.items.clear()                  # nothing of it here: no row
        self.keyring.locked = False
        self.sync._counted = 0
        self.sync.cycle(remote_seq=self.sync.local.get("cycle_seq"))
        self.assertNotIn("passwords", self.sync.state()["held"])
        self.assertIn("passwords", self.sync.state()["other_account"])
        self.assertEqual(self.held_by(self.account), a)

    def test_the_identity_is_the_one_the_library_uses(self) -> None:
        one = device_data.account_fingerprint("https://hub.example/", {"dav_username": "u12"})
        self.assertEqual(one, "6954554bea7b8ba868a2bcd4b5d7c044e6d44b88363625cc8ac95ff00e35ff32")
        self.assertEqual(one, device_data.account_fingerprint("https://HUB.example.:443", {"account": {"id": 12}}))
        self.assertEqual(device_data.account_fingerprint("https://hub.example", {}), "")

    def test_the_update_while_signed_out(self) -> None:
        for who in ("account", "other"):
            with self.subTest(who):
                self.setUp() if who == "other" else None
                self.first_account()
                self.forget_owners()
                shutil.rmtree(self.home / ".local/share/luma/connect")
                self.keyring.add("out", secret_item("out"), "added signed out")
                self.sign_in(getattr(self, who))
                self.cycles()
                if who == "account":
                    self.assertIn("added signed out", self.a_holds())
                    self.assertEqual(self.sync.state()["held"], {})
                else:
                    self.assertEqual(set(self.held_by(self.other, live=True)), {"device-profiles"})

    # -- the claim, on a device the released version had mixed
    def mixed(self) -> None:
        self.first_account()
        member = self.members[self.account]
        with mock.patch("luma_connect_sync.device_data.Owners.held", lambda *_: ""), \
                mock.patch("luma_connect_sync.device_data.Owners.settle", lambda *_: None):
            self.sign_in(self.other)
            self.cycles()
        self.forget_owners()
        self.sync = self.start()
        self.assertTrue(member)

    def test_a_claim_merges_and_loses_nothing(self) -> None:
        self.mixed()
        self.changes_under_the_other()
        self.cycles()
        self.assertEqual(set(self.sync.state()["other_account"]), set(device_data.TYPES))
        member = self.members[self.other]       # B's other device changes the same things meanwhile
        saved, self.portal = self.portal, []
        theirs = FakeKeyring()
        part = passwords.Passwords(member.engine, member.local, member.hub.device, "computer", keyring=theirs, entries=[], installed=set)
        member.account.refresh()
        part.run()
        theirs.store("keep", secret_item("keep"), "keep 2 elsewhere")
        theirs.store("edit", secret_item("edit"), "edit 2 elsewhere")
        part.run()
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        path = member.root / "home/.var/app" / base.APP / "data/note.txt"
        path.write_text("note 2, elsewhere")
        os.utime(path, (time.time() + 60,) * 2)
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        self.portal = saved
        self.assertEqual({*self.sync.claim_device_data(), *device_data.SECRETS}, {*device_data.TYPES})
        self.assertEqual([self.sync.claim_device_data(kind) for kind in device_data.SECRETS], [[kind] for kind in device_data.SECRETS])
        self.cycles(3)
        here, text = self.secrets(), json.dumps(self.held_by(self.other))
        self.assertEqual(here["keep"], "keep 2 elsewhere")
        self.assertIn("note changed under B", text + json.dumps([p.read_text() for p in self.sync.appdata.versions_root.rglob("*.txt")]))
        self.assertIn("made under B", text)

    def test_a_held_type_is_not_shown_as_synced(self) -> None:
        from luma_connect_sync import profile
        self.mixed()
        self.cycles()
        held, shown = self.sync.state()["other_account"], profile.category_states(self.sync)
        self.assertEqual({kind for kind in held if shown.get(kind) == "ok"}, set(), "Luma Connect shows these as synced")

    def test_a_claim_during_a_cycle_is_synced_without_another_change(self) -> None:
        self.mixed()
        self.keyring.add("later", secret_item("later"), "made later")
        self.cycles()
        publish = self.sync.sessions.publish

        def claim(*args, **kw):                 # the service answers ClaimDeviceData on its pool, beside the worker's cycle
            self.sync.claim_device_data("passwords")
            return publish(*args, **kw)
        self.sync.recheck = True
        with mock.patch.object(self.sync.sessions, "publish", claim):
            self.sync.cycle(remote_seq=self.fake.accounts[self.other]["seq"])
        for _ in range(3):
            seq = self.fake.accounts[self.other]["seq"]
            self.sync.list_zones(seq)               # as the long-poll does: a light cycle must not swallow the claim
            self.sync.cycle(remote_seq=seq)
        self.assertIn("made later", json.dumps(self.held_by(self.other)))

    # -- nothing secret where it doesn't belong
    def test_nothing_secret_in_owners_logs_errors_or_names(self) -> None:
        with self.assertLogs("luma-connect-sync", "DEBUG") as logs:
            self.a_then_b_then_a()
            self.sign_in(self.account)
            self.cycles(3)
            said = json.dumps(self.sync.state())
        root = self.home / ".local/state/luma/connect-sync"
        names = [str(p.relative_to(self.home)) for p in self.home.rglob("*")]
        for text in ((root / "owners.json").read_text(), "\n".join(logs.output), said, "\n".join(names)):
            for word in ("of A", "under B", "of B", self.account, self.other):
                self.assertNotIn(word, text)


for name in [n for n in dir(base.DeviceDataTests) if n.startswith("test")]:
    setattr(ReturnTests, name, None)
secret_item = base.secret_item


class ClaimOverDBus(test_service.ServiceTests):
    """ClaimDeviceData on a private session bus: the real service in its own process."""

    def started(self, allow: bool):
        child = test_service.CHILD
        if allow:
            child = child.replace("service.Service().run()", "service.Service._authorized = lambda *_: True\nservice.Service().run()")
        with mock.patch.object(test_service, "CHILD", child):
            return self.device("Desktop")[0]

    def claim(self, bus, kind: str):
        return json.loads(self.call(bus, "ClaimDeviceData", base.gi.repository.GLib.Variant("(s)", (kind,)), "(s)")[0])

    def refused(self, bus, kind: str) -> str:
        from gi.repository import GLib
        with self.assertRaises(GLib.Error) as error:
            self.claim(bus, kind)
        return error.exception.message

    def set_up(self, bus) -> None:
        from gi.repository import GLib
        words, check = self.call(bus, "BeginSetup", None, "(asai)")
        self.call(bus, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))

    def test_claim_over_dbus(self) -> None:
        bus = self.started(True)
        self.assertIn("not joined", self.refused(bus, "passwords"))
        self.set_up(bus)
        self.assertEqual(json.loads(self.call(bus, "GetState", None, "(s)")[0])["other_account"], {})
        self.assertEqual(self.claim(bus, ""), [])
        self.assertIn("nonsense", self.refused(bus, "nonsense"))
        path = self.root / "Desktop/.local/state/luma/connect-sync/owners.json"
        data = json.loads(path.read_text())
        data["types"]["passwords"] = {"unknown": True}
        data["types"]["wifi"] = {"owner": "0" * 32, "device": "other", "away": True}
        path.write_text(json.dumps(data))
        self.assertIn("belong to another", self.refused(bus, "wifi"))
        self.assertEqual(self.claim(bus, ""), [], "passwords are only given by name")
        self.assertEqual(self.claim(bus, "passwords"), ["passwords"])
        self.assertEqual(set(json.loads(self.call(bus, "GetState", None, "(s)")[0])["other_account"]), {"wifi"})

    def test_claim_needs_the_password_and_no_sandbox(self) -> None:
        bus = self.started(False)
        self.set_up(bus)
        message = self.refused(bus, "")
        self.assertIn("NotAuthorized", message)
        from luma_connect_sync import service
        self.assertNotIn("ClaimDeviceData", {m for methods in service.SANDBOXED_CALLERS.values() for m in methods})


for name in [n for n in dir(test_service.ServiceTests) if n.startswith("test")]:
    setattr(ClaimOverDBus, name, None)

class RandomHistories(unittest.TestCase):
    def test_short_histories(self) -> None:
        """device_data_histories.py, a few of them: nothing of one account in the other, nothing lost."""
        import device_data_histories as histories
        self.addCleanup(histories.History.tearDownClass)
        histories.History.setUpClass()
        for mode, seed in [("two", n) for n in range(6)] + [("one", n) for n in range(3)]:
            case = type("One", (histories.History,), {"MODE": mode, "SEED": seed, "ABSENT": mode == "two", "LARGE": mode == "two" and seed > 2})("runTest")
            result = unittest.TestResult()
            case.run(result)
            self.assertEqual([text for _case, text in result.failures + result.errors], [], f"{mode} {seed}")


if __name__ == "__main__":
    unittest.main()
