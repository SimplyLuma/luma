# SPDX-License-Identifier: Apache-2.0
"""Each sign-in's app data stays its own, whatever fails or crosses on the way (ADR-057 §1.8)."""
from __future__ import annotations

import dataclasses
import errno
import os
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from apps_harness import APP, value_of
from luma_connect_sync import service as service_module
from luma_connect_sync.apps_api import accounts, assets
from luma_connect_sync.apps_api.accounts import OTHER_ACCOUNT_MS
from luma_connect_sync.apps_api.limits import ApiError
from luma_connect_sync.engine import LocalState
from luma_connect_sync.hub import Hub, HubError, SignIn
from test_account_change import RunningService
from test_service import Gio, GLib
from test_apps_dbus import AnotherAccount
from test_apps_accounts import Case, SignedOut


def whole(device) -> dict:
    return device.api.get_status(device.ctx())


class GuideApp:
    """The guide's Python example ("When the account changes"), word for word but for the bus call."""

    def __init__(self, case, device) -> None:
        self.case, self.device = case, device
        self.account, self.data, self.aside = "", {}, {}

    def put_aside(self):
        self.aside[self.account] = dict(self.data)

    def start_empty(self):
        self.data = {}

    def fetch_from_the_start(self):
        token, more = "", True
        while more:
            page = self.device.api.fetch_changes(self.device.ctx(), "saves", token)
            self.data.update({r["name"]: value_of(r) for r in page["records"] if r["version"]})
            token, more = page["token"], page["more"]

    def status_changed(self):
        now = self.device.api.get_status(self.device.ctx()).get("account", "")
        if now != self.account and self.account:
            self.put_aside()
            self.start_empty()
        self.account = now
        self.fetch_from_the_start()


class Guide(Case):
    def test_the_guide_keeps_two_known_accounts_apart(self) -> None:
        game = GuideApp(self, self.a)
        game.status_changed()
        self.save(self.a, "mine", b"A")
        game.status_changed()
        self.enrol(self.a, self.other)
        game.status_changed()
        self.assertEqual(game.data, {})
        self.assertEqual(list(game.aside.values()), [{"mine": b"A"}])
        self.enrol(self.a, self.account, self.b.dev)
        game.status_changed()
        self.assertEqual(game.data, {"mine": b"A"})

    def test_the_guide_keeps_two_sign_ins_apart_that_have_not_joined(self) -> None:
        """A signs in and doesn't turn Sync on; B signs in and does."""
        self.enrol(self.a, "acct-first", setup=False)
        game = GuideApp(self, self.a)
        game.status_changed()
        self.save(self.a, "mine", b"first person")
        game.status_changed()
        second = self.enrol(self.a, self.other, setup=False)
        game.status_changed()
        self.join(second)
        game.status_changed()
        self.assertTrue(game.account)
        self.assertEqual(game.data, {})


class AccountValue(Case):
    """``account`` in GetStatus: one value per sign-in, the same before and after it joins Sync."""

    def account_now(self) -> str:
        return whole(self.a)["account"]

    def test_it_names_the_sign_in_before_and_after_it_joins(self) -> None:
        self.a.api = SignedOut.rebuilt(self, self.a, account=None, device="", fresh=True)
        self.assertEqual(self.account_now(), "")                    # nobody signed in yet
        self.save(self.a, "rom/x", b"1")
        dev = self.enrol(self.a, self.other, setup=False)
        first = self.account_now()
        self.assertRegex(first, r"^[0-9a-f]{32}$")
        self.next_process(self.a)
        self.assertEqual(self.account_now(), first)
        self.join(dev)
        self.assertEqual(self.account_now(), first)
        self.next_process(self.a)
        self.assertEqual(self.account_now(), first)
        self.assertEqual(self.seen(self.a), {"rom/x": b"1"})
        self.a.api.detach()                                         # signed out: its writes wait for it, so it stays
        self.assertEqual(self.account_now(), first)
        self.enrol(self.a, self.new_account(), setup=False)
        second = self.account_now()
        self.enrol(self.a, self.new_account(), setup=False)
        self.assertEqual(len({first, second, self.account_now(), ""}), 4)

    def test_an_account_that_was_here_before_gets_its_value_back_when_it_joins(self) -> None:
        first = self.account_now()
        self.enrol(self.a, self.other)
        dev = self.enrol(self.a, self.account, setup=False)
        self.assertNotIn(self.account_now(), ("", first))           # the device can't tell yet who this is
        self.save(self.a, "rom/new", b"2")
        self.join(dev, self.b.dev)
        self.assertEqual(self.account_now(), first)
        self.assertEqual(self.seen(self.a), {"rom/new": b"2"})


class Permission(Case):
    def test_a_row_for_an_account_of_another_device_counts_for_nobody_here(self) -> None:
        self.assertEqual(whole(self.a)["status"], "available")
        for scope in ("a" + "0" * 32, "d" + "0" * 32, "unclaimed", "local"):
            self.a.api.permissions.set(APP, "on", scope)
            self.a.api.local.put("apps_answers", {"": {}})
            self.assertEqual(whole(self.a)["status"], "offered")


class InTheGap(Case):
    """A call that chose its sign-in just before the stores move."""

    def call_over(self, change) -> dict:
        api, real, once = self.a.api, self.a.api.resolver.identity, [change]

        def identity(*args):
            found = real(*args)
            while once:
                once.pop()()
            return found
        with mock.patch.object(api.resolver, "identity", identity):
            ctx = self.a.ctx()
        return self.save(self.a, "rom/gap", b"answered", ctx=ctx)

    def test_a_write_answered_while_the_stores_move_is_there(self) -> None:
        """Joined, Sync switched off (or the app not approved): the call reaches store() while _move_all holds the lock,
        with the scope it read before. It makes the old scope's store again, which nothing moves or reads any more."""
        dev = self.enrol(self.a, self.other, setup=False)
        self.a.settings["enabled"] = False
        self.a.api.get_status(self.a.ctx())
        self.save(self.a, "rom/before", b"x")
        api, moving, answers = self.a.api, threading.Event(), []
        real_identity, real_move = api.resolver.identity, api._move
        mover = threading.Thread(target=lambda: api.settle_account())

        def identity(*args):
            found = real_identity(*args)
            if threading.current_thread() is app:
                self.join(dev)
                mover.start()
                moving.wait(10)
            return found

        def move(*args):
            moving.set()
            time.sleep(0.5)
            return real_move(*args)
        app = threading.Thread(target=lambda: answers.append(self.save(self.a, "rom/gap", b"answered", ctx=self.a.ctx())))
        with mock.patch.object(api.resolver, "identity", identity), mock.patch.object(api, "_move", move):
            app.start()
            app.join()
            mover.join()
        self.assertIn(answers[0]["outcome"], ("saved", "queued"))
        self.next_process(self.a)
        self.assertEqual(self.seen(self.a), {"rom/before": b"x", "rom/gap": b"answered"})

    def test_a_write_answered_during_the_first_sign_in_never_goes_to_the_second_account(self) -> None:
        self.a.api = SignedOut.rebuilt(self, self.a, account=None, device="", fresh=True)
        self.save(self.a, "rom/before", b"x")
        self.a.callers[APP] = dataclasses.replace(self.a.callers[APP], sender=":1.999")      # the app's first call ever
        answer = self.call_over(lambda: self.enrol(self.a, self.other, setup=False))
        self.assertIn(answer["outcome"], ("saved", "queued"))
        mine = self.seen(self.a)
        self.enrol(self.a, self.new_account())
        self.assertEqual(self.seen(self.a), {}, "the second account has the first one's write")
        self.assertEqual(mine, {"rom/before": b"x", "rom/gap": b"answered"})


class FullDisk:
    """From the ``after``th write on, the disk is full: databases and renames say so, until ``with`` ends."""

    def __init__(self, after: int) -> None:
        self.left, self.hit = after, False
        full = sqlite3.OperationalError("database or disk is full"), OSError(errno.ENOSPC, "No space left on device")
        self.patches = [mock.patch.object(owner, name, self._write(getattr(owner, name), error)) for owner, name, error in (
            (LocalState, "put", full[0]), (LocalState, "delete", full[0]), (accounts.AppStore, "put_row", full[0]),
            (accounts.AppStore, "add_file", full[0]), (accounts.os, "rename", full[1]))]

    def _write(self, real, error):
        def write(*args, **kwargs):
            if self.left <= 0:
                self.hit = True
                raise error
            self.left -= 1
            return real(*args, **kwargs)
        return write

    def __enter__(self) -> "FullDisk":
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *_error) -> None:
        for patch in self.patches:
            patch.stop()


class Keeps(Case):
    def setUp(self) -> None:
        super().setUp()
        room = mock.patch.object(assets, "RESERVE", 0)      # these are about whose a file is, not about this disk
        room.start()
        self.addCleanup(room.stop)

    def test_a_full_disk_while_the_account_changes_loses_and_mixes_nothing(self) -> None:
        """Full from the first write on, from the second, and so on; then there is room, in this process or the next one."""
        for restarts in (False, True):
            after, hit = 0, True
            while hit and after < 80:
                with self.subTest(after=after, restarts=restarts):
                    first, second = self.new_account(), self.new_account()
                    self.enrol(self.a, first)
                    self.assertEqual(self.seen(self.a), {})
                    self.save(self.a, "rom/first", b"1")
                    self.a.api.put_asset(self.a.ctx(), "saves", "rom/file", "x", self.memfd(b"only here"), "", {"on_demand": True})
                    here = self.a.dev
                    dev = self.enrol(self.a, second, setup=False)
                    self.a.api.get_status(self.a.ctx())
                    self.save(self.a, "rom/second", b"2")
                    self.join(dev)
                    with FullDisk(after) as disk:
                        for _ in range(2):
                            try:
                                self.assertLessEqual(set(self.seen(self.a)), {"rom/second"}, "another account's data")
                            except (sqlite3.OperationalError, OSError, ApiError):
                                pass
                    if restarts:
                        self.next_process(self.a)
                    self.assertEqual(self.seen(self.a), {"rom/second": b"2"})
                    with FullDisk(after) as back:
                        try:
                            self.attach(self.a, here)
                            self.assertLessEqual(set(self.seen(self.a)), {"rom/first", "rom/file"}, "another account's data")
                        except (sqlite3.OperationalError, OSError, ApiError):
                            pass
                    if restarts:
                        self.next_process(self.a)
                    self.attach(self.a, here)
                    self.assertEqual(self.seen(self.a), {"rom/first": b"1", "rom/file": b""})
                    self.assertEqual(self.a.api.open_asset(self.a.ctx(), "saves", "rom/file", "x", "")[0], "here")
                    hit, after = disk.hit or back.hit, after + 1
                    self.a.api.detach()
            self.assertFalse(hit, "still writing after eighty")
            self.assertGreater(after, 5)

    def test_no_room_for_a_new_file_is_said_and_everything_else_goes_on(self) -> None:
        self.save(self.a, "rom/before", b"1")
        with mock.patch.object(assets, "RESERVE", 1 << 60):
            self.fails("quota", lambda: self.a.api.put_asset(self.a.ctx(), "saves", "rom/f", "x", self.memfd(b"new"), "", {}))
            self.save(self.a, "rom/after", b"2")
            self.assertEqual(self.seen(self.a), {"rom/before": b"1", "rom/after": b"2"})
            self.enrol(self.a, self.other)
            self.assertEqual(self.seen(self.a), {})

    def test_a_crash_between_the_file_and_its_row_is_survived(self) -> None:
        """_merge: "Doing it twice changes nothing"."""
        self.save(self.a, "rom/old", b"x")                      # this account already has a store here
        dev = self.enrol(self.a, self.account, setup=False)
        self.a.api.get_status(self.a.ctx())
        self.a.api.put_asset(self.a.ctx(), "saves", "rom/f", "x", self.memfd(b"bytes"), "", {})
        real = accounts.AppStore.add_file
        with mock.patch.object(accounts.AppStore, "add_file", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.join(dev, self.b.dev)
                self.a.api.settle_account()
        self.assertIs(accounts.AppStore.add_file, real)
        self.next_process(self.a)
        self.assertIn("rom/f", self.seen(self.a))
        self.assertEqual(self.a.api.open_asset(self.a.ctx(), "saves", "rom/f", "x", "")[0], "here")

    def test_the_only_copy_of_an_on_demand_file_outlives_30_days_of_another_account(self) -> None:
        ctx = self.a.ctx()
        self.a.api.put_asset(ctx, "saves", "rom/big", "x", self.memfd(b"only here"), "", {"on_demand": True})
        self.a.sync()
        self.a.sync()
        scope = self.a.api.binding.scope
        store = self.a.api.store(self.keys.owner, APP)
        self.assertEqual(store.pending(), [])
        asset, = [e["id"] for v in store.row("saves", "rom/big")["hub"] for e in v["a"].values()]
        self.assertEqual(store.file(asset)["kind"], "held")
        self.enrol(self.a, self.other)
        real = self.a.api.wall
        self.a.api.wall = lambda: real() + OTHER_ACCOUNT_MS + 1000
        self.a.api.release_others()
        self.a.api.wall = real
        self.assertIsNotNone(self.a.api.store(self.keys.owner, APP, scope).file(asset))

    def test_it_opens_again_when_that_account_is_back_and_when_the_device_was_removed(self) -> None:
        self.a.api.put_asset(self.a.ctx(), "saves", "rom/big", "x", self.memfd(b"only here"), "", {"on_demand": True})
        self.a.sync()
        self.a.sync()
        first = self.a.dev
        self.a.api.forget_all()
        self.assertEqual(self.seen(self.a), {})
        self.enrol(self.a, self.other)
        self.attach(self.a, first)
        self.a.sync()
        self.assertEqual(self.seen(self.a), {"rom/big": b""})
        self.assertEqual(self.a.api.open_asset(self.a.ctx(), "saves", "rom/big", "x", "")[0], "here")

    def test_a_crash_while_a_sign_in_joins_leaves_nothing_behind(self) -> None:
        dev = self.enrol(self.a, self.other, setup=False)
        self.save(self.a, "rom/x", b"1")
        self.join(dev)
        for step in ("_move_all", "_move"):
            with mock.patch.object(self.a.api, step, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.a.api.settle_account()
            self.next_process(self.a)
            self.assertEqual(self.seen(self.a), {"rom/x": b"1"})
            dev = self.enrol(self.a, self.new_account(), setup=False)
            self.a.api.get_status(self.a.ctx())
            self.save(self.a, "rom/x", b"1")
            self.join(dev)

    def test_what_a_sign_in_wrote_that_never_joined_stays_and_goes_to_nobody(self) -> None:
        self.a.api = SignedOut.rebuilt(self, self.a, account=None, device="", fresh=True)
        self.save(self.a, "rom/before", b"0")
        gone = self.enrol(self.a, self.other, setup=False)
        self.assertEqual(self.seen(self.a), {"rom/before": b"0"})   # the app is used under it: its data now
        self.a.api.detach()
        self.enrol(self.a, self.other)
        self.assertEqual(self.seen(self.a), {})
        self.attach(self.a, gone)
        self.assertEqual(self.seen(self.a), {"rom/before": b"0"})

    def test_an_unjoined_sign_in_of_the_same_account_keeps_its_writes(self) -> None:
        """Signed in, not joined, signed out, signed in again, joined: one person all along."""
        self.a.api = SignedOut.rebuilt(self, self.a, account=None, device="", fresh=True)
        self.save(self.a, "rom/months", b"before any sign-in")
        self.enrol(self.a, self.other, setup=False)
        self.a.api.detach()
        self.enrol(self.a, self.other)
        self.assertEqual(self.seen(self.a), {"rom/months": b"before any sign-in"})


class JoinIsHeard(AnotherAccount):
    """Signed in, then Sync is turned on: the status and ``account`` change, and the app is to compare them "after every
    StatusChanged". The version before signalled it at the app's next call."""

    def test_turning_sync_on_is_signalled(self) -> None:
        dev = self.enrol(self.a, self.other, setup=False)
        self.portal.flush()
        self.heard()
        (before,), _ = self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.join(dev)
        self.a.sync()
        self.portal.flush()
        self.call(self.frontend, "Get", "ss", ("saves", "x"), "(ba{sv})")
        self.portal.flush()
        told = self.heard()
        (after,), _ = self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.assertNotEqual((before["status"], before["account"]), (after["status"], after["account"]))
        self.assertIn("StatusChanged", {t[0] for t in told})


GUIDE = Path(os.environ.get("LUMA_SYNC_GUIDE") or Path(__file__).resolve().parents[3] / "docs/developer/platform/connect-sync.md")
PORTAL = """<node><interface name="org.projectluma.portal.Sync"><method name="GetStatus"><arg type="a{sv}" direction="out"/></method>
</interface></node>"""


@unittest.skipUnless(GUIDE.is_file(), "the guide isn't beside the source")
class GuideOnTheBus(AnotherAccount):
    """The guide's Python code as it is printed, through a portal on the bus, against the service."""

    def test_the_printed_example(self) -> None:
        part = GUIDE.read_text().split("## When the account changes")[1]
        code: dict = {"Gio": Gio, "GLib": GLib}
        exec(part.split("```python\n")[1].split("```")[0], code)
        context, ready = GLib.MainContext.new(), threading.Event()
        loop = GLib.MainLoop.new(context, False)

        def portal() -> None:
            context.push_thread_default()

            def answer(_c, _s, _p, _i, method, _a, invocation) -> None:
                self.assertEqual(method, "GetStatus")
                invocation.return_value(self.call(self.frontend, "GetStatus", "", (), "(a{sv})", unpack=False)[0])
            self.frontend.register_object("/org/freedesktop/portal/desktop", Gio.DBusNodeInfo.new_for_xml(PORTAL).interfaces[0],
                                          answer, None, None)
            ready.set()
            loop.run()
        threading.Thread(target=portal, daemon=True).start()
        self.addCleanup(loop.quit)
        ready.wait(10)
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        bus = Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)
        self.addCleanup(bus.close_sync, None)
        case = self

        class Game(GuideApp):
            def fetch_from_the_start(self) -> None:
                token, more = "", True
                while more:
                    (records, token, more), _ = case.call(case.frontend, "FetchChanges", "ssa{sv}", ("saves", token, {}), "(aa{sv}sb)")
                    self.data.update({r["name"]: bytes(r["value"]) for r in records if r["version"]})
        game = Game(self, self.a)
        code["status_changed"](bus, game)
        first = game.account
        self.assertEqual(game.data, {"of-a": b"A"})
        dev = self.enrol(self.a, self.other, setup=False)
        code["status_changed"](bus, game)
        second = game.account
        self.assertEqual((game.data, game.aside), ({}, {first: {"of-a": b"A"}}))
        self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("of-b", b"B", "")], {}), "(aa{sv})")
        self.join(dev)
        code["status_changed"](bus, game)
        self.assertEqual((game.account, game.data, list(game.aside)), (second, {"of-b": b"B"}, [first]))


class InTheService(RunningService):
    def asked(self, name: str) -> dict | None:
        """The record after another sign-in: the app's call fails until it has asked for the status."""
        with self.assertRaises(ApiError) as caught:
            self.a.api.get(self.context(), "saves", name)
        self.assertEqual(caught.exception.kind, "failed")
        self.a.api.get_status(self.context())
        return self.a.api.get(self.context(), "saves", name)

    def test_a_sign_in_sync_cannot_start_for_never_sees_the_last_accounts_data(self) -> None:
        self.save("of-a", b"A")
        self.register(None)
        self.service._try_sign_in()
        self.register(self.other)
        with mock.patch.object(service_module, "Sync", side_effect=OSError("the keyring is locked")):
            self.assertIsNone(self.asked("of-a"))

    def test_and_what_it_writes_never_goes_to_the_last_account(self) -> None:
        self.register(None)
        self.service._try_sign_in()
        self.register(self.other)
        with mock.patch.object(service_module, "Sync", side_effect=OSError("the keyring is locked")):
            self.assertEqual(self.save("of-b", b"B")["outcome"], "queued")
        self.register(self.account)
        self.service._try_sign_in()
        self.joined(self.b.dev)
        self.assertIsNone(self.asked("of-b"))

    def test_while_nobody_can_tell_who_is_signed_in_no_call_is_answered(self) -> None:
        self.save("of-a", b"A")
        mine = self.service.sync
        self.register(self.other)
        with mock.patch("luma_connect_sync.hub.load_registration", side_effect=OSError(24, "Too many open files")):
            self.assertRaises(OSError, self.context)
            self.assertFalse(mine.hub.signed_in())
            self.service.next_sign_in()             # a loop goes on
        self.assertIsNone(self.asked("of-a"))
        self.register(None)
        self.register(self.other)
        self.service._try_sign_in()
        mine = self.service.sync
        with mock.patch.object(type(self.service.sign_in.path), "stat", side_effect=OSError(5, "Input/output error")):
            self.assertRaises(OSError, self.service._try_sign_in)
        self.assertIs(self.service.sync, mine)
        self.assertTrue(self.service._try_sign_in())
        self.assertIs(self.service.sync, mine)

    def test_while_the_stores_cannot_change_over_no_call_is_answered(self) -> None:
        self.save("of-a", b"A")
        self.register(self.other)
        with mock.patch.object(self.a.api, "_bind", side_effect=OSError(28, "No space left on device")):
            self.assertRaises(OSError, self.context)
            self.assertRaises(OSError, self.context)
        self.assertIsNone(self.asked("of-a"))

    def test_a_registration_restored_from_a_backup_is_its_own_sign_in_again(self) -> None:
        path = self.service.sign_in.path
        backup = path.read_text()
        self.save("of-a", b"A")
        self.register(self.other)
        self.assertEqual(self.save("of-b", b"B")["outcome"], "queued")
        path.write_text(backup)
        self.assertIsNone(self.asked("of-b"))
        self.assertEqual(bytes(self.a.api.get(self.context(), "saves", "of-a")["value"]), b"A")

    def test_a_refusal_and_the_waits_state_stay_with_their_sign_in(self) -> None:
        refused = self.service.sync
        refused._record("attention", "", code="not_enabled")
        refused.recheck, self.service.seq = True, 7
        self.assertEqual(self.a.api.get_status(self.context())["status"], "no-account")
        self.register(self.other)
        self.joined()
        self.a.api.set_answer(APP, "on")
        self.assertEqual(self.a.api.get_status(self.context())["status"], "available")
        self.assertEqual((self.service.sync.recheck, self.service.seq, self.service.sync.hub_refuses()), (False, 0, False))
        refused.recheck = True                      # and what the old wait still says reaches nobody
        self.assertFalse(self.service.sync.recheck)
        self.service.sync._record("attention", "", code="not_enabled")
        self.assertEqual(self.a.api.get_status(self.context())["status"], "no-account")
        self.register(self.account)
        self.joined(self.b.dev)
        self.a.api.set_answer(APP, "on")
        self.assertEqual(self.a.api.get_status(self.context())["status"], "available")

    def test_a_wait_cut_by_a_switch_does_not_hold_up_the_next_accounts_first(self) -> None:
        """Also when the old one was in the longest pause after a refusal."""
        for failure in (None, HubError(403, "Sync isn't open to this account yet.", "not_enabled", retry_after=600)):
            asked, real = [], Hub.get

            def get(hub, path, *args, **kwargs):
                if path.startswith("wait?"):
                    asked.append((hub, time.monotonic(), path))
                    if failure is not None and hub is old.hub:
                        raise failure
                return real(hub, path, *args, **kwargs)
            old = self.service.sync
            with mock.patch.object(Hub, "get", get), mock.patch.object(service_module, "backoff", lambda _n: 600.0):
                waiting = threading.Thread(target=self.service.hub_wait, daemon=True)
                waiting.start()
                self.eventually(lambda: asked)
                time.sleep(0.3)
                self.register(self.new_account())
                began = time.monotonic()
                self.service._try_sign_in()
                self.join(self.service.sync)
                self.service.poll_wake.set()
                new = self.service.sync.hub
                self.eventually(lambda: any(hub is new for hub, _at, _path in asked))
                first = next(entry for entry in asked if entry[0] is new)
                self.assertLess(first[1] - began, 60)       # the pauses here are 600
                self.assertIn("after=0&", first[2])
                self.service.stop.set()
                self.service.switched.set()
                new.retire()
                waiting.join(10)
                self.assertFalse(waiting.is_alive())
            self.service.stop.clear()
            self.register(self.new_account())
            self.joined()

    def eventually(self, what) -> None:
        deadline = time.monotonic() + 60
        while not what():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def test_a_registration_unreadable_once_is_read_again(self) -> None:
        sign_in = SignIn(self.service.sign_in.path)
        with mock.patch("luma_connect_sync.hub.load_registration", side_effect=OSError(24, "Too many open files")):
            self.assertIsNone(sign_in.now())
        self.assertIsNotNone(sign_in.now())


if __name__ == "__main__":
    unittest.main()
