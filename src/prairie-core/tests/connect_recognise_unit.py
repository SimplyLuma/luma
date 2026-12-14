# SPDX-License-Identifier: Apache-2.0

"""A library of no known account that is in the signed-in one already, item for item (connect_recognise.py). Made-up data."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import connect_library_return_unit as ret
import connect_library_unit as base
from prairie_apps import connect_library as library, connect_recognise as recognise, connect_sync as sync
from prairie_apps.connect_collections import COLLECTIONS
from prairie_apps.connect_photos import library_directory

WEATHER, CLOCKS = COLLECTIONS[:2]
NS = ret.NS


def place(name, latitude=1.0):
    return {"uid": name, "name": name, "region": "", "country": "", "latitude": latitude, "longitude": 2.0, "timezone": "UTC"}


def texts(evo):
    """server_texts for the made-up server."""
    def read(component, url, *_a):
        if evo.hub.offline:
            raise OSError("offline")
        show = (lambda u, t, s: json.dumps([t, s])) if component == "CARD" else (
            lambda u, t, s: f"BEGIN:{component}\r\nUID:{u}\r\nSUMMARY:{t}\r\nLAST-MODIFIED:{s}\r\nEND:{component}\r\n")
        return {u: show(u, t, s) for u, (t, s) in evo.server[url.split("|")[0], component].items()}
    return read


class Case(ret.DavReturn):
    locals().update({name: None for name in dir(ret.DavReturn) if name.startswith("test_")})
    ON = ("notes", "contacts", "calendar", "weather-places", "world-clocks", "photos", "messages", "calls")
    LAYOUT = 2

    def setUp(self):
        super().setUp()
        self.extra = {name: {"layout": {}, "clocks": {}, "photos": {}, "blobs": {}, "messages": {}, "calls": {}} for name in "AB"}
        self.sent = []
        real_get, real_post = base.TwoAccounts.get_json, base.TwoAccounts.post_json
        rows = lambda items: {"revision": 1, "items": [{"uid": uid, "data": data} for uid, data in items.items()]}
        name_of = lambda url: {"collections/notes-layout": "layout", "collections/world-clocks": "clocks"}.get(url.split("/sync/", 1)[-1])
        def get(hub, url, *, token="", timeout=None):
            found, mine = real_get(hub, url, token=token, timeout=timeout) if "/messages?" not in url and "/calls?" not in url and (
                not url.endswith("/photos")) else hub._of(url, token), self.extra[hub.tokens[token]]
            if url.endswith("/capabilities"):
                return {**found, "notes_layout": self.LAYOUT}
            if name_of(url):
                return rows(mine[name_of(url)])
            if url.endswith("/photos"):
                return {"items": list(mine["photos"].values())}
            for kind in ("messages", "calls"):
                if f"/{kind}?" in url:      # two at a time
                    after = int(url.split("after=")[1].split("&")[0]); items = list(mine[kind].values())
                    return {"items": items[after:after + 2], "cursor": min(after + 2, len(items)), "more": after + 2 < len(items)}
            return found
        def post(hub, url, payload, *, token=""):
            who = hub.tokens[token]; mine = self.extra[who]
            kind = url.rsplit("/", 1)[-1]
            if name_of(url):
                hub._of(url, token)
                for change in payload["changes"]:
                    self.sent.append((who, name_of(url), change["uid"], change["op"]))
                    mine[name_of(url)].pop(change["uid"], None) if change["op"] == "delete" else mine[name_of(url)].__setitem__(change["uid"], change["data"])
                return rows(mine[name_of(url)])
            if kind == "manifest":
                hub._of(url, token)
                held, before = {item["sha256"] for item in payload["items"]}, mine["blobs"].get(payload["device_id"], ())
                for sha in [sha for sha in mine["photos"] if sha in before and sha not in held]:
                    self.sent.append((who, "photos", sha, "delete")); del mine["photos"][sha]
                new = [item for item in payload["items"] if item["sha256"] not in mine["photos"]]
                self.sent += [(who, "photos", item["sha256"], "new") for item in new]
                mine["photos"].update({item["sha256"]: item for item in new}); mine["blobs"][payload["device_id"]] = held
                return {"missing": []}
            if kind in ("messages", "calls") and "/sync/" in url:
                hub._of(url, token)
                for item in payload["items"]:
                    if {k: v for k, v in mine[kind].get(item["id"], {}).items() if k != "device_id"} != item:
                        self.sent.append((who, kind, item["id"], item["body"] if kind == "messages" else item["number"]))
                    mine[kind][item["id"]] = {**item, "device_id": payload["device_id"]}
                return {}
            return real_post(hub, url, payload, token=token)
        def revision(*_a, **_k):
            raise sync.ConnectError("none here")
        registry = self.evo.modules
        def modules():
            found = registry()
            found[0].SOURCE_EXTENSION_ADDRESS_BOOK = "book"
            real = found[0].SourceRegistry.new_sync(None)
            real.list_sources = lambda _e: [NS(get_uid=lambda u=u: u) for u in ("system-address-book", *self.of("CARD"))]
            return found
        events = lambda: [NS(uid=u, is_default=False) for u in ("system-calendar", *self.of("VEVENT"))]
        tasks = lambda: (["system-task-list", *self.of("VTODO")], None)
        for patch in (mock.patch.object(base.TwoAccounts, "get_json", get), mock.patch.object(base.TwoAccounts, "post_json", post),
                      mock.patch("prairie_apps.connect_contacts._modules", modules),
                      mock.patch("prairie_apps.calendar_backend.list_sources", events),
                      mock.patch("prairie_apps.calendar_backend.task_lists", tasks),
                      mock.patch.object(recognise, "server_texts", texts(self.evo))):
            patch.start(); self.addCleanup(patch.stop)
        directory = sync.connect_data_directory(self.env); directory.mkdir(parents=True, exist_ok=True)
        (directory / "services.json").write_text(json.dumps({name: name in self.ON for name in library.RETURN}))

    def sync(self, env=None, fails=True):
        return super().sync(env, fails)

    def of(self, kind):
        """The Luma sources of one kind on this device."""
        name = lambda uid: "CARD" if uid.startswith("luma-connect-contacts-") else "VTODO" if uid.endswith("-tasks") else "VEVENT"
        return [uid for uid in self.evo.sources if name(uid) == kind]

    # -------------------------------------------------------------- what is here

    def put_list(self, collection, value):
        path = collection.path(self.env); path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(value))

    def photo(self, name):
        path = library_directory(self.env) / f"{name}.jpg"; path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xd8\xff" + name.encode()); return path

    def log(self, kind, uid, text, read="read"):
        from prairie_apps.connect_messages import calls_path, messages_path
        path = (messages_path if kind == "messages" else calls_path)(self.env); path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as database, database:
            if kind == "messages":
                database.execute("CREATE TABLE IF NOT EXISTS messages(uid,address,body,timestamp,direction,state,transport_id)")
                database.execute("DELETE FROM messages WHERE uid=?", (uid,))
                database.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,'')", (uid, "+49 30 555", text, 1760000000, "incoming", read))
            else:
                database.execute("CREATE TABLE IF NOT EXISTS calls(uid,address,direction,started,duration,outcome)")
                database.execute("INSERT INTO calls VALUES(?,?,'incoming',1760000000,5,'completed')", (uid, text))

    def fill(self):
        """Everything a person has, synced with A by this device."""
        self.join("A")
        folder = self.store().create_folder("Work")
        self.one, self.two = self.write("One", "one of A"), self.write("Two", "two of A")
        self.store().move_note(self.one, getattr(folder, "id", folder))
        for kind in self.evo.personal:
            self.evo.put(kind, "one", f"one of A {kind}"); self.evo.put(kind, "two", f"two of A {kind}")
        self.put_list(WEATHER, [place("Aix"), place("Bonn")])
        self.put_list(CLOCKS, {"world": [{"uid": "w1", "label": "Oslo", "zone": "Europe/Oslo"}], "alarms": [], "timers": []})
        self.pictures = [self.photo("p1"), self.photo("p2")]
        for number in range(5):
            self.log("messages", f"m{number}", f"text {number}")
        self.log("calls", "c1", "+49 30 556")
        self.sync(); self.sync()

    def release_leaves(self):
        """As the released version leaves a device that signed out: no sync state, the lock file, events and tasks copied
        into Personal, the address book still there (a cache: its password isn't accepted any more)."""
        self.evo.owners.update({uid: next(a for (a, _k), items in self.evo.server.items() if items is self.evo.sources[uid])
                                for uid in self.of("CARD")})
        with mock.patch("prairie_apps.connect_contacts.disconnect_contacts", return_value="kept"):
            self.leave()
        self.evo.sources = {uid: dict(self.evo.sources[uid]) for uid in self.of("CARD")}
        self.evo.personal["CARD"].update(one=next(iter(self.evo.sources.values()))["one"])   # from turning Contacts off once
        directory = sync.connect_data_directory(self.env)
        for path in directory.glob("librar*.json"):
            path.unlink()
        (directory / ".sync.lock").touch()
        sync._save_state({}, self.env)
        with self.store().connection as database:
            database.execute("DELETE FROM metadata WHERE key='sync-owner'")

    def same_in_b(self):
        """The released version let A's library into B."""
        import copy
        a, b = self.hub.accounts["A"], self.hub.accounts["B"]
        b.notes, b.places, b.blobs = copy.deepcopy(a.notes), copy.deepcopy(a.places), copy.deepcopy(a.blobs)
        for kind in self.evo.personal:
            self.evo.server["B", kind].update(self.evo.server["A", kind])
        self.extra["B"] = copy.deepcopy(self.extra["A"])

    def everything(self, name):
        import copy
        extra = copy.deepcopy(self.extra[name]); extra.pop("blobs")
        for kind in ("messages", "calls"):
            for item in extra[kind].values():
                item.pop("device_id", None)
        return self.hub.holds(name), self.evo.all(name), extra

    def waiting(self):
        return {name for name in self.ON if library._load(self.env)["held"].get(name)}


class Recognised(Case):
    def test_every_service_goes_on_without_a_question_and_nothing_is_sent(self):
        self.fill()
        a = self.everything("A"); local = sorted(self.bodies())
        self.assertEqual({len(items) for items in a[1].values()}, {2})
        self.assertEqual([len(a[2][name]) for name in ("photos", "messages", "calls", "clocks")], [2, 5, 1, 1])
        self.release_leaves()
        self.join("A"); self.sent.clear(); self.sync(); self.sync()
        self.assertEqual(self.waiting(), set())
        self.assertEqual((self.sent, self.everything("A")), ([], a))
        self.assertEqual((self.bodies(), self.evo.personal), (local, {kind: {} for kind in self.evo.personal}))
        # Changes of this sign-in are the account's, deletions too.
        self.edit(self.one, "edited now"); self.store().soft_delete_note(self.two); self.pictures[0].unlink()
        self.put_list(WEATHER, [place("Bonn")]); self.sync(); self.sync()
        notes, places = self.hub.holds("A")
        self.assertEqual((notes[self.one][1], self.two in notes and not notes[self.two][2], list(places)), ("edited now", False, ["Bonn"]))

    def test_one_difference_holds_that_service_and_nothing_moves(self):
        edits = {
            "notes": (lambda: self.edit(self.one, "typed while signed out"), lambda: self.write("New", "new"),
                      lambda: self.store().set_mark("note", self.one, {"kind": "emoji", "value": "x"}),
                      lambda: self.store().rename_folder(self.store().list_folders()[0].id, "Renamed"),
                      lambda: self.hub.accounts["A"].notes.pop(self.one)),
            "contacts": (lambda: self.evo.put("CARD", "one", "changed"), lambda: self.evo.server["A", "CARD"].pop("one")),
            "calendar": (lambda: self.evo.put("VEVENT", "new", "new"), lambda: self.evo.put("VTODO", "one", "changed")),
            "weather-places": (lambda: self.put_list(WEATHER, [place("Aix", 9.0), place("Bonn")]), lambda: self.put_list(WEATHER, [place("Bonn"), place("Aix")])),
            "world-clocks": (lambda: self.put_list(CLOCKS, {"world": [{"uid": "w1", "label": "Home", "zone": "Europe/Oslo"}]}),),
            "photos": (lambda: self.photo("p3"),),
            "messages": (lambda: self.log("messages", "m9", "new"), lambda: self.log("messages", "m1", "text 1", "unread")),
            "calls": (lambda: self.log("calls", "c2", "+49 30 557"),),
        }
        for service, changes in edits.items():
            for number, change in enumerate(changes):
                with self.subTest(service=service, number=number):
                    self.setUp(); self.fill(); self.release_leaves()
                    try:
                        change()
                    except Exception as error:  # noqa: BLE001
                        self.fail(f"{service} {number}: {error!r}")
                    a = self.everything("A"); store = self.evo.personal["CARD"].copy()
                    self.join("A"); self.sent.clear(); self.sync(); self.sync()
                    self.assertEqual(self.waiting(), {service})
                    self.assertEqual(library.held_row(service, self.env)["held_reason"], library.OWNER_UNKNOWN)
                    self.assertEqual((self.sent, self.everything("A")), ([], a))
                    if service == "contacts":
                        self.assertEqual(self.evo.personal["CARD"], store)
                    self.doCleanups()

    def test_not_reachable_is_undecided_and_asked_again(self):
        self.fill(); self.release_leaves(); a = self.everything("A")
        self.join("A"); real = base.TwoAccounts.get_json
        def down(hub, url, *, token="", timeout=None):
            if url.endswith("/sync/account"):
                return real(hub, url, token=token, timeout=timeout)
            raise sync.ConnectError("down")
        with mock.patch.object(base.TwoAccounts, "get_json", down), mock.patch.object(recognise, "server_texts", side_effect=OSError("down")):
            self.sync()
        data = library._load(self.env)
        self.assertEqual(self.waiting(), set(self.ON))
        self.assertEqual({data["libraries"][name]["account"] for name in self.ON} | {*data["held"].values()} - {library.OWNER_UNKNOWN}, {"", library.ACCOUNT_UNKNOWN})
        self.assertFalse(any("different" in entry for entry in data["libraries"].values()))
        self.assertNotIn(library.OWNER_UNKNOWN, {data["held"][name] for name in self.ON})
        self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.everything("A")), (set(), a))

    def test_cut_off_at_every_write(self):
        self.fill(); self.release_leaves(); a = self.everything("A"); self.join("A")
        class Died(BaseException):
            pass
        for where in ("prairie_apps.connect_library._write", "prairie_apps.connect_sync._save_state"):
            real = {"_write": library._write, "_save_state": sync._save_state}[where.rsplit(".", 1)[1]]
            for after in (False, True):
                for stop in range(4):
                    left = [stop]
                    def cut(*args, **kw):
                        left[0] -= 1
                        if left[0] < 0:
                            if after:
                                real(*args, **kw)
                            raise Died()
                        return real(*args, **kw)
                    with mock.patch(where, cut), contextlib.suppress(Died):
                        self.sync()
                    self.assertEqual(self.everything("A"), a)
        self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.everything("A")), (set(), a))

    def test_what_is_kept_back_of_another_service_stays_so(self):
        """An event that another account's person made here is kept back. Contacts, found to be the account's at the next
        sign-in, start a record of their own: the event's still counts."""
        self.fill(); self.switch("B"); self.sync(); self.evo.personal["VEVENT"]["b"] = ("made under B", "20261213120000")
        self.switch("A"); self.sync(); self.sync(); a = self.everything("A")
        self.assertIn("b", self.evo.personal["VEVENT"]); self.leave()
        data = library._load(self.env); data["libraries"]["contacts"] = {"account": ""}; library._save(data, self.env)
        self.evo.sources = {uid: items for uid, items in self.evo.sources.items() if uid not in self.of("CARD")}
        self.evo.personal["CARD"] = {"one": self.evo.server["A", "CARD"]["one"]}
        self.join("A"); self.sync(); self.sync(); self.sync()
        self.assertEqual((self.waiting() - {"messages", "calls", "photos"}, self.everything("A")[1]), (set(), a[1]))
        self.assertIn("b", self.evo.personal["VEVENT"])

    def test_an_unsent_deletion_is_discarded(self):
        """Deleted here before the update without being sent: the account's comes back, nothing is deleted there."""
        self.fill(); self.release_leaves(); self.store().soft_delete_note(self.one)
        for kind in ("VEVENT", "VTODO"):
            self.evo.personal[kind].pop("two")
        self.put_list(WEATHER, [place("Bonn")]); self.pictures[1].unlink()
        a = self.everything("A")
        self.join("A"); self.sent.clear()
        with mock.patch.object(base.Account, "download", create=True, side_effect=sync.ConnectError("no blobs here")):
            self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.sent, self.everything("A")), (set(), [], a))
        self.assertEqual(self.bodies(), ["one of A", "two of A"])

    def test_an_unsent_deletion_of_a_folder_is_discarded(self):
        self.fill()
        self.store().trash_folder(self.store().create_folder("Gone").id)     # numbers the pages anew
        folder = self.store().create_folder("Empty").id
        self.sync(); self.sync(); self.release_leaves()
        self.store().trash_folder(folder)
        self.join("A"); self.sent.clear(); self.sync(); self.sync()
        self.assertEqual((self.waiting(), [item for item in self.sent if item[-1] == "delete"]), (set(), []))
        self.assertIn(folder, {item.id for item in self.store().list_folders()})

    def test_old_sync_state_is_never_applied(self):
        """Bases and marks of a sign-in nobody knows, saying that pages and cities were deleted here."""
        self.fill(); self.hub.accounts["A"].notes["gone"] = {**self.hub.accounts["A"].notes[self.one], "id": "gone"}
        self.hub.accounts["A"].places["Gone"] = {k: v for k, v in place("Gone").items() if k != "uid"}
        self.release_leaves(); a = self.everything("A"); old = f"{base.HUB}|99999999-0000-4000-8000-000000000000"
        sync._save_state({f"{old}|notes-delta": {"store": str(sync.notes_store_path(self.env)), "bootstrapped": True, "withheld": {self.two: "x"},
                                                 "notes": {"gone": {"etag": self.hub.accounts["A"].notes["gone"]["etag"], "sent": "x"}}},
                          f"{old}|collection|weather-places": {"revision": 1, "items": [["Gone", a[0][1]["Gone"]]]},
                          f"{old}|dav-withheld": {"contacts": {"one": ["x", False]}}}, self.env)
        self.join("A"); self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.everything("A")), (set(), a))
        self.assertFalse([key for key, record in sync._load_state(self.env).items() if key.startswith(old) and record])

    def test_the_city_clock_added_by_itself_does_not_count(self):
        self.fill(); self.release_leaves()
        self.put_list(CLOCKS, {"world": [{"uid": "fresh", "label": "Berlin", "zone": "Europe/Berlin"}], "world_setup_done": True})
        a = self.everything("A"); self.join("A"); self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.everything("A")), (set(), a))
        self.assertEqual([row["uid"] for row in json.loads(CLOCKS.path(self.env).read_text())["world"]], ["w1"])

    def photos_gone(self, gone):
        self.setUp(); self.fill(); self.release_leaves()
        for path in self.pictures:
            path.unlink()
        if gone:
            library_directory(self.env).rmdir()

    def test_an_empty_or_missing_photo_folder_of_this_home_takes_the_accounts_photos(self):
        for gone in (False, True):
            self.photos_gone(gone)
            a = self.everything("A"); self.join("A"); self.sent.clear()
            with mock.patch.object(base.Account, "download", create=True, side_effect=sync.ConnectError("no blobs here")):
                self.sync(); self.sync()
            self.assertEqual((self.waiting(), self.sent, self.everything("A")), (set(), [], a))
            self.assertTrue(library_directory(self.env).is_dir())
            # The folder is another one now: a drive that no list names was mounted after all.
            folder = library_directory(self.env); folder.rename(folder.with_name("was")); self.photo("of the drive")
            self.sync(); self.sync()
            self.assertEqual((self.waiting(), self.sent, self.everything("A")), ({"photos"}, [], a))
            self.doCleanups()

    def test_an_empty_photo_folder_that_may_be_a_drives_decides_nothing(self):
        from prairie_apps import connect_empty
        folder = lambda: library_directory(self.env)
        def listed(point, text="UUID=1 {} ext4 noauto 0 0"):
            def add():
                table = Path(self.env["HOME"]) / "fstab"; table.write_text("# x\n" + text.format(str(point()).replace(" ", "\\040")) + "\n")
                patch = mock.patch.object(connect_empty, "MOUNTS", (str(table.resolve()),)); patch.start(); self.addCleanup(patch.stop)
            return add
        def user_unit():
            unit = Path(self.env["XDG_CONFIG_HOME"]) / "systemd/user/pictures.mount"; unit.parent.mkdir(parents=True)
            unit.write_text("[Mount]\nWhat=nas:/p\nWhere=%h/Pictures\n")
        def link():
            folder().rmdir(); (Path(self.env["HOME"]).parent / "drive").mkdir(); folder().symlink_to(Path(self.env["HOME"]).parent / "drive")
        def gone_link():
            folder().rmdir(); folder().symlink_to("/run/media/nobody/drive")
        def other_filesystem():
            real, there = os.stat, os.path.realpath(folder())
            def stat(path, *args, **kw):
                found = real(path, *args, **kw)
                return os.stat_result((*found[:2], found[2] + 1, *found[3:10])) if str(path) == there else found
            patch = mock.patch.object(connect_empty.os, "stat", stat); patch.start(); self.addCleanup(patch.stop)
        def unreadable():       # for root too
            real, there = os.scandir, str(folder())
            def scandir(path="."):
                if str(path) == there:
                    raise PermissionError(there)
                return real(path)
            patch = mock.patch.object(os, "scandir", scandir); patch.start(); self.addCleanup(patch.stop)
        def remembered():
            sync._save_state({f"{base.HUB}|99999999-0000-4000-8000-000000000000|photos": {"cache": {"a.jpg": [1, 2, "x"]}, "library": [1, 2]}}, self.env)
        for prepare in (listed(folder), listed(lambda: folder() / "My drive"), listed(lambda: folder(), "x {} autofs"), user_unit, link, gone_link,
                        other_filesystem, remembered, unreadable):
            with self.subTest(prepare):
                self.photos_gone(False); prepare(); a = self.everything("A"); self.join("A"); self.sent.clear(); self.sync(); self.sync()
                self.assertEqual((self.waiting(), self.sent, self.everything("A")), ({"photos"}, [], a))
                self.assertEqual(library.held_row("photos", self.env).get("local_count"), None)
                self.doCleanups()

    def test_photos_that_were_here_at_the_sign_in(self):
        """Noted as the account signed in, gone at its first pass: their drive may be away."""
        self.fill(); self.release_leaves(); a = self.everything("A"); self.join("A"); self.sent.clear()
        for path in self.pictures:
            path.unlink()
        self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.sent, self.everything("A")), ({"photos"}, [], a))

    def test_nothing_was_ever_opened_here(self):
        """No store of any service: the account's items arrive, and nothing is sent."""
        self.fill(); self.release_leaves(); a = self.everything("A")
        import shutil
        for path in (Path(self.env["XDG_DATA_HOME"]) / "prairie", sync.notes_store_path(self.env).parent, library_directory(self.env)):
            shutil.rmtree(path, ignore_errors=True)
        self.evo.sources.clear()
        for kind in self.evo.personal:
            self.evo.personal[kind].clear()
        self.join("A"); self.sent.clear()
        with mock.patch.object(base.Account, "download", create=True, side_effect=sync.ConnectError("no blobs here")):
            self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.sent, self.everything("A")), (set(), [], a))
        self.assertEqual(self.bodies(), ["one of A", "two of A"])
        self.assertEqual([len(json.loads(WEATHER.path(self.env).read_text())), len(json.loads(CLOCKS.path(self.env).read_text())["world"])], [2, 1])
        self.assertEqual({name for name, entry in library._load(self.env)["libraries"].items() if not entry["account"]}, set(), "music and books too")

    def test_an_old_copy_of_this_accounts_address_book(self):
        """The released version leaves the address book at a sign-out. A card deleted in the account since is still in it."""
        from prairie_apps import connect_empty
        for unsent, held in ((False, set()), (True, {"contacts"})):
            self.setUp(); self.fill(); self.release_leaves()
            self.evo.server["A", "CARD"].pop("two"); a = self.everything("A")
            uid = self.of("CARD")[0]; path = Path(self.env["HOME"]) / ".cache/evolution/addressbook" / uid / "cache.db"
            path.parent.mkdir(parents=True)
            with contextlib.closing(sqlite3.connect(path)) as database, database:
                database.execute("CREATE TABLE ECacheObjects(ECacheUID TEXT PRIMARY KEY, ECacheREV, ECacheOBJ, ECacheState INTEGER)")
                database.executemany("INSERT INTO ECacheObjects VALUES(?,'','',?)", [("one", 0), ("two", 2 * unsent)])
            self.assertEqual(connect_empty.unsent(uid, self.env), unsent)
            self.join("A"); self.sync(); self.sync()
            self.assertEqual((self.waiting(), self.everything("A")), (held, a))
            self.doCleanups()
        self.setUp(); self.fill(); self.release_leaves(); self.evo.server["A", "CARD"].pop("two"); self.same_in_b()
        with mock.patch.object(connect_empty, "unsent", return_value=False):
            self.join("B"); self.sync(); self.sync()
        self.assertEqual(self.waiting(), {"contacts"}, "another account's book")


class Counted(Case):
    ON = ("messages", "calls", "tide-sources")

    def test_only_what_is_here_is_counted(self):
        from prairie_apps import connect_tide
        path = Path(self.env["HOME"]) / "tide.db"
        count = lambda name: library._local_count(name, self.env)
        with mock.patch.object(connect_tide, "library", lambda _e: (path, "")):
            self.assertEqual([count(name) for name in self.ON], [0, 0, 0])
            self.log("messages", "m1", "one"); self.log("calls", "c1", "+49 30 555"); self.log("calls", "c2", "+49 30 556")
            with contextlib.closing(sqlite3.connect(path)) as database, database:
                database.executescript("CREATE TABLE sources(local); CREATE TABLE tracks(favorite); CREATE TABLE playlists(id); INSERT INTO sources VALUES(1);")
                self.assertEqual([count(name) for name in self.ON], [1, 2, 0])
                database.execute("INSERT INTO playlists VALUES(1)"); database.commit()
                self.assertIsNone(count("tide-sources"))
                database.execute("INSERT INTO sources VALUES(0)"); database.commit()
                self.assertEqual(count("tide-sources"), 1)


class Mixed(Case):
    """The released version let A's library into B before the update. A's server is A's at every step."""

    def update_as(self, name):
        self.fill(); self.same_in_b(); self.release_leaves()
        self.join(name); self.sync(); self.sync()

    def test_b_first_then_a(self):
        self.update_as("B"); a, b = self.everything("A"), self.everything("B")
        self.assertEqual((self.waiting(), a), (set(), b), "B has identical copies: its library now")
        self.edit(self.one, "edited by B"); self.store().soft_delete_note(self.two); self.pictures[0].unlink()
        self.put_list(WEATHER, [place("Aix", 5.0)])
        for uid, items in self.evo.sources.items():
            items["one"] = ("edited by B", "20261213100000"); items.pop("two", None)
        self.sync(); self.sync()
        now = self.everything("B")
        self.assertEqual((now[0][0][self.one][1], now[0][1]["Aix"]["latitude"], len(now[2]["photos"])), ("edited by B", 5.0, 1))
        self.assertEqual({kind: list(items) for kind, items in now[1].items()}, dict.fromkeys(now[1], ["one"]))
        self.assertEqual(self.everything("A"), a)
        self.switch("A"); here = self.bodies(); self.sync(); self.sync()
        self.assertEqual({library.held_row(name, self.env)["held_reason"] for name in self.ON}, {library.OTHER})
        self.assertEqual((self.everything("A"), self.everything("B"), self.bodies()), (a, now, here))

    def test_the_same_id_with_other_contents_in_b(self):
        self.fill(); self.same_in_b()
        self.hub.accounts["B"].notes[self.one]["body"] = "B's own words"; self.hub.accounts["B"].notes[self.one]["etag"] = "0" * 64
        self.evo.server["B", "CARD"]["one"] = ("B's own", "20261213100000")
        self.release_leaves(); a, b = self.everything("A"), self.everything("B")
        self.join("B"); self.sync(); self.sync()
        self.assertEqual((self.waiting(), self.everything("A"), self.everything("B")), ({"notes", "contacts"}, a, b))
        self.switch("A"); self.sync(); self.sync()
        self.assertEqual((library.held_row("notes", self.env)["held"], library.held_row("contacts", self.env)["held"]), ("", ""), "still A's")
        self.assertEqual((self.everything("A"), self.everything("B")), (a, b))

    def test_a_second_device_not_updated(self):
        """It goes on in A as before; what it sends arrives here only while the library is A's."""
        self.update_as("B"); b = self.everything("B")
        self.hub.accounts["A"].notes[self.two].update(body="from the other device", etag="1" * 64, modified_at="2027-01-01T00:00:00+00:00")
        a = self.everything("A"); self.sync(); self.switch("A"); self.sync(); self.sync()
        self.assertEqual((self.everything("A"), self.everything("B")), (a, b))
        self.assertNotIn("from the other device", self.bodies())


if __name__ == "__main__":
    unittest.main()
