# SPDX-License-Identifier: Apache-2.0
"""An app's folder, a keyring or the list of networks that is missing or empty for a while is not a deletion, and what comes
back isn't a change (AppData._weigh, Passwords._turned_up, Wifi, portal_secrets.publish)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import appdata_gone_histories as histories  # noqa: E402
import test_sync  # noqa: E402
from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager  # noqa: E402
from luma_connect_sync import appdata, passwords, portal_secrets, wifi  # noqa: E402

APP = "org.example.Kiln"
NOTE, OTHER = "data/note.txt", "data/other.txt"


class Two(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        patch = mock.patch.object(appdata, "dconf_paths", lambda _app: [])
        patch.start()
        self.addCleanup(patch.stop)


class FolderTests(Two):
    def setUp(self) -> None:
        super().setUp()
        self.put(self.a, NOTE, "note 1")
        self.put(self.a, OTHER, "other 1")
        self.sync(self.a, self.b, self.a)
        self.folder = self.a.target(APP).folder
        self.disk = self.folder.parent / "disk"

    def put(self, device, name: str, text: str) -> None:
        time.sleep(0.003)
        path = device.target(APP).folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def sync(self, *devices) -> None:
        for device in devices:
            self.assertEqual(device.appdata.sync_app(device.target(APP), quiet=True), "synced")

    def files(self, device) -> dict[str, str]:
        return {name: data.decode() for name, data in test_sync.tree(device.target(APP).folder).items()}

    def kept(self, device) -> list[str]:
        return sorted(p.read_text() for p in device.appdata.versions_root.rglob("*") if p.is_file())

    def both(self, files: dict[str, str]) -> None:
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual(self.files(self.a), files)
        self.assertEqual(self.files(self.b), files)

    def back(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.disk.rename(self.folder)

    def test_empty_for_one_cycle_while_the_other_device_changed_a_file(self) -> None:
        for make in (True, False):
            with self.subTest(empty=make):
                new = f"note 2 {make}"
                self.put(self.b, NOTE, new)
                self.sync(self.b)
                self.folder.rename(self.disk)
                if make:
                    self.folder.mkdir()
                self.sync(self.a)
                self.back()
                self.both({NOTE: new, OTHER: "other 1"})
                self.assertEqual(self.kept(self.a) + self.kept(self.b), [])

    def test_missing_with_nothing_new_deletes_nothing(self) -> None:
        self.folder.rename(self.disk)
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), {NOTE: "note 1", OTHER: "other 1"})
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b, self.a)
        self.back()
        self.both({NOTE: "note 2", OTHER: "other 1"})

    def test_changed_here_before_it_went_and_elsewhere_meanwhile(self) -> None:
        self.put(self.a, NOTE, "note of a")
        self.folder.rename(self.disk)
        self.sync(self.a)
        self.put(self.b, NOTE, "note of b")
        self.sync(self.b, self.a)
        self.back()
        self.both({NOTE: "note of b", OTHER: "other 1"})
        self.assertEqual(self.kept(self.a), ["note of a"])

    def test_deleted_here_before_it_went(self) -> None:
        (self.folder / OTHER).unlink()
        self.folder.rename(self.disk)
        self.sync(self.a)
        self.assertIn(OTHER, self.files(self.b))
        self.back()
        self.both({NOTE: "note 1"})

    def test_deletions_by_a_person_sync(self) -> None:
        (self.folder / OTHER).unlink()
        self.both({NOTE: "note 1"})
        (self.folder / NOTE).unlink()           # the last one: its folder is still there
        self.both({})
        self.put(self.a, "data/more/x", "x")
        self.put(self.a, "config/y", "y")
        self.both({"data/more/x": "x", "config/y": "y"})
        shutil.rmtree(self.folder / "data")
        self.both({"config/y": "y"})

    def test_a_reinstall_takes_the_accounts_files(self) -> None:
        shutil.rmtree(self.folder)
        for name in ("data", "config"):
            (self.folder / name).mkdir(parents=True)
        self.put(self.a, NOTE, "what the app writes at its first start")
        self.put(self.a, "config/new", "new")
        self.both({NOTE: "note 1", OTHER: "other 1", "config/new": "new"})
        self.assertEqual(self.kept(self.a), ["what the app writes at its first start"])

    def test_emptied_and_filled_again(self) -> None:
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        (self.folder / "data").rename(self.disk)
        self.sync(self.a)
        self.assertEqual(self.files(self.a), {NOTE: "note 2", OTHER: "other 1"})
        shutil.rmtree(self.folder / "data")
        self.disk.rename(self.folder / "data")
        self.both({NOTE: "note 2", OTHER: "other 1"})

    def test_a_copy_in_its_place(self) -> None:
        for number, copy in enumerate((shutil.copy, shutil.copy2)):
            with self.subTest(copy.__name__):
                new = f"note 2 {number}"
                self.put(self.b, NOTE, new)
                self.sync(self.b)
                shutil.copytree(self.folder, self.disk, copy_function=copy)
                (self.disk / OTHER).unlink()        # a copy that isn't complete deletes nothing
                self.back()
                self.both({NOTE: new, OTHER: "other 1"})

    def test_a_folder_that_cannot_be_read(self) -> None:
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        real = os.scandir
        for closed in (self.folder, self.folder / "data"):
            def scandir(path=".", closed=closed):
                if Path(path) == closed:
                    raise PermissionError(13, "closed")
                return real(path)
            with self.subTest(closed.name), mock.patch.object(appdata.os, "scandir", scandir):
                self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=True), "waiting")
            self.sync(self.b)
            self.assertEqual(self.files(self.b), {NOTE: "note 2", OTHER: "other 1"})
        self.both({NOTE: "note 2", OTHER: "other 1"})

    def test_a_folder_that_goes_while_it_is_read(self) -> None:
        self.put(self.a, "data/third", "3")
        real = appdata.Uploads.send

        def send(uploads):
            shutil.rmtree(self.folder / "data")
            return real(uploads)
        with mock.patch.object(appdata.Uploads, "send", send), self.assertRaises(appdata.SnapshotAborted):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)
        self.sync(self.b)
        self.assertEqual(self.files(self.b), {NOTE: "note 1", OTHER: "other 1"})

    def test_the_link_to_a_disk_that_is_away(self) -> None:
        apps = self.folder.parent
        apps.rename(apps.parent / "real")
        apps.symlink_to(apps.parent / "real")
        self.sync(self.a)
        (apps.parent / "real").rename(apps.parent / "away")
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=True), "waiting")
        (apps.parent / "away").rename(apps.parent / "real")
        self.both({NOTE: "note 1", OTHER: "other 1"})

    def test_from_an_older_version(self) -> None:
        path = self.a.appdata._manifest_path(self.a.target(APP))
        old = {key: value for key, value in json.loads(path.read_text()).items() if not key.startswith("_")}
        path.write_text(json.dumps(old))
        self.sync(self.a)
        self.assertIn("_places", json.loads(path.read_text()))
        path.write_text(json.dumps(old))
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.folder.rename(self.disk)
        self.sync(self.a)
        self.back()
        self.both({NOTE: "note 2", OTHER: "other 1"})

    def test_an_update_that_stops_keeps_what_never_syncs(self) -> None:
        keyring = self.folder / "data/keyrings/default.keyring"
        keyring.parent.mkdir()
        keyring.write_text("locked")
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        target, real = self.a.target(APP), os.rename
        with mock.patch.object(self.a.appdata, "still_quiet", lambda _app: False), self.assertRaises(appdata.SnapshotAborted):
            self.a.appdata.sync_app(target, quiet=True)
        self.assertEqual(keyring.read_text(), "locked")
        for stop in (1, 2, 3):                  # killed before each of: the keyring moved over, the old folder away, the new one in
            calls = []

            def rename(*args):
                calls.append(args)
                if len(calls) == stop:
                    raise histories.Cut
                real(*args)
            self.put(self.a, OTHER, f"other of a {stop}")
            self.put(self.b, NOTE, f"note of b {stop}")
            self.sync(self.b)
            with self.subTest(stop), mock.patch.object(appdata.os, "rename", rename), self.assertRaises(histories.Cut):
                self.a.appdata.sync_app(target, quiet=True)
            self.sync(self.a)
            self.assertEqual(keyring.read_text(), "locked")
            self.assertEqual([p.name for p in self.folder.parent.iterdir()], [APP])
            self.assertEqual(self.files(self.a)[OTHER], f"other of a {stop}")
            self.assertEqual(self.files(self.a)[NOTE], f"note of b {stop}")

    def test_histories(self) -> None:
        self.assertEqual([text for seed in range(6) if (text := histories.run(seed))], [])


class StoreTests(Two):
    """The same for the keyring, the networks and the sign-ins inside an app."""

    def test_an_old_keyring_comes_back(self) -> None:
        item = lambda name: {"xdg:schema": "org.example.Login", "account": name, "luma:sync": "1"}  # noqa: E731
        rings = FakeKeyring(), FakeKeyring()
        parts = [passwords.Passwords(d.engine, d.local, d.hub.device, "computer", keyring=ring, entries=[], installed=set)
                 for d, ring in zip((self.a, self.b), rings)]
        run = lambda: [part.run() for part in (*parts, *parts)]  # noqa: E731
        secrets = lambda ring: {i["attributes"]["account"]: i["secret"] for i in ring.items}  # noqa: E731
        for name in ("one", "two", "three"):
            rings[0].add(name, item(name), f"{name} 1")
        run()
        old, rings[0].items = rings[0].items, []
        rings[0].add("fresh", item("fresh"), "made in the new keyring first")
        rings[1].store("one", item("one"), "one 2")
        run()
        rings[0].items = old
        run()
        want = {"one": "one 2", "two": "two 1", "three": "three 1"}
        self.assertEqual({k: v for k, v in secrets(rings[1]).items() if k != "fresh"}, want)
        self.assertEqual({k: v for k, v in secrets(rings[0]).items() if k != "fresh"}, want)
        rings[0]._clock = int(time.time()) + 10         # the person sets an old password again
        rings[0].store("one", item("one"), "one 1")
        run()
        self.assertEqual(secrets(rings[1])["one"], "one 1")
        rings[0].delete(item("two"))
        run()
        self.assertNotIn("two", secrets(rings[1]))

    def test_old_networks_come_back(self) -> None:
        managers = FakeNetworkManager(), FakeNetworkManager()
        parts = [wifi.Wifi(d.engine, d.local, d.hub.device, backend=nm) for d, nm in zip((self.a, self.b), managers)]
        psk = lambda nm, name: nm.one(name)["secrets"]["802-11-wireless-security"]["psk"]  # noqa: E731
        for name in ("Home", "Office"):
            managers[0].make(name, psk="password 1")
        for part in (*parts, *parts):
            part.run()
        old, managers[0].profiles = managers[0].profiles, {}
        managers[0].make("Cafe", psk="password 3")       # joined right away in the new list
        managers[1].one("Home")["secrets"]["802-11-wireless-security"]["psk"] = "password 2"
        later = time.time()
        for after in (0, 400):
            with mock.patch.object(wifi.time, "time", lambda after=after: later + after):
                for part in (*parts, *parts):
                    part.run()
            self.assertTrue(managers[1].by_ssid("Office"), "deleted on the other device")
        managers[0].profiles = old
        for part in (*parts, *parts):
            part.run()
        self.assertEqual((psk(managers[0], "Home"), psk(managers[1], "Home")), ("password 2", "password 2"))

    def test_old_sign_ins_come_back(self) -> None:
        sign = lambda text: {"label": "login", "attributes": {"service": "kiln"}, "content_type": "text/plain", "secret": text}  # noqa: E731
        rings: dict[str, list] = {"a": [], "b": []}
        now = ["a"]

        def write(_app, entries):
            names = [entry["attributes"] for entry in entries]
            rings[now[0]] = [e for e in rings[now[0]] if e["attributes"] not in names]
            for entry in entries:               # one after the other, as libsecret stores them
                rings[now[0]] = [e for e in rings[now[0]] if e["attributes"] != entry["attributes"]] + [entry]
        stamp = lambda _app: [len(rings[now[0]]), portal_secrets.fingerprint(rings[now[0]])] if rings[now[0]] else []  # noqa: E731

        def run() -> None:
            for name in ("a", "b", "a", "b"):
                now[0] = name
                device = getattr(self, name)
                target = appdata.Target(APP, "flatpak", device.target(APP).folder, "Kiln", owner=device.target(APP).owner)
                portal_secrets.publish(device.engine, device.local, target)
                portal_secrets.restore(device.engine, device.local, target)
        with mock.patch.multiple(portal_secrets, uses_portal=lambda _a: True, read=lambda _a: list(rings[now[0]]), write=write, _stamp=stamp):
            rings["a"] = [sign("token 1")]
            run()
            self.assertEqual(rings["b"], [sign("token 1")])
            rings["b"] = [sign("token 2")]              # the app renewed it
            run()
            self.assertEqual((rings["a"], rings["b"]), ([sign("token 2")], [sign("token 2")]))
            rings["a"] = [sign("token 1")]              # the folder from before is back
            run()
            self.assertEqual((rings["a"], rings["b"]), ([sign("token 2")], [sign("token 2")]))
            rings["a"] = [sign("token 3")]
            run()
            self.assertEqual((rings["a"], rings["b"]), ([sign("token 3")], [sign("token 3")]))


if __name__ == "__main__":
    unittest.main()
