# SPDX-License-Identifier: Apache-2.0
"""Another Luma account signs in while the service runs: the service follows the registration file at once, through its
own sign-in path (Service, Sync, Hub), and the person's permission counts for one account (ADR-057 §1.8, §4.1)."""
from __future__ import annotations

import json
import os
import random
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apps_accounts import AccountsBase  # noqa: E402
from apps_harness import APP  # noqa: E402
from harness import enrol_fake  # noqa: E402
from luma_connect_sync import service as service_module  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402
from luma_connect_sync.hub import HubError, Offline  # noqa: E402
from luma_connect_sync.keystore import FileKeystore, KeystoreError  # noqa: E402
from luma_connect_sync.overview import Overview  # noqa: E402
from test_service import Gio, GLib, ServiceTests, write_registration  # noqa: E402

ZONE = "photos-library"


@unittest.skipIf(Gio is None, "needs GLib")
class RunningService(AccountsBase):
    """The real Service over this device's app stores; only the registry and the permission store are the tests'."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home-of-service"
        self.home.mkdir()
        env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / ".local/share"), "XDG_STATE_HOME": str(self.home / ".local/state"),
               "LUMA_CONNECT_SYNC_KEYSTORE": f"file:{self.home / 'keys'}", "GSETTINGS_BACKEND": "memory", "LUMA_SYNC_NETWORKMANAGER": "off",
               "LUMA_DEVICE_CLASS": "computer"}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(service_module, "make_apps", lambda: (self.a.api, self.a.cycle))):
            patch.start()
            self.addCleanup(patch.stop)
        self.a.install()
        self.a.sync()                           # the registry
        self.other = self.new_account()
        self.register(self.account)
        self.service = service_module.Service()
        self.addCleanup(self.service.stop.set)
        self.joined(self.b.dev)

    def register(self, account: str | None) -> None:
        """What Connect does: the file replaced at a sign-in, removed at a sign-out."""
        path = self.home / ".local/share/luma/connect/device.json"
        if account is None:
            path.unlink()
            return
        device, token = enrol_fake(self.url, account, f"Desktop {time.monotonic_ns()}")
        if not path.exists() and not path.parent.exists():
            write_registration(self.home, self.url, device, token, "Desktop")
            return
        new = path.with_name(".device-new")
        new.write_text(json.dumps({"device_id": device, "token": token, "hub": self.url, "name": "Desktop"}))
        new.chmod(0o600)
        new.replace(path)

    def joined(self, via=None) -> None:
        self.assertTrue(self.service._try_sign_in())
        self.join(self.service.sync, via)

    def context(self):
        self.service.portal.follow()            # what AppsPortal does before it answers a call
        return self.a.api.context(self.a.callers[APP])

    def save(self, name: str, value: bytes) -> dict:
        self.a.api.get_status(self.context())
        return self.a.api.save(self.context(), "saves", [[name, value, ""]], {})[0]

    def answer(self, value: str) -> None:
        self.context()
        self.a.api.set_answer(APP, value)

    def names(self, device) -> set[str]:
        device.sync()
        return {r["name"] for r in device.api.fetch_changes(device.ctx(), "saves", "")["records"]}

    def test_a_running_service_follows_a_sign_in_a_sign_out_and_another_account(self) -> None:
        self.ready(self.b)
        self.answer("on")
        self.service.sync.cycle()
        self.save("of-a", b"A")
        first = self.service.sync
        self.register(self.other)
        # Nobody looked yet: the account that left already sends nothing, in the middle of a cycle too.
        with self.assertRaises(Offline):
            first.hub.post("zones", {})
        first.cycle()
        self.assertNotIn("of-a", self.names(self.b))
        self.assertEqual(self.context().status, "no-account")
        self.assertIsNot(self.service.sync, first)
        self.assertEqual(self.a.api.device, self.service.sync.registration.device)
        self.joined()
        second = self.service.sync
        self.answer("on")
        self.save("of-b", b"B")
        second.cycle()
        third = type(self.b)(self, "Second of B")
        third.install(), third.allow()
        self.enrol(third, self.other, second)
        third.sync()
        self.assertEqual(self.names(third), {"of-b"})
        self.assertNotIn("of-b", self.names(self.b))
        self.register(None)
        self.assertEqual(self.context().status, "no-account")
        self.assertIsNone(self.service.sync)
        self.save("out", b"B signed out")
        self.register(self.account)
        self.joined(self.b.dev)
        self.service.sync.cycle()
        self.assertEqual(self.names(self.b), {"of-a"})
        self.assertEqual(self.names(third), {"of-b"})

    def test_keys_that_cant_be_opened_are_said(self) -> None:
        """The security chip was reset, or the folders moved to another computer: every cycle after the next start says
        so, Settings and Connect can still ask, and no call waits for the credential service again and again."""
        self.service.sync.cycle()
        self.assertEqual(self.service.sync.state()["state"], "up_to_date")
        self.service.stop.set()

        asked = []

        def get(_store, _device, kind):
            asked.append(kind)
            raise KeystoreError("This device's Sync keys can't be opened any more.")
        with mock.patch.object(FileKeystore, "get", get):
            self.service = service_module.Service()
            self.addCleanup(self.service.stop.set)
            self.service._try_sign_in()
            sync, overview = self.service.sync, Overview(self.service.sync, prairie=dict)
            sync.state(), overview.categories(), overview.devices(), overview.storage(), sync.dock()
            self.assertLessEqual(asked.count("bundle"), 1, asked)
            for _ in range(2):
                asked.clear()
                sync.account._unopened = (time.monotonic() - 300, "some minutes ago")
                said = self.service.sync.cycle()
                self.assertEqual(asked.count("bundle"), 1, "a cycle always asks, and once")
                self.assertEqual((said["state"], said["code"]), ("attention", "keys_unreadable"))
                self.assertEqual(self.service.sync.state()["attention"]["reason"], "keys_unreadable")
                if hasattr(self.service.sync, "_counted"):
                    self.service.sync._counted -= 60            # as long as it takes to the next one
            seq = sync.local.get("cycle_seq")
            with self.assertRaises(KeystoreError):
                sync.account.bundle_to_show()
            sync.set_dock(False)
            with self.assertRaises(SyncStateError) as choice:
                sync.set_dock(True)
            self.assertEqual(choice.exception.code, "dock_choice", "whether they differ can't be told: ask")
        # They open again, with the failure still remembered: the next cycle neither idles nor waits, and what is shown follows.
        self.assertEqual(sync.cycle(remote_seq=seq)["state"], "up_to_date")
        self.assertIsNotNone(sync.account.bundle_to_show())
        self.assertNotIn("attention", sync.state()["state"])

    def test_a_remembered_failure_reaches_nothing_that_acts(self) -> None:
        self.service.sync.cycle()
        account = self.service.sync.account
        for act in (account.bundle, account.refresh, lambda: account._keep(account.bundle()),
                    lambda: self.assertEqual(self.service.sync.owners.refuses("settings-keyboard"), "")):
            account._bundle, account._unopened = None, (time.monotonic(), "not now")
            with self.assertRaises(KeystoreError):
                account.bundle_to_show()
            act()
            self.assertIsNotNone(account.bundle_to_show(), "and it ends the memory")
            self.assertIsNone(account._unopened)

    def test_work_under_way_keeps_its_account_and_the_next_accounts_waits_for_it(self) -> None:
        service, first = self.service, self.service.sync
        with service.one_sign_in():
            service.seq = 41
            with first.exclusive():
                self.register(self.other)
                service._try_sign_in()
                self.assertIs(service.sync, first)
                self.assertIs(self.a.api.now, first.apps_binding)
                order = []
                waits = threading.Thread(target=lambda: (service._sync.sync_settings(set()), order.append("settings")))
                cycle = threading.Thread(target=lambda: service._sync.exclusive().__enter__() or order.append("cycle"))
                waits.start(), cycle.start()
                time.sleep(0.5)
                self.assertEqual(order, [])
        waits.join(10), cycle.join(10)
        self.assertEqual(sorted(order), ["cycle", "settings"])
        self.assertIsNot(service.sync, first)
        self.assertEqual(service.seq, 0)

    def test_a_removed_device_found_late_drops_nothing_of_the_next_account(self) -> None:
        first = self.service.sync
        self.register(self.other)
        self.joined()
        self.answer("on")
        self.save("of-b", b"B")
        self.service.sync.cycle()
        first.hub.signed_in, first.hub._retired = lambda: True, False
        with mock.patch.object(first.account, "refresh", return_value="revoked"):
            first.cycle()
        self.assertEqual(self.a.api.get(self.context(), "saves", "of-b")["name"], "of-b")

    def test_the_open_long_poll_ends_and_the_next_accounts_begins_at_its_own_sequence(self) -> None:
        service, asked = self.service, []
        first, service.seq = service.sync, 10_000_000
        poll = threading.Thread(target=service.hub_wait, daemon=True)
        poll.start()
        time.sleep(1)
        real = service_module.Sync.list_zones
        with mock.patch.object(service_module.Sync, "list_zones", lambda sync, seq: (asked.append((sync, seq)), real(sync, seq))):
            self.register(self.other)
            self.joined()
            service.poll_wake.set()
            deadline = time.monotonic() + 20
            while not asked and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertTrue(asked)
        self.assertTrue(all(sync is not first and seq < 10_000_000 for sync, seq in asked))
        service.stop.set()
        service._sync.hub.retire()
        poll.join(5)
        self.assertFalse(poll.is_alive())

    def test_a_recovery_key_shown_for_one_account_never_sets_up_another(self) -> None:
        self.register(self.new_account())
        self.service._try_sign_in()
        words, check = self.service.m_BeginSetup("").unpack()
        setup = self.service.setup
        self.register(self.other)
        self.service._try_sign_in()
        self.service.setup = setup
        with self.assertRaises(Exception) as caught:
            self.service.m_FinishSetup("", {i: words[i - 1] for i in check})
        self.assertEqual(caught.exception.code, "no_setup")

    def test_a_registration_that_cannot_be_used_sends_nothing(self) -> None:
        first = self.service.sync
        path = self.home / ".local/share/luma/connect/device.json"
        path.write_text("{")
        self.assertFalse(self.service._try_sign_in())
        with self.assertRaises(Offline):
            first.hub.get("zones")
        self.register(self.account)
        self.assertTrue(self.service._try_sign_in())

    # ------------------------------------------------------------ the person's permission
    def test_permission_counts_for_one_account(self) -> None:
        asked = []
        self.a.api.offer = lambda app, owner: asked.append(self.a.api.now.account_id)
        self.assertEqual(self.context().status, "offered")
        self.answer("on")
        first = self.service.sync.account.bundle().account
        self.assertEqual(self.context().status, "available")
        self.register(self.other)
        self.joined()
        second, theirs = self.service.sync.account.bundle().account, self.a.api.binding
        self.assertEqual(self.context().status, "offered")
        self.save("waits", b"B")
        self.service.sync.cycle()
        self.assertEqual([row["name"] for _label, row in self.context().store.pending()], ["waits"])
        self.assertEqual(asked, [first, second])
        row = next(json.loads(self.service.m_ListSyncApps("").unpack()[0]).__iter__())
        self.service.m_SetSyncAppEnabled("", row["owner"], APP, False)
        self.assertEqual(self.context().status, "not-allowed")
        self.register(self.account)
        self.joined(self.b.dev)
        self.assertEqual(self.context().status, "available")
        with self.a.api.pinned(theirs):
            self.assertEqual(self.a.api.answer(APP), "off")

    def test_an_answer_that_comes_late_counts_for_the_account_it_was_asked_for(self) -> None:
        asked_for = self.a.api.binding
        self.register(self.other)
        self.joined()
        with self.a.api.pinned(asked_for):
            self.a.api.set_answer(APP, "on")
        self.assertEqual(self.context().status, "offered")

    def test_a_row_written_by_someone_else_belongs_to_the_account_signed_in_then(self) -> None:
        self.a.allow()                          # flatpak permission-set; nothing read it before the change
        self.register(self.other)
        self.joined()
        self.assertEqual(self.context().status, "offered")
        self.register(self.account)
        self.joined(self.b.dev)
        self.assertEqual(self.context().status, "available")
        self.a.permissions.rows.clear()         # flatpak permission-remove
        self.assertEqual(self.context().status, "offered")

    def test_without_the_permission_store_a_change_allows_nothing(self) -> None:
        self.a.allow()
        with mock.patch.object(self.a.permissions, "lookup", side_effect=OSError("gone")):
            self.register(self.other)
            self.joined()
            self.assertEqual(self.context().status, "offered")
        self.assertEqual(self.context().status, "offered")      # reachable again: the row was the first account's

    # ------------------------------------------------------------ records for Luma's own host apps (records.py)
    def records(self, method: str, *args, sender: str = ":1.7"):
        """What Service._call does for a host app's call."""
        self.service._try_sign_in()
        with self.service.one_sign_in() as sync:
            if sync is None:
                raise SyncStateError("signed_out", "")
            return json.loads(getattr(self.service, f"m_{method}")(sender, ZONE, *args).unpack()[0])

    def put(self, name: str, value, base: int = 0, **sender) -> dict:
        return self.records("Put", json.dumps([{"name": name, "value": value, "base": base}]), **sender)

    def refused(self, code: str, method: str, *args, **sender) -> None:
        with self.assertRaises((SyncStateError, HubError), msg=method) as caught:
            self.records(method, *args, **sender)
        self.assertEqual(caught.exception.code, code)

    @staticmethod
    def hosted(dev) -> dict:
        """What the Hub has in the zone of ``dev``'s account."""
        dev.engine.refresh_zones()
        info = dev.engine.zone(ZONE, create=False)
        return {row[0]: row[1] for row in dev.engine.changes_page(info["zone"], 0)[0]} if info else {}

    def test_a_host_app_asks_whose_records_they_are_after_every_change(self) -> None:
        self.refused("account_changed", "FetchChanges", 0)      # its own copy may be from before this service started
        of_a = self.records("GetZone")
        self.assertEqual(of_a["state"], "available")
        version = self.put("p:00", "A")["saved"][0]["version"]
        token = self.records("FetchChanges", 0)["token"]
        self.register(self.other)
        calls = (("FetchChanges", token), ("FetchChanges", 0), ("Put", json.dumps([{"name": "p:01", "value": "A", "base": 0}])),
                 ("Delete", json.dumps([{"name": "p:00", "base": version}])))
        for call in calls:
            self.refused("not_member", *call)
        waiting = self.records("GetZone")
        self.assertEqual((waiting["state"], waiting["account"]), ("not-member", ""))
        self.joined()
        second = self.service.sync
        for call in calls:
            self.refused("account_changed", *call)
        of_b = self.records("GetZone")
        self.assertEqual(of_b["state"], "available")
        self.assertNotIn(of_b["account"], ("", of_a["account"]))
        self.assertNotIn(second.account.bundle().account, of_b["account"])
        self.refused("account_changed", "FetchChanges", 0, sender=":1.8")       # each connection for itself
        self.assertEqual(self.records("FetchChanges", 0)["records"], [])
        self.put("p:00", "B")
        self.assertEqual((self.hosted(self.b.dev), self.hosted(second)), ({"p:00": "A"}, {"p:00": "B"}))
        self.register(None)
        for method, *args in (("GetZone",), ("FetchChanges", 0), ("Put", "[]"), ("Delete", "[]")):
            self.refused("signed_out", method, *args)
        self.register(self.account)                             # a new device id: the account is the same one
        self.joined(self.b.dev)
        self.refused("account_changed", "FetchChanges", token)
        self.assertEqual(self.records("GetZone")["account"], of_a["account"])
        self.assertEqual(self.records("FetchChanges", token)["records"], [])
        self.assertEqual([r["value"] for r in self.records("FetchChanges", 0)["records"]], ["A"])

    def test_no_records_while_sync_cannot_start_for_the_next_account(self) -> None:
        first = self.service.sync
        self.records("GetZone")
        self.put("p:00", "A")
        self.register(self.other)
        with mock.patch.object(service_module, "Sync", side_effect=RuntimeError("no state file")):
            for method, *args in (("GetZone",), ("FetchChanges", 0), ("Put", json.dumps([{"name": "p:01", "value": "A"}]))):
                self.refused("signed_out", method, *args)
            with self.service.one_sign_in(), self.assertRaises(Offline):
                first.hub.get("zones")
        self.assertEqual(self.records("GetZone")["state"], "not-member")
        self.assertEqual(self.hosted(self.b.dev), {"p:00": "A"})

    def test_a_records_call_keeps_its_account_through_a_change(self) -> None:
        service, first = self.service, self.service.sync
        self.records("GetZone")
        self.put("p:00", "A")
        real = first.hub.post

        def change() -> None:
            self.register(self.new_account())
            other = threading.Thread(target=self.joined)        # another call, on its own thread
            other.start(), other.join(30)
            self.assertIsNot(service._sync, first)

        def before(*args, **kwargs):
            change()
            return real(*args, **kwargs)

        def after(*args, **kwargs):
            answer = real(*args, **kwargs)
            change()
            return answer
        with mock.patch.object(first.hub, "post", before), self.assertRaises(Offline):
            self.put("p:01", "A")                               # not sent yet: nowhere
        self.assertEqual((self.hosted(self.b.dev), self.hosted(service._sync)), ({"p:00": "A"}, {}))
        self.register(self.account)
        self.joined(self.b.dev)
        first = service.sync
        self.records("GetZone")
        real = first.hub.post
        with mock.patch.object(first.hub, "post", after):
            self.assertEqual(len(self.put("p:02", "A")["saved"]), 1)     # sent: the first account's, and its answer
        self.assertEqual((self.hosted(self.b.dev), self.hosted(service._sync)), ({"p:00": "A", "p:02": "A"}, {}))
        self.refused("account_changed", "Put", json.dumps([{"name": "p:03", "value": "A"}]))

    def test_two_accounts_calls_at_once_each_have_their_own_records(self) -> None:
        service, first = self.service, self.service.sync
        self.register(self.other)
        self.joined()
        second, wrong, interval = service._sync, [], sys.getswitchinterval()

        def look(sync) -> None:
            service._pins.service, service._pins.sync = service, sync
            for _ in range(20_000):
                if service.records.sync is not sync:
                    wrong.append(sync)
        threads = [threading.Thread(target=look, args=(sync,)) for sync in (first, second) * 2]
        sys.setswitchinterval(1e-6)
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            sys.setswitchinterval(interval)
        self.assertEqual(wrong, [])

    RECORDS_SEED = 57

    def test_random_changes_during_host_apps_calls(self) -> None:
        """Host apps that go by GetZone's account alone, while the sign-in changes at any moment: every record lands with
        the account its writer had in mind, and nobody reads another one's."""
        signs, whose = [], {}
        path = self.home / ".local/share/luma/connect/device.json"
        for account in (self.account, self.other):
            self.register(account)
            self.joined(self.b.dev if account == self.account else None)
            signs.append(path.read_text())
            whose[self.records("GetZone")["account"]] = len(signs) - 1
        done, wrong, wrote = threading.Event(), [], [0, 0]

        def signed(number: int) -> None:
            new = path.with_name(".device-new")
            new.write_text(signs[number])
            new.chmod(0o600)
            new.replace(path)

        def app(number: int) -> None:
            rng, me, turn, sender = random.Random(self.RECORDS_SEED * 10 + number), None, 0, f":2.{number}"
            while not done.is_set():
                turn += 1
                try:
                    if me is None:
                        me = whose.get(self.records("GetZone", sender=sender)["account"])
                    elif rng.random() < 0.6:
                        self.put(f"{number}:{turn}", me, sender=sender)
                        wrote[me] += 1
                    else:
                        rows = self.records("FetchChanges", 0, sender=sender)["records"]
                        wrong.extend(r for r in rows if r["value"] != me)
                except SyncStateError as error:
                    if error.code not in ("account_changed", "signed_out"):
                        wrong.append(error)
                    me = None
                except Offline:
                    pass
                except Exception as error:  # noqa: BLE001 - shown by the assertion below
                    wrong.append(error)

        def person() -> None:
            rng = random.Random(self.RECORDS_SEED)
            for turn in range(16):
                if rng.random() < 0.2:
                    path.unlink()                       # signed out for a moment
                signed(turn % 2)
                enough, deadline = sum(wrote) + rng.randrange(8), time.monotonic() + 10
                while sum(wrote) < enough and time.monotonic() < deadline:
                    time.sleep(0.001)
            done.set()
        threads = [threading.Thread(target=person), *(threading.Thread(target=app, args=(number,)) for number in range(4))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(200)
        self.assertEqual(wrong, [])
        self.assertTrue(all(wrote), wrote)
        for number in range(2):
            signed(number)
            self.service._try_sign_in()
            self.assertLessEqual(set(self.hosted(self.service._sync).values()), {number})


class OnTheBus(ServiceTests):
    def test_the_file_alone_moves_a_running_service(self) -> None:
        a, first = self.device("Desktop")
        self.call(a, "GetState", None, "(s)")
        self.assertTrue(list((self.root / "Desktop").rglob(first)))
        changed = []
        a.signal_subscribe(None, "org.projectluma.ConnectSync1", "StateChanged", None, None, Gio.DBusSignalFlags.NONE, lambda *_: changed.append(1))
        path = self.root / "Desktop/.local/share/luma/connect/device.json"

        def heard() -> bool:
            changed.clear()
            deadline = time.monotonic() + 10
            while not changed and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            return bool(changed)
        for _ in range(50):
            GLib.MainContext.default().iteration(False)
        second, token = enrol_fake(self.url, "someone-else", "Desktop")
        new = path.with_name(".device-x")
        new.write_text(json.dumps({"device_id": second, "token": token, "hub": self.url, "name": "Desktop"}))
        new.chmod(0o600)
        new.replace(path)
        self.assertTrue(heard())
        self.assertTrue(list((self.root / "Desktop").rglob(second)))       # its Sync is there before anyone called
        self.call(a, "GetState", None, "(s)")
        with self.assertRaises(GLib.Error) as refused:          # a host app hears it from the error, too
            a.call_sync("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1.Records", "Put",
                        GLib.Variant("(ss)", (ZONE, "[]")), None, Gio.DBusCallFlags.NONE, 60000, None)
        self.assertIn("NotMember", refused.exception.message)
        path.unlink()
        self.assertTrue(heard())
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "GetState", None, "(s)")
        self.assertIn("SignedOut", refused.exception.message)


for _name in [n for n in dir(ServiceTests) if n.startswith("test_")]:
    setattr(OnTheBus, _name, None)              # they run in test_service
del ServiceTests

if __name__ == "__main__":
    unittest.main()
