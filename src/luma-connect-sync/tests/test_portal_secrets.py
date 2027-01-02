#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A Flatpak app's sign-ins between devices: a changed one stays changed, a removed one stays removed, and one that
nobody removed is never lost."""
from __future__ import annotations

import itertools
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from luma_connect_sync import portal_secrets  # noqa: E402
from luma_connect_sync.appdata import Target  # noqa: E402

TARGET = Target("org.example.Editor", "flatpak", None, "Editor", owner="example")
NOTES = f"portal:{TARGET.zone}"
CLOCK = itertools.count(1_700_000_000, 10)


class Crash(BaseException):
    pass


def copy(value):
    return json.loads(json.dumps(value))


def entry(who: str, secret: str) -> dict:
    return {"label": who, "attributes": {"account": who}, "content_type": "text/plain", "secret": secret}


class Account:
    """The account's keychain zone. Each device has the copy it fetched last, as Engine's mirror."""

    def __init__(self) -> None:
        self.version, self.record = 0, None

    def secrets(self) -> dict[str, str]:
        return {e["attributes"]["account"]: e["secret"] for e in (self.record or {}).get("items", [])}


class Device:
    """Its local notes, the app's keyring file (as libsecret keeps it) and its view of the account."""

    def __init__(self, account: Account) -> None:
        self.account, self.notes, self.mirror = account, {}, (0, None)
        self.file: dict | None = None
        self.opens = self.skips = self.running = False
        self.opens = True
        self.writes, self.before_save, self.step = 0, None, None

    # -- the engine
    def refuses(self, *_names) -> bool:
        return False

    def zone(self, *_names, **_more):
        return {}

    def fetch(self, _zone) -> None:
        self.mirror = copy((self.account.version, self.account.record))

    def engine_get(self, _zone, _name):
        return copy(self.mirror)

    def save(self, _zone, _name, record):
        if self.before_save:
            action, self.before_save = self.before_save, None
            action()
        self.stop()
        saved = self.mirror[0] == self.account.version
        if saved:
            self.account.version, self.account.record = self.account.version + 1, copy(record)
        self.fetch(_zone)
        self.stop()
        return saved, copy(self.account.record)

    def stop(self) -> None:
        """The device goes off at the step counted down to."""
        if self.step is not None:
            self.step -= 1
            if self.step < 0:
                raise Crash

    # -- the local notes
    def get(self, name, default=None):
        return self.engine_get(name, default) if name == portal_secrets.ZONE else copy(self.notes.get(name, default))

    def put(self, name, value) -> None:
        self.stop()
        self.notes[name] = copy(value)

    def delete(self, name) -> None:
        self.notes.pop(name, None)

    # -- the app
    @property
    def keyring(self) -> dict[str, str]:
        return {who: secret for who, (secret, _at) in (self.file or {"items": {}})["items"].items()}

    def sign(self, who: str, secret: str | None) -> None:
        now = next(CLOCK)
        if self.file is None:
            self.file = {"salt": str(now), "uses": 0, "items": {}}
        if secret is None:
            self.file["items"].pop(who, None)
        else:
            self.file["items"][who] = (secret, now)
            self.file["uses"] += 1
        self.file["mtime"] = now * 10**9 + 5

    def read(self, _app):
        if not self.opens:
            return None
        found = [{**entry(who, secret), "modified": at} for who, (secret, at) in (self.file or {"items": {}})["items"].items()]
        if self.running:
            self.running = False
            self.sign("meanwhile", "1")
        return found

    def write(self, _app, entries) -> None:
        if not self.opens:
            raise RuntimeError("locked")
        for one in entries:
            self.stop()
            if not self.skips:
                self.sign(one["attributes"]["account"], one["secret"])
                self.writes += 1

    def patched(self):
        return mock.patch.multiple(
            portal_secrets, read=self.read, write=self.write, uses_portal=lambda _a: self.file is not None,
            _stamp=lambda _a: [len(json.dumps(self.file)), self.file["mtime"]] if self.file else [],
            _ring=lambda _a: [self.file["salt"], self.file["uses"]] if self.file else None)

    def sync(self) -> None:
        """One quiet point, as AppData.sync_app does it: what came first, then what changed here."""
        with self.patched():
            portal_secrets.restore(self, self, TARGET)
            portal_secrets.publish(self, self, TARGET)


class Earlier(Device):
    """The version before: merges by content and knows nothing of removals."""

    def sync(self) -> None:
        with self.patched():
            self.fetch("")
            if self.opens:
                self._publish()
                self._restore()

    def _print(self, items):
        return portal_secrets.fingerprint(items)

    def _stamped(self):
        return portal_secrets._stamp(TARGET.app)

    def _publish(self) -> None:
        if not self.file or self.get(NOTES, {}).get("stamp") == self._stamped():
            return
        mine = [{k: v for k, v in one.items() if k != "modified"} for one in self.read("")]
        synced = (self.mirror[1] or {}).get("items") or []
        merged = {self._print([e]): e for e in synced + mine}
        items = sorted(merged.values(), key=lambda e: sorted(e["attributes"].items()))[:portal_secrets.MAX_ITEMS]
        if items and synced != items:
            self.save("", "", {"items": items, "owner": TARGET.owner})
        here = {self._print([e]) for e in mine}
        self.write("", [e for e in items if self._print([e]) not in here])
        self.put(NOTES, {"stamp": self._stamped(), "applied": self._print(items)})

    def _restore(self) -> None:
        items = (self.mirror[1] or {}).get("items") or []
        if items and self.get(NOTES, {}).get("applied") != self._print(items):
            self.write("", items)
            self.put(NOTES, {"stamp": self._stamped(), "applied": self._print(items)})


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.account = Account()
        self.desk, self.sofa = Device(self.account), Device(self.account)
        self.desk.sign("a", "old")
        self.sync(self.desk, self.sofa)
        self.assertEqual(self.sofa.keyring, {"a": "old"})

    def sync(self, *devices) -> None:
        for device in devices:
            device.sync()


class Changes(Base):
    def test_a_changed_one_stays_changed(self) -> None:
        self.desk.sign("a", "new")
        self.sync(self.desk, self.sofa, self.desk, self.sofa)
        self.assertEqual((self.desk.keyring, self.sofa.keyring, self.account.secrets()), ({"a": "new"},) * 3)

    def test_a_removed_one_does_not_come_back(self) -> None:
        self.desk.sign("b", "other")
        self.sync(self.desk)
        self.desk.sign("a", None)
        self.sync(self.desk, self.sofa, self.desk)
        self.assertEqual(self.desk.keyring, {"b": "other"})
        self.sofa.sign("c", "third")
        self.sync(self.sofa, self.desk)
        self.assertEqual(self.desk.keyring, {"b": "other", "c": "third"})

    def test_the_last_one_removed_leaves_the_account(self) -> None:
        self.desk.sign("a", None)
        self.sync(self.desk)
        self.assertEqual((self.desk.keyring, self.account.secrets()), ({}, {}))

    def test_one_removed_where_it_arrived_is_removed(self) -> None:
        self.sofa.sign("a", None)
        self.sync(self.sofa, self.desk, self.sofa)
        self.assertEqual((self.sofa.keyring, self.account.secrets()), ({}, {}))

    def test_a_removal_counts_once(self) -> None:
        self.desk.sign("a", None)
        self.sync(self.desk)
        phone = Device(self.account)
        phone.sign("a", "old")                  # signed in again there, with the same password
        self.sync(phone, self.desk, self.sofa, self.desk)
        self.assertEqual((self.account.secrets(), self.desk.keyring), ({"a": "old"}, {"a": "old"}))

    def test_ones_made_on_both_are_kept(self) -> None:
        self.desk.sign("b", "desk")
        self.sofa.sign("c", "sofa")
        self.sync(self.desk, self.sofa, self.desk)
        self.assertEqual(self.desk.keyring, {"a": "old", "b": "desk", "c": "sofa"})
        self.assertEqual(self.sofa.keyring, self.desk.keyring)

    def test_one_changed_on_both_is_the_one_that_came_last(self) -> None:
        self.desk.sign("a", "desk")
        self.sofa.sign("a", "sofa")
        self.sync(self.desk, self.sofa, self.desk)
        self.assertEqual((self.desk.keyring, self.sofa.keyring), ({"a": "sofa"}, {"a": "sofa"}))

    def test_one_changed_and_removed_is_kept(self) -> None:
        self.desk.sign("a", "new")
        self.sofa.sign("a", None)
        self.sync(self.desk, self.sofa, self.desk)
        self.assertEqual((self.account.secrets(), self.sofa.keyring), ({"a": "new"}, {"a": "new"}))

    def test_nothing_is_done_twice(self) -> None:
        self.sync(self.desk, self.sofa)
        version, writes = self.account.version, self.sofa.writes
        with mock.patch.object(Device, "read", side_effect=AssertionError("looked again")):
            self.sync(self.desk, self.sofa, self.desk)
        self.assertEqual((self.account.version, self.sofa.writes), (version, writes))


class NeverLost(Base):
    def setUp(self) -> None:
        super().setUp()
        self.desk.sign("b", "1")
        self.sync(self.desk, self.sofa)

    def whole(self, **more) -> None:
        self.assertEqual(self.account.secrets(), {"a": "old", "b": "1", **more})

    def test_a_keyring_that_does_not_open_changes_nothing(self) -> None:
        self.desk.sign("a", "new")
        self.sofa.sign("c", "sofa")
        self.sync(self.sofa)
        self.desk.opens = False
        self.sync(self.desk)
        self.whole(c="sofa")
        self.assertEqual(self.desk.keyring, {"a": "new", "b": "1"})
        self.assertTrue(portal_secrets.unfinished(self.desk), "asked again soon")
        self.desk.opens = True
        self.sync(self.desk)
        self.whole(a="new", c="sofa")
        self.assertFalse(portal_secrets.unfinished(self.desk))

    def test_a_helper_that_says_nothing_or_something_else(self) -> None:
        for said in ("", "ok", "null", "{}", '["a"]', '[{"label": "a"}]'):
            with self.subTest(said), mock.patch.object(portal_secrets, "_helper", lambda *_: said):
                self.assertIsNone(portal_secrets.read(TARGET.app))
        with mock.patch.object(portal_secrets, "_helper", lambda *_: "[]"):
            self.assertEqual(portal_secrets.read(TARGET.app), [])

    def test_the_app_data_was_deleted(self) -> None:
        self.desk.file = None
        self.sync(self.desk)
        self.whole()
        self.assertEqual(self.desk.keyring, self.account.secrets())

    def test_a_new_keyring_removes_nothing(self) -> None:
        for signed in (None, "again"):
            with self.subTest(signed):
                self.desk.file = None
                for n in range(5):
                    self.desk.sign("x", str(n))
                self.desk.sign("x", None)
                self.desk.sign("a", signed)     # None: made, and nothing in it
                self.sync(self.desk, self.sofa)
                self.whole(a=signed or "old")
                self.assertEqual((self.desk.keyring, self.sofa.keyring), (self.account.secrets(),) * 2)

    def test_the_keyring_of_a_backup(self) -> None:
        for more in (False, True):
            with self.subTest(written_since=more):
                backup = copy(self.desk.file)
                self.desk.sign("a", "new")
                self.desk.sign("c", "1")
                self.desk.sign("d", "1")
                self.sync(self.desk)
                self.desk.file = backup
                if more:
                    self.desk.sign("e", "1")
                self.sync(self.desk, self.sofa)
                self.whole(a="new", c="1", d="1", **({"e": "1"} if more else {}))
                self.assertEqual(self.desk.keyring, self.account.secrets())

    def test_the_notes_of_a_backup(self) -> None:
        notes = copy(self.desk.notes)
        self.desk.sign("a", "new")
        self.desk.sign("c", "1")
        self.sync(self.desk, self.sofa)
        self.desk.notes = notes
        self.sync(self.desk)
        self.whole(a="new", c="1")
        self.desk.notes, self.desk.file = notes, None
        self.desk.sign("e", "1")
        self.sync(self.desk)
        self.whole(a="new", c="1", e="1")

    def test_notes_without_what_was_had(self) -> None:
        self.desk.notes = {NOTES: {name: self.desk.notes[NOTES][name] for name in ("stamp", "applied")}}
        self.sofa.sign("b", "2")
        self.sync(self.sofa)
        self.desk.sign("a", "new")
        self.sync(self.desk, self.sofa)
        self.whole(a="new", b="2")
        self.assertEqual((self.desk.keyring, self.sofa.keyring), (self.account.secrets(),) * 2)

    def test_no_notes(self) -> None:
        self.desk.notes = {}
        self.desk.file["items"].pop("a")
        self.sync(self.desk)
        self.whole()

    def test_the_account_began_anew(self) -> None:
        self.account.record = None
        self.sync(self.desk)
        self.desk.sign("c", "1")
        self.sync(self.desk)
        self.whole(c="1")

    def test_one_that_could_not_be_stored_is_not_removed(self) -> None:
        self.sofa.skips = True
        self.desk.sign("c", "1")
        self.sync(self.desk, self.sofa)
        self.sofa.sign("d", "1")
        self.sync(self.sofa, self.desk)
        self.whole(c="1", d="1")

    def test_storing_one_that_drops_another(self) -> None:
        self.sofa.sign("a", "new")
        self.sync(self.sofa)
        store = self.desk.write

        def write(app, entries) -> None:
            store(app, entries)
            if entries[0]["secret"] == "new":
                self.desk.sign("b", None)
        self.desk.write = write
        self.sync(self.desk)
        self.whole(a="new")
        self.assertEqual(self.desk.keyring, self.account.secrets())

    def test_another_device_writes_in_between(self) -> None:
        self.desk.sign("a", "new")
        self.desk.sign("b", None)
        self.sofa.sign("c", "1")
        self.desk.before_save = self.sofa.sync
        self.sync(self.desk, self.sofa)
        self.assertEqual(self.account.secrets(), {"a": "new", "c": "1"})
        self.assertEqual(self.desk.keyring, {"a": "new", "c": "1"})

    def test_the_account_cannot_be_written(self) -> None:
        self.desk.sign("a", "new")
        with mock.patch.object(self.desk, "save", side_effect=OSError("offline")), self.assertRaises(OSError):
            self.sync(self.desk)
        self.whole()
        self.sync(self.desk)
        self.whole(a="new")

    def test_ended_at_every_step(self) -> None:
        for step in range(12):
            for further in (False, True):
                with self.subTest(step=step, further=further):
                    self.setUp()
                    self.sofa.sign("a", "sofa")
                    self.sofa.sign("c", "1")
                    self.sync(self.sofa)
                    self.desk.sign("d", "1")
                    self.desk.step = step
                    try:
                        self.sync(self.desk)
                    except Crash:
                        pass
                    self.desk.step = None
                    if further:
                        self.sofa.sign("a", "sofa 2")
                        self.sync(self.sofa)
                    self.sync(self.desk, self.sofa)
                    self.whole(a="sofa 2" if further else "sofa", c="1", d="1")
                    self.assertEqual((self.desk.keyring, self.sofa.keyring), (self.account.secrets(),) * 2)

    def test_the_app_stores_one_while_it_is_read(self) -> None:
        self.desk.sign("a", "new")
        self.desk.running = True
        self.sync(self.desk)
        self.sync(self.desk)
        self.whole(a="new", meanwhile="1")

    def test_the_keyring_goes_while_it_is_read(self) -> None:
        def read(_app):
            self.desk.file = None
            return []                           # libsecret's answer without a file
        self.desk.sign("a", "new")
        with mock.patch.object(self.desk, "read", read):
            self.sync(self.desk)
        self.whole()
        self.sync(self.desk)
        self.assertEqual(self.desk.keyring, self.account.secrets())

    def test_more_than_fit(self) -> None:
        self.desk.sign("zz", "1")
        self.sync(self.desk, self.sofa)
        for n in range(portal_secrets.MAX_ITEMS):
            self.sofa.sign(f"0{n:02}", "1")
        self.sync(self.sofa, self.desk)
        self.sofa.sign("0", "1")
        self.sync(self.sofa, self.desk)
        held = self.account.secrets()
        self.assertEqual(len(held), portal_secrets.MAX_ITEMS)
        self.assertEqual({who: held.get(who) for who in ("a", "b", "zz")}, {"a": "old", "b": "1", "zz": "1"})
        self.assertEqual(len(self.sofa.keyring), portal_secrets.MAX_ITEMS + 4)

    def test_an_earlier_version_elsewhere(self) -> None:
        old = Earlier(self.account)
        self.sync(old)
        self.desk.sign("a", "new")
        self.sync(self.desk)
        old.sign("c", "1")
        self.sync(old)                          # sends "a" as it was, too
        self.assertEqual(len(self.account.record["items"]), 4)
        self.sync(self.desk, old, self.sofa, self.desk)
        self.whole(a="new", c="1")
        old.sign("a", "newer")
        self.sync(old, self.desk, self.sofa, old)
        self.whole(a="newer", c="1")
        self.assertEqual((self.desk.keyring, self.sofa.keyring, old.keyring), (self.account.secrets(),) * 3)

    def test_histories(self) -> None:
        """Whatever happens in whatever order: what nobody removed is in the account and on every device in the end."""
        for seed in range(400):
            with self.subTest(seed):
                self._history(random.Random(seed))

    def _history(self, rng: random.Random) -> None:
        account = Account()
        devices = [Device(account), Device(account), Earlier(account) if rng.random() < 0.3 else Device(account)]
        made, removed, said = set(), set(), []
        for n in range(25):
            device, who = rng.choice(devices), rng.choice("abcdef")
            act = rng.choice(("sign", "sign", "sign", "remove", "sync", "sync", "sync", "crash", "shut", "delete", "backup", "race"))
            said.append((devices.index(device), act, who))
            if act == "sign":
                device.sign(who, f"{who}{n}")
                device.sync()
                made.add(who)
            elif act == "remove" and who in device.keyring and who in "ab":
                device.sign(who, None)
                removed.add(who)
            elif act == "sync":
                device.sync()
            elif act == "crash":
                device.step = rng.randrange(8)
                try:
                    device.sync()
                except Crash:
                    pass
                device.step = None
            elif act == "shut":
                device.opens = False
                try:
                    device.sync()
                except RuntimeError:            # nothing to read, and storing the account's failed
                    pass
                device.opens = True
            elif type(device) is Earlier:
                continue                        # what happens to its own keyring is that version's
            elif act == "delete":
                device.file = None
            elif act == "backup":
                if getattr(device, "backup", None):
                    device.file = copy(device.backup)
                    device.sync()
                device.backup = copy(device.file)
            elif act == "race":
                device.sign("f", f"f{n}")
                made.add("f")
                device.before_save = rng.choice([d for d in devices if d is not device]).sync
                device.sync()
                device.before_save = None
        for device in devices * 3:
            device.sync()
        kept = made - removed
        self.assertLessEqual(kept, set(account.secrets()), said)
        for device in devices:
            self.assertLessEqual(kept, set(device.keyring), said)
            self.assertEqual({w: device.keyring[w] for w in kept}, {w: account.secrets()[w] for w in kept}, said)


class Ring(unittest.TestCase):
    """The plain header of libsecret's file."""

    def test_which_keyring_it_is(self) -> None:
        # Written by libsecret 0.21 with SECRET_BACKEND=file and a made-up password: one sign-in, stored once.
        head = bytes.fromhex("476e6f6d654b657972696e670a0d000a0100200000008255" "36f566185"
                             "43cb44607953c87581723cc27a6d180c0b05852c5a0a0a39f6ea0860100e683386b000000000100000061")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "default.keyring"
            with mock.patch.object(portal_secrets, "keyring_file", lambda _a: path):
                self.assertIsNone(portal_secrets._ring("app"))
                path.write_bytes(head + bytes(200))
                self.assertEqual(portal_secrets._ring("app"), [head[22:54].hex(), 1])
                for broken in (b"", head[:40], head[:66], b"x" + head[1:], head[:18] + b"\xff" * 4 + head[22:]):
                    path.write_bytes(broken)
                    self.assertIsNone(portal_secrets._ring("app"))


def libsecret() -> bool:
    code = 'import gi; gi.require_version("Secret", "1"); from gi.repository import Secret'
    return subprocess.run([sys.executable, "-c", code], capture_output=True).returncode == 0


@unittest.skipUnless(libsecret(), "needs libsecret")
class Libsecret(unittest.TestCase):
    """The helpers and the file as libsecret writes it, each device with a made-up password of its own."""

    class Device(Device):
        def __init__(self, account: Account, path: Path) -> None:
            super().__init__(account)
            self.path = path

        def helper(self, _app, code, stdin="") -> str:
            env = {**os.environ, "SECRET_BACKEND": "file", "SECRET_FILE_TEST_PATH": str(self.path), "SECRET_FILE_TEST_PASSWORD": self.path.name}
            done = subprocess.run([sys.executable, "-c", code], input=stdin, env=env, capture_output=True, text=True)
            if done.returncode:
                raise RuntimeError(done.stderr)
            return done.stdout.strip()

        def patched(self):
            return mock.patch.multiple(portal_secrets, _helper=self.helper, keyring_file=lambda _a: self.path, uses_portal=lambda _a: self.path.exists())

        def sign(self, who, secret) -> None:
            with self.patched():
                if secret is not None:
                    return portal_secrets.write("", [entry(who, secret)])
                self.helper("", f"""
import gi
gi.require_version("Secret", "1")
from gi.repository import Secret
Secret.password_clear_sync(None, {{"account": "{who}"}}, None)""")

        @property
        def keyring(self) -> dict[str, str]:
            with self.patched():
                return {e["attributes"]["account"]: e["secret"] for e in portal_secrets.read("")}

    def test_there_and_back(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            account = Account()
            desk, sofa = (self.Device(account, Path(folder) / name) for name in ("desk", "sofa"))
            one, two, three = "b25l", "dHdv", "dGhyZWU="
            desk.sign("a", one)
            desk.sign("b", one)
            desk.sync()
            sofa.sync()
            self.assertEqual(sofa.keyring, {"a": one, "b": one})
            sofa.sign("a", two)
            sofa.sign("b", None)
            sofa.sync()
            self.assertEqual(account.secrets(), {"a": two})
            desk.sync()
            backup = sofa.path.read_bytes()
            sofa.sign("c", three)
            sofa.sync()
            for content in (backup, backup[:-40], b"", None):
                with self.subTest(size=len(content or b"")):
                    sofa.path.unlink() if content is None else sofa.path.write_bytes(content)
                    sofa.sync()
                    self.assertEqual(account.secrets(), {"a": two, "c": three})
            self.assertEqual(sofa.keyring, account.secrets())


if __name__ == "__main__":
    unittest.main()
