# SPDX-License-Identifier: Apache-2.0
"""Settings put back from a backup, reset, or from under another account (store_mark.py): none of their values replaces a
newer one in the account, what isn't set here resets nothing, and what the person changes goes out at once."""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from luma_connect_sync import settings_sync, store_mark  # noqa: E402
from luma_connect_sync.hub import Hub, Offline  # noqa: E402

HELD = base.DeviceDataTests
MEMBER = settings_sync                  # the code the account's other device runs
KEYS = "org.gnome.desktop.wm.keybindings"
SET = {"accent": (base.LOOK, "accent-color", "s"), "buttons": ("org.gnome.desktop.wm.preferences", "button-layout", "s"),
       "close": (KEYS, "close", "as"), "minimize": (KEYS, "minimize", "as")}
CATEGORY = {"accent": "appearance", "buttons": "settings", "close": "keyboard", "minimize": "keyboard"}
PICTURE = ("org.gnome.desktop.background", "picture-uri")
EVERYTHING = set(settings_sync.CATEGORIES)


def full(name: str) -> str:
    return "/".join(SET[name][:2])


class SettingsStoreTests(HELD):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch("luma_connect_sync.account.Account.JOIN_ANSWERS_PER_DAY", 10_000)
        patch.start()
        self.addCleanup(patch.stop)
        self.ini = self.home / "gsettings.ini"
        self.files = (self.ini, self.home / "gsettings.ini.mark")

    @staticmethod
    def write(backend, name: str, value: str) -> None:
        schema, key, kind = SET[name]
        assert backend.write(schema, key, kind, f"'{value}'" if kind == "s" else f"['{value}']")

    @staticmethod
    def read(backend, name: str) -> str:
        return backend.read(*SET[name][:2])[1].strip("[]'")

    def put(self, name: str, value: str | None) -> None:
        if value is None:
            self.backend.settings(SET[name][0]).reset(SET[name][1])
            self.backend.Gio.Settings.sync()
        else:
            self.write(self.backend, name, value)

    def here(self) -> dict:
        return {name: self.read(self.backend, name) for name in SET}

    def backup(self) -> list:
        return [path.read_bytes() if path.exists() else None for path in self.files]

    def restore(self, saved: list) -> None:
        for path, content in zip(self.files, saved):
            path.unlink(missing_ok=True)
            if content is not None:
                path.write_bytes(content)
        self.backend = settings_sync.Backend(self.schemas, self.ini)
        self.sync.system_settings._backend = self.backend

    def reset(self) -> None:
        self.restore([None, None])

    def holds(self, account: str | None = None) -> dict:
        rows = {name: row for zone, rows in self.held_by(account or self.account).items() if zone.startswith("settings-") for name, row in rows.items()}
        return {name: rows[full(name)]["v"].strip("[]'") for name in SET if full(name) in rows}

    def other_device(self, account: str | None = None):
        member = self.members[account or self.account]
        if not hasattr(member, "settings"):
            member.settings = MEMBER.SystemSettings(member.engine, member.local, member.hub.device, "computer", home=member.root / "home", tables=base.TABLES,
                                                    backend=MEMBER.Backend(self.schemas, member.root / "gsettings.ini"))
        member.account.refresh()
        member.settings.run(EVERYTHING)
        return member.settings

    def elsewhere(self, name: str, value: str) -> None:
        other = self.other_device()
        self.write(other.backend, name, value)
        other.run(EVERYTHING)

    def start_with(self, value: str = "v1") -> dict:
        for name in SET:
            self.put(name, f"{value}-{name}")
        self.sign_in(self.account)
        self.cycles()
        self.same({name: f"{value}-{name}" for name in SET})
        return {name: f"{value}-{name}" for name in SET}

    def same(self, want: dict) -> None:
        self.assertEqual(self.holds(), want)
        self.assertEqual(self.here(), want)

    def changed_twice(self) -> tuple[list, dict]:
        """A backup, then a change here and one elsewhere: (the backup, what counts)."""
        want = self.start_with()
        old = self.backup()
        self.put("accent", "v2-accent")
        self.cycles()
        self.elsewhere("close", "v2-close")
        self.cycles()
        self.same(want := {**want, "accent": "v2-accent", "close": "v2-close"})
        return old, want

    def offline(self):
        def no(*_args, **_kw):
            raise Offline("offline")
        return mock.patch.multiple(Hub, get=no, post=no)

    # -- 1. put back, reset, fresh
    def test_older_settings_replace_nothing(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        self.cycles()
        self.same(want)
        self.elsewhere("buttons", "v3-buttons")
        self.cycles()
        self.same({**want, "buttons": "v3-buttons"})

    def test_a_reset_resets_nothing_elsewhere(self) -> None:
        _old, want = self.changed_twice()
        self.reset()
        self.cycles()
        self.same(want)

    def test_older_settings_found_by_the_next_start(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        self.sync = self.start()
        self.cycles()
        self.same(want)

    def test_the_cycle_isnt_skipped_for_the_same_values_in_another_store(self) -> None:
        want = self.start_with()
        old = self.backup()
        self.put("accent", "v2-accent")
        self.cycles()
        self.put("accent", "v1-accent")
        self.cycles(3)
        seq = self.sync.local.get("cycle_seq")
        self.assertTrue(self.sync.idle(seq))
        self.restore(old)
        self.assertFalse(self.sync.idle(seq))
        self.sync.cycle(remote_seq=seq)
        self.put("accent", "v3-accent")                 # the person's, in a store that was compared
        self.sync.cycle_settings({full("accent")})
        self.same({**want, "accent": "v3-accent"})

    # -- changed after the store was put back, before the next pass
    def unlisted(self, **values: str) -> tuple[list, dict]:
        """Settings from before this version are put back: no mark, and values that no list has."""
        want = self.start_with()
        for name, value in values.items():
            self.put(name, value)
        self.backend.Gio.Settings.sync()
        self.restore([self.ini.read_bytes(), None])
        self.cycles()
        return want

    def test_a_change_made_after_the_older_settings_were_put_back_counts(self) -> None:
        old, want = self.changed_twice()
        for live in (False, True):
            with self.subTest(live=live):
                self.restore(old)
                self.put("accent", f"v3-{live}")
                if live:
                    self.sync.cycle_settings({full("accent")})
                self.cycles()
                self.same(want := {**want, "accent": f"v3-{live}"})
                self.assertIsNone(self.sync.state()["attention"])
                self.assertEqual(self.sync.device_only_settings(), [])

    def test_a_change_before_the_start_that_finds_the_older_settings_counts(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        self.put("accent", "v3-accent")
        self.sync = self.start()
        self.sync.system_settings.by_person = lambda _name: False
        with self.offline():
            self.sync.recheck = True
            self.sync.cycle()
            with self.assertRaises(Offline):
                self.sync.system_settings.run(EVERYTHING)
        self.cycles()
        self.same({**want, "accent": "v3-accent"})

    def test_set_to_a_former_value_is_old(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        self.put("close", "v1-close")
        self.cycles()
        self.same(want)

    def test_a_value_that_only_an_offline_look_saw_is_old(self) -> None:
        want = self.start_with()
        self.put("accent", "v2-accent")
        with self.offline(), self.assertRaises(Offline):
            self.sync.system_settings.run(EVERYTHING)
        old = self.backup()
        self.put("accent", "v3-accent")
        self.cycles()
        self.restore(old)
        self.cycles()
        self.same({**want, "accent": "v3-accent"})

    def test_what_nobody_can_tell_stays_on_both_sides_and_is_said(self) -> None:
        want = self.unlisted(accent="from before", close="from before")
        self.assertEqual(self.holds(), want)
        self.assertEqual(self.here(), {**want, "accent": "from before", "close": "from before"})
        self.assertEqual(self.sync.state()["attention"], {"reason": "unsure", "detail": "Some settings aren’t the same here and in your account. "
                                                          "Both were kept. Change one here to sync it again."})
        self.sync = self.start()
        self.cycles()
        self.assertEqual(self.sync.device_only_settings(), sorted([full("accent"), full("close")]))
        self.put("accent", "v2-accent")                     # changed here: the person's
        self.cycles()
        self.assertEqual(self.holds(), {**want, "accent": "v2-accent"})
        self.elsewhere("close", "from before")              # the account has the same now
        self.cycles()
        self.same({**want, "accent": "v2-accent", "close": "from before"})
        self.assertIsNone(self.sync.state()["attention"])
        self.elsewhere("close", "v3-close")
        self.cycles()
        self.assertEqual(self.here()["close"], "v3-close")

    def test_it_is_said_for_a_week_and_not_for_a_category_that_is_off(self) -> None:
        self.unlisted(close="from before")
        self.sync.set_setting(category="keyboard", on=False)
        self.assertIsNone(self.sync.state()["attention"])
        self.sync.set_setting(category="keyboard", on=True)
        self.assertEqual(self.sync.state()["attention"]["reason"], "unsure")
        row = self.sync.local.get("unsure:settings")
        self.sync.local.put("unsure:settings", {**row, "at": row["at"] - 8 * 86400})
        self.assertIsNone(self.sync.state()["attention"])
        self.assertEqual(self.here()["close"], "from before")

    def test_what_nobody_can_tell_over_another_accounts_time(self) -> None:
        want = self.unlisted(accent="from before")
        self.sign_in(self.other)
        self.cycles()
        self.assertEqual(self.holds(self.other), {})
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds(), want)
        self.assertEqual(self.here(), {**want, "accent": "from before"})
        self.put("accent", "v2-accent")
        self.cycles()
        self.same({**want, "accent": "v2-accent"})

    def test_there_and_back_twice(self) -> None:
        want = self.start_with()
        for turn in range(2):
            self.sign_in(self.other)
            self.cycles()
            if not turn:
                self.put("accent", "of-B")
                self.cycles()
            self.sign_in(self.account)
            self.cycles(3)
            self.assertEqual(self.holds(), want)
            self.assertEqual(self.here(), {**want, "accent": "of-B"})
        self.put("close", "v2-close")
        self.cycles()
        self.assertEqual(self.holds(), {**want, "close": "v2-close"})
        self.assertEqual(self.holds(self.other), {})

    def test_settings_backed_up_before_the_other_accounts_first_pass(self) -> None:
        want = self.start_with()
        real = settings_sync.SystemSettings.backend
        with mock.patch.object(settings_sync.SystemSettings, "backend", property(lambda _self: self.backend)):
            self.sign_in(self.other, join=False)
        self.assertIs(settings_sync.SystemSettings.backend, real)
        self.put("accent", "of-B")
        old = self.backup()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds(), want)
        self.restore(old)
        self.cycles(3)
        self.assertEqual(self.holds(), want)
        self.assertEqual(self.here(), {**want, "accent": "of-B"})

    def test_a_value_of_the_other_account_put_back_after_it_was_changed_here(self) -> None:
        want = self.start_with()
        self.sign_in(self.other)
        self.cycles()
        self.put("accent", "of-B")
        self.sign_in(self.account)
        self.sync.set_setting(category="wallpaper", on=True)
        self.cycles(3)
        self.assertFalse(self.sync.local.get("return:settings"))
        old = self.backup()                                 # marked by this account, with that value in it
        self.put("accent", "v2-accent")
        self.cycles()
        self.restore(old)
        self.cycles(3)
        self.assertEqual(self.holds(), {**want, "accent": "v2-accent"})

    def test_settings_put_back_while_the_look_reads_them(self) -> None:
        old, want = self.changed_twice()
        oldest = [old[0].replace(b"v1-", b"v0-"), None]
        for first, then in ((self.backup(), old), (old, oldest)):
            self.restore(first)
            real, done = settings_sync.Backend.read, []

            def swap(backend, *key):
                if not done and key == SET["minimize"][:2]:
                    done.append(self.restore(then))
                return real(self.backend, *key)
            with mock.patch.object(settings_sync.Backend, "read", swap):
                self.assertEqual(self.sync.cycle_settings(None)["sent"], 0)
            self.assertTrue(done)
            self.assertTrue(self.sync.recheck)
            self.assertEqual(self.holds(), want)
            self.assertNotIn(f"had:settings:{full('accent')}", {key for key, row in self.sync.owners.local_rows("had:settings:").items()
                                                                if self.had(row, "v0-accent")})
            if then is old:
                self.cycles()
                self.same(want)

    def had(self, row: dict, value: str) -> bool:
        one = store_mark.Had(self.sync.engine, self.sync.local, "settings")
        return one.value(full("accent"), f"'{value}'") in row["v"]

    # -- 2. another account
    def put_back_from_the_other(self, join: bool) -> None:
        want = self.start_with()
        self.sign_in(self.other, join=join)
        self.sync.cycle()
        for name in SET:
            self.put(name, f"of-B-{name}")
        self.sync.cycle()
        of_b = self.backup()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds(), want)
        self.assertEqual(self.here(), {name: f"of-B-{name}" for name in SET})       # stays, on this device only
        for name in SET:
            self.put(name, f"v2-{name}")
        self.cycles()
        self.same(want := {name: f"v2-{name}" for name in SET})
        for sign_in_again in (False, True):
            self.restore(of_b)
            if sign_in_again:
                self.sign_in(self.account)
            self.sync.cycle_settings({full("accent")})
            self.cycles(3)
            self.assertEqual(self.holds(), want, sign_in_again)
        self.put("close", "v3-close")
        self.cycles()
        self.assertEqual(self.holds(), {**want, "close": "v3-close"})
        if join:
            self.assertEqual(self.holds(self.other), {})

    def test_settings_from_another_accounts_time_put_back_later(self) -> None:
        self.put_back_from_the_other(True)

    def test_settings_from_a_sign_in_that_never_joined_put_back_later(self) -> None:
        self.put_back_from_the_other(False)

    def test_a_reset_where_another_account_was(self) -> None:
        want = self.start_with()
        self.sign_in(self.other)
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.reset()
        self.cycles()
        self.same(want)
        self.assertEqual(self.sync.device_only_settings(), [])

    # -- 3. what the person changes, and the pass of its own it gets
    def test_a_change_goes_out_at_once(self) -> None:
        want = self.start_with()
        for number in (2, 3):
            self.put("accent", f"v{number}-accent")
            self.assertEqual(self.sync.cycle_settings({full("accent")})["sent"], 1)
            self.same({**want, "accent": f"v{number}-accent"})
        self.put("accent", None)                        # a reset of one setting is a change too
        self.sync.cycle_settings({full("accent")})
        self.same({**want, "accent": "blue"})

    def test_the_live_pass_compares_every_setting(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        self.sync.cycle_settings({full("buttons")})     # not the category that differs
        self.assertEqual(self.holds(), want)
        self.sync.cycle_settings({full("accent")})
        self.sync.cycle_settings({full("close")})
        self.same(want)

    def test_a_change_after_an_offline_look_goes_out(self) -> None:
        old, want = self.changed_twice()
        self.restore(old)
        with self.offline():
            self.sync.recheck = True
            self.sync.cycle()
            with self.assertRaises(Offline):
                self.sync.system_settings.run(EVERYTHING)
            self.put("accent", "v3-accent")
            with self.assertRaises(Offline):
                self.sync.system_settings.run(EVERYTHING)
        self.cycles()
        self.same({**want, "accent": "v3-accent"})

    def test_a_setting_kept_apart_and_changed_offline_goes_out(self) -> None:
        want = self.start_with()
        self.sign_in(self.other)
        self.cycles()
        self.put("accent", "of-B")
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.sync.device_only_settings(), [full("accent")])
        self.put("accent", "v2-accent")
        with self.offline(), self.assertRaises(Offline):
            self.sync.system_settings.run(EVERYTHING)
        self.cycles()
        self.same({**want, "accent": "v2-accent"})

    # -- 4. only the state of Sync is gone
    def test_the_state_lost(self) -> None:
        _old, want = self.changed_twice()
        self.elsewhere("accent", "v3-accent")
        self.put("close", "never sent")
        kept = {row[0]: row[1] for row in self.sync.local.db.execute("SELECT key,value FROM kv WHERE key NOT LIKE '%sett%'")}
        with self.sync.local.lock:
            self.sync.local.db.execute("DELETE FROM kv")
            self.sync.local.db.execute("DELETE FROM mirror")
            self.sync.local.db.execute("DELETE FROM tokens")
        self.assertIn("mark:passwords", kept)
        self.sync = self.start()
        self.cycles()
        want["accent"] = "v3-accent"
        self.assertEqual(self.holds(), want)            # the question of a new device is open: nothing goes out meanwhile
        self.sync.set_join_choice("account")
        self.cycles()
        self.same(want)
        self.put("close", "v4-close")
        self.cycles()
        self.same({**want, "close": "v4-close"})

    # -- 5. a category that is off
    def test_a_category_turned_on_later(self) -> None:
        for back in (False, True):
            with self.subTest(another_account=back):
                old, want = self.changed_twice() if not back else (self.backup(), self.holds())
                if back:
                    self.sign_in(self.other)
                    self.cycles()
                    for name in SET:
                        self.put(name, f"of-B-{name}")
                    self.sync.cycle()
                    old = self.backup()
                    self.sign_in(self.account)
                self.sync.set_setting(category="keyboard", on=False)
                self.restore(old)
                self.cycles(3)
                self.sync.set_setting(category="keyboard", on=True)
                self.cycles()
                self.assertEqual(self.holds(), want)
                if not back:
                    self.assertEqual(self.here(), want)

    def test_a_change_while_its_category_is_off_goes_out_when_it_is_on(self) -> None:
        old, want = self.changed_twice()
        self.sync.set_setting(category="keyboard", on=False)
        self.restore(old)
        self.cycles()
        self.put("close", "v3-close")
        self.cycles()
        self.assertEqual(self.holds(), want)
        self.sync.set_setting(category="keyboard", on=True)
        self.cycles()
        self.same({**want, "close": "v3-close"})

    def test_settings_put_back_while_a_return_is_open(self) -> None:
        """The return waits for a category that is off: what it compared already isn't edited by an older store."""
        want = self.start_with()
        self.sign_in(self.other)
        self.cycles()
        self.sign_in(self.account)
        self.sync.set_setting(category="keyboard", on=False)
        self.cycles(3)
        self.assertTrue(self.sync.local.get("return:settings"))
        old = self.backup()
        self.put("accent", "v2-accent")
        self.sync.cycle_settings({full("accent")})
        self.assertEqual(self.holds()["accent"], "v2-accent")
        self.restore(old)
        self.cycles(3)
        for category in ("keyboard", "wallpaper"):
            self.sync.set_setting(category=category, on=True)
        self.cycles(3)
        self.assertEqual(self.holds(), {**want, "accent": "v2-accent"})
        self.assertFalse(self.sync.local.get("return:settings"))
        self.assertEqual(json.loads(self.backend.unpack("s", self.files[1].read_text()))["used"], [store_mark.sign_in(self.sync.hub.device)])

    def test_the_same_account_again_while_a_return_is_open(self) -> None:
        want = self.start_with()
        self.sign_in(self.other)
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertTrue(self.sync.local.get("return:settings"))
        old = self.backup()
        for number, put_back in enumerate((False, True), 2):
            self.put("accent", f"v{number}-accent")
            self.cycles()
            self.elsewhere("accent", f"v{number}-elsewhere")
            if put_back:
                self.restore(old)
            self.sign_in(self.account)
            self.cycles(3)
            self.assertEqual(self.holds(), {**want, "accent": f"v{number}-elsewhere"})
            if not put_back:
                self.same({**want, "accent": f"v{number}-elsewhere"})

    # -- 6. wallpaper files
    def test_an_older_wallpaper(self) -> None:
        images = self.home / "Pictures"
        images.mkdir()
        for name in ("one", "two"):
            (images / f"{name}.png").write_bytes(name.encode() * 50)
        uri = lambda name: f"'{(images / name).as_uri()}.png'"  # noqa: E731
        self.backend.write(*PICTURE, "s", uri("one"))
        self.start_with()
        self.sync.set_setting(category="wallpaper", on=True)
        self.cycles()
        old = self.backup()
        self.backend.write(*PICTURE, "s", uri("two"))
        self.cycles()
        record = lambda: self.held_by(self.account)["settings-wallpaper-shared"]["/".join(PICTURE)]["file"]["sha256"]  # noqa: E731
        shown = lambda: Path(self.backend.read(*PICTURE)[1].strip("'")[7:]).read_bytes()  # noqa: E731
        two = record()
        self.restore(old)
        self.cycles()
        self.assertEqual((record(), shown()), (two, b"two" * 50))
        for path in (self.home / ".local/share/backgrounds/luma-sync").iterdir():      # the folder of files is from before, too
            path.unlink()
        self.files[1].unlink()
        self.cycles()
        self.assertEqual((record(), shown()), (two, b"two" * 50))

    # -- 7. nothing changed
    def test_a_pass_that_changes_nothing_writes_nothing(self) -> None:
        self.backend.write(*PICTURE, "s", "'file:///nowhere/gone.png'")     # an image that can't be sent
        self.start_with()
        self.sync.set_setting(category="wallpaper", on=True)
        self.cycles(3)
        rows = lambda: dict(self.sync.local.db.execute("SELECT key,value FROM kv WHERE key LIKE 'setting:%' OR key LIKE 'mark:%' OR key='settings_clock'"))  # noqa: E731
        before, saved, seq = rows(), self.backup(), self.sync.account.state(fresh=True)["seq"]
        with mock.patch.object(settings_sync.Backend, "write", side_effect=AssertionError), \
                mock.patch.object(settings_sync.Backend, "put_mark", side_effect=AssertionError):
            self.cycles(3)
            self.sync.cycle_settings({full("accent")})
            self.sync.cycle_settings()
        self.assertEqual((rows(), self.backup(), self.sync.account.state(fresh=True)["seq"]), (before, saved, seq))

    # -- found in Notes' reviews
    def test_settings_put_back_while_a_pass_runs(self) -> None:
        old, want = self.changed_twice()
        for moment in ("_tick", "save_many"):
            with self.subTest(moment):
                owner = self.sync.system_settings if moment == "_tick" else self.sync.engine
                real, done = getattr(owner, moment), []

                def swap(*args, **kw):
                    answer = real(*args, **kw)
                    if not done:
                        done.append(self.restore(old))
                    return answer
                self.put("minimize", f"v3-{moment}")
                with mock.patch.object(owner, moment, swap):
                    self.sync.cycle_settings({full("minimize")})
                self.assertTrue(done)
                self.assertTrue(self.sync.recheck)
                self.cycles(3)
                if moment == "save_many":
                    want["minimize"] = f"v3-{moment}"
                self.same(want)

    def test_settings_put_back_while_they_are_read(self) -> None:
        old, want = self.changed_twice()
        real = settings_sync.SystemSettings._apart

        def swap(*args):
            self.restore(old)
            return real(*args)
        with mock.patch.object(settings_sync.SystemSettings, "_apart", swap):
            self.sync.cycle_settings({full("accent")})
        self.assertEqual(self.holds(), want)
        self.cycles()
        self.same(want)

    def test_a_store_that_cant_say_is_neither_compared_nor_sent(self) -> None:
        want = self.start_with()
        self.put("accent", "v2-accent")
        with mock.patch.object(settings_sync.Backend, "mark", side_effect=settings_sync.Unreadable("no")):
            self.sync.recheck = True
            self.assertEqual(self.sync.cycle()["state"], "up_to_date")
            self.assertIsNone(self.sync.cycle_settings({full("accent")}))
            self.assertEqual(self.holds(), want)
        self.cycles()
        self.same({**want, "accent": "v2-accent"})

    def test_killed_around_the_mark(self) -> None:
        old, want = self.changed_twice()
        for number, written in enumerate((False, True)):
            real = settings_sync.Backend.put_mark

            def killed(backend, said):
                if written:
                    real(backend, said)
                raise KeyboardInterrupt
            self.restore(old)
            with mock.patch.object(settings_sync.Backend, "put_mark", killed), self.assertRaises(KeyboardInterrupt):
                self.sync.system_settings.run(EVERYTHING)
            self.sync = self.start()
            if written:
                self.put("buttons", f"v{number + 2}-buttons")        # compared, so this is the person's
                want["buttons"] = f"v{number + 2}-buttons"
            self.cycles()
            self.same(want)

    # -- random
    def changed_before_the_pass(self, name: str, n: int, want: dict, on: bool) -> str:
        """A change in the store that was just put back. In one from another account's time nobody can tell whose it is."""
        mark = self.sync.system_settings.mark()
        found, seen = mark.compare(), mark.seen
        if found == store_mark.OTHER or self.sync.local.get("return:settings") or (not on and CATEGORY[name] == "keyboard"):
            return ""
        self.put(name, f"v{n}-{name}")
        if found == store_mark.SAME or store_mark.valid(seen):
            want[name] = f"v{n}-{name}"
        return f", then {name} v{n}"

    def history(self, seed: int) -> None:
        """Changes on two devices, settings put back or reset, another account's time: the account always has what was changed last."""
        rng, want, saved, n, on = random.Random(seed), self.start_with("v0"), [], 0, True
        of_b: list = []
        for step in range(16):
            what, name, n = rng.random(), rng.choice(list(SET)), n + 1
            said = ""
            if what < .35:
                if not on and CATEGORY[name] == "keyboard":
                    continue
                self.put(name, f"v{n}-{name}")
                want[name] = f"v{n}-{name}"
                if rng.random() < .3:
                    saved.append(self.backup())         # with a change that wasn't sent yet
                said = f"put {name} v{n}"
            elif what < .5:
                self.elsewhere(name, f"v{n}-{name}")
                want[name] = f"v{n}-{name}"
                said = f"elsewhere {name} v{n}"
            elif what < .7 and (saved or of_b):
                self.restore(rng.choice(saved + of_b))
                said = "restore"
                if rng.random() < .5:
                    said += self.changed_before_the_pass(name, n, want, on)
            elif what < .78:
                self.reset()
                said = "reset"
                if rng.random() < .5:
                    said += self.changed_before_the_pass(name, n, want, on)
            elif what < .86:
                on = not on
                self.sync.set_setting(category="keyboard", on=on)
                said = f"keyboard {on}"
            elif what < .93:
                self.sign_in(self.other, join=rng.random() < .7)
                self.sync.cycle()
                if rng.random() < .3 and saved:
                    self.restore(rng.choice(saved))
                    self.sync.cycle()
                self.put(name, f"of-B{n}")
                if rng.random() < .7:
                    self.sync.cycle()
                of_b.append(self.backup())
                self.sign_in(self.account)
                self.sync.set_setting(category="keyboard", on=on)
                said = f"B {name}"
            else:
                self.sync = self.start()
                said = "start"
            self.steps = [*getattr(self, "steps", []), said]
            if said.startswith("put") and rng.random() < .5:
                self.sync.cycle_settings({full(name)})
            elif rng.random() < .3:
                with self.offline():
                    self.sync.recheck = True
                    self.sync.cycle()
            self.cycles(2)
            if rng.random() < .4:
                saved.append(self.backup())
            holds = self.holds()
            self.assertEqual(holds, want, f"seed {seed}, step {step}: {self.steps}")
            apart = set(self.sync.device_only_settings())
            for one, value in self.here().items():
                if full(one) not in apart and (on or CATEGORY[one] != "keyboard"):
                    self.assertEqual(value, want[one], f"seed {seed}, step {step}, here {one}: {self.steps}")
        if self.other in self.members:
            self.assertEqual(self.holds(self.other), {})

    def test_histories(self) -> None:
        self.history(1)

    def test_another_history(self) -> None:
        self.history(2)


for name in [n for n in dir(HELD) if n.startswith("test")]:
    setattr(SettingsStoreTests, name, None)


class ManySettingsTests(SettingsStoreTests):
    """A hundred settings: an update, and settings from before it, must not become a hundred questions."""
    KEYS = [f"key-{n:03}" for n in range(100)]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        text = base.SCHEMAS.replace('<key name="close"', "".join(f'<key name="{key}" type="as"><default>[]</default></key>' for key in cls.KEYS) + '<key name="close"')
        (cls.schemas / "test.gschema.xml").write_text(text)
        subprocess.run(["glib-compile-schemas", str(cls.schemas)], check=True)

    def fill(self, value: str) -> None:
        settings = self.backend.settings(KEYS)
        for key in self.KEYS:
            settings.set_strv(key, [f"{value}-{key}"])
        self.backend.Gio.Settings.sync()

    def many(self, account: bool) -> set[str]:
        """The beginnings of the values here, or of those in the account."""
        if not account:
            return {self.backend.read(KEYS, key)[1].strip("[]'").split("-")[0] for key in self.KEYS}
        rows = {name: row for zone, rows in self.held_by(self.account).items() if zone.startswith("settings-") for name, row in rows.items()}
        return {rows[f"{KEYS}/{key}"]["v"].strip("[]'").split("-")[0] for key in self.KEYS}

    def test_an_update_asks_nothing(self) -> None:
        self.fill("a")
        self.sign_in(self.account)
        self.cycles()
        before = self.backup()[0]
        with self.sync.local.lock:              # as the version before left it
            self.sync.local.db.execute("DELETE FROM kv WHERE key LIKE 'had:%' OR key LIKE 'mark:%'")
        self.files[1].unlink()
        self.put("accent", "changed before the update")
        self.sync = self.start()
        self.cycles()
        self.assertEqual((self.many(True), self.many(False)), ({"a"}, {"a"}))
        self.assertEqual(self.holds()["accent"], "changed before the update")
        self.fill("b")
        self.cycles()
        self.assertEqual((self.many(True), self.many(False)), ({"b"}, {"b"}))
        self.restore([before, None])            # a backup from before the update, of values the update found here
        self.cycles()
        self.assertEqual((self.many(True), self.many(False)), ({"b"}, {"b"}))
        self.assertEqual(self.sync.device_only_settings(), [])
        self.assertIsNone(self.sync.state()["attention"])

    def test_settings_from_before_it_are_one_question(self) -> None:
        self.fill("x")
        oldest = self.backup()[0]
        self.fill("a")
        self.sign_in(self.account)
        self.cycles()
        self.restore([oldest, None])
        self.cycles()
        self.assertEqual((self.many(True), self.many(False)), ({"a"}, {"x"}))
        self.assertEqual(self.sync.state()["attention"]["detail"],
                         "Some settings aren’t the same here and in your account. Both were kept. Change one here to sync it again.")
        self.assertEqual(len(self.sync.device_only_settings()), 100)


for name in [n for n in dir(SettingsStoreTests) if n.startswith("test")]:
    setattr(ManySettingsTests, name, ManySettingsTests.__dict__.get(name))


@unittest.skipUnless(base.gi is not None and shutil.which("dconf") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "needs dconf and a session bus")
class DconfTests(unittest.TestCase):
    def test_the_mark_is_in_dconf(self) -> None:
        with mock.patch.dict(os.environ, {"GSETTINGS_BACKEND": "memory"}):
            backend = settings_sync.Backend()
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("dconf asked")):
                backend.put_mark({"id": "1", "used": []})
                self.assertEqual((backend.mark(), settings_sync.Backend().mark()), ({"id": "1", "used": []}, None))
        with mock.patch.dict(os.environ):
            os.environ.pop("GSETTINGS_BACKEND", None)
            backend = settings_sync.Backend()
        with mock.patch.object(settings_sync, "MARK_PATH", "/org/projectluma/connect-sync/test-mark"):
            self.addCleanup(subprocess.run, ["dconf", "reset", settings_sync.MARK_PATH], check=False)
            self.assertIsNone(backend.mark())
            said = {"id": "a'b\"c", "used": ["1"]}
            backend.put_mark(said)
            self.assertEqual(backend.mark(), said)
        with mock.patch.dict(os.environ, {"PATH": "/nowhere"}), self.assertRaises(settings_sync.Unreadable):
            backend.mark()


if __name__ == "__main__":
    unittest.main()
