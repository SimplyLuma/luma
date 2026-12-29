# SPDX-License-Identifier: Apache-2.0
"""The recovery key stays until the person has another one, and a computer that signs out and in again needs none."""
from __future__ import annotations

import contextlib
import threading
import types
import unittest
from urllib.request import Request, urlopen

from harness import enrol_fake, make_device

from luma_connect_sync import crypto
from luma_connect_sync.account import SyncStateError
from luma_connect_sync.hub import Offline
from luma_connect_sync.keystore import forget_earlier
from test_sync import Base


class ComeBack(Base):
    def on(self, name: str):
        """A device that turned Sync on; its words are ``self.words``."""
        device = self.device(name)
        pending = device.account.begin_setup()
        device.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        device.account.refresh()
        self.words = pending.words
        return device

    def sign_out(self, device) -> None:
        """What Connect does: the Hub forgets the device's token. Nothing on the computer is deleted."""
        request = Request(f"{self.url}/api/hub/sync/devices/{device.hub.device}/revoke", data=b"{}", method="POST",
                          headers={"Authorization": f"Bearer {device.hub.registration.token}", "Content-Type": "application/json"})
        urlopen(request, timeout=10).read()

    def sign_in(self, old, account: str | None = None):
        """The same computer signs in again: another device id over the same folders."""
        device, token = enrol_fake(self.url, account or self.account, old.name)
        new = make_device(old.name, self.url, device, token, self.root / f"{old.name}-{device[:6]}")
        new.account.keystore, new.earlier = old.account.keystore, {**getattr(old, "earlier", {}), old.hub.device: old.local}
        return new

    def come_back(self, device) -> bool:
        def before(earlier):
            local = device.earlier.get(earlier)
            return None if local is None else {k: v for k in ("last", "settings", "earlier_here") if (v := local.get(k)) is not None}
        return device.account.come_back(before)

    def test_the_only_computer_signs_out_and_in(self) -> None:
        a = self.on("Desktop")
        a.engine.save("apps", "one", {"id": "one"})
        for _ in range(3):                      # as often as they like
            self.sign_out(a)
            a = self.sign_in(a)
            self.assertFalse(a.account.activated())
            self.assertTrue(self.come_back(a))
            self.assertTrue(a.account.activated())
            self.assertEqual(a.account.refresh(), "member")
            self.assertEqual(a.account.recovery_words(), self.words, "the words the person wrote down are the ones that count")
            self.assertIsNone(a.local.get("recovery_replaced"))
            self.assertIsNone(a.account.recovery_due())
            a.engine.fetch("apps")
            self.assertEqual(a.engine.get("apps", "one")[1]["id"], "one")
        self.assertEqual(sorted(a.account.members()), [a.hub.device])
        fresh = self.device("New computer")     # and on another computer they open the account
        fresh.account.join_with_recovery(self.words)
        self.assertEqual(fresh.account.refresh(), "member")

    def test_the_last_computer_never_had_the_words(self) -> None:
        a, b = self.on("Desktop"), self.device("Laptop")
        self.joined(a, b)
        self.sign_out(a)
        self.assertEqual(b.account.refresh(), "member")
        self.assertEqual(b.account.recovery_due()["why"], "left")
        with self.assertRaises(SyncStateError):
            b.account.recovery_words()
        self.sign_out(b)
        again = self.sign_in(b)
        self.assertTrue(self.come_back(again))
        self.assertEqual(again.account.refresh(), "member")
        self.assertIsNone(again.account.recovery_due())
        fresh = self.device("New computer")
        fresh.account.join_with_recovery(self.words)
        self.assertEqual(fresh.account.refresh(), "member")

    def test_a_hub_from_before_asks_for_the_words(self) -> None:
        self.need_fake()
        self.fake.returns = False
        a = self.on("Desktop")
        self.sign_out(a)
        a = self.sign_in(a)
        self.assertFalse(self.come_back(a), "it doesn't say who ended the sign-in")
        a.account.join_with_recovery(self.words)
        self.assertEqual(a.account.refresh(), "member")
        self.assertEqual(a.account.recovery_words(), self.words, "and they stay the ones that count")

    def test_with_another_device_at_home(self) -> None:
        a, b = self.on("Desktop"), self.device("Laptop")
        self.joined(a, b)
        self.sign_out(a)
        self.assertEqual(b.account.refresh(), "member")         # a new account key without the desktop
        again = self.sign_in(a)
        self.assertTrue(self.come_back(again))                   # by the words it kept
        self.assertEqual(again.account.refresh(), "member")
        self.assertEqual(again.account.bundle().ask, b.account.bundle().ask)
        self.sign_out(b)                                         # one that kept none is asked for, as any new one
        self.assertEqual(again.account.refresh(), "member")
        other = self.sign_in(b)
        self.assertFalse(self.come_back(other))
        self.assertFalse(other.account.activated())
        self.joined(again, other)

    def test_a_removed_computer_asks(self) -> None:
        """Somebody removed the desktop, which kept the words, and nobody was left to make a new account key."""
        for the_other in ("signs out", "stays"):
            with self.subTest(the_other=the_other):
                self.account = f"acct-stolen-{the_other[:4]}"
                a, b = self.on(f"Desktop {the_other}"), self.device(f"Laptop {the_other}")
                self.joined(a, b)
                b.account.members()
                b.hub.revoke(a.hub.device)              # the Hub's part only: the laptop is off before it makes a new key
                if the_other == "signs out":
                    self.sign_out(b)
                again = self.sign_in(a)
                self.assertFalse(self.come_back(again))
                self.assertIsNone(again.account.bundle())
                if the_other == "signs out":
                    home = self.sign_in(b)
                    self.assertTrue(self.come_back(home))
                    self.assertEqual(home.account.refresh(), "member")
                    self.assertEqual(sorted(home.account.members()), [home.hub.device])

    def test_removed_after_it_came_back(self) -> None:
        a = self.on("Desktop")
        for _ in range(2):
            self.sign_out(a)
            a = self.sign_in(a)
            self.assertTrue(self.come_back(a))
            self.assertEqual(a.account.refresh(), "member")
        b = self.device("Laptop")
        self.joined(a, b)
        b.account.members()
        b.hub.revoke(a.hub.device)
        self.assertEqual(b.account.refresh(), "member")
        again = self.sign_in(a)                 # with the keys and the words of two sign-ins it ended itself
        self.assertFalse(self.come_back(again))
        self.assertIsNone(again.account.bundle())

    def test_another_account_is_asked(self) -> None:
        a = self.on("Desktop")
        self.sign_out(a)
        other = self.sign_in(a, "acct-other")
        self.assertFalse(self.come_back(other))
        self.assertIsNone(other.account.bundle())

    def test_its_settings_come_along(self) -> None:
        a = self.on("Desktop")
        a.local.put("settings", {"enabled": False, "categories": {"clipboard": False}})
        self.sign_out(a)
        a = self.sign_in(a)
        self.assertTrue(self.come_back(a))
        self.assertEqual(a.local.get("settings"), {"enabled": False, "categories": {"clipboard": False}})

    def test_forgotten(self) -> None:
        a = self.on("Desktop")
        self.sign_out(a)
        a = self.sign_in(a)
        self.assertEqual(forget_earlier(a.account.keystore, a.hub.device), 1)
        self.assertFalse(self.come_back(a))

    def test_removing_a_device_keeps_the_key(self) -> None:
        for later in (False, True):
            with self.subTest(later=later):
                self.account = f"acct-later-{later}"
                a, b = self.on(f"Desktop{later}"), self.device(f"Laptop{later}")
                self.joined(a, b)
                _epoch, words = b.account.revoke(a.hub.device)
                self.assertIsNone(words)
                self.assertEqual(b.account.recovery_due()["why"], "removed")
                c = self.device(f"Phone{later}")
                c.account.join_with_recovery(self.words)         # until the person has another key this one opens the account
                self.assertEqual(c.account.refresh(), "member")
                b.account.refresh()
                if later:
                    b.local.put("recovery_due", {**b.local.get("recovery_due"), "at": 1})
                entropy = crypto.new_recovery_entropy()
                _kept, preview = b.account.replace_recovery_preview()
                _epoch, words, left_out = b.account.replace_recovery(entropy)
                # The removed device's words let it in a moment later: it may be the removed device.
                self.assertEqual((words, left_out, preview), (crypto.recovery_words(entropy), *[[] if later else [c.hub.device]] * 2))
                self.assertIsNone(b.account.recovery_due())
                with self.assertRaises(SyncStateError):
                    self.device(f"Late{later}").account.join_with_recovery(self.words)

    def service(self, device):
        """The calls Settings makes, over this device's Sync."""
        from luma_connect_sync.sync import Sync
        from luma_connect_sync.service import Service
        sync = types.SimpleNamespace(account=device.account, local=device.local, exclusive=contextlib.nullcontext, emit=lambda *_a: None)
        service = types.SimpleNamespace(sync=sync, new_key=None, key_shown={}, _which=Service._which, _shown_again=Service._shown_again, wake=threading.Event(), _require=lambda *_a: None)
        for name in ("_new_words", "m_ReplaceRecoveryKey", "m_AcknowledgeRecoveryKey", "m_RemoveDevice", "m_RecoveryKeySaved", "m_RevealRecoveryKey"):
            setattr(service, name, getattr(Service, name).__get__(service))
        for name in ("key_is_kept", "recovery_key_saved", "_key_id"):
            setattr(sync, name, getattr(Sync, name).__get__(sync))
        sync.owed = lambda: Sync.recovery_owed(sync)
        return service

    def test_settings_shows_the_words_before_they_count(self) -> None:
        a, b = self.on("Desktop"), self.device("Laptop")
        self.joined(a, b)
        settings = self.service(a)
        words, _said = settings.m_ReplaceRecoveryKey("s").unpack()
        self.assertEqual(a.account.recovery_words(), self.words, "Later: nothing changed")
        words, _said = settings.m_ReplaceRecoveryKey("s").unpack()
        settings.m_AcknowledgeRecoveryKey("s")
        self.assertEqual(a.account.recovery_words(), words)
        self.assertIsNone(a.local.get("recovery_replaced"))
        self.assertEqual(b.account.refresh(), "member")
        settings.m_AcknowledgeRecoveryKey("s")                   # twice does no harm
        self.assertEqual(a.account.recovery_words(), words)
        c = self.device("Phone")
        self.joined(a, c)
        self.assertEqual(settings.m_RemoveDevice("s", c.hub.device, False).unpack()[0], [], "it never knew the key")
        self.assertEqual(b.account.refresh(), "member")
        remover = self.service(b)
        shown = remover.m_RemoveDevice("s", a.hub.device, False).unpack()[0]
        self.assertEqual(len(shown), 24)
        fresh = self.device("New computer")
        with self.assertRaises(SyncStateError):
            fresh.account.join_with_recovery(shown)
        remover.m_AcknowledgeRecoveryKey("s")
        fresh.account.join_with_recovery(shown)
        self.assertEqual(fresh.account.refresh(), "member")

    def test_done_counts_only_for_the_words_that_window_showed(self) -> None:
        """Settings and Luma Connect both have a sheet with words open: the person may have written down either."""
        a = self.on("Desktop")
        service = self.service(a)
        old = service.m_ReplaceRecoveryKey("settings").unpack()[0]
        new = service.m_ReplaceRecoveryKey("connect").unpack()[0]
        for refused in (lambda: service.m_AcknowledgeRecoveryKey("settings"), lambda: service.m_RecoveryKeySaved("connect", old),
                        lambda: service.m_AcknowledgeRecoveryKey("somebody")):
            with self.assertRaises(SyncStateError) as error:
                refused()
            self.assertEqual(error.exception.code, "shown_again")
        self.assertEqual(a.account.recovery_words(), self.words, "nothing changed")
        service.m_RecoveryKeySaved("connect", new)
        self.assertEqual(a.account.recovery_words(), new)
        with self.assertRaises(SyncStateError):
            service.m_AcknowledgeRecoveryKey("settings")        # its words are on a paper that opens nothing
        self.assertEqual(a.account.recovery_words(), new)
        self.assertEqual(service.m_RevealRecoveryKey("settings").unpack()[0], new)
        service.m_AcknowledgeRecoveryKey("settings")

    def test_later_means_new_words_later(self) -> None:
        """TurnOn, "Later", then "Save key…": the first words end once the new ones are kept, so a program that turned Sync on
        before the person did, and kept them, has nothing. Until then the first ones work: somebody may have written them down."""
        a = self.on("Desktop")
        luma = self.service(a)
        a.local.put("recovery_made", luma.sync._key_id())
        self.assertTrue(luma.sync.owed())
        words, _said = luma.m_ReplaceRecoveryKey("s").unpack()
        self.assertTrue(luma.sync.owed(), "only shown")
        with self.assertRaises(SyncStateError):
            luma.m_RecoveryKeySaved("s", words[:23] + ["zoo"])
        luma.m_RecoveryKeySaved("s", words)
        self.assertEqual(a.account.recovery_words(), words)
        self.assertFalse(luma.sync.owed())
        with self.assertRaises(SyncStateError):
            self.device("Thief").account.join_with_recovery(self.words)

    def test_a_lost_device_ends_the_old_words_at_once(self) -> None:
        a, b, c = self.on("Desktop"), self.device("Laptop"), self.device("Phone")
        self.joined(a, b)
        self.joined(a, c)
        settings = self.service(b)
        shown = settings.m_RemoveDevice("s", c.hub.device, True).unpack()[0]     # it never knew them: a paper may lie beside it
        self.assertEqual(len(shown), 24)
        self.assertIsNotNone(b.local.get("recovery_replaced"), "said until the person has them")
        self.assertEqual(b.account.recovery_words(), shown, "and shown again until then")
        with self.assertRaises(SyncStateError):
            self.device("Thief").account.join_with_recovery(self.words)
        self.assertEqual(a.account.refresh(), "member")
        fresh = self.device("New phone")
        fresh.account.join_with_recovery(shown)
        self.assertEqual(fresh.account.refresh(), "member")
        settings.m_AcknowledgeRecoveryKey("s")
        self.assertIsNone(b.local.get("recovery_replaced"))
        self.assertEqual(b.account.recovery_words(), shown)

    def test_lost_while_other_words_are_on_screen(self) -> None:
        """Luma Connect shows words nobody has kept yet, then Settings says a device is lost: only what Settings shows counts."""
        a, b = self.on("Desktop"), self.device("Laptop")
        self.joined(a, b)
        service = self.service(a)
        a.local.put("recovery_made", service.sync._key_id())
        self.assertTrue(service.sync.owed())
        waiting = service.m_ReplaceRecoveryKey("connect").unpack()[0]
        shown = service.m_RemoveDevice("settings", b.hub.device, True).unpack()[0]
        for refused in (lambda: service.m_AcknowledgeRecoveryKey("connect"), lambda: service.m_RecoveryKeySaved("connect", waiting),
                        lambda: service.m_RecoveryKeySaved("connect", self.words)):
            with self.assertRaises(SyncStateError):
                refused()
        self.assertIsNotNone(a.local.get("recovery_replaced"), "still asked for")
        self.assertEqual(a.account.recovery_words(), shown)
        service.m_AcknowledgeRecoveryKey("settings")
        self.assertIsNone(a.local.get("recovery_replaced"))
        self.assertFalse(service.sync.owed())
        self.assertEqual(a.account.recovery_words(), shown)
        for words in (waiting, self.words):
            with self.assertRaises(SyncStateError):
                self.device("Thief").account.join_with_recovery(words)

    def test_lost_and_the_answer_was_lost_too(self) -> None:
        """The device is gone from the Hub, but the new key didn't get through: the next look makes it."""
        for fail in ("before", "after"):
            with self.subTest(fail=fail):
                self.account = f"acct-lost-{fail}"
                a, b = self.on(f"Desktop {fail}"), self.device(f"Laptop {fail}")
                self.joined(a, b)
                real, account = a.account.hub.post, a.account

                def post(path, *args, **kwargs):
                    if path != "keys/epoch":
                        return real(path, *args, **kwargs)
                    if fail == "after":
                        real(path, *args, **kwargs)
                    raise Offline("gone")
                account.hub.post = post
                with self.assertRaises(Offline):
                    account.lost(b.hub.device)
                account.hub.post = real
                self.assertEqual(account.refresh(), "member")
                self.assertIsNone(a.local.get("recovery_lost"))
                self.assertIsNotNone(a.local.get("recovery_replaced"))
                words = account.recovery_words()
                self.assertNotEqual(words, self.words)
                with self.assertRaises(SyncStateError):
                    self.device(f"Thief {fail}").account.join_with_recovery(self.words)
                self.device(f"New {fail}").account.join_with_recovery(words)

    def test_lost_said_on_the_account_page(self) -> None:
        """The page ends the device and can't make a key: the computers ask for a new one."""
        self.need_fake()
        a, b = self.on("Desktop"), self.device("Laptop")
        b.account.join_with_recovery(self.words)
        a.account.refresh()
        self.sign_out(b)
        self.fake.accounts[self.account]["devices"][b.hub.device]["lost"] = True
        self.assertEqual(a.account.refresh(), "member")
        self.assertEqual(a.account.recovery_due()["why"], "removed")
        self.assertEqual(a.account.recovery_words(), self.words)

    def test_a_computer_that_typed_the_words_counts(self) -> None:
        a = self.on("Desktop")
        b = self.device("Laptop")
        b.account.join_with_recovery(self.words)
        b.account.refresh()
        self.assertEqual(b.account.recovery_words(), self.words)
        a.account.revoke(b.hub.device)
        self.assertEqual(a.account.recovery_due()["why"], "removed")


if __name__ == "__main__":
    unittest.main()
