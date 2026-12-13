# SPDX-License-Identifier: Apache-2.0
"""Another account signs in on the device: each account's app data stays its own (ADR-057 §1.8)."""
from __future__ import annotations

import dataclasses
import shutil
import threading
import unittest

from apps_accounts import AccountsBase
from apps_harness import APP, Device, value_of
from luma_connect_sync.apps_api.accounts import OTHER_ACCOUNT_MS
from luma_connect_sync.apps_api.api import AppsApi
from luma_connect_sync.apps_api.cycle import AppsCycle
from luma_connect_sync.apps_api.limits import ApiError
from luma_connect_sync.hub import HubError


class Case(AccountsBase):
    def setUp(self) -> None:
        super().setUp()
        self.ready()
        self.other = self.new_account()

    def save(self, device, name: str, value: bytes, base: str = "", ctx=None) -> dict:
        return device.api.save(ctx or device.ctx(), "saves", [[name, value, base]], {})[0]

    def seen(self, device) -> dict[str, bytes]:
        """What the app has here after a status call, as one that starts over would read it."""
        device.api.get_status(device.ctx())
        out, token, more = {}, "", True
        while more:
            page = device.api.fetch_changes(device.ctx(), "saves", token)
            out.update({r["name"]: value_of(r) for r in page["records"] if r["version"]})
            token, more = page["token"], page["more"]
        return out

    def fails(self, kind: str, call, *args) -> None:
        with self.assertRaises(ApiError) as caught:
            call(*args)
        self.assertEqual(caught.exception.kind, kind)


class TwoAccounts(Case):
    def test_nothing_crosses_and_the_first_account_goes_on(self) -> None:
        self.save(self.a, "rom/old", b"A synced")
        self.a.sync()
        self.save(self.a, "rom/waits", b"A waits")
        self.a.api.put_asset(self.a.ctx(), "saves", "rom/file", "state", self.memfd(b"A file"), "", {})
        handle = self.a.api.get_status(self.a.ctx())["account"]
        first = self.a.dev
        other = self.enrol(self.a, self.other)
        self.assertEqual(self.seen(self.a), {})
        self.assertEqual(self.a.api.get_status(self.a.ctx())["usage"]["outbox_bytes"], 0)
        c = Device(self, "Second of the other account")
        self.enrol(c, self.other, other)
        c.install()
        c.allow()
        self.save(c, "rom/x", b"B elsewhere")
        c.sync()
        c.sync()
        self.a.sync()
        self.save(self.a, "rom/b", b"B here")
        self.a.sync()
        c.sync()
        self.assertEqual(self.seen(self.a), {"rom/x": b"B elsewhere", "rom/b": b"B here"})
        self.assertEqual(self.seen(c), {"rom/x": b"B elsewhere", "rom/b": b"B here"})
        self.assertNotEqual(self.a.api.get_status(self.a.ctx())["account"], handle)
        # The first account again, on a new device id: it goes on where it was, the unsent writes and the file included.
        again = self.enrol(self.a, self.account, self.b.dev)
        self.assertNotEqual(again.hub.device, first.hub.device)
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits", "rom/file": b""})
        self.assertEqual(self.a.api.get_status(self.a.ctx())["account"], handle)
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.seen(self.b), {"rom/old": b"A synced", "rom/waits": b"A waits", "rom/file": b""})
        self.assertEqual(self.b.api.open_asset(self.b.ctx(), "saves", "rom/file", "state", "")[0], "here")

    def test_a_lease_and_a_zone_deletion_stay_with_their_account(self) -> None:
        self.save(self.a, "rom/z", b"A")
        self.a.sync()
        self.a.api.lease(self.a.ctx(), "saves", "rom/z", 600, False)
        self.a.api.delete_zone(self.a.ctx(), "library")
        self.enrol(self.a, self.other)
        self.a.api.get_status(self.a.ctx())
        self.assertFalse(self.a.api.get_lease(self.a.ctx(), "saves", "rom/z")["active"])
        self.a.sync()
        record = self.a.api.directory.get(self.keys.owner, APP)
        self.assertNotIn("library", (record or {}).get("zones", {}))

    def test_the_account_handle_is_the_apps_own(self) -> None:
        a, b = (d.api.get_status(d.ctx())["account"] for d in (self.a, self.b))
        self.assertNotEqual(a, b)               # it is for one device: it says nothing about the person anywhere else
        self.assertRegex(a, r"^[0-9a-f]{32}$")
        other = dataclasses.replace(self.a.ctx(), app="org.example.Notes")
        self.assertNotEqual(self.a.api._account_handle(other), a)
        self.assertNotIn(self.account, str(self.a.api.get_status(self.a.ctx())))


class SignedOut(Case):
    def test_writes_made_signed_out_wait_for_the_account_that_was_here(self) -> None:
        self.a.api.account = None
        self.assertEqual(self.save(self.a, "rom/out", b"A signed out")["outcome"], "queued")
        self.enrol(self.a, self.other)
        self.a.api.get_status(self.a.ctx())
        self.a.sync()
        self.assertEqual(self.seen(self.a), {})
        self.enrol(self.a, self.account, self.b.dev)
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.seen(self.b), {"rom/out": b"A signed out"})

    def test_before_the_first_sign_in_goes_to_the_first_account(self) -> None:
        c = Device(self, "New computer")
        c.install()
        c.allow()
        c.api = self.rebuilt(c, account=None, device="", fresh=True)
        self.save(c, "rom/first", b"before any account")
        token = c.api.fetch_changes(c.ctx(), "saves", "")["token"]
        dev = self.enrol(c, self.other, setup=False)
        self.assertEqual(self.seen(c), {"rom/first": b"before any account"})
        self.join(dev)
        self.assertEqual(c.api.fetch_changes(c.ctx(), "saves", token), {"records": [], "token": token, "more": False})
        c.api.registry.next_check = 0
        c.sync()
        self.assertEqual(self.save(c, "rom/second", b"goes on")["outcome"], "saved")

    def test_a_sign_in_that_never_joined_keeps_its_writes_from_the_next_account(self) -> None:
        self.enrol(self.a, self.other, setup=False)
        self.a.api.get_status(self.a.ctx())
        self.save(self.a, "rom/mid", b"not joined yet")
        self.enrol(self.a, self.account, self.b.dev)
        self.assertEqual(self.seen(self.a), {})

    def rebuilt(self, d: Device, *, account="keep", device=None, fresh: bool = False, here=None) -> AppsApi:
        """The service starts again on the same folders."""
        old = d.api
        if fresh:
            shutil.rmtree(d.root / "apps/stores", ignore_errors=True)
            shutil.rmtree(d.root / "apps/accounts", ignore_errors=True)
            old.local.db.execute("DELETE FROM kv")
        for store in old.stores.values():
            store.close()
        api = AppsApi(engine=d.dev.engine, account=d.dev.account if account == "keep" else account, local=old.local,
                      device=d.dev.hub.device if device is None else device, device_name=d.name, device_class="computer",
                      folder=d.root / "apps/stores", registry=old.registry, metrics=old.metrics, permissions=old.permissions,
                      settings=lambda: d.settings, devices=self.devices, accounts_here=here)
        d.cycle = AppsCycle(api, installed=lambda: d.installed, metered=lambda: False)
        return api


class Upgrade(SignedOut):
    """The version before kept ``stores/`` for whoever was signed in."""

    def old_layout(self, d: Device) -> None:
        api, scope = d.api, d.api.binding.scope
        for store in api.stores.values():
            store.close()
        api.stores.clear()
        shutil.rmtree(api.folder)
        shutil.move(api._root(scope), api.folder)
        api.local.put("apps_index", api._index(scope))
        for key in (api._index_key(scope), "apps_scope", "apps_devices", "apps_accounts"):
            api.local.delete(key)

    def prepared(self) -> str:
        self.save(self.a, "rom/old", b"A synced")
        self.a.sync()
        self.a.sync()
        self.save(self.a, "rom/waits", b"A waits")
        token = self.a.api.fetch_changes(self.a.ctx(), "saves", "")["token"]
        self.old_layout(self.a)
        return token

    def test_one_account_keeps_its_stores_without_fetching_again(self) -> None:
        token = self.prepared()
        self.a.api = self.rebuilt(self.a, here=lambda: {self.a.dev.hub.device: self.account})
        self.assertEqual(self.a.api.fetch_changes(self.a.ctx(), "saves", token), {"records": [], "token": token, "more": False})
        self.assertEqual(self.a.sync()["fetched"], 0)
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits"})
        self.assertEqual(self.a.api._index(""), {})

    def test_a_crash_in_the_middle_goes_on_at_the_next_start(self) -> None:
        token = self.prepared()
        from luma_connect_sync.apps_api import accounts
        real, accounts.os.rename = accounts.os.rename, lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.rebuilt(self.a, here=lambda: {self.a.dev.hub.device: self.account})
        finally:
            accounts.os.rename = real
        self.a.api = self.rebuilt(self.a, here=lambda: {self.a.dev.hub.device: self.account})
        self.assertEqual(self.a.api.fetch_changes(self.a.ctx(), "saves", token)["token"], token)
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits"})

    def test_stores_that_may_be_another_accounts_are_never_attached(self) -> None:
        self.prepared()
        first = self.a.dev.hub.device
        dev = self.enrol(self.a, self.other)
        self.old_devices, self.devices = self.devices, lambda: {dev.hub.device: {}}
        self.a.api.local.delete("apps_scope")
        here = {first: None, dev.hub.device: self.other}
        self.a.api = self.rebuilt(self.a, here=lambda: here)
        self.assertEqual(self.seen(self.a), {})
        self.a.sync()
        self.assertEqual(self.seen(self.a), {})
        # The account that wrote them is back: every device in them is its own.
        self.devices = self.old_devices
        members = lambda: {first: {}, self.b.dev.hub.device: {}}                   # noqa: E731
        self.enrol(self.a, self.account, self.b.dev, attach_first=False)
        self.a.api.devices = members
        self.a.api.binding.account_id = ""
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits"})

    def test_a_downgrade_starts_over_and_its_writes_come_back(self) -> None:
        self.prepared()
        here = lambda: {self.a.dev.hub.device: self.account}                        # noqa: E731
        self.a.api = self.rebuilt(self.a, here=here)
        self.assertFalse(list((self.a.root / "apps/stores").iterdir()))
        # The older version made a store of its own meanwhile.
        from luma_connect_sync.apps_api import model
        from luma_connect_sync.apps_api.store import QUEUED, AppStore, app_key
        old = AppStore(self.a.root / "apps/stores", self.keys.owner, APP)
        old.zone("saves")
        for name in ("rom/down", "rom/waits"):
            version = model.version(b"older version", self.a.dev.hub.device, (1, 0), assets={}, supersedes=set())
            old.put_row("saves", name, pending={"op": "put", "vs": [version], "local": False}, flags=QUEUED, size=1024)
        me, now = self.a.dev.hub.device, self.a.api.wall()
        self.assertTrue(self.a.api.lease(self.a.ctx(), "saves", "rom/waits", 3600, False)["mine"])
        old.set_lease("saves", "rom/down", me, now + 600_000, (now, 0), pending=False)          # sent by it
        old.set_lease("saves", "rom/old", "a-device-before", now + 600_000, (now, 0), pending=True)
        old.set_lease("saves", "rom/waits", me, now, (now - 60_000, 0), pending=True)           # released before it was taken again
        old.close()
        self.a.api.local.put("apps_index", {app_key(self.keys.owner, APP): {"owner": self.keys.owner, "app": APP}})
        self.a.api = self.rebuilt(self.a, here=here)
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits", "rom/down": b"older version"})
        self.assertEqual(len(self.a.api.get(self.a.ctx(), "saves", "rom/waits")["siblings"]), 1)
        lease = lambda device, name: device.api.get_lease(device.ctx(), "saves", name)  # noqa: E731
        self.assertEqual([lease(self.a, f"rom/{name}")["mine"] for name in ("down", "waits", "old")], [True, True, False])
        self.a.sync()
        self.b.sync()
        self.assertEqual([lease(self.b, f"rom/{name}")["active"] for name in ("down", "waits", "old")], [True, True, False])


class Removal(Case):
    def test_a_removed_device_drops_synced_copies_and_keeps_what_never_left(self) -> None:
        self.save(self.a, "rom/old", b"A synced")
        self.a.sync()
        self.save(self.a, "rom/waits", b"A waits")
        self.a.dev.account.forget()
        self.a.api.forget_all()
        self.assertEqual(self.seen(self.a), {"rom/waits": b"A waits"})
        self.enrol(self.a, self.other)
        self.assertEqual(self.seen(self.a), {})
        self.enrol(self.a, self.account, self.b.dev)
        self.a.sync()
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.seen(self.b), {"rom/old": b"A synced", "rom/waits": b"A waits"})

    def test_another_accounts_copies_go_after_30_days_its_unsent_writes_never(self) -> None:
        self.save(self.a, "rom/old", b"A synced")
        self.a.sync()
        self.save(self.a, "rom/waits", b"A waits")
        scope = self.a.api.binding.scope
        self.enrol(self.a, self.other)
        self.a.sync()
        names = lambda: {r["name"] for r in self.a.api.store(self.keys.owner, APP, scope).names("saves", "", 99)}  # noqa: E731
        self.assertEqual(names(), {"rom/old", "rom/waits"})
        real = self.a.api.wall
        self.a.api.wall = lambda: real() + OTHER_ACCOUNT_MS + 1000
        self.a.api.release_others()
        self.a.api.wall = real
        self.assertEqual(names(), {"rom/waits"})
        self.enrol(self.a, self.account, self.b.dev)
        self.a.sync()
        self.a.sync()
        self.assertEqual(self.seen(self.a), {"rom/old": b"A synced", "rom/waits": b"A waits"})


class InTheMiddle(Case):
    def test_an_app_that_has_not_noticed(self) -> None:
        saved = self.save(self.a, "rom/r", b"A")
        base, api = saved["record"]["version"], self.a.api
        token = api.fetch_changes(self.a.ctx(), "saves", "")["token"]
        self.enrol(self.a, self.other)
        for call in (lambda c: self.save(self.a, "rom/r", b"A2", base, c), lambda c: self.save(self.a, "rom/new", b"A", "", c),
                     lambda c: api.delete(c, "saves", [["rom/r", base]]), lambda c: api.delete_zone(c, "saves"),
                     lambda c: api.put_asset(c, "saves", "rom/r", "s", self.memfd(b"A"), "", {}), lambda c: api.get(c, "saves", "rom/r"),
                     lambda c: api.lease(c, "saves", "rom/r", 60, False), lambda c: api.resolve_siblings(c, "saves", "rom/r", base)):
            self.fails("failed", call, self.a.ctx())
        # The signal's own status answer doesn't count as the app's question.
        api.status_out(self.a.ctx())
        self.fails("failed", self.save, self.a, "rom/new", b"A")
        self.assertEqual(api.fetch_changes(self.a.ctx(), "saves", token), {"records": [], "token": "", "more": True})
        self.fails("failed", self.save, self.a, "rom/new", b"A")
        api.get_status(self.a.ctx())
        self.assertEqual(api.fetch_changes(self.a.ctx(), "saves", token), {"records": [], "token": "", "more": True})
        self.assertEqual(self.save(self.a, "rom/new", b"B")["outcome"], "queued" if self.a.ctx().status != "available" else "saved")
        self.assertEqual(self.seen(self.a), {"rom/new": b"B"})

    def test_starting_over_from_the_empty_token_counts_as_knowing(self) -> None:
        token = self.a.api.fetch_changes(self.a.ctx(), "saves", "")["token"]
        self.enrol(self.a, self.other)
        answer = self.a.api.fetch_changes(self.a.ctx(), "saves", token)
        answer = self.a.api.fetch_changes(self.a.ctx(), "saves", answer["token"])
        self.assertFalse(answer["more"])
        self.save(self.a, "rom/b", b"B")

    def test_a_call_and_a_cycle_begun_before_end_where_they_began(self) -> None:
        ctx = self.a.ctx()
        self.save(self.a, "rom/r", b"A", ctx=ctx)
        first, engine, member = self.a.api.binding, self.a.api.engine, self.b.dev
        real, sent, held, go = engine.write, [], threading.Event(), threading.Event()

        def slow(zone, name, *args, **kwargs):
            if name.startswith("rom/"):
                sent.append(name)
                held.set()
                go.wait(10)
            return real(zone, name, *args, **kwargs)
        engine.write = slow
        errors = []

        def cycle():
            try:
                self.a.sync()
            except Exception as error:  # noqa: BLE001
                errors.append(error)
        thread = threading.Thread(target=cycle)
        thread.start()
        self.assertTrue(held.wait(10))
        dev = self.enrol(self.a, self.other)
        self.a.api.get_status(self.a.ctx())
        self.assertEqual(self.save(self.a, "rom/late", b"A late", ctx=ctx)["outcome"], "saved")
        go.set()
        thread.join(20)
        self.assertFalse(errors)
        self.assertEqual(sent, ["rom/r"])
        self.assertEqual(self.seen(self.a), {})
        self.a.sync()
        theirs, mine = ({z["zone"] for z in d.hub.get("zones")["zones"]} for d in (dev, member))
        self.assertFalse(theirs & mine)
        member.account.refresh()
        self.b.sync()
        self.assertEqual(self.seen(self.b), {"rom/r": b"A"})
        with self.a.api.pinned(first):
            self.assertEqual(self.a.api.store(self.keys.owner, APP).row("saves", "rom/r")["pending"], None)
            self.assertIsNotNone(self.a.api.store(self.keys.owner, APP).row("saves", "rom/late")["pending"])

    def test_the_hub_answering_401_keeps_everything_for_the_account(self) -> None:
        self.save(self.a, "rom/waits", b"A waits")
        real = self.a.api.engine.refresh_zones
        self.a.api.engine.refresh_zones = lambda: (_ for _ in ()).throw(HubError(401, "signed out", "unauthorized"))
        with self.assertRaises(HubError):
            self.a.api.engine._zones.clear()
            self.a.sync()
        self.a.api.engine.refresh_zones = real
        self.assertEqual(self.seen(self.a), {"rom/waits": b"A waits"})

    def test_calls_on_many_threads_while_accounts_change(self) -> None:
        stop, crossed = threading.Event(), []
        devices = [(self.account, self.a.dev)]

        def app(number: int) -> None:
            caller = dataclasses.replace(self.a.callers[APP], sender=f":9.{number}")
            while not stop.is_set():
                try:
                    ctx = self.a.api.context(caller)
                    handle = self.a.api.get_status(ctx)["account"]
                    for _ in range(3):
                        ctx = self.a.api.context(caller)
                        record = self.a.api.save(ctx, "saves", [["rom/t", handle.encode(), ""]], {})[0]["record"]
                        for item in [record, *record["siblings"]]:
                            if handle and value_of(item) not in (handle.encode(), b""):
                                crossed.append((handle, value_of(item)))
                except ApiError:
                    pass
        threads = [threading.Thread(target=app, args=(n,)) for n in range(3)]
        devices.append((self.other, self.enrol(self.a, self.other)))
        for thread in threads:
            thread.start()
        for turn in range(8):
            self.attach(self.a, devices[turn % 2][1])
        stop.set()
        for thread in threads:
            thread.join(20)
        self.assertEqual(crossed, [])


if __name__ == "__main__":
    unittest.main()
