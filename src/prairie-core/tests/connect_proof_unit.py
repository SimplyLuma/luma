# SPDX-License-Identifier: Apache-2.0
"""Random histories. Every text says who was signed in when it was made ("A#7", "-" nobody).
Three accounts, photos in a folder, behind a link to a drive, or where a drive is mounted (over the folder, or inside it), services switched off and on, "Sync Them", cut-off passes, offline, Evolution
not running, left-over address books. RUNS=n FIRST=n ACCOUNTS=ABC"""
import collections
import io
import json
import os
from pathlib import Path
import random
import re
import sys
import time
import unittest
from unittest import mock

import connect_adopt_photos_unit as ph
import connect_library_return_unit as ret
import connect_library_unit as base
from connect_adopt_unit import place, WEATHER
from connect_recognise_unit import recognise, texts
from prairie_apps import connect_adopt as adopt, connect_empty, connect_library as library, connect_services as services, connect_sync as sync

TAG = re.compile(r"([ABC-])#(\d+)\b")
KINDS = ("VEVENT", "VTODO", "CARD")


class Died(BaseException):
    pass


class Proof(ph.Case):
    locals().update({n: None for n in dir(ph.Case) if n.startswith("test_")})
    ON = ("notes", "contacts", "calendar", "weather-places", "photos")
    leave = ret.DavReturn.leave

    def setUp(self):
        super().setUp()
        self.hub.accounts["C"] = base.Account(3); self.pictures["C"] = ph.Pictures()
        self.evo = ret.Evolution(self.hub)
        self.evo.server.update({("C", k): {} for k in KINDS})
        real = base.TwoAccounts.post_json
        def post(hub, url, payload, *, token=""):
            if "/sync/services/" in url:
                hub._of(url, token); return {}
            return real(hub, url, payload, token=token)
        def versions(url, *_a, component="VEVENT", **_k):
            if self.hub.offline: raise OSError("offline")
            return {u: s for u, (_t, s) in self.evo.server[url.split("|")[0], component].items()}
        def books():
            found = ret.Evolution.modules(self.evo); found[0].SOURCE_EXTENSION_ADDRESS_BOOK = "book"
            found[0].SourceRegistry.new_sync(None).list_sources = lambda _e: [mock.Mock(get_uid=lambda u=u: u) for u in (
                "system-address-book", *self.evo.sources) if u.startswith(("system", "luma-connect-contacts"))]
            return found
        patches = [*self.evo.patches(), mock.patch.object(base.TwoAccounts, "post_json", post),
                   mock.patch("prairie_apps.connect_calendar.server_event_versions", versions),
                   mock.patch("prairie_apps.connect_tasks.server_event_versions", versions),
                   mock.patch("prairie_apps.connect_contacts._modules", books),
                   mock.patch.object(recognise, "server_texts", texts(self.evo)), mock.patch.object(adopt, "server_texts", texts(self.evo)),
                   mock.patch.object(connect_empty, "unsent", lambda *_a: self.unsent)]
        stack = base.contextlib_stack(patches); stack.__enter__(); self.addCleanup(stack.close)
        self.away_dir, self.under, self.kind = self.root.parent / "drive", self.root.parent / "under", "folder"
        self.signed_out_photo, self.known = False, set()        # known: photos that were looked at under the account that added them
        real_stores = library._stores
        def stores(root):       # a drive mounted inside the photo folder is a filesystem of its own
            store, disk = real_stores(root), self.root / "disk"
            return lambda folder: f"disk {disk.stat().st_ino}" if self.kind == "inside" and disk in (folder, *folder.parents) else store(folder)
        patch = mock.patch.object(library, "_stores", stores); patch.start(); self.addCleanup(patch.stop)
        self.unsent, self.who, self.number, self.alive, self.allowed, self.log = True, "", 0, {}, collections.defaultdict(set), []
        self.photo_allowed = collections.defaultdict(set); self.live = set()

    # ------------------------------------------------ what is where
    def account(self, name):
        h = self.hub.accounts[name]
        out = {"notes": json.dumps([[n["title"], n["body"], n.get("folder_name")] for n in h.notes.values() if not n.get("deleted")]),
               "places": json.dumps(h.places), **{k: json.dumps(self.evo.server[name, k]) for k in KINDS},
               "photos": " ".join(x["data"].decode("latin1") for x in self.pictures[name].photos.values() if x["data"] and not x["hidden"])}
        return {k: {m[0] for m in TAG.finditer(v)} for k, v in out.items()}

    def device(self_or, root=None):
        return base.LibraryCase.device(self_or, root)

    def on_device(self, files=True):
        s = self.store()
        pages = [n.body + " | " + n.title for d in (False, True) for n in s.list_notes(deleted=d)]
        text = json.dumps(pages) + json.dumps(self.evo.personal) + json.dumps([dict(v) for v in self.evo.sources.values()])
        path = WEATHER.path(self.env)
        text += path.read_text() if path.exists() else ""
        for top in (self.root, self.away_dir, self.under, *([sync.connect_data_directory(self.env)] if files else [])):
            for f in top.rglob("*") if top.exists() else ():
                if f.is_file() and (top in (self.root, self.away_dir, self.under) or "kept" in f.parts or "backup" in str(f)): text += f.read_bytes().decode("latin1")
        return {m[0] for m in TAG.finditer(text)}

    # ------------------------------------------------ what a person does
    def text(self):
        self.number += 1; t = f"{self.who or '-'}#{self.number}"; self.alive[t] = True; return t

    def gone(self, text):
        for m in TAG.finditer(str(text)): self.alive.pop(m[0], None)

    def stamp(self): return f"202612{13 + self.number // 1000:02d}{10 + self.number // 60 % 12:02d}{self.number % 60:02d}00"

    def do(self, rng, names):
        act = rng.choice(("page page edit trash item item item change remove leftover photo photo unphoto place unplace drive toggle toggle "
                          "rare say say sync sync sync sync sync leave leave force join join join cut cut offline evo").split())
        kind = rng.choice(KINDS); s = self.store(); pages = s.list_notes()
        mine = [v for u, v in self.evo.sources.items() if self.who and v is self.evo.server[self.who, kind]]
        items = mine[-1] if mine else self.evo.personal[kind]
        if act == "page": t = self.text(); self.write(t, t)
        elif act == "edit" and pages:
            n = rng.choice(pages); self.gone(n.body); self.gone(n.title); t = self.text(); self.store().update_note(n.id, title=t, body=t, runs=())
        elif act == "trash" and pages:
            n = rng.choice(pages); self.gone(n.body); self.gone(n.title); s.soft_delete_note(n.id)
        elif act == "item": t = self.text(); items[f"i{self.number}"] = (t, self.stamp())
        elif act in ("change", "remove") and items:
            u = rng.choice(sorted(items)); self.gone(items[u]); items.pop(u)
            if act == "change": items[u] = (self.text(), self.stamp())
        elif act == "leftover":
            dead = [v for u, v in self.evo.sources.items() if not any(v is x for x in self.evo.server.values())]
            if dead: rng.choice(dead)[f"d{self.number}"] = (self.text(), self.stamp())
        elif act == "photo": t = self.text(); self.signed_out_photo |= not self.who; (self.kind != "link" or self.root.exists()) and self.put(rng.choice((f"p{self.number}.jpg", f"disk/p{self.number}.jpg")) if self.kind == "inside" else f"p{self.number}.jpg", t + " ") or self.gone(t)
        elif act == "unphoto":
            f = sorted(self.root.glob("**/*.jpg"))
            if f: p = rng.choice(f); self.gone(p.read_bytes().decode("latin1")); p.unlink()
        elif act in ("place", "unplace"):
            path = WEATHER.path(self.env); now = json.loads(path.read_text()) if path.exists() else []
            if act == "place": now.append(place(self.text()))
            elif now: self.gone(now.pop(rng.randrange(len(now)))["name"])
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(now))
        elif act == "drive": self.drive(); self.signed_out_photo = True
        elif act == "rare":        # the same card but for a field that is rarely filled in
            where = [v for v in (self.evo.personal["CARD"], *((self.evo.server[self.who, "CARD"],) if self.who else ()))]
            uid = rng.choice(sorted({u for v in where for u in v if u.startswith("ann")}) or [f"ann{rng.randrange(2)}"])
            into = rng.choice(where); [self.gone(v.get(uid, "")) for v in where]       # of the same id and newer: an edit
            field = rng.choice(("X-EVOLUTION-SPOUSE", "X-EVOLUTION-MANAGER", "X-EVOLUTION-ANNIVERSARY", "ORG", "X-UNHEARD-OF;X-B=1"))
            into[uid] = (f"Ann\r\n{field}:{self.text()}", self.stamp())
        elif act == "toggle" and self.who:
            name = rng.choice(self.ON); on = services.enabled_services(sync.connect_data_directory(self.env))[name]
            act += f" {name} {'off' if on else 'on'}"
            try: sync.set_service(name, not on, environment=self.env, http=self.hub, out=io.StringIO())
            except sync.ConnectError: pass
        elif act == "say" and self.who:
            of = {mark: whose for whose, marks in library._seen(self.env)["of"].items() for mark in marks}
            mine = library._own(library._load(self.env))
            for path in self.root.glob("**/*.jpg") if self.root.exists() else ():
                if of.get(library._mark(path.name, path.stat().st_size, path.stat().st_mtime_ns), "") not in ("", *mine):
                    self.known |= {m[0] for m in TAG.finditer(path.read_bytes().decode("latin1"))}
            st = sync.status(environment=self.env, http=self.hub)
            which = [r["id"] for r in st["services"] if r.get("held_reason") == library.OWNER_UNKNOWN and r.get("answers")]
            if which and adopt.answer("adopt", **st["library_question"], services=which, environment=self.env, http=self.hub):
                act += " " + ",".join(which); self.allowed[self.who] |= {(g, t) for t in self.on_device(False) for w in which for g in self.groups(w)}
        elif act == "sync" and self.who: self.sync(fails=True)
        elif act == "cut" and self.who:
            left, real = [rng.randint(0, 14)], os.replace
            def cut(*a):
                left[0] -= 1
                if left[0] < 0: raise Died
                return real(*a)
            try:
                with mock.patch("os.replace", cut): self.sync(fails=True)
            except Died: pass
        elif act == "evo": self.evo.drop = not self.evo.drop
        elif act == "offline" and self.who:
            self.hub.offline = True
            try: self.sync(fails=True) if rng.random() < .5 else self.leave()
            except sync.ConnectError: pass
            self.hub.offline = False
            act += self.check_out()
        elif act == "leave" and self.who:
            self.leave(); act += self.check_out()
        elif act in ("join", "force"):
            if act == "join" and self.who: self.leave(); self.check_out()
            self.who = rng.choice(names); self.join(self.who); act += " " + self.who
        return act

    def drive(self):
        """Away if it is there, and back if not. No list of mounts names it."""
        if self.kind == "link": place, under = self.root.parent / "media", None
        elif self.kind == "inside": place, under = self.root / "disk", self.under
        else: place, under = self.root, self.under
        if self.away_dir.exists():
            if under: place.rename(under)
            self.away_dir.rename(place)
        else:
            place.rename(self.away_dir)
            if under: under.rename(place) if under.exists() else place.mkdir()

    def groups(self, w): return {"notes": ["notes"], "contacts": ["CARD"], "calendar": ["VEVENT", "VTODO"], "weather-places": ["places"], "photos": ["photos"]}[w]

    def check_out(self):
        if sync.load_identity(self.env) is None:
            self.who = ""; self.evo.sources = {u: dict(v) for u, v in self.evo.sources.items()}; return " out"
        return ""

    def history(self, seed, names):
        rng = random.Random(seed); self.setUp(); self.unsent = rng.random() < .5; log = self.log; bad = []
        self.kind = rng.choice(("folder", "link", "over", "inside"))
        if self.kind == "link": self.root.rmdir(); (self.root.parent / "media").mkdir(); self.root.symlink_to(self.root.parent / "media")
        if self.kind == "inside": (self.root / "disk").mkdir()
        consent = lambda n, g, t: (g, t) in self.allowed[n]
        start = rng.choice(("fresh", "out", "in"))
        if start != "fresh":
            for _ in range(8):
                log.append(self.do(random.Random(rng.random()), names) if rng.random() < .7 and not self.who else "")
                t = self.text(); self.write(t, t); t = self.text(); self.evo.personal[rng.choice(KINDS)][f"i{self.number}"] = (t, self.stamp())
            if self.who: self.leave(); self.check_out()
            self.update(); log.append("UPDATE")
        self.alive = {t: True for t in self.alive if t in self.on_device() or any(t in x for a in names for x in self.account(a).values())}
        for n in names:
            self.allowed[n] |= {(g, t) for g, ts in self.account(n).items() for t in ts}
        for _ in range(int(os.environ.get("STEPS", "34"))):
            was, before = self.who, {n: self.account(n) for n in names}
            log.append(self.do(rng, names))
            for n in names:
                now = self.account(n)
                for g, ts in now.items():
                    for t in ts - before[n][g]:
                        if t[0] not in ("-", n) and not consent(n, g, t): bad.append(("LEAK", n, g, t))
                        elif t[0] not in ("-", n) and g == "photos" and n == self.who and t in self.known: bad.append(("photo of a known account after the answer", n, g, t))
                    if n not in (was, self.who) and ts != before[n][g]: bad.append(("account changed while away", n, g, ts ^ before[n][g]))
            if bad: break
        if not bad:
            have = self.on_device().union(*(x for n in names for x in self.account(n).values()))
            if lost := set(self.alive) - have: bad.append(("LOST", lost))
            if len(names) == 1:
                if self.away_dir.exists(): self.drive()
                self.evo.drop = True
                if not self.who: self.who = "A"; self.join("A")
                services.save_enabled(sync.connect_data_directory(self.env), {s: s in self.ON for s in services.SERVICE_IDS}, self.env)
                for _ in range(4): self.sync(fails=True)
                rows = {r["id"]: r for r in sync.status(environment=self.env, http=self.hub)["services"] if r["id"] in self.ON}
                for s, r in rows.items():
                    why = library._load(self.env)["held"].get(s)
                    if why: self.held_count[start, s, why, r.get("answers", False), bool(r["held"])] += 1
                    if why and not r["held"]: bad.append(("held without a row", s, why))
                    # Asked for photos only, and only once one was added while nobody was signed in, or on a drive that was away then.
                    if why and start == "fresh" and not (s == "photos" and self.signed_out_photo): bad.append(("one account, held", s, why))
                    if not why:
                        here = {t for t in self.on_device(False) if t in self.alive}
        self.doCleanups(); return bad, [a for a in log if a]

    def run_all(self, names):
        found, first = collections.Counter(), {}; self.held_count = collections.Counter(); a = int(os.environ.get("FIRST", "0")); n = int(os.environ.get("RUNS", "20"))
        acts = collections.Counter()
        for seed in range(a, a + n):
            bad, log = self.history(seed, names); acts.update(x.split()[0] for x in log)
            for b in bad[:1]:
                key = (b[0], b[2] if b[0] != "LOST" else ""); found[key] += 1
                if key not in first or len(log) < len(first[key][2]): first[key] = (seed, b, log)
        print(f"{names} {a}+{n}: {dict(found)} held {dict(self.held_count)}", file=sys.stderr)
        for key, case in first.items(): print("  ", key, str(case)[-900:], file=sys.stderr)
        return found

    def test_random(self): self.assertFalse(self.run_all(os.environ.get("ACCOUNTS", "ABC")))

    def test_another_account_is_never_asked_about_photos_of_a_known_one(self):
        """Signed out when the update came, no photo yet: the empty folder makes the library A's. A's photos sync. Pictures becomes
        another folder of the same name (home copied to a new disk, restored, deleted and made again): B is told nobody knows whose
        they are, and "Sync Them" puts A's photos into B's account."""
        import shutil
        self.update(); self.join("A"); self.sync(fails=True)
        self.put("a.jpg", "A#1 "); self.put("b.jpg", "A#2 "); self.sync(fails=True); self.sync(fails=True)
        self.assertEqual(self.account("A")["photos"], {"A#1", "A#2"})
        self.leave(); self.check_out()
        copy = self.root.with_name("copy"); shutil.copytree(self.root, copy); shutil.rmtree(self.root); copy.rename(self.root)
        self.join("B"); self.sync(fails=True); self.sync(fails=True)
        row = self.row()
        if row.get("held_reason") == library.OWNER_UNKNOWN: ph.Case.say(self)
        for _ in range(4): self.sync(fails=True)
        self.assertEqual((row.get("held_reason"), self.account("B")["photos"]), (library.OTHER, set()))

    def test_a_merge_that_did_not_finish_is_not_taken_for_this_accounts_library(self):
        """A answers "Sync Them" and the pass after it fails; B signs in and writes a page; A is back. The first pass holds Notes
        (owner-unknown) and _carry moves A's record to the new sign-in; the second takes it as proof (_first_owner) and sends B's page."""
        self.write("mine", "-#1"); self.update(); self.join("A"); self.sync(fails=True)
        st = sync.status(environment=self.env, http=self.hub)
        self.assertTrue(adopt.answer("adopt", **st["library_question"], services=[r["id"] for r in st["services"] if r.get("answers")], environment=self.env, http=self.hub))
        with mock.patch.object(base.TwoAccounts, "post_json", side_effect=sync.ConnectError("refused")): self.sync(fails=True)
        self.leave(); self.check_out(); self.join("B"); self.sync(fails=True); self.write("B#2", "B#2")
        self.leave(); self.check_out(); self.join("A"); held = []
        for _ in range(3): self.sync(fails=True); held.append(library._load(self.env)["held"].get("notes", ""))
        self.assertNotIn("B#2", self.account("A")["notes"], held)

    def test_photos_on_a_drive_that_was_away_when_its_account_was_back(self):
        """~/Pictures is a link to a drive. Away as A signs in, there while A adds a photo, away again as B, the owner, is back:
        "nothing here" before and after, so nothing was added; then the drive comes and A's photo goes to B."""
        drive, hidden = self.root.parent / "media", self.root.parent / "unplugged"
        drive.mkdir(); self.root.rmdir(); self.root.symlink_to(drive)
        self.join("B"); self.put("b.jpg", "B#1 "); self.sync(fails=True); self.sync(fails=True)
        self.leave(); self.check_out(); drive.rename(hidden); self.join("A"); self.sync(fails=True)
        hidden.rename(drive); self.put("a.jpg", "A#2 "); self.sync(fails=True)
        drive.rename(hidden); self.leave(); self.check_out(); self.join("B"); self.sync(fails=True)
        hidden.rename(drive)
        for _ in range(3): self.sync(fails=True)
        self.assertEqual(self.account("B")["photos"], {"B#1"})

    def test_two_cards_that_differ_in_the_spouse_are_two(self):
        """Evolution keeps spouse, manager, assistant and anniversary in X-EVOLUTION-… lines: they are the person's, not its own."""
        card = lambda who: f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:u\r\nFN:Ann\r\nX-EVOLUTION-SPOUSE:{who}\r\nEND:VCARD"
        done = []
        client = mock.Mock(add_contacts_sync=lambda cards, *_a: done.append(cards), remove_contacts_sync=lambda uids, *_a: done.append(uids))
        real = mock.Mock(get_property=lambda _n: "u", to_string=lambda: card("Carl"))
        with mock.patch("prairie_apps.connect_contacts._all_cards", lambda _c: [real]), mock.patch.object(adopt, "server_texts", lambda *_a: {"u": card("Bob")}):
            adopt.split_contacts({"s|adopting": ["contacts"]}, "s", {"url": ""}, "", client, mock.Mock(), 0)
        self.assertEqual(len(done), 2, "this device's card gets an id of its own")


if __name__ == "__main__":
    unittest.main()
