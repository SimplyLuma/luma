# SPDX-License-Identifier: Apache-2.0
"""A library with one account, and back on its account after another: contacts, calendar, tasks, photos,
messages, music and live pages (connect_library.py). Made-up data."""
import hashlib
import json
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace as NS
import unittest
from unittest import mock

import connect_library_unit as base
from connect_library_unit import HUB, LibraryCase, contextlib_stack, library, services, sync
import prairie_apps.calendar_backend  # noqa: F401
import prairie_apps.collaboration_transport as broker


class UsualCase(LibraryCase):
    """One person, one account."""

    def test_flatpak_notes_signed_in_and_syncing_shows_no_sentence(self):
        self.join("A"); self.write("One", "one"); self.sync()
        self.assertEqual(self.held(), "")
        real, sandbox = sync.load_identity(self.env), Path(self.env["HOME"]) / ".var/app/org.projectluma.Notes/data"
        seen = {"HOME": self.env["HOME"], "XDG_DATA_HOME": str(sandbox), "FLATPAK_ID": "org.projectluma.Notes"}
        with mock.patch.object(broker, "identity", return_value=real):
            self.assertEqual(library.why_held("notes", seen), "")

    def test_flatpak_notes_never_signed_in_shows_no_sentence(self):
        seen = {"HOME": self.env["HOME"], "XDG_DATA_HOME": self.env["HOME"] + "/.var/d", "FLATPAK_ID": "org.projectluma.Notes"}
        with mock.patch.object(broker, "call", return_value={"error": {"status": 0, "detail": "Sign in to Luma Connect to collaborate."}}), \
                mock.patch.object(broker, "_subscribe_invalidations"):
            self.assertEqual(library.why_held("notes", seen), "")

    def turn_on(self, service):
        directory = sync.connect_data_directory(self.env)
        services.save_enabled(directory, {**services.enabled_services(directory), service: True}, self.env)

    def old_lock(self):
        lock = sync.connect_data_directory(self.env) / ".sync.lock"
        lock.touch(); os.utime(lock, (time.time() - 9999,) * 2)

    def test_service_first_turned_on_after_signing_in_again(self):
        for service in ("messages", "calls", "photos"):
            with self.subTest(service):
                self.setUp()
                self.join("A"); self.write("One", "one"); self.sync(); self.old_lock()
                self.switch("A"); self.sync()
                self.turn_on(service); self.sync(fails=True)
                self.assertEqual(self.held("notes"), "")
                self.assertEqual(self.held(service), "")

    def test_same_hub_written_differently(self):
        self.join("A"); self.write("One", "one"); self.sync()
        for address in (HUB + "/", "https://Hub.Example", "https://hub.example:443", "https://connect.example"):
            with self.subTest(address):
                self.leave()
                self.join("A")
                path = sync.device_file(self.env)
                path.write_text(json.dumps({**json.loads(path.read_text()), "hub": address}))
                with mock.patch.object(base.TwoAccounts, "_of", lambda hub, url, token: (hub.calls.append(url), hub.accounts[hub.tokens[token]])[1]):
                    self.sync(fails=True)
                self.assertEqual(self.held(), "")

    def test_first_sign_in_ever_while_the_clock_was_ahead(self):
        self.write("One", "one")
        self.join("A", at=time.time() + 3600)       # clock set right by the network before the first pass
        self.sync(); self.sync()
        self.assertEqual(self.held(), "")


    def test_another_account_at_the_new_address_is_not_the_first_one(self):
        self.join("A"); self.write("One", "one"); self.sync()
        self.leave(); self.join("B")
        path = sync.device_file(self.env)
        path.write_text(json.dumps({**json.loads(path.read_text()), "hub": "https://connect.example"}))
        with mock.patch.object(base.TwoAccounts, "_of", lambda hub, url, token: (hub.calls.append(url), hub.accounts[hub.tokens[token]])[1]):
            self.sync(fails=True)
        self.assertIn("another Luma account", self.held())
        self.assertEqual(self.hub.holds("B"), ({}, {}))

    def test_the_device_is_called_what_it_is(self):
        from prairie_apps.connect_device import device_word
        root = Path(self.env["HOME"]) / "root"
        (root / "etc").mkdir(parents=True); (root / "sys/class/dmi/id").mkdir(parents=True)
        for declared, chassis, word in (("tablet", "", "tablet"), ("phone", "", "phone"), ("tv", "", "TV"), ("", "30\n", "tablet"), ("", "10\n", "computer")):
            (root / "etc/luma-device-class").write_text(declared); (root / "sys/class/dmi/id/chassis_type").write_text(chassis)
            self.assertEqual(device_word({}, root=root), word)
        self.assertEqual(library.sentence("calendar", library.OTHER, {"LUMA_DEVICE_CLASS": "tv"}),
                         "This calendar belongs to another Luma account, so it stays on this TV and doesn’t sync. Sign in to that account again to sync it.")
        self.assertEqual(library.sentence("calls", library.OWNER_UNKNOWN), "Luma can’t tell which account this call history belongs to, so it’s paused.")


class OlderVersion(LibraryCase):
    def test_back_to_the_older_version_and_forward_again(self):
        """The older version's sign-out deletes the sync state and knows nothing of libraries.json."""
        self.a_with_two()
        def old(account):
            sync.state_file(self.env).unlink(); sync.device_file(self.env).unlink()
            with mock.patch.object(library, "record_sign_in"):
                self.join(account)
        old("A"); self.edit(self.one, "edited by A"); self.sync()
        self.assertEqual((self.held(), self.hub.accounts["A"].notes[self.one]["body"]), ("", "edited by A"))
        a = self.hub.holds("A")
        old("B"); self.sync()
        self.assertIn("another Luma account", self.held())
        self.edit(self.one, "changed under B"); old("A"); self.sync()
        self.assertEqual((self.hub.holds("A"), self.hub.holds("B")), (a, ({}, {})))


class LivePages(LibraryCase):
    def test_a_page_open_in_live_editing_during_the_switch(self):
        """Its document holds what was typed under B: back on A it is dropped, not merged into A's."""
        self.a_with_two()
        a = self.hub.holds("A")
        store = self.store()
        store.put_page_state(self.one, b"document", b"sv", {}); store.put_page_state(self.two, b"document", b"sv", {})
        self.switch("B"); self.sync(); self.edit(self.one, "typed under B")
        store.put_page_state(self.one, b"document of B", b"sv", {})
        self.switch("A"); self.sync()
        self.assertEqual(self.hub.holds("A"), a)
        self.assertIsNone(self.store().page_state(self.one))
        self.assertIsNotNone(self.store().page_state(self.two), "not touched, so still A's")

    def test_notes_opens_no_live_page_while_held(self):
        try:
            from prairie_apps.notes_live import LiveNotes
        except ImportError as error:
            self.skipTest(str(error))
        live = LiveNotes.__new__(LiveNotes); live.page = None
        with mock.patch.object(library, "why_held", return_value="held"), mock.patch("prairie_apps.notes_live.LivePage") as page:
            live.open(NS(id="x"))
            page.assert_not_called()

    def test_an_older_host_holds_nothing_back(self):
        seen = {"HOME": self.env["HOME"], "FLATPAK_ID": "org.projectluma.Notes"}
        for answer, said in ((sync.ConnectError("no such method"), ""), ({"held": "These notes …"}, "These notes …"), ({"held": 1}, "")):
            how = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
            with mock.patch.object(broker, "call", **how):
                self.assertEqual(library.why_held("notes", seen), said)

    def test_a_window_never_waits_for_the_host(self):
        import sys, threading
        from prairie_apps.connect_library import ask_held
        loop, main, asked, heard = [], threading.current_thread(), [], []
        go, done = threading.Event(), threading.Semaphore(0)
        def call(*_a, **_k):
            asked.append(threading.current_thread() is main); go.wait(5); return {"held": f"notice {len(asked)}"}
        idle = NS(GLib=NS(idle_add=lambda *task: (loop.append(task), done.release())))
        def turn():
            self.assertTrue(done.acquire(timeout=5)); function, *values = loop.pop(0); function(*values)
        with mock.patch.dict(os.environ, {"FLATPAK_ID": "org.projectluma.Notes"}), mock.patch.object(broker, "call", call), \
                mock.patch.object(broker, "_subscribe_invalidations"), mock.patch.object(broker, "_notice", broker._Notice()), \
                mock.patch.dict(sys.modules, {"gi": NS(repository=idle), "gi.repository": idle}):
            ask_held("notes", heard.append); ask_held("notes", heard.append)
            self.assertEqual(heard, [], "not known yet, and nobody waited")
            broker._invalidated()       # another account signed in before the answer came
            go.set(); turn(); self.assertEqual(heard, []); turn()
            self.assertEqual((heard, asked), (["notice 2"], [False, False]))
            ask_held("notes", heard.append)
            self.assertEqual((heard, len(asked)), (["notice 2"] * 2, 2), "known for a while")

    def test_a_page_opens_live_only_once_the_host_has_answered(self):
        try:
            from prairie_apps.notes_live import LiveNotes
        except ImportError as error:
            self.skipTest(str(error))
        answers = []
        live = LiveNotes.__new__(LiveNotes); live.page = None
        live.window = NS(current=NS(id="x"), _flush_save=mock.Mock())
        with mock.patch.object(library, "ask_held", lambda _s, answer, item="": answers.append(answer)), \
                mock.patch("prairie_apps.notes_live.LivePage") as page:
            live.open(NS(id="x")); page.assert_not_called()
            answers[-1](""); page.assert_called_once(); live.window._flush_save.assert_called_once()
            live.open(NS(id="x")); answers[-1]("held"); page.assert_called_once()
            live.open(NS(id="x")); live.close_page(); answers[-1](""); page.assert_called_once()
            live.open(NS(id="x")); live.window.current = NS(id="y"); answers[-1](""); page.assert_called_once()


class WrongClock(LibraryCase):
    def test_second_account_signed_in_while_the_clock_was_ahead(self):
        self.a_with_two()
        a = self.hub.holds("A")
        self.leave()
        ahead, real = time.time() + 5 * 3600, time.time
        with mock.patch("time.time", lambda: real() + 5 * 3600):
            self.join("B", at=ahead); self.sync()
        self.edit(self.one, "changed under B"); self.store().soft_delete_note(self.two)    # clock right again
        self.switch("A"); self.sync(); self.sync()
        self.assertEqual(self.hub.holds("A"), a)


def parse(text):
    return {re.search("UID:(.*)", part)[1].strip(): (re.search("SUMMARY:(.*)", part)[1].strip(), re.search("LAST-MODIFIED:(.*)", part)[1].strip())
            for part in re.findall(r"BEGIN:V(?:EVENT|TODO).*?END:V", text.replace("\r", ""), re.S)}


class Evolution:
    """Personal and the Luma sources of one device, and both accounts' calendar and contacts on the server."""

    def __init__(self, hub):
        self.hub, self.sources, self.drop = hub, {}, True
        self.default, self.owners, self.unsent = dict.fromkeys(("VEVENT", "VTODO", "CARD")), {}, {}
        self.personal = {"VEVENT": {}, "VTODO": {}, "CARD": {}}
        self.server = {(a, k): {} for a in "AB" for k in self.personal}

    def put(self, kind, uid, text, minute=0):
        self.personal[kind][uid] = (text, f"202612130{900 + minute}00")

    def where(self, uid, kind):
        return self.personal[kind] if uid.startswith("system") else self.sources[uid]

    def export(self, uid, tasks=False):
        kind = "VTODO" if tasks else "VEVENT"
        return "BEGIN:VCALENDAR\r\n" + "".join(f"BEGIN:{kind}\r\nUID:{u}\r\nSUMMARY:{t}\r\nLAST-MODIFIED:{s}\r\nEND:{kind}\r\n"
                                               for u, (t, s) in self.where(uid, kind).items()) + "END:VCALENDAR\r\n"

    def take(self, uid, text, tasks=False):
        items = parse(text); self.where(uid, "VTODO" if tasks else "VEVENT").update(items); return len(items)

    def create(self, _name, *, url, uid, tasks=False, **_kw):
        self.sources[uid] = self.server[url.split("|")[0], "VTODO" if tasks else "VEVENT"]

    def store(self, kind, _present=None):
        """connect_sources.store"""
        name = {"contacts": "CARD", "calendar": "VEVENT", "tasks": "VTODO"}[kind]
        home = {"CARD": "system-address-book", "VEVENT": "system-calendar", "VTODO": "system-task-list"}[name]
        if not self.drop:
            raise RuntimeError("away")
        of = lambda uid: "CARD" if uid.startswith("luma-connect-contacts-") else "VTODO" if uid.endswith("-tasks") else "VEVENT"
        uids = [home, *(uid for uid in self.sources if of(uid) == name)]
        show = (lambda u, t, s: json.dumps([t, s])) if name == "CARD" else (
            lambda u, t, s: f"BEGIN:{name}\r\nUID:{u}\r\nSUMMARY:{t}\r\nLAST-MODIFIED:{s}\r\nEND:{name}\r\n")
        def add(uid, texts):
            for item, text in texts.items():
                said = lambda field: re.search(rf"{field}:(.*)", text)[1].strip()
                self.where(uid, name)[item] = tuple(json.loads(text)) if name == "CARD" else (said("SUMMARY"), said("LAST-MODIFIED"))
        owner = lambda uid: (base.HUB, "u1" if self.owners.get(uid, next((a for (a, _k), items in self.server.items()
                                                                         if items is self.sources[uid]), "")) == "A" else "u2")
        default = self.default[name]
        return NS(uids=uids, default=default if default in uids else home, personal=home, owner=owner, add=add,
                  choose=lambda uid: self.default.__setitem__(name, uid), whole=lambda uid: "a copy",
                  read=lambda uid: {u: show(u, t, s) for u, (t, s) in self.where(uid, name).items()}, remove=self.sources.pop)

    def texts(self, component, url, *_a):
        """connect_recognise.server_texts"""
        if self.hub.offline:
            raise OSError("offline")
        kind = {"CARD": "contacts", "VEVENT": "calendar", "VTODO": "tasks"}[component]
        self.sources["luma-connect-server"] = items = self.server[url.split("|")[0], component]
        try:
            return self.store(kind).read("luma-connect-server") if items else {}
        finally:
            del self.sources["luma-connect-server"]

    def leave_behind(self, kind, uid, account, items, unsent=()):
        """A source of an earlier sign-in that nothing syncs any more: {id: text}, and the ids that never went out."""
        self.sources[uid] = {item: (text, "20261213070000") for item, text in items.items()}
        self.owners[uid], self.unsent[uid], self.default[kind] = account, set(unsent), uid

    def versions(self, url, *_a, component="VEVENT", **_kw):
        return {u: s for u, (_t, s) in self.server[url.split("|")[0], component].items()}

    def client(self, _registry, uid, _book):
        uid = getattr(uid, "uid", uid)
        cards = self.where(uid, "CARD")
        def add(new, *_a):
            cards.update({c.uid: c.value for c in new}); return True, []
        return NS(add_contacts_sync=add, modify_contacts_sync=add, refresh_sync=lambda *_a: None, cards=cards,
                  remove_contacts_sync=lambda uids, *_a: [cards.pop(u) for u in uids])

    def modules(self):
        if not self.drop:
            raise RuntimeError("away")
        source = lambda uid: NS(uid=uid, remove_sync=lambda _c: self.sources.pop(uid))
        registry = NS(ref_source=lambda uid: source(uid) if uid.startswith("system") or uid in self.sources else None,
                      ref_default_address_book=lambda: None, set_default_address_book=lambda _s: None)
        card = lambda text, uid: NS(uid=uid, value=tuple(json.loads(text)))
        return (NS(SourceRegistry=NS(new_sync=lambda _c: registry)), None,
                NS(Contact=NS(new_from_vcard_with_uid=card), BookOperationFlags=NS(NONE=0)), None)

    def patches(self):
        login = lambda *, token, **_k: {"username": self.hub.tokens[token], "password": "x", "home": self.hub.tokens[token] + "|"}
        c, t, k, b = ("prairie_apps." + m for m in ("connect_calendar.", "connect_tasks.", "connect_contacts.", "calendar_backend."))
        def calendars():
            if not self.drop:
                from prairie_apps.calendar_backend import CalendarUnavailable
                raise CalendarUnavailable("away")
            return [NS(uid=u, is_default=False) for u in ("system-calendar", *self.sources)]
        lists = lambda: (calendars() and [LOCAL_TASK_LIST, *self.sources], None)
        from prairie_apps.connect_sources import unsent
        from prairie_apps.connect_tasks import LOCAL_TASK_LIST
        fakes = {
            b + "list_sources": calendars, b + "create_calendar": self.create, b + "export_ics": self.export, b + "import_ics": self.take,
            b + "set_default_calendar": lambda _u: None, b + "set_default_task_list": lambda _u: None,
            b + "delete_event": lambda _c, u: self.personal["VEVENT"].pop(u), b + "delete_task": lambda _c, u: self.personal["VTODO"].pop(u),
            b + "remove_calendar": lambda u, **_k: self.sources.pop(u), b + "task_lists": lists,
            "prairie_apps.connect_sources.store": self.store, "prairie_apps.connect_recognise.server_texts": self.texts,
            "prairie_apps.connect_sources.unsent": lambda kind, uid, env: self.unsent[uid] if uid in self.unsent else unsent(kind, uid, env),
            "prairie_apps.connect_dav.credential": login, "prairie_apps.connect_dav.stored_password": lambda *_a: "x",
            c + "ensure_collection": lambda home, *_a, **_k: home, c + "server_event_versions": self.versions, t + "server_event_versions": self.versions,
            k + "credential": login, k + "ensure_collection": lambda url, *_a: url, k + "_modules": self.modules, k + "_client": self.client,
            k + "add_address_book": lambda *_a, uid, url, **_k: self.sources.__setitem__(uid, self.server[url.split("|")[0], "CARD"]),
            k + "_all_cards": lambda client: [NS(get_property=lambda _n, u=u: u, to_string=lambda v=v: json.dumps(v)) for u, v in client.cards.items()],
            k + "_rev": lambda text: json.loads(text)[1], k + "server_cards": lambda url, *_a: {u: s for u, (_t, s) in self.server[url.split("|")[0], "CARD"].items()},
            "prairie_apps.connect_sync.contacts_snapshot": mock.Mock(side_effect=sync.ConnectError("no snapshot here")),
        }
        return [mock.patch.dict(os.environ, {"PRAIRIE_EDS_MODE": "on"}), *(mock.patch(name, value) for name, value in fakes.items())]

    def all(self, account):
        return {kind: dict(self.server[account, kind]) for kind in self.personal}


class DavReturn(LibraryCase):
    ON = ("contacts", "calendar")

    def setUp(self):
        super().setUp()
        self.evo = Evolution(self.hub)
        stack = contextlib_stack(self.evo.patches()); stack.__enter__(); self.addCleanup(stack.close)

    def leave(self, env=None):
        with mock.patch.object(services, "stop_units"):
            import io
            real = base.TwoAccounts.post_json
            with mock.patch.object(base.TwoAccounts, "post_json", lambda hub, url, payload, *, token="": {} if "revoke" in url else real(hub, url, payload, token=token)):
                sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())

    def there_and_back(self):
        for kind in self.evo.personal:
            self.evo.put(kind, "one", "one of A"); self.evo.put(kind, "two", "two of A")
        self.join("A"); self.sync(fails=True)
        a = self.evo.all("A")
        self.assertEqual({k: sorted(v) for k, v in a.items()}, dict.fromkeys(a, ["one", "two"]))
        self.switch("B"); self.sync(fails=True)
        for kind, items in self.evo.personal.items():
            self.evo.put(kind, "new", "made under B", 5); self.evo.put(kind, "one", "changed under B", 6); items.pop("two", None)
        self.sync(fails=True)
        self.assertEqual(self.evo.all("B"), dict.fromkeys(a, {}))
        self.switch("A"); self.sync(fails=True); self.sync(fails=True)
        return a

    def test_there_and_back(self):
        a = self.there_and_back()
        self.assertEqual((self.evo.all("A"), self.evo.all("B")), (a, dict.fromkeys(a, {})))
        self.assertEqual(self.evo.personal, dict.fromkeys(a, {"new": ("made under B", "202612130" + "90500"), "one": ("changed under B", "202612130" + "90600")}))

    def test_and_signing_in_to_the_same_account_once_more(self):
        a = self.there_and_back()
        self.switch("A"); self.sync(fails=True)
        self.assertEqual((self.evo.all("A"), self.evo.all("B")), (a, dict.fromkeys(a, {})))


    def test_replaced_without_signing_out(self):
        """enrol --force: A's sources go, as at a sign-out, and again on the next pass when they couldn't."""
        for kind in self.evo.personal:
            self.evo.put(kind, "one", "one of A")
        self.join("A"); self.sync(fails=True)
        a, mine = self.evo.all("A"), dict(self.evo.sources)
        self.assertEqual(len(mine), 3)
        self.evo.drop = False
        self.join("B"); self.sync(fails=True)
        self.assertEqual(self.evo.sources, mine)
        self.evo.drop = True
        self.sync(fails=True)
        self.assertEqual(self.evo.sources, {})
        self.assertEqual(self.evo.personal, a, "everything stays on this device")
        self.assertEqual((self.evo.all("A"), self.evo.all("B")), (a, dict.fromkeys(a, {})))
        self.assertIn("another Luma account", self.held("contacts"))


class MessagesReturn(LibraryCase):
    ON = ("messages", "calls")

    def test_there_and_back_nothing_is_sent(self):
        ran = []
        with contextlib_stack(mock.patch(f"prairie_apps.connect_messages.sync_{kind}", side_effect=lambda *a, k=kind, **kw: ran.append(k) or k)
                              for kind in ("messages", "calls")):
            self.join("A"); self.sync()
            self.assertEqual(ran, ["messages", "calls"]); ran.clear()
            self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
            self.assertEqual(ran, [])
        self.assertIn("made while another Luma account", self.held("messages"))
        self.assertEqual(library.held_row("messages", self.env)["held_reason"], "changed-meanwhile")


class MusicReturn(LibraryCase):
    ON = ("tide-sources",)

    def test_a_sign_in_changed_meanwhile_is_not_sent(self):
        from prairie_apps import connect_collections, connect_tide
        keyring, secrets, sent = {"keyring:s": "of A"}, {"A": {}, "B": {}}, []
        of = lambda token: secrets[self.hub.tokens[token]]
        database = Path(self.env["HOME"]) / "library.db"; database.touch()
        def get(hub, url, *, token="", timeout=None):
            if url.endswith("/sync/secrets"):
                return {"items": [{"ref": ref} for ref in of(token)]}
            if "/sync/secrets/" in url:
                return {"secret": of(token)[url.rsplit("/", 1)[1]]}
            return real(hub, url, token=token, timeout=timeout)
        real = base.TwoAccounts.get_json
        put = lambda url, payload, *, token="": (sent.append(self.hub.tokens[token]), of(token).__setitem__(url.rsplit("/", 1)[1], payload["secret"]))
        fakes = {"library": lambda _e: (database, ""), "_remote_capable": lambda _d: True, "tide_collection": mock.Mock(), "library_collection": mock.Mock(),
                 "_rows": lambda _d: [("s", {"name": "Fixture"}, "keyring:s")], "REFERENCE_PREFIX": "keyring:",
                 "keyring_lookup": lambda auth, _c: keyring[auth], "keyring_store": lambda auth, _l, secret, _c: keyring.__setitem__(auth, secret)}
        self.env["LUMA_TIDE_LIBRARY"] = str(database)
        with contextlib_stack([*(mock.patch.object(connect_tide, name, value) for name, value in fakes.items()),
                               mock.patch.object(connect_collections, "sync_collection", return_value="music"),
                               mock.patch.object(base.TwoAccounts, "get_json", get), mock.patch.object(base.TwoAccounts, "put_json", staticmethod(put), create=True)]):
            self.join("A"); self.sync()
            self.assertEqual((sent, list(secrets["A"].values())), (["A"], ["of A"]))
            self.switch("B"); self.sync(); keyring["keyring:s"] = "typed under B"
            self.switch("A"); self.sync(); self.sync()
        self.assertEqual((sent, list(secrets["A"].values()), secrets["B"], keyring["keyring:s"]), (["A"], ["of A"], {}, "of A"))


class FoldersReturn(LibraryCase):
    def test_folders_arranged_meanwhile_stay_out_of_the_account(self):
        from prairie_apps.notes_layout_sync import NotesLayoutSync
        items, posted = {}, []
        def request(method, path, value=None):
            if method == "POST":
                posted.append(value)
                for change in value["changes"]:
                    items.pop(change["uid"], None) if change["op"] == "delete" else items.__setitem__(change["uid"], change["data"])
            return {"revision": len(posted), "items": [{"uid": k, "data": v} for k, v in items.items()]}
        store, layout = self.store(), NotesLayoutSync(request)
        folder = store.create_folder("Of A"); layout.run(store)
        a = json.dumps(items, sort_keys=True); posted.clear()
        store.rename_folder(folder.id, "Renamed under B")
        store.create_note(title="B", folder_id=store.create_folder("Made under B").id)
        layout.run(store, account_wins=True); layout.run(store)
        self.assertEqual(sorted(f.name for f in store.list_folders()), ["Made under B", "Of A"])
        # The sidebar's order may name that folder's id; the folder itself, its name and its pages never go up.
        self.assertEqual([change["uid"] for post in posted for change in post["changes"]], ["root"])
        order = items.pop("root"); self.assertEqual(json.dumps({**items, "root": json.loads(a)["root"]}, sort_keys=True), a)
        self.assertNotIn("Made under B", json.dumps(order))


class PhotosReturn(LibraryCase):
    ON = ("photos",)

    def test_there_and_back(self):
        pictures = Path(self.env["HOME"]) / "Pictures"; pictures.mkdir()
        shas = {}
        def add(name):
            data = b"\xff\xd8\xff" + name.encode() * 99
            (pictures / name).write_bytes(data); shas[hashlib.sha256(data).hexdigest()] = data
        manifests = {"A": [], "B": []}
        real_get, real_post = base.TwoAccounts.get_json, base.TwoAccounts.post_json
        def get(hub, url, *, token="", timeout=None):
            if url.endswith("/sync/photos"):
                return {"items": [dict(i) for i in manifests[hub.tokens[token]]]}
            return real_get(hub, url, token=token, timeout=timeout)
        def post(hub, url, payload, *, token=""):
            if url.endswith("/photos/manifest"):
                manifests[hub.tokens[token]] = payload["items"]; return {"missing": []}
            return real_post(hub, url, payload, token=token)
        with mock.patch.object(base.TwoAccounts, "get_json", get), mock.patch.object(base.TwoAccounts, "post_json", post):
            add("one.jpg"); time.sleep(0.05); self.join("A"); self.sync()
            a = list(manifests["A"]); self.assertEqual(len(a), 1)
            time.sleep(1.1); self.switch("B"); self.sync(); self.assertEqual(manifests["B"], [])
            self.switch("A"); self.sync()
            self.assertEqual(self.held("photos"), "")
            time.sleep(1.1); self.switch("B"); self.sync(); add("two.jpg"); self.sync()
            self.switch("A"); self.sync()
            self.assertEqual((manifests["A"], manifests["B"]), (a, []))
            row = lambda: library.held_row("photos", self.env)
            self.assertEqual(row(), {"held": ""}, "not said while it may pass")
            self.sync()
            self.assertIn("another Luma account", self.held("photos"))
            self.assertEqual((row()["held_reason"], "local_count" in row()), ("changed-meanwhile", False))
            self.switch("B"); self.sync(); (pictures / "two.jpg").unlink(); (pictures / "one.jpg").unlink()
            self.switch("A"); self.sync()
            self.assertEqual(manifests["A"], a, "a photo deleted meanwhile stays in the account")


if __name__ == "__main__":
    unittest.main()
