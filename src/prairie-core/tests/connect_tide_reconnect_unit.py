# SPDX-License-Identifier: Apache-2.0

"""Music servers of no known account, removed in Tide and added again: the way out Luma Connect names in their row.
With Tide's own library and account code; the server, the Hub and the keyring are made up."""

from pathlib import Path
import os
import sys
import types
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
TIDE = Path(__file__).resolve().parents[2] / "luma-tide"
import connect_library_return_unit as ret
import connect_library_unit as base
from prairie_apps import connect_library as library, connect_sync as sync, connect_tide


@unittest.skipUnless((TIDE / "luma_tide").is_dir(), "Tide's source isn't here")
class Reconnect(base.LibraryCase):
    ON = ("tide-sources",)

    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(TIDE)); self.addCleanup(sys.path.remove, str(TIDE))
        from luma_tide.credentials import MemoryCredentialStore
        from luma_tide.model import LibraryStore
        from luma_tide.remote import RemoteSources
        home = Path(self.env["HOME"])
        self.env.update(LUMA_TIDE_LIBRARY=str(home / "library.db"), LUMA_TIDE_PYTHONPATH=str(TIDE))
        self.lists, self.secrets, self.log = {"tide-sources": {}, "tide-library": {}}, {}, []
        self.keyring, self.store_ = MemoryCredentialStore(), LibraryStore(home / "library.db")
        client = lambda address, user, password, **_kw: types.SimpleNamespace(
            address=address, username=user, ping=lambda: types.SimpleNamespace(display_name="Fixture", server_type="fixture"), close=lambda: None)
        self.tide = RemoteSources(self.store_, lambda: self.keyring, offline_root=home / "off", artwork_root=home / "art", client_factory=client)
        real_get, real_post = base.TwoAccounts.get_json, base.TwoAccounts.post_json
        named = lambda url: next((name for name in self.lists if url.endswith(f"/collections/{name}")), None)
        show = lambda name: {"revision": len(self.log), "items": [{"uid": u, "data": d} for u, d in self.lists[name].items()]}
        def get(hub, url, *, token="", timeout=None):
            if named(url):
                return show(named(url))
            if url.endswith("/sync/secrets"):
                return {"items": [{"ref": ref, "updated_by": "another"} for ref in self.secrets]}
            if "/sync/secrets/" in url:
                ref = url.rsplit("/", 1)[1]
                if ref not in self.secrets:
                    raise sync.HubResponseError(404, "Not Found")
                return {"secret": self.secrets[ref]}
            return real_get(hub, url, token=token, timeout=timeout)
        def post(hub, url, payload, *, token=""):
            if not named(url):
                return real_post(hub, url, payload, token=token)
            for change in payload["changes"]:
                self.log.append((change["op"], change["uid"], (change.get("data") or {}).get("uri")))
                self.lists[named(url)].pop(change["uid"], None) if change["op"] == "delete" else self.lists[named(url)].__setitem__(change["uid"], change["data"])
            return show(named(url))
        def put(_hub, url, payload, *, token=""):
            self.secrets[url.rsplit("/", 1)[1]] = payload["secret"]; self.log.append(("secret", payload["secret"], None))
        for patch in (*(mock.patch.object(base.TwoAccounts, name, f, create=True) for name, f in (("get_json", get), ("post_json", post), ("put_json", put))),
                      mock.patch.object(connect_tide, "keyring_lookup", lambda ref, _code="": self.keyring.lookup(ref)),
                      mock.patch.object(connect_tide, "keyring_store", lambda ref, label, secret, _code="": self.keyring.store(ref, label, secret)),
                      mock.patch.object(connect_tide, "keyring_clear", lambda ref, _code="": self.keyring.clear(ref))):
            patch.start(); self.addCleanup(patch.stop)

    def add(self, host, password):
        return self.tide.add_server(f"https://{host}.example", "fixture", password, allow_plaintext=False).result(10).id

    def remove(self, source):
        self.tide.remove_source(source).result(10)

    def paused(self, count=2):
        """Two servers from before, signed in since the update; the account has one of its own."""
        there = self.store_.source_id_for("subsonic", "https://there.example")
        self.lists["tide-sources"][there] = {"name": "There", "kind": "subsonic", "uri": "https://there.example", "account": "fixture", "capabilities": ["browse", "play"]}
        self.secrets[connect_tide.secret_ref(there)] = "there's password"
        ids = [self.add(f"server{n}", f"old password {n}") for n in range(count)]
        directory = sync.connect_data_directory(self.env); (directory / ".sync.lock").touch(); sync._save_state({}, self.env)
        self.join("A"); self.sync(fails=True)
        self.assertEqual(self.row()["held_reason"], library.OWNER_UNKNOWN)
        return there, ids

    def row(self):
        return next(s for s in sync.status(environment=self.env, http=self.hub)["services"] if s["id"] == "tide-sources")

    def here(self):
        return {s.uri: self.keyring.lookup(s.auth_ref) for s in self.store_.sources() if not s.local}

    def test_removed_and_added_again(self):
        there, ids = self.paused()
        self.assertIs(self.row().get("reconnect"), True)
        for source in ids:
            self.remove(source)
        self.sync(); self.sync()
        self.assertEqual((self.row()["held"], self.here()), ("", {"https://there.example": "there's password"}))
        self.assertEqual(self.log, [], "nothing of the old sign-ins is sent and nothing deleted")
        for number in range(2):
            self.assertEqual(self.add(f"server{number}", f"new password {number}"), ids[number])
        self.sync(); self.sync()
        self.assertEqual(sorted(self.lists["tide-sources"]), sorted([there, *ids]))
        self.assertEqual(sorted(self.secrets.values()), ["new password 0", "new password 1", "there's password"])
        self.assertEqual(len(self.here()), 3); self.assertFalse([entry for entry in self.log if entry[0] == "delete" or "old" in entry[1]])

    def test_one_of_two(self):
        _there, ids = self.paused()
        self.remove(ids[0]); self.sync(fails=True); self.add("server0", "new password 0"); self.sync(fails=True)
        self.assertEqual((self.row()["held_reason"], self.log), (library.OWNER_UNKNOWN, []))
        self.assertEqual(len(self.here()), 2)

    def test_no_pass_in_between(self):
        _there, ids = self.paused(1)
        self.remove(ids[0]); self.add("server0", "new password 0"); self.sync(fails=True)
        self.assertEqual((self.row()["held_reason"], self.log), (library.OWNER_UNKNOWN, []))

    def test_not_said_where_it_would_not_work(self):
        """A playlist, or a favourite among the songs on this device, stays when the servers go."""
        _there, ids = self.paused(1)
        playlist = self.store_.create_playlist("Mine")
        self.assertNotIn("reconnect", self.row())
        self.remove(ids[0]); self.sync(fails=True)
        self.assertEqual(self.row()["held_reason"], library.OWNER_UNKNOWN); self.assertNotIn("reconnect", self.row())
        self.store_.delete_playlist(playlist); self.sync(); self.assertEqual(self.row()["held"], "")


if __name__ == "__main__":
    unittest.main()
