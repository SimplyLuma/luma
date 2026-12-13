# SPDX-License-Identifier: Apache-2.0
"""Random histories of one device with one or two accounts (connect_library.py). Made-up data.

LIBRARY_HISTORIES sets how many of each run. Each text says who was signed in when it was written."""
import io
import json
import os
import random
import unittest
from unittest import mock

import connect_library_return_unit as ret
from connect_library_unit import sync


class Histories(ret.DavReturn):
    ON = ("notes", "contacts", "calendar", "weather-places")
    COUNT = int(os.environ.get("LIBRARY_HISTORIES", "12"))
    test_there_and_back = test_and_signing_in_to_the_same_account_once_more = test_replaced_without_signing_out = None

    def tearDown(self):
        self.doCleanups()

    def network(self, on):
        """Evolution's calendars keep a cache while offline and send what is new or changed once they are back."""
        self.hub.offline = not on
        for uid, items in list(self.evo.sources.items()):
            if not on:
                self.links.setdefault(uid, items)
                self.evo.sources[uid] = dict(items)
            elif uid in self.links:
                server = self.links.pop(uid)
                server.update({item: value for item, value in items.items() if value != server.get(item)})
                self.evo.sources[uid] = server
        if on:
            self.links.clear()

    def versions(self, url, *_a, component="VEVENT", **_kw):
        if self.hub.offline:
            raise OSError("offline")
        return {uid: stamp for uid, (_text, stamp) in self.evo.server[url.split("|")[0], component].items()}

    def step(self, rng, accounts):
        self.number += 1
        who = self.who or "-"
        text, minute = f"{who}#{self.number}", self.number % 90 + 5
        kinds = list(self.evo.personal)
        act = rng.choice(("write", "edit", "trash", "event", "event", "change", "remove", "sync", "sync", "sync",
                          "leave", "leave offline", "join", "join", "offline"))
        store = self.store()
        pages = list(store.list_notes())
        if act == "write":
            self.write(text, text)
        elif act == "edit" and pages:
            self.edit(rng.choice(pages).id, text)
        elif act == "trash" and pages:
            store.soft_delete_note(rng.choice(pages).id)
        elif act in ("event", "change", "remove"):
            kind = rng.choice(kinds)
            places = [self.evo.personal[kind], *(items for uid, items in self.evo.sources.items()
                                                 if self.ready and self.kind_of.get(uid) == kind)]
            items = places[-1]
            if act == "event":
                items[f"i{self.number}"] = (text, f"2026121309{minute:02d}00")
            elif items:
                item = rng.choice(sorted(items))
                items.pop(item) if act == "remove" else items.__setitem__(item, (text, f"2026121309{minute:02d}00"))
        elif act == "sync" and self.who:
            self.sync(fails=True); self.ready = True
        elif act == "leave" and self.who:
            self.leave(); self.who, self.ready = "", False
            # What stays of it (the address book) is a cache: the Hub doesn't accept the registration any more.
            self.evo.sources = {uid: dict(items) for uid, items in self.evo.sources.items()}
        elif act == "leave offline" and self.who:
            self.network(False)
            with self.assertRaises(sync.ConnectError):
                sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())
            self.network(True)
        elif act == "join":
            self.who, self.ready = rng.choice(accounts), False; self.join(self.who)
        elif act == "offline" and self.ready:
            self.network(False); kind = rng.choice(kinds)
            for uid, items in self.evo.sources.items():
                if self.kind_of.get(uid) == kind:
                    items[f"o{self.number}"] = (text, f"2026121309{minute:02d}00")
            if rng.random() < .5:
                with self.assertRaises(sync.ConnectError):
                    sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())
            self.network(True)
        self.kind_of = {uid: kind for uid, items in self.evo.sources.items() for (_a, kind), server in self.evo.server.items()
                        if items is server}
        return act

    def has(self, account):
        return {"notes": {i: n[1] for i, n in self.hub.holds(account)[0].items() if not n[2]}, **{
            kind: {i: value[0] for i, value in items.items()} for kind, items in self.evo.all(account).items()}}

    def history(self, seed, accounts):
        rng = random.Random(seed)
        self.setUp()
        self.ready = False     # whether the calendars here are this sign-in's: an earlier one's go with its first pass
        self.who, self.number, self.links, self.kind_of, acts = "", 0, {}, {}, []
        with mock.patch("prairie_apps.connect_calendar.server_event_versions", self.versions), \
                mock.patch("prairie_apps.connect_tasks.server_event_versions", self.versions):
            for _ in range(22):
                before = {name: self.has(name) for name in accounts}
                was = self.who
                acts.append(self.step(rng, accounts) + (f" {self.who}" if self.who != was else ""))
                for name in accounts:
                    if name not in (self.who, was):
                        self.assertEqual(self.has(name), before[name], (seed, acts))
                    for other in set(accounts) - {name}:
                        self.assertNotIn(f'"{other}#', json.dumps(self.has(name)), (seed, acts))
            if len(accounts) == 1:
                self.leave() if self.who else None
                self.join("A")
                for _ in range(3):
                    self.sync(fails=True)
        self.doCleanups()
        return acts, self.has("A")

    def test_two_accounts_never_mix(self):
        for seed in range(self.COUNT):
            self.history(seed, "AB")

    def test_one_account_holds_everything(self):
        """Nothing is held at the end, and nothing that should be in the account is only on the device."""
        for seed in range(self.COUNT):
            acts, has = self.history(seed, "A")
            self.assertEqual([self.held(service) for service in self.ON], [""] * len(self.ON), (seed, acts))
            if path := os.environ.get("LIBRARY_HISTORIES_OUT"):
                with open(path, "a") as out:
                    out.write(json.dumps([seed, acts, has, {k: {i: v[0] for i, v in items.items()} for k, items in self.evo.personal.items()}]) + "\n")




if __name__ == "__main__":
    unittest.main()
