# SPDX-License-Identifier: Apache-2.0

"""Taking a photo library of no known account into the one signed in now: no photo is lost on either side. Made-up data."""

import hashlib
import os
from pathlib import Path
import random
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import connect_library_cutoff_unit as cut
import connect_library_return_unit as ret
import connect_library_unit as base
from prairie_apps import connect_adopt as adopt, connect_library as library, connect_photos as photos, connect_services as services, connect_sync as sync

Died = cut.Died


def jpeg(text: str) -> bytes:
    return b"\xff\xd8\xff" + text.encode() * 9


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Pictures:
    """An account's photos as the Hub keeps them: one that no device lists is hidden."""

    def __init__(self):
        self.photos, self.holders, self.manifests, self.puts = {}, set(), [], []

    def add(self, name, data, taken="2025-01-01T00:00:00+00:00", holder="another device"):
        self.photos[sha(data)] = {"sha256": sha(data), "name": name, "size": len(data), "mime": "image/jpeg", "taken_at": taken, "data": data, "hidden": False}
        if holder:
            self.holders.add((sha(data), holder))

    def listing(self):
        return [{k: v for k, v in p.items() if k not in ("data", "hidden")} for p in self.photos.values() if p["data"] is not None and not p["hidden"]]

    def manifest(self, device, items):
        self.manifests.append([item["sha256"] for item in items])
        self.holders = {h for h in self.holders if h[1] != device} | {(item["sha256"], device) for item in items}
        for item in items:
            self.photos.setdefault(item["sha256"], {**item, "data": None})["hidden"] = False
        held = {h[0] for h in self.holders}
        for key, photo in self.photos.items():
            photo["hidden"] = photo["hidden"] or key not in held
        return {"missing": [item["sha256"] for item in items if self.photos[item["sha256"]]["data"] is None]}

    def names(self):
        return {p["sha256"]: p["name"] for p in self.listing()}


class Case(base.LibraryCase):
    ON = ("photos",)

    def setUp(self):
        super().setUp()
        self.pictures = {"A": Pictures(), "B": Pictures()}
        real_get, real_post = base.TwoAccounts.get_json, base.TwoAccounts.post_json
        of = lambda hub, url, token: (hub._of(url, token), self.pictures[hub.tokens[token]])[1]
        def get(hub, url, *, token="", timeout=None):
            return {"items": of(hub, url, token).listing()} if url.endswith("/sync/photos") else real_get(hub, url, token=token, timeout=timeout)
        def post(hub, url, payload, *, token=""):
            if url.endswith("/photos/manifest"):
                return of(hub, url, token).manifest(payload["device_id"], payload["items"])
            return real_post(hub, url, payload, token=token)
        def put(hub, url, path, size, *, token=""):
            data, key = Path(path).read_bytes(), url.rsplit("/", 1)[1]
            self.assertEqual((sha(data), len(data)), (key, size))
            there = of(hub, url, token)
            there.puts.append(key); there.photos[key]["data"] = data
        def download(hub, url, path, *, token=""):
            Path(path).write_bytes(of(hub, url, token).photos[url.rsplit("/", 1)[1]]["data"])
        for name, function in (("get_json", get), ("post_json", post), ("put_file", put), ("download", download)):
            patch = mock.patch.object(base.TwoAccounts, name, function, create=True); patch.start(); self.addCleanup(patch.stop)
        self.root = Path(self.env["HOME"]) / "Pictures"; self.root.mkdir()

    def put(self, name, text, when=None):
        path = self.root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(jpeg(text))
        if when:
            os.utime(path, (when, when))
        return path

    def here(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in photos._walk(self.root)}

    def update(self):
        """As the released version leaves a device that is signed out."""
        directory = sync.connect_data_directory(self.env)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "libraries.json").unlink(missing_ok=True); (directory / ".sync.lock").touch()
        sync._save_state({}, self.env)

    def row(self):
        return next(s for s in sync.status(environment=self.env, http=self.hub)["services"] if s["id"] == "photos")

    def say(self, choice="adopt", services=("photos",)):
        return adopt.answer(choice, **sync.status(environment=self.env, http=self.hub)["library_question"], services=services, environment=self.env, http=self.hub)

    def until_done(self, rounds=60):
        for _round in range(rounds):
            self.sync(fails=True)
            if not self.held("photos"):
                return
        self.fail("never finished")


class Adopt(Case):
    def prepare(self):
        """The same, the same with another name, album and time, edited, only here, only there, deleted here."""
        there = self.pictures["A"]
        there.add("same.jpg", jpeg("same")); there.add("named there.jpg", jpeg("named"), "2024-05-05T05:05:05+00:00")
        there.add("edited.jpg", jpeg("before the edit")); there.add("there.jpg", jpeg("there"), holder=None); there.add("Deleted.jpg", jpeg("deleted"))
        there.add("here.jpg", jpeg("another one of that name"))
        self.put("same.jpg", "same"); self.named = self.put("Album/named here.jpg", "named", 1_600_000_000)
        self.put("edited.jpg", "after the edit"); self.put("here.jpg", "here"); self.put("Copies/here.jpg", "here")
        self.put("Luma Hub/here.jpg", "a third one")
        self.before = self.here()
        self.update(); self.join("A"); self.sync(fails=True)

    def check(self):
        there, here = self.pictures["A"], self.here()
        self.assertEqual({k: here[k] for k in self.before}, self.before, "no file here is touched")
        self.assertEqual(self.named.stat().st_mtime, 1_600_000_000)
        self.assertEqual(sorted(there.names().values()), sorted(["same.jpg", "named there.jpg", "edited.jpg", "there.jpg", "Deleted.jpg", "here.jpg",
                                                                 "edited.jpg", "here.jpg", "here.jpg"]))
        self.assertEqual(there.photos[sha(jpeg("named"))]["taken_at"], "2024-05-05T05:05:05+00:00")
        self.assertEqual({sha(data) for data in here.values()}, set(there.names()))
        self.assertEqual(set(here) - set(self.before), {"Luma Hub/edited.jpg", "Luma Hub/there.jpg", "Luma Hub/Deleted.jpg", "Luma Hub/here (2).jpg"})
        self.assertEqual(len(there.puts), len(set(there.puts)))
        self.assertEqual(self.row()["held"], "")
        self.assertNotIn("withheld_count", self.row())

    def test_merge(self):
        self.prepare()
        row = self.row()
        self.assertEqual((row["held_reason"], row["local_count"], row["answers"]), (library.OWNER_UNKNOWN, 6, True))
        self.assertEqual(self.pictures["A"].manifests, [])
        self.assertTrue(self.say()); self.assertTrue(self.say())
        self.assertEqual(self.pictures["A"].manifests, [], "the answer alone sends nothing")
        self.sync(); self.assertNotEqual(self.held("photos"), "", "until everything has arrived")
        self.until_done(); self.check()
        self.assertTrue(self.say())
        sent = len(self.pictures["A"].manifests)
        self.sync(); self.check(); self.assertEqual(len(self.pictures["A"].manifests), sent)
        # From here on the ordinary rules: what the person deletes goes.
        (self.root / "same.jpg").unlink(); self.sync()
        self.assertFalse(any(device != "another device" for key, device in self.pictures["A"].holders if key == sha(jpeg("same"))))

    def test_the_ordinary_pass_loses(self):
        self.prepare(); self.assertTrue(self.say())
        with mock.patch.object(adopt, "adopting", lambda *_a: False), mock.patch.object(photos, "MAX_DOWNLOADS_PER_ROUND", 1):
            for _round in range(8):
                self.sync(fails=True)
        self.assertNotIn(sha(jpeg("there")), self.pictures["A"].names(), "hidden: no device lists it any more")

    def test_old_state_and_trash_delete_nothing(self):
        """The state of an earlier sign-in lists photos that are gone here, some by way of the Trash."""
        self.prepare()
        there = self.pictures["A"]; device = sync.load_identity(self.env).device_id
        for name in ("Deleted.jpg", "there.jpg"):
            there.holders = {h for h in there.holders if h[0] != sha(jpeg(name[:-4].lower()))} | {(sha(jpeg(name[:-4].lower())), device)}
        state = sync._load_state(self.env)
        for scope in (f"{base.HUB}|{device}", f"{base.HUB}|00000099-0000-4000-8000-000000000000"):
            state[f"{scope}|photos"] = {"cache": {str(self.root / name): [1, 1, sha(jpeg(name[:-4].lower())), "image/jpeg"] for name in ("Deleted.jpg", "there.jpg")},
                                        "library": photos.file_identity(self.root), "downloaded": [sha(jpeg("deleted"))], "count": 2}
        sync._save_state(state, self.env)
        files = Path(self.env["XDG_DATA_HOME"]) / "Trash"; (files / "info").mkdir(parents=True)
        (files / "info/Deleted.jpg.trashinfo").write_text(f"[Trash Info]\nPath={self.root}/Deleted.jpg\nDeletionDate=2026-12-01T00:00:00\n")
        data = library._load(self.env); data["libraries"]["photos"] = {"account": ""}; data["held"]["photos"] = library.OWNER_UNKNOWN; library._save(data, self.env)
        with mock.patch.object(library.Libraries, "_first_owner", return_value=False):
            self.sync(fails=True); self.assertTrue(self.say()); self.until_done()
        self.check()

    def test_deleted_meanwhile(self):
        self.prepare(); self.assertTrue(self.say())
        with mock.patch.object(photos, "MAX_DOWNLOADS_PER_ROUND", 1):
            self.sync(); (self.root / "same.jpg").unlink(); self.sync(); self.until_done()
        self.assertEqual(len(self.pictures["A"].names()), 9)
        self.assertIn("Luma Hub/same.jpg", self.here())

    def test_away_or_unreadable(self):
        self.prepare(); there = self.pictures["A"]; away = self.root.with_name("away"); locked, real = [], os.scandir
        def scandir(path="."):
            if locked and str(path).endswith("/Album"):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        patch = mock.patch("os.scandir", scandir); patch.start(); self.addCleanup(patch.stop)
        def gone():
            self.root.rename(away)
        def empty():
            self.root.rename(away); self.root.mkdir()
        def closed():
            locked.append(1)
        def back():
            locked.clear() if not away.exists() else (shutil.rmtree(self.root, ignore_errors=True), away.rename(self.root))
        self.sync(fails=True)
        for break_it in (gone, empty, closed):      # before the answer: a row, and no question
            break_it()
            with self.subTest(break_it.__name__):
                row = self.row()
                self.assertEqual((row["held_reason"], "local_count" in row, "answers" in row), (library.OWNER_UNKNOWN, False, False))
                self.assertFalse(self.say())
            back()
        self.assertTrue(self.say())
        with mock.patch.object(photos, "MAX_DOWNLOADS_PER_ROUND", 1):
            for break_it in (gone, empty, closed, gone):        # and while it runs
                names, here = there.names(), self.here()
                break_it(); self.sync(fails=True); self.sync(fails=True)
                with self.subTest(break_it.__name__):
                    self.assertEqual(there.names(), names)
                    self.assertEqual(self.row()["held_reason"], library.CHECKING)
                back(); self.assertEqual(self.here(), here); self.sync()
            self.until_done()
        self.check()

    def test_nothing_here(self):
        self.update(); self.join("A"); self.sync(fails=True)
        self.assertNotIn("held_reason", self.row(), "an empty folder of this home: the account's photos arrive")

    def test_a_folder_that_was_not_empty_before(self):
        self.put("old.jpg", "old"); self.update(); self.join("A"); (self.root / "old.jpg").unlink(); self.sync(fails=True); self.sync(fails=True)
        row = self.row()
        self.assertEqual((row["held_reason"], "local_count" in row, "answers" in row), (library.OWNER_UNKNOWN, False, False))
        self.assertFalse(self.say())

    def test_another_accounts_stay(self):
        """Kept back through the merge, a move, and a sign-out and back; an edit makes it this person's."""
        self.put("old.jpg", "old"); self.update(); self.join("A"); self.sync(fails=True); self.leave()
        self.put("signed out.jpg", "signed out"); self.join("B"); self.sync(fails=True)
        self.put("of B.jpg", "of B"); self.put("B too.jpg", "B too"); self.put("copy of old.jpg", "old"); self.put("known.jpg", "known"); self.sync(fails=True); self.leave()
        self.put("after B.jpg", "after B"); self.pictures["A"].add("known.jpg", jpeg("known"))
        self.join("A"); self.sync(fails=True); self.assertTrue(self.say()); self.until_done()
        back = {sha(jpeg("of B")), sha(jpeg("B too"))}
        want = {sha(jpeg(t)) for t in ("old", "signed out", "after B", "known")}
        self.assertEqual((set(self.pictures["A"].names()), self.pictures["B"].manifests), (want, []))
        self.assertEqual(self.row()["withheld_count"], 2)
        (self.root / "of B.jpg").rename(self.root / "moved.jpg"); self.sync()
        self.switch("A"); self.sync(); self.sync()
        self.assertEqual(set(self.pictures["A"].names()), want); self.assertFalse(back & {s for m in self.pictures["A"].manifests for s in m})
        self.put("moved.jpg", "edited by A"); self.sync()
        self.pictures["A"].add("B too.jpg", jpeg("B too")); self.hub.accounts["A"].revision += 1; self.sync(); self.sync(); self.sync()
        self.assertEqual(set(self.pictures["A"].names()), want | {sha(jpeg("edited by A")), sha(jpeg("B too"))})
        self.assertNotIn("withheld_count", self.row()); self.assertEqual(len(self.here()), 7)

    def test_the_ordinary_pass_sends_another_accounts(self):
        self.put("old.jpg", "old"); self.update(); self.join("A"); self.sync(fails=True); self.switch("B"); self.sync(fails=True)
        self.put("of B.jpg", "of B"); self.switch("A"); self.sync(fails=True); self.assertTrue(self.say())
        with mock.patch.object(adopt, "adopting", lambda *_a: False):
            self.sync()
        self.assertIn(sha(jpeg("of B")), self.pictures["A"].names())

    def test_replaced_without_signing_out(self):
        self.put("old.jpg", "old"); self.update(); self.join("A"); self.sync(fails=True); self.join("B"); self.put("of B.jpg", "of B"); self.sync(fails=True)
        self.join("A"); self.sync(fails=True); self.assertTrue(self.say()); self.until_done()
        self.assertEqual(set(self.pictures["A"].names()), {sha(jpeg("old"))})

    def test_too_many(self):
        self.prepare()
        with mock.patch.object(photos, "MAX_MANIFEST_ITEMS", 5):
            self.assertNotIn("answers", self.row()); self.assertFalse(self.say())
        self.assertTrue(self.say())
        with mock.patch.object(photos, "MAX_MANIFEST_ITEMS", 8):
            self.sync(fails=True)
            self.assertEqual((self.pictures["A"].manifests, self.row()["held_reason"] if library.lasting("photos", self.env) else ""), ([], library.CHECKING))

    def test_read_once_and_in_rounds(self):
        """The others don't wait for the photos, and no photo is read a second time."""
        self.prepare(); read, real = [], Path.open
        def opened(path, *args, **kw):
            if args == ("rb",) and self.root in path.parents:
                read.append(path.name)
            return real(path, *args, **kw)
        self.assertTrue(self.say())
        with mock.patch.object(Path, "open", opened), mock.patch.object(adopt, "ROUND_SECONDS", -1.0):
            self.sync(); self.assertEqual(len(read), 1); self.assertEqual(self.pictures["A"].manifests, [])
            self.until_done()
        self.assertEqual(len(read), 6); self.check()

    def test_the_check_reads_in_rounds(self):
        from prairie_apps import connect_recognise as recognise
        for name in ("one", "two", "three"):
            self.put(f"{name}.jpg", name); self.pictures["A"].add(f"{name}.jpg", jpeg(name))
        self.update(); self.join("A")
        with mock.patch.object(recognise, "READING_SECONDS", -1.0):
            for _round in range(2):
                self.sync(fails=True); self.assertEqual(library._load(self.env)["held"]["photos"], library.CHECKING)
            self.sync()
        self.assertEqual(self.row()["held"], "")

    def counted(self, left):
        def wrap(real):
            def write(*args, **kw):
                left[0] -= 1
                if left[0] == 0:
                    raise Died
                done = real(*args, **kw)
                left[0] -= 1
                if left[0] == 0:
                    raise Died
                return done
            return write
        return [mock.patch("os.replace", wrap(os.replace)), *(mock.patch.object(base.TwoAccounts, name, wrap(getattr(base.TwoAccounts, name)))
                for name in ("post_json", "put_file", "download"))]

    def test_cut_off_anywhere(self):
        """Ended before or after each write, here and at the Hub; or the Hub fails there instead."""
        for death in (Died, sync.ConnectError("The hub could not be reached."), sync.HubResponseError(500, "Fixture")):
            at = 0
            while True:
                at += 1
                self.doCleanups(); self.setUp(); self.prepare(); left = [at]
                with ret.contextlib_stack(self.counted(left) if death is Died else self.failing(left, death)), \
                        mock.patch.object(photos, "MAX_DOWNLOADS_PER_ROUND", 2):
                    for step in (self.say, self.until_done):
                        while True:
                            try:
                                step()
                            except Died:
                                continue
                            break
                with self.subTest(at=at, death=death):
                    self.check()
                if left[0] > 0:
                    break
            print(f"cut off at {at - 1} points", file=sys.stderr)
            self.assertGreater(at, 10)

    def failing(self, left, error):
        def wrap(real):
            def write(*args, **kw):
                left[0] -= 1
                if left[0] == 0:
                    raise error
                done = real(*args, **kw)
                left[0] -= 1
                if left[0] == 0:
                    raise error     # it arrived, and the answer didn't
                return done
            return write
        return [mock.patch.object(base.TwoAccounts, name, wrap(getattr(base.TwoAccounts, name))) for name in ("post_json", "put_file", "download")]


class Rounds(Case):
    ON = ("photos", "notes")

    def test_the_others_go_on_between_rounds(self):
        """The service goes on by itself until the photos are in, and a page written meanwhile goes with the next round."""
        for number in range(6):
            self.put(f"{number}.jpg", f"photo {number}")
        self.update(); self.join("A"); self.sync(fails=True); self.assertTrue(self.say(services={"photos"}), "no page was here")
        sent, calls = [], []
        real = photos.scan
        def scan(*args, **kw):
            sent.append({n["title"] for n in self.hub.accounts["A"].notes.values()})
            self.write(f"Page {len(sent)}", "text")
            return real(*args, **kw)
        real_get = base.TwoAccounts.get_json
        def get(hub, url, **kw):
            calls.append(url); return real_get(hub, url, **kw)
        with mock.patch.object(photos, "scan", scan), mock.patch.object(adopt, "ROUND_SECONDS", -1.0), mock.patch.object(base.TwoAccounts, "get_json", get), \
                open(os.devnull, "w") as out:
            rounds = 0
            while self.held("photos"):
                rounds += 1; self.assertLess(rounds, 3, "goes on without waiting for a change")
                sync.watch(environment=self.env, http=self.hub, out=out, sleep=lambda _s: False, rounds=12)
        self.assertGreater(len(sent), 10)
        self.assertEqual([len(titles) for titles in sent[:10]], list(range(10)))
        self.assertTrue(any("after=" in url and url.endswith("&wait=0") and "after=0" not in url for url in calls))
        self.assertEqual(len(self.pictures["A"].names()), 6)


class Histories(Case):
    """Made-up lives of a device and its account, then the answer, cut off at a random point."""

    def life(self, chance):
        made, number, held_by = {}, 0, None          # {file: whose sign-in it was added under}
        there = self.pictures["A"]
        for _photo in range(chance.randrange(5)):
            number += 1; there.add(f"p{chance.randrange(3)}.jpg", jpeg(f"t{number}"), holder=chance.choice(("another device", None)))
        def add():
            nonlocal number
            number += 1
            data = chance.choice([f"n{number}", f"n{number}", *(p.read_bytes()[3:].decode() for p in made)])
            if len(data) > 9 and len(data) % 9 == 0:
                data = data[:len(data) // 9]
            if chance.random() < .3 and there.photos:
                data = chance.choice([p["data"] for p in there.photos.values()])[3:].decode(); data = data[:len(data) // 9]
            path = self.root / chance.choice(("", "Album", "Luma Hub")) / f"p{number % 4}-{number}.jpg"
            path.parent.mkdir(exist_ok=True); path.write_bytes(jpeg(data)); made[path] = held_by
        for _photo in range(1 + chance.randrange(4)):
            add()
        self.update()
        for _step in range(chance.randrange(12)):
            what = chance.choice(("add", "add", "add", "delete", "A", "B", "B", "out", "pass", "there"))
            if what == "add":
                add()
            elif what == "delete" and len(self.here()) > 1:
                path = self.root / chance.choice(sorted(self.here())); path.unlink(); made.pop(path, None)
            elif what in ("A", "B") and what != held_by:
                if held_by and chance.random() < .7:
                    self.leave()
                held_by = what; self.join(what); self.sync(fails=True)
            elif what == "out" and held_by:
                self.leave(); held_by = None
            elif what == "pass" and held_by:
                self.sync(fails=True)
            elif what == "there":
                number += 1; there.add(f"p{number}.jpg", jpeg(f"t{number}")); self.hub.accounts["A"].revision += 1
        if held_by != "A":
            if held_by:
                self.leave()
            self.join("A")
        self.sync(fails=True)
        return made

    def test_random_histories(self):
        asked = kept = 0
        for seed in range(int(os.environ.get("HISTORIES", "250"))):
            self.doCleanups(); self.setUp()
            chance = random.Random(seed); made = self.life(chance)
            there, files = self.pictures["A"], self.here()
            account = there.names()
            with self.subTest(seed=seed):
                if not files:
                    continue
                reason = library._load(self.env)["held"].get("photos")
                if reason == library.ADDED:
                    continue        # known to be this account's since, and changed under another: not asked
                if reason:
                    asked += 1
                    left = [chance.randrange(1, 40)]
                    with ret.contextlib_stack(Adopt.counted(self, left)), mock.patch.object(photos, "MAX_DOWNLOADS_PER_ROUND", chance.choice((1, 250))), \
                            mock.patch.object(adopt, "ROUND_SECONDS", chance.choice((-1.0, 30.0))):
                        for step in (self.say, self.until_done):
                            while True:
                                try:
                                    self.assertIsNot(step(), False)
                                except Died:
                                    continue
                                break
                for _pass in range(2):
                    self.sync()
                now, here = there.names(), self.here()
                self.assertEqual({k: now.get(k) for k in account}, account, "nothing of the account's goes or is renamed")
                self.assertEqual({k: here.get(k) for k in files}, files, "nothing here goes")
                by = lambda *who: {sha(path.read_bytes()) for path, whose in made.items() if whose in who}
                foreign = by("B") - by("A", None) - account.keys()
                self.assertEqual(set(now), account.keys() | ({sha(data) for data in files.values()} - foreign))
                if reason:      # else one deleted since it was known to be the account's stays deleted here
                    self.assertEqual(len(here), len(files) + len(now.keys() - {sha(d) for d in files.values()}), "once each")
                self.assertEqual(self.pictures["B"].manifests, [])
                kept += bool(foreign & {sha(d) for d in files.values()})
        print(f"{asked} answered, {kept} with another account's photos", file=sys.stderr)
        self.assertGreater(asked, 150); self.assertGreater(kept, 20)


if __name__ == "__main__":
    unittest.main()
