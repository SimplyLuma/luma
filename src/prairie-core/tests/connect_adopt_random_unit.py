# SPDX-License-Identifier: Apache-2.0
"""Random pairs of a device and an account taken together by "Sync Them" (connect_adopt.py), with edits,
failures, kills and sign-outs in between. Made-up data. MERGES=n"""
import collections
import json
import os
import random
import sys
import unittest
from unittest import mock

import connect_adopt_unit as au
import connect_library_return_unit as ret
import connect_library_unit as base
from prairie_apps import calendar_backend, connect_adopt as adopt, connect_library as library, connect_sync as sync
from prairie_apps.notes_backend import NotesStore


class Merge(au.Adopt):
    locals().update({name: None for name in dir(au.Adopt) if name.startswith("test_")})
    COUNT = int(os.environ.get("MERGES", "12"))

    def build(self, rng):
        there, mine = self.store(self.other), self.store()
        self.need, self.trash = collections.defaultdict(set), set()
        note = lambda store, page, text, minute: store.put_synced_note(
            page, title=page[-4:], body=text, runs=(), folder_id=None, folder_name="", favorite=rng.random() < .2,
            created_at="2026-12-01T00:00:00+00:00", modified_at=f"2026-12-13T08:{minute:02d}:00+00:00")
        for n in range(rng.randint(0, 9)):
            page, way = f"00000000-0000-4000-8000-{n:012d}", rng.choice("same differs here there icon trash trash2 trash3 gone".split())
            text = f"page {n}"
            if way != "there":
                note(mine, page, text, rng.randint(0, 59)); self.need["notes"].add(text)
            if way not in ("here", "trash3"):
                other = text if way in ("same", "icon", "trash") else text + " there"
                note(there, page, other, rng.randint(0, 59)); self.need["notes"].add(other)
            if way == "icon":
                mine.set_mark("note", page, {"kind": "emoji", "value": "🌊"})
            if way.startswith("trash"):
                mine.soft_delete_note(page)
                if way != "trash":
                    self.need["notes"].discard(text); self.trash.add(text)
            if way == "gone":      # deleted in the account
                self.need["notes"].discard(text + " there"); self.dead = page
        from prairie_apps import connect_services as services
        services.save_enabled(sync.connect_data_directory(self.other), {s: s in ("notes", "weather-places") for s in services.SERVICE_IDS}, self.other)
        places = {u: (rng.choice((1.0, 2.0)), rng.choice((None, 1.0, 2.0)), rng.choice((None, 1))) for u in "PQRS"}
        self.put_places(self.other, *(au.place(u, t) for u, (_m, t, _x) in places.items() if t))
        self.join("A", self.other); self.sync(self.other)
        for page, item in self.hub.accounts["A"].notes.items():
            if item["body"].endswith(" there") and item["body"] not in self.need["notes"]:
                item["deleted"] = "2026-12-13T09:00:00+00:00"; item["body"] = ""
        here = [(u, m) for u, (m, _t, x) in places.items() if x]; rng.shuffle(here)
        self.put_places(self.env, *(au.place(u, m) for u, m in here))
        self.need["places"] = {(u, m) for u, m in here} | {(u, t) for u, (_m, t, _x) in places.items() if t}
        for kind in self.evo.personal:
            for n in range(rng.randint(0, 7)):
                way, uid = rng.choice(("same", "differs", "here", "there")), f"i{n}"
                stamp = lambda: f"20261213{rng.randint(6, 12):02d}0000"
                if way != "there":
                    self.evo.personal[kind][uid] = (f"{kind} {n}", stamp()); self.need[kind].add(f"{kind} {n}")
                if way != "here":
                    text = f"{kind} {n}" + (" there" if way != "same" else "")
                    self.evo.server["A", kind][uid] = (text, stamp()); self.need[kind].add(text)

    def known(self, rng):
        """Pages, cards, events and tasks written down as another, known account's: they stay here, whatever is answered."""
        from prairie_apps.connect_calendar import item_contents
        old, store, pages, items = f"{base.HUB}|99999999-0000-4000-8000-000000000000", self.store(), {}, {}
        for n in range(rng.randint(1, 3)):
            page = f"00000000-0000-4000-8000-9{n:011d}"
            store.put_synced_note(page, title="b", body=f"B's page {n}", runs=(), folder_id=None, folder_name="", favorite=False,
                                  created_at="2026-12-01T00:00:00+00:00", modified_at="2026-12-13T09:00:00+00:00")
            pages[page] = store.get_note(page).modified_at
        for kind, name in (("CARD", "contacts"), ("VEVENT", "calendar"), ("VTODO", "tasks")):
            uid, value = "b1", (f"B's {kind}", "20261213120000"); self.evo.personal[kind][uid] = value
            now = (library.contents(json.dumps(list(value))) if kind == "CARD" else item_contents(self.evo.export(
                "system-calendar" if kind == "VEVENT" else "system-task-list", tasks=kind == "VTODO"), kind)[uid])
            items[name] = {uid: [now, False]}
        state = sync._load_state(self.env)
        state.update({f"{old}|notes-delta": {"store": str(sync.notes_store_path(self.env)), "notes": {}, "withheld": pages, "bootstrapped": True},
                      f"{old}|dav-withheld": items})
        sync._save_state(state, self.env); self.theirs += 1

    def person(self, rng):
        """Something done on the device meanwhile."""
        self.number += 1; text = f"edit {self.number}"
        if rng.random() < .6:
            store = self.store(); store.connection.execute("PRAGMA busy_timeout=20")
            pages = store.list_notes(); gone = store.list_notes(deleted=True)
            try:
                if pages and rng.random() < .7:
                    page = rng.choice(pages); was = store.get_note(page.id).body; text = f"edit {self.number} of ({was})"
                    store.update_note(page.id, title=page.title, body=text, runs=())
                    # A page half taken holds what its "(other copy)" has: editing the copy edits that text.
                    half = {row[0] for row in store.connection.execute("SELECT key FROM metadata WHERE key LIKE 'connect-taking:%'")}
                    others = [p for p in pages if p.body == was and p.id != page.id and "connect-taking:" + p.id not in half]
                    self.need["notes"].discard(was) if not others else None
                    self.replaced.append(was)
                elif gone:
                    page = rng.choice(gone); store.restore_note(page.id)
                    self.need["notes"].add(page.body) if not page.body.startswith("B's ") else None; return "restore"
                else:
                    page = store.create_note(title="new"); store.update_note(page.id, title="new", body=text, runs=())
                self.need["notes"].add(text); return f"page {text}"
            except Exception as error:
                if "locked" not in str(error): raise
                return "locked"
        kind = rng.choice(list(self.evo.personal))
        mine = next((items for items in self.evo.sources.values() if items is self.evo.server["A", kind]), self.evo.personal[kind])
        mine[f"e{self.number}"] = (text, "20261213110000"); self.need[kind].add(text)
        return f"{kind} {text}"

    def wrapped(self, rng, log, rate):
        def counted(real, name, hub=False):
            def write(*args, **kw):
                if self.calm or self.busy: return real(*args, **kw)
                roll = rng.random()
                if roll < rate: log.append(f"died before {name}"); raise au.Died
                if roll < 2 * rate and hub: log.append(f"hub error {name}"); raise sync.ConnectError("refused")
                if roll < 4 * rate:
                    self.busy = True
                    try: log.append(f"{self.person(rng)} before {name}")
                    finally: self.busy = False
                done = real(*args, **kw)
                if rng.random() < rate: log.append(f"died after {name}"); raise au.Died
                return done
            return write
        client = ret.Evolution.client
        def book(evo, *args):
            found = client(evo, *args)
            for name in ("add_contacts_sync", "modify_contacts_sync", "remove_contacts_sync"):
                setattr(found, name, counted(getattr(found, name), name))
            return found
        return [mock.patch("os.replace", counted(os.replace, "file")), mock.patch("prairie_apps.connect_contacts._client", lambda *a: book(self.evo, *a)),
                mock.patch.object(base.TwoAccounts, "post_json", counted(base.TwoAccounts.post_json, "post", True)),
                *(mock.patch.object(NotesStore, n, counted(getattr(NotesStore, n), n)) for n in ("put_synced_note", "soft_delete_note", "drop_page_state")),
                *(mock.patch.object(calendar_backend, n, counted(getattr(calendar_backend, n), n)) for n in ("import_ics", "create_calendar", "delete_event", "delete_task"))]

    def one(self, seed, out=False):
        rng = random.Random(seed); self.setUp()
        self.number, self.busy, self.calm, self.replaced, log = 0, False, True, [], []
        self.build(rng); self.signed_out_at_the_update(); self.known(rng) if rng.random() < .5 else None; self.join("A"); self.sync(fails=True)
        with ret.contextlib_stack(self.wrapped(rng, log, rng.choice((0, .01, .03)))):
            self.calm = False
            for turn in range(6):
                try:
                    self.say(); log.append("say")
                    if rng.random() < .3: self.say(); log.append("again")
                    self.sync(fails=True); log.append("sync")
                except au.Died:
                    pass
                if out and turn in (0, 1) and rng.random() < .7:
                    self.calm = True; self.leave(); log.append("OUT"); log.append(f"{self.person(rng)} signed out") if rng.random() < .5 else None
                    self.join("A"); self.sync(fails=True); self.calm = False
            self.calm = True
        for _ in range(4):
            if self.ask()[1]: self.say()
            self.sync(fails=True)
        bad = []
        if left := [f"{n} {self.held(n)}" for n in self.ON if self.held(n)]: bad.append(("held", left))
        sent = {n["body"] for n in self.hub.accounts["A"].notes.values()} | {t for kind in self.evo.personal for t, _s in self.evo.server["A", kind].values()}
        if leak := {text for text in sent if text.startswith("B's ")}: bad.append(("LEAK", leak))
        account = {p: n["body"] for p, n in self.hub.accounts["A"].notes.items() if not n.get("deleted")}
        here = {n.id: n.body for n in self.store().list_notes() if not n.body.startswith("B's ")}; trash = {n.body for n in self.store().list_notes(deleted=True)}
        # A page the account has as deleted goes to Recently Deleted here, with what was written in it.
        dead = set() if base.PLAIN else {n.body for n in self.store().list_notes(deleted=True)
                                         if self.hub.accounts["A"].notes.get(n.id, {}).get("deleted")}
        if lost := self.need["notes"] - set(account.values()) - dead: bad.append(("pages not in the account", lost, [b for b in lost if b in here.values()]))
        if here != account: bad.append(("device and account differ", here, account))
        if lost := self.trash - trash - set(account.values()) - set(self.replaced): bad.append(("trash lost", lost))
        for kind in self.evo.personal:
            texts = {t for t, _s in self.evo.server["A", kind].values()}
            stay = {t for t, _s in self.evo.personal[kind].values()}; self.stayed += bool(self.need[kind] - texts)
            if lost := self.need[kind] - texts - stay: bad.append((kind, lost, self.evo.personal[kind]))
        places = {(d["name"], d["latitude"]) for d in self.hub.accounts["A"].places.values()}
        if lost := self.need["places"] - places: bad.append(("places", lost))
        if json.loads(au.WEATHER.path(self.env).read_text()) and {(p["name"], p["latitude"]) for p in json.loads(au.WEATHER.path(self.env).read_text())} != places: bad.append(("places differ",))
        copies = [p for p in account.values()]
        if len(copies) > len(set(copies)): self.twice.append(seed)
        self.doCleanups()
        return bad, log

    def run_all(self, out):
        failed = collections.Counter(); self.twice = []; self.stayed = self.theirs = 0; first = {}
        start = int(os.environ.get("FIRST", "0"))
        for seed in range(start, start + self.COUNT):
            bad, log = self.one(seed, out)
            for b in bad: failed[b[0]] += 1; first.setdefault(b[0], []).append((seed, b, log))
        print(f"{self.COUNT} merges, sign-out={out}: {dict(failed)}; same text twice {len(self.twice)}; stays in Personal {self.stayed}; with another account's items {self.theirs}", file=sys.stderr)
        for name, cases in first.items():
            for case in sorted(cases, key=lambda c: len(c[2]))[:2]: print("  ", name, len(cases), str(case)[:900], file=sys.stderr)
        self.assertFalse(failed)

    def test_random(self): self.run_all(False)
    def test_signed_out_in_the_middle(self): self.run_all(True)


if __name__ == "__main__":
    unittest.main()
