# SPDX-License-Identifier: Apache-2.0
"""Random histories of one device with one or two accounts (connect_library.py). Made-up data.

LIBRARY_HISTORIES sets how many of each run. Each text says who was signed in when it was written.
Upgrades: the first half runs as the release does, without the check, then the update comes. LIBRARY_STARTS=folder: that half
written there by the released code itself (this file run in its tree, with connect_library_return_unit.py, connect_library_unit.py
and a connect_library.py that checks nothing), and taken from there otherwise."""
import contextlib
import io
import json
import os
from pathlib import Path
import pickle
import random
import shutil
import tempfile
import unittest
from unittest import mock

import connect_library_return_unit as ret
from connect_library_unit import contextlib_stack, library, sync
try:
    from connect_recognise_unit import recognise, texts
except ImportError:     # the released version
    recognise = texts = None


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


class Upgrades(Histories):
    """What an account holds changes after the update only by what was done under it since."""
    test_two_accounts_never_mix = test_one_account_holds_everything = None
    STARTS = os.environ.get("LIBRARY_STARTS", "")
    WRITING = bool(STARTS) and not hasattr(library, "Libraries")

    def setUp(self):
        super().setUp()
        if not self.STARTS:
            return
        # The sync state names the store by its path, so it is the same in both runs.
        root = Path(self.STARTS) / "device"; shutil.rmtree(root, ignore_errors=True); root.mkdir(parents=True)
        self.env = self.device(root / "desk")

    @contextlib.contextmanager
    def release(self):
        """Nothing is checked and nothing noted, and a sign-out takes the whole sync state along."""
        if self.WRITING:
            yield
            return
        def gate(libraries, _enabled):
            libraries.account = "x"
            return {}
        def out(_state):
            return {}
        fakes = {"gate": gate, "_save": lambda _l: None, "settled": lambda *_a, **_k: None, "hold": lambda *_a: "", "foreign": lambda *_a: False}
        with mock.patch.object(library, "record_sign_in", lambda *_a, **_k: {"signed_in": {}, "libraries": {}, "held": {}}), \
                mock.patch.object(library, "after_sign_out", out), mock.patch.object(library, "settle_owners", lambda **_k: None), \
                mock.patch.multiple(library.Libraries, **fakes):
            yield

    def start(self, seed, accounts):
        """The released version's half; how the device stands when the update comes is in ``who``."""
        kept = Path(self.STARTS) / f"{accounts}-{seed}"
        rng, acts = random.Random(seed), []
        if self.STARTS and not self.WRITING:
            found = pickle.loads((kept / "hub").read_bytes())
            shutil.rmtree(self.env["HOME"]); shutil.copytree(kept / "desk", self.env["HOME"])
            for name, (fields, server) in found["accounts"].items():
                vars(self.hub.accounts[name]).update(fields)
                for kind, items in server.items():
                    self.evo.server[name, kind].update(items)
            for uid, (link, items) in found["sources"].items():
                self.evo.sources[uid] = self.evo.server[link] if link else items
            for kind in self.evo.personal:
                self.evo.personal[kind].update(found["personal"][kind])
            self.hub.tokens, self.serial = found["tokens"], found["serial"]
            self.who, self.ready, self.number, self.kind_of = found["here"]
            return found["acts"]
        with self.release():
            for _ in range(14):
                was = self.who
                acts.append(self.step(rng, accounts) + (f" {self.who}" if self.who != was else ""))
                if self.who and acts[-1].startswith("join") and rng.random() < .7:
                    self.sync(fails=True); self.ready = True; acts.append("sync")
            if rng.random() < .6 and self.who:      # most of those asked today were signed out
                self.leave(); self.who, self.ready = "", False; acts.append("leave")
                self.evo.sources = {uid: dict(items) for uid, items in self.evo.sources.items()}
        if self.WRITING:
            shutil.rmtree(kept, ignore_errors=True); shutil.copytree(self.env["HOME"], kept / "desk")
            link = lambda items: next((key for key, server in self.evo.server.items() if server is items), None)
            plain = lambda account: {name: value for name, value in vars(account).items() if _pickles(value)}
            (kept / "hub").write_bytes(pickle.dumps({
                "accounts": {name: (plain(self.hub.accounts[name]), {kind: self.evo.server[name, kind] for kind in self.evo.personal}) for name in "AB"},
                "sources": {uid: (link(items), dict(items)) for uid, items in self.evo.sources.items()}, "personal": self.evo.personal,
                "tokens": self.hub.tokens, "serial": self.serial, "here": (self.who, self.ready, self.number, self.kind_of), "acts": acts}))
        return acts

    def upgraded(self, seed, accounts):
        self.setUp()
        self.ready, self.who, self.number, self.links, self.kind_of = False, "", 0, {}, {}
        found = []
        with contextlib_stack([mock.patch("prairie_apps.connect_calendar.server_event_versions", self.versions),
                               mock.patch("prairie_apps.connect_tasks.server_event_versions", self.versions)]):
            acts = self.start(seed, accounts)
            if self.WRITING:
                self.doCleanups()
                return acts, {}, []
            acts.append("UPDATE"); updated = self.number
            rng, whole = random.Random(-seed - 1), recognise.recognised
            def look(libraries, service):
                if answer := whole(libraries, service):
                    found.append((service, self.who))
                return answer
            with mock.patch.object(recognise, "recognised", look), mock.patch.object(recognise, "server_texts", texts(self.evo)), \
                    mock.patch("prairie_apps.connect_contacts._modules", self.address_books(self.evo.modules)):
                for turn in range(16):
                    before, was, so_far = {name: self.has(name) for name in accounts}, self.who, len(found)
                    if turn == 0:
                        self.who, self.ready = rng.choice(accounts) if not self.who else self.who, True
                        act = f"as {self.who}"
                        if was != self.who:
                            self.join(self.who)
                        self.sync(fails=True)
                    else:
                        act = self.step(rng, accounts) + (f" {self.who}" if self.who != was else "")
                    acts.append(act)
                    for name in accounts:
                        now = self.has(name)
                        if name not in (self.who, was):
                            self.assertEqual(now, before[name], (seed, acts))
                        for kind, items in now.items():
                            new = {text for uid, text in items.items() if before[name][kind].get(uid) != text}
                            others = [text for text in new if text.split("#")[0] not in (name, "-")]
                            self.assertEqual(others, [], (seed, name, acts, "another account's text"))
                        for service, who in found[so_far:]:
                            for kind in {"notes": ("notes",), "contacts": ("CARD",), "calendar": ("VEVENT", "VTODO")}.get(service, ()):
                                if who == name:
                                    self.assertEqual(now[kind], before[name][kind], (seed, acts, "changed as it was recognised"))
            state = {service: library._load(self.env)["held"].get(service, "") for service in self.ON} if self.who else {}
        self.doCleanups()
        return acts, state, found

    def address_books(self, real):
        def modules():
            found = real(); found[0].SOURCE_EXTENSION_ADDRESS_BOOK = "book"
            found[0].SourceRegistry.new_sync(None).list_sources = lambda _e: [
                mock.Mock(get_uid=lambda u=u: u) for u in ("system-address-book", *self.evo.sources) if u.startswith(("system", "luma-connect-contacts"))]
            return found
        return modules

    def run_all(self, accounts):
        held, recognised = {}, {}
        for seed in range(self.COUNT):
            _acts, state, found = self.upgraded(seed, accounts)
            for service, reason in state.items():
                held[reason] = held.get(reason, 0) + 1
            for service, _who in found:
                recognised[service] = recognised.get(service, 0) + 1
        if self.STARTS or self.COUNT > 100:
            print(f"{self.COUNT} upgrades, accounts {accounts}: recognised {recognised}; at the end {held}", flush=True)

    def test_an_update_after_two_accounts_were_mixed(self):
        self.run_all("AB")

    def test_an_update_with_one_account(self):
        self.run_all("A")


def _pickles(value) -> bool:
    try:
        return bool(pickle.dumps(value))
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    unittest.main()
