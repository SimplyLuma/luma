# SPDX-License-Identifier: Apache-2.0
"""The first account is back before an app has looked (ADR-057 §1.8): what each connection knows, and where what was
written in between goes."""
from __future__ import annotations

import json
import os
import random
import shutil
import threading
import unittest
from dataclasses import replace
from unittest import mock

from apps_harness import APP
from luma_connect_sync.apps_api import accounts, model
from luma_connect_sync.apps_api.limits import ApiError
from luma_connect_sync.apps_api.store import QUEUED, AppStore, app_key
from test_apps_accounts import Case, SignedOut
from test_apps_dbus import AnotherAccount, GLib


class ThereAndBack(AnotherAccount):
    def setUp(self):
        super().setUp()
        self.mine, self.known = self.a.dev, self.ask()

    def ask(self, sender: str = "") -> str:
        return self.call(self.frontend, "GetStatus", "", (), "(a{sv})", sender=sender)[0][0]["account"]

    def back(self, *_args) -> None:
        self.attach(self.a, self.mine)

    def told(self, sender: str = "") -> str:
        """The account in the last StatusChanged to this connection."""
        self.portal.flush()
        out = [h[2].get("account") for h in self.settled() if h[:2] == ("StatusChanged", sender or self.app_name)]
        return out[-1] if out else ""

    def refused(self, sender: str = "") -> None:
        with self.assertRaises(GLib.Error) as caught:
            self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("made-for-other", b"B's", "")], {}), "(aa{sv})", sender=sender)
        self.assertIn(".Failed", caught.exception.message)

    def test_the_first_account_back_is_signalled_and_the_app_must_ask(self):
        self.switch()
        other = self.told()
        self.assertNotIn(other, ("", self.known))
        self.back()
        self.assertEqual(self.told(), self.known)
        self.refused()
        fetch = ("FetchChanges", "ssa{sv}", ("saves", "", {}), "(aa{sv}sb)")
        self.assertEqual(self.call(self.frontend, *fetch)[0], ([], "", True))
        with self.assertRaises(GLib.Error):                 # whose records these are only GetStatus says
            self.call(self.frontend, *fetch)
        self.assertEqual(self.ask(), self.known)
        self.save()

    def test_over_a_restart_in_between(self):
        self.switch()
        self.assertNotEqual(self.told(), self.known)
        self.restart(lambda: (self.a.api.told.clear(), self.back()))
        self.refused()
        self.assertEqual(self.told(), self.known)
        self.assertEqual(self.ask(), self.known)
        self.save()

    def test_several_quick_switches(self):
        self.switch()
        self.told()
        other = self.a.dev
        for n in range(8):
            self.attach(self.a, self.mine if n % 2 else other)
            if n % 3:
                self.portal._flush(self.a.api)
        self.assertEqual(self.told(), self.known)
        self.refused()
        self.assertEqual(self.ask(), self.known)

    def test_a_switch_while_the_status_is_asked(self):
        self.switch()
        other, real = self.a.dev, self.a.api.status_out
        self.told()
        left = [self.mine, other, self.mine]

        def status_out(ctx):
            out = real(ctx)
            if left:                                        # the answer is made, and hasn't left
                self.attach(self.a, left.pop(0))
                self.portal._flush(self.a.api)
            return out
        self.a.api.status_out = status_out
        self.assertEqual(self.ask(), self.known)
        self.assertFalse(left)
        self.assertIn(self.told(), ("", self.known))
        if self.a.api.told[self.app_name][1]:
            self.save()

    def test_a_late_answer_tells_nothing(self):
        """The call ran past its deadline: the app has no answer, so it doesn't know."""
        self.switch()
        self.told()
        self.portal._answer_status(self.a.api, self.sub_caller(), self.a.api.context(self.sub_caller()), lambda _variant: False)
        self.refused()

    def sub_caller(self):
        return self.portal.subs[self.app_name]["caller"]

    def test_each_connection_of_an_app_on_its_own(self):
        second = ":1.4343"
        self.subscribe(sender=second)
        self.assertEqual(self.ask(second), self.known)
        self.switch()
        self.told()
        other = self.ask(second)
        self.assertNotEqual(other, self.known)
        self.back()
        self.assertEqual(self.told(second), self.known)
        self.refused()
        self.refused(second)
        self.ask()
        self.refused(second)
        self.ask(second)
        for sender in ("", second):
            self.call(self.frontend, "Get", "ss", ("saves", "of-a"), "(ba{sv})", sender=sender)


class RandomApps(Case):
    """Two apps keep separate data per account: one takes the account only from StatusChanged, the other only from
    GetStatus. Switches come at any moment, also between an answer and its sending; the service dies at any save of
    what it told. What an app writes always lands with the account it believes in."""

    SEED, STEPS = 662, 160

    class Died(BaseException):
        pass

    def test_whatever_an_app_goes_by_it_never_writes_into_another_account(self):
        from luma_connect_sync.apps_api.dbus import AppsPortal
        case, rng, api = self, random.Random(self.SEED), self.a.api
        signs = [self.a.dev, self.enrol(self.a, self.other), self.enrol(self.a, self.new_account(), setup=False)]
        self.attach(self.a, signs[0])
        # :7.1 goes by the signal, :7.2 by the answer
        callers = {name: replace(self.a.callers[APP], sender=name) for name in (":7.1", ":7.2")}
        believes: dict[str, str] = {}
        whose = {}                                          # account value -> the sign-in's number
        calm, died, wrote, refused = [False], [0], [0], [0]

        class Answer:
            def __init__(self, value):
                self.value = value

            def unpack(self):
                return self.value

        class Bus:
            def call_sync(self, _name, _path, _iface, method, *_args):
                return Answer({"ListNames": (list(callers),), "GetId": ("bus",), "GetNameOwner": (":0.1",)}[method])

            def emit_signal(self, _to, _path, _iface, signal, args):
                name, *rest = args.unpack()
                if signal == "StatusChanged" and name == ":7.1":
                    believes[name] = rest[0]["account"]

        class Keeper:
            notify, value = "x", None

            def save(self, value):
                if not calm[0] and rng.random() < 0.1:
                    raise case.Died                         # before it is kept
                Keeper.value = json.loads(json.dumps(value))
                if not calm[0] and rng.random() < 0.1:
                    raise case.Died

        def start():
            portal = AppsPortal(lambda: api, kept=Keeper())
            portal.connection = Bus()
            portal._subscriber = lambda item: callers[item["sender"]]
            portal.flush = lambda: None
            api.told.clear()
            api.restarted.clear()
            portal._recall_told()
            if portal.kept.value:
                portal._restore()
            return portal

        def restart():
            while True:
                died[0] += 1
                try:
                    return start()
                except self.Died:
                    pass

        def switch(odds: float = 1.0):
            while not calm[0] and rng.random() < odds:
                self.attach(self.a, rng.choice(signs))
                odds /= 2
        real = api.status_out

        def status_out(ctx):
            switch(0.15)
            out = real(ctx)
            whose.setdefault(out["account"], ctx.binding.device)
            self.assertEqual(whose[out["account"]], ctx.binding.device)
            switch(0.15)
            return out
        api.status_out = status_out

        def ask(name):
            def send(variant):
                if name == ":7.2" or name not in believes:
                    believes[name] = variant.unpack()[0]["account"]
                return True
            portal._answer_status(api, callers[name], api.context(callers[name]), send)

        def write(name):
            if name not in believes:
                return ask(name)
            ctx = api.context(callers[name])
            switch(0.1)
            try:
                if rng.random() < 0.3:
                    api.fetch_changes(ctx, "saves", "")
                    portal._flush(api)                      # before the answer leaves, as after every call
                    ctx = api.context(callers[name])
                api.save(ctx, "saves", [[f"n{wrote[0]}", b"x", ""]], {})
            except ApiError as error:
                self.assertEqual(error.kind, "failed")
                refused[0] += 1
                portal._flush(api)                          # as before every answer
                return ask(name)
            wrote[0] += 1
            self.assertEqual(whose[believes[name]], ctx.binding.device, name)
        portal = start()
        for name, caller in callers.items():
            ctx = api.context(caller)
            portal.subs[name] = {"key": ctx.store.key, "owner": ctx.owner, "caller": caller, "zones": {"saves"}}
        calm[0] = True
        portal._keep()
        for name in callers:
            ask(name)
        calm[0] = False
        for _ in range(self.STEPS):
            try:
                rng.choices((switch, lambda: portal._flush(api), lambda: ask(rng.choice(list(callers))), lambda: write(rng.choice(list(callers)))),
                            (3, 4, 1, 8))[0]()
            except self.Died:
                portal = restart()
        calm[0] = True
        portal._flush(api)
        for name in callers:
            for _ in range(3):
                write(name)
            self.assertEqual(whose[believes[name]], self.a.dev.hub.device, name)
        self.assertGreater(min(wrote[0], refused[0], died[0]), 0)


class Approval(Case):
    def approve(self) -> None:
        self.publish()
        self.refresh(self.a)
        self.a.sync()
        self.assertEqual(self.a.ctx().status, "available")

    def account_now(self) -> str:
        return self.a.api.get_status(self.a.ctx())["account"]

    def test_account_stays_when_luma_approves_the_app(self) -> None:
        self.publish([])
        self.refresh(self.a)
        self.a.sync()
        self.assertEqual(self.a.ctx().status, "not-approved")
        self.save(self.a, "made-in-development", b"1")
        first, before = self.a.dev, self.account_now()
        self.approve()
        self.assertEqual(self.account_now(), before, "the same person, the same app")
        self.assertIn("made-in-development", self.seen(self.a))
        self.enrol(self.a, self.other)
        self.assertNotEqual(self.account_now(), before)
        self.attach(self.a, first)
        self.assertEqual(self.account_now(), before)

    def test_also_for_a_sign_in_that_joins_later(self) -> None:
        self.publish([])
        self.refresh(self.a)
        dev = self.enrol(self.a, self.other, setup=False)
        self.save(self.a, "early", b"1")
        before = self.account_now()
        self.publish()
        self.refresh(self.a)
        self.assertEqual(self.account_now(), before)
        self.join(dev)
        self.a.api.settle_account()
        self.assertEqual(self.account_now(), before)


class Kept(SignedOut):
    def old_stores(self) -> None:
        """As the version before left them: one store per app, and nothing known about accounts."""
        d, scope = self.a, self.a.api.binding.scope
        for store in d.api.stores.values():
            store.close()
        d.api.stores.clear()
        shutil.rmtree(d.api.folder)
        shutil.move(d.api._root(scope), d.api.folder)
        d.api.local.put("apps_index", d.api._index(scope))
        for key in (d.api._index_key(scope), "apps_scope", "apps_devices", "apps_accounts", "apps_answers", "apps_rows_of", "apps_rows_found"):
            d.api.local.delete(key)

    def test_what_is_written_signed_out_after_an_upgrade_goes_to_the_next_sign_in(self) -> None:
        dev = self.a.dev
        self.save(self.a, "earlier", b"0")
        self.old_stores()
        self.a.allow()                                      # an answer of nobody knows whom
        here = {dev.hub.device: self.account, "x": None}
        self.a.api = self.rebuilt(self.a, account=None, device="", here=lambda: here)
        self.assertEqual(self.a.api.get_status(self.a.ctx())["account"], "")
        self.assertIn(self.save(self.a, "signed-out", b"1")["outcome"], ("saved", "queued"))
        self.enrol(self.a, self.other, allow=False)
        self.assertEqual(self.a.ctx().status, "offered", "the earlier answer isn't this person's")
        self.assertEqual(set(self.seen(self.a)), {"signed-out"}, "and nothing of the earlier sign-ins")
        self.save(self.a, "of-other", b"2")
        self.a.api.detach()
        self.save(self.a, "signed-out-again", b"3")         # waits for the one who was here
        self.attach(self.a, dev)
        self.assertFalse({"signed-out", "of-other", "signed-out-again"} & set(self.seen(self.a)))

    def test_back_from_a_downgrade_with_the_keyring_locked_at_the_start(self) -> None:
        dev = self.a.dev
        self.save(self.a, "first", b"1")
        old = AppStore(self.a.root / "apps/stores", self.keys.owner, APP)
        old.zone("saves")
        version = model.version(b"older version", dev.hub.device, (1, 0), assets={}, supersedes=set())
        old.put_row("saves", "down", pending={"op": "put", "vs": [version], "local": False}, flags=QUEUED, size=1024)
        old.close()
        self.a.api.local.put("apps_index", {app_key(self.keys.owner, APP): {"owner": self.keys.owner, "app": APP}})
        self.a.api = self.rebuilt(self.a, account=None, device="", here=lambda: {dev.hub.device: None})
        self.attach(self.a, dev)
        self.assertEqual(set(self.seen(self.a)), {"first", "down"})

    def test_a_kill_while_the_first_sign_in_takes_an_apps_store(self) -> None:
        for after in (False, True):                         # before the folder is moved, and right after
            with self.subTest(after=after):
                self.a.api = self.rebuilt(self.a, account=None, device="", here=dict, fresh=True)
                self.assertEqual(self.a.api.binding.scope, "local")
                self.save(self.a, "before", b"1")
                for store in self.a.api.stores.values():
                    store.close()
                self.a.api.stores.clear()
                self.a.api.detach("d1-not-joined")
                real = os.rename

                def rename(*args, **options):
                    if after:
                        real(*args, **options)
                    raise KeyboardInterrupt
                accounts.os.rename = rename
                try:
                    with self.assertRaises(KeyboardInterrupt):
                        self.a.ctx()
                finally:
                    accounts.os.rename = real
                self.a.api = self.rebuilt(self.a, account=None, device="d1-not-joined", here=dict)
                self.assertIn("before", self.seen(self.a))


class PermissionStoreHangs(Case):
    """Nothing waits for the permission store but the call that needs its answer."""

    def held_up(self, name: str, work) -> None:
        """``work`` is stuck in the store's ``name``; the api's lock is free meanwhile."""
        asked, go, real = threading.Event(), threading.Event(), getattr(self.a.api.permissions, name)

        def slow(*args):
            asked.set()
            self.assertTrue(go.wait(30))
            return real(*args)
        setattr(self.a.api.permissions, name, slow)
        thread = threading.Thread(target=work)
        thread.start()
        try:
            self.assertTrue(asked.wait(30))
            free = threading.Event()
            other = threading.Thread(target=lambda: (self.a.api.forget_connection(":1.5"), free.set()))     # the main loop does
            other.start()
            self.assertTrue(free.wait(10), f"{name} is called under the lock")
            self.meanwhile()
        finally:
            setattr(self.a.api.permissions, name, real)
            go.set()
            thread.join(30)
            other.join(30)

    def meanwhile(self) -> None:
        pass

    def test_a_call_a_sign_in_and_an_answer(self) -> None:
        api = self.a.api
        self.held_up("rows", self.a.ctx)
        self.held_up("rows", lambda: api.detach("d2"))
        self.attach(self.a, self.a.dev)
        self.held_up("set", lambda: api.set_answer(APP, "off"))
        self.assertEqual(self.a.ctx().status, "not-allowed")
        self.a.allow()                                      # by someone else: the row doesn't say for whom
        self.held_up("set", self.a.ctx)
        self.assertEqual(self.a.ctx().status, "available")

    def test_rows_read_before_a_switch_never_answer_for_the_next_account(self) -> None:
        self.a.ctx()
        first, second = self.a.dev, self.enrol(self.a, self.other, allow=False)
        self.attach(self.a, first)
        self.a.allow()
        self.meanwhile = lambda: self.attach(self.a, second)
        self.held_up("rows", lambda: self.a.api.answer(APP))
        self.assertEqual(self.a.ctx().status, "offered")
        self.attach(self.a, first)
        self.assertEqual(self.a.ctx().status, "available")

    def test_a_no_given_while_the_rows_are_read_stays(self) -> None:
        self.a.allow()
        self.meanwhile = lambda: self.a.api.set_answer(APP, "off")
        self.held_up("rows", self.a.ctx)
        self.assertEqual(self.a.ctx().status, "not-allowed")
        first = self.a.dev
        self.enrol(self.a, self.other)
        self.attach(self.a, first)
        self.assertEqual(self.a.ctx().status, "not-allowed")


class AnsweredByHand(SignedOut):
    """``flatpak permission-set luma sync APP on``: an answer for the person signed in when it is given."""

    def by_hand(self, value: str) -> None:
        self.a.permissions.set("luma", "sync", APP, [value])

    def two(self) -> tuple:
        first, second = self.a.dev, self.enrol(self.a, self.new_account(), allow=False)
        self.attach(self.a, first)
        return first, second

    def answers(self, first: str, second: str, devs) -> None:
        for dev, status in zip((devs[1], devs[0], devs[1]), (second, first, second)):
            self.attach(self.a, dev)
            self.assertEqual(self.a.ctx().status, status)

    def test_each_persons_answer_is_their_own(self) -> None:
        devs = self.two()
        self.by_hand("off")
        self.attach(self.a, devs[1])                    # finds the first one's "off" and writes whose it is
        self.by_hand("on")
        self.answers("not-allowed", "available", devs)

    def test_also_for_a_sign_in_that_has_not_joined(self) -> None:
        first = self.a.dev
        self.by_hand("off")
        second = self.enrol(self.a, self.other, setup=False, allow=False)
        self.a.ctx()                                    # the app is used; no account yet, so nobody asks for the answer
        self.by_hand("on")
        self.join(second)
        self.assertEqual(self.a.ctx().status, "available")
        self.answers("not-allowed", "available", (first, second))

    def test_the_row_could_not_be_written_before_the_second_answer(self) -> None:
        for answer in (self.by_hand, lambda value: self.a.api.set_answer(APP, value)):
            with self.subTest(answer=answer):
                devs = self.two()
                self.by_hand("off")
                with mock.patch.object(self.a.permissions, "set", side_effect=OSError("gone")):
                    self.attach(self.a, devs[1])
                self.assertEqual(self.a.ctx().status, "offered")
                with mock.patch.object(self.a.permissions, "set", side_effect=OSError("gone")):
                    self.attach(self.a, devs[1])
                answer("on")
                self.answers("not-allowed", "available", devs)
                self.attach(self.a, devs[0])

    def test_a_yes_given_while_nobody_watched_is_not_the_one_befores(self) -> None:
        devs = self.two()
        self.a.api.set_answer(APP, "off")
        self.by_hand("on")                              # the second person, while an older version ran
        self.a.api = self.rebuilt(self.a, account=None, device="", here=dict)
        self.answers("not-allowed", "offered", devs)
        self.attach(self.a, devs[0])
        with mock.patch.object(self.a.permissions, "lookup", side_effect=OSError("gone")):
            self.attach(self.a, devs[1])
        self.by_hand("on")
        self.answers("not-allowed", "offered", devs)

    def test_the_answer_since_signing_in_again_counts_once_joined(self) -> None:
        self.a.api.set_answer(APP, "on")
        again = self.enrol(self.a, self.account, setup=False, allow=False)
        self.a.api.set_answer(APP, "off")
        self.join(again, self.b.dev)
        self.assertEqual(self.a.ctx().status, "not-allowed")


for _name in [n for n in dir(AnotherAccount) if n.startswith("test_")]:
    setattr(ThereAndBack, _name, None)
for _name in [n for n in dir(SignedOut) if n.startswith("test_")]:
    setattr(Kept, _name, None)
    setattr(AnsweredByHand, _name, None)
del AnotherAccount, Case, SignedOut         # they run in their own files

if __name__ == "__main__":
    unittest.main()
