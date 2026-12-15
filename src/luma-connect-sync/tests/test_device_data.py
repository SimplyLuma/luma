# SPDX-License-Identifier: Apache-2.0
"""What is on a device syncs only with the account it was synced with (device_data.py): the real Sync and the fake Hub,
two accounts, and everything both accounts' servers hold, opened with each account's own keys."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apps_accounts import AccountsBase  # noqa: E402
from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager  # noqa: E402
from harness import enrol_fake, make_device, tree  # noqa: E402
from luma_connect_sync import appdata, apps, apps_used, device_data, passwords, portal_secrets, settings_sync, sync as sync_module, wifi  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402
from luma_connect_sync.overview import Overview  # noqa: E402
from test_service import write_registration  # noqa: E402
from test_settings_sync import SCHEMAS, TABLES, gi  # noqa: E402

APP, OWNER = "org.example.Editor", "flatpak:test-remote"
LOOK, SCHEME = "org.gnome.desktop.interface", "color-scheme"


class Born(set):
    """The apps installed here. Each one's install time is kept the first time it is added, as a device keeps it
    (apps.install_times); one in ``unknown`` has none."""

    def __init__(self, times: dict, names=()) -> None:
        super().__init__()
        self.times = times
        self.update(names)

    def add(self, name) -> None:
        self.times.setdefault(name, time.time())
        super().add(name)

    def update(self, *others) -> None:
        for other in others:
            for name in other:
                self.add(name)

    def __ior__(self, other):
        self.update(other)
        return self


def secret_item(name: str) -> dict:
    return {"xdg:schema": "org.example.Login", "account": name, "luma:sync": "1"}


@unittest.skipIf(gi is None or not shutil.which("glib-compile-schemas"), "needs PyGObject and glib-compile-schemas")
class DeviceDataTests(AccountsBase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = Path(tempfile.mkdtemp(prefix="lcs-schemas-"))
        (cls.schemas / "test.gschema.xml").write_text(SCHEMAS)
        subprocess.run(["glib-compile-schemas", str(cls.schemas)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.schemas, ignore_errors=True)

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "desk"
        self.home.mkdir()
        self.born, self.unknown = {}, set()
        self.installed = Born(self.born, {f"flatpak:{APP}"})
        self.portal: list[dict] = []
        self.keyring, self.nm = FakeKeyring(), FakeNetworkManager()
        self.backend = settings_sync.Backend(self.schemas, self.home / "gsettings.ini")
        env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / ".local/share"), "XDG_STATE_HOME": str(self.home / ".local/state"),
               "LUMA_CONNECT_SYNC_KEYSTORE": f"file:{self.home / 'keys'}", "GSETTINGS_BACKEND": "memory", "LUMA_DEVICE_CLASS": "computer"}
        record = lambda name: {"kind": "flatpak", "id": name.split(":")[1], "name": name, "class": "computer"}  # noqa: E731
        for patch in (mock.patch.dict(os.environ, env),
                      mock.patch.object(apps, "installed_names", lambda: set(self.installed)),
                      mock.patch.object(apps, "local_records", lambda device, _c="computer": {n: {**record(n), "from": device} for n in self.installed}),
                      mock.patch.object(apps, "flatpak_available", lambda: True),
                      mock.patch.object(apps, "install_times", lambda: {n: self.born[n] for n in self.installed if n in self.born and n not in self.unknown}),
                      mock.patch.object(apps_used, "install_times", lambda: {}),
                      mock.patch.object(apps, "image_apps", lambda: set()), mock.patch.object(apps, "check", self._no_build),
                      mock.patch.object(apps, "flatpak_build", lambda _app: ("", 0)),
                      mock.patch.object(apps_used, "local_records", lambda *_: {}), mock.patch.object(apps_used, "present", lambda: set(self.installed)),
                      mock.patch.object(appdata, "targets", lambda _d="": {APP: self.target()}), mock.patch.object(appdata, "dconf_paths", lambda _a: []),
                      mock.patch.object(portal_secrets, "uses_portal", lambda _a: True),
                      mock.patch.object(portal_secrets, "read", lambda _a: json.loads(json.dumps(self.portal))),
                      mock.patch.object(portal_secrets, "write", self._portal_write), mock.patch.object(portal_secrets, "_stamp", lambda _a: self._stamp()),
                      mock.patch.object(sync_module.quiet_points, "running", lambda *_: set())):
            patch.start()
            self.addCleanup(patch.stop)
        self.account, self.other, self.members = self.new_account(), self.new_account(), {}

    @staticmethod
    def _no_build(_value) -> None:
        raise apps.Unavailable("not in this test")

    def _stamp(self) -> list[int]:
        return [len(json.dumps(self.portal)), hash(json.dumps(self.portal)) & 0xffffffff] if self.portal else []

    def _portal_write(self, _app: str, entries: list[dict]) -> None:
        names = [e["attributes"] for e in entries]
        self.portal = [e for e in self.portal if e["attributes"] not in names] + json.loads(json.dumps(entries))

    def target(self) -> appdata.Target:
        return appdata.Target(APP, "flatpak", self.home / ".var/app" / APP, "Editor", owner=OWNER)

    def file(self, name: str, text: str | None = None) -> str | None:
        path = self.home / ".var/app" / APP / "data" / name
        if text is None:
            return path.read_text() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return text

    def sign(self, text: str) -> None:
        self.portal = [{"label": "login", "attributes": {"service": "editor"}, "content_type": "text/plain", "secret": text}]

    # -- the device
    def sign_in(self, account: str, join: bool = True):
        """Connect's file replaced by a new registration, then what the service makes of it."""
        device, token = enrol_fake(self.url, account, "Desk")
        path = self.home / ".local/share/luma/connect/device.json"
        if path.exists():
            path.write_text(json.dumps({"device_id": device, "token": token, "hub": self.url, "name": "Desk"}))
        else:
            write_registration(self.home, self.url, device, token, "Desk")
        self.sync = self.start()
        if join:
            self.enter(account)
        return self.sync

    def enter(self, account: str) -> None:
        self.join(self.sync, self.members.get(account))
        if account not in self.members:
            name = f"Other device of {account}"
            member = self.members[account] = make_device(name, self.url, *enrol_fake(self.url, account, name), self.root / account)
            self.join(member, self.sync)
        self.sync.system_settings.choices.ask_if_new(fresh=False)

    def start(self):
        sync = sync_module.Sync(apps=(None, None), service=True)
        sync.passwords = passwords.Passwords(sync.engine, sync.local, sync.hub.device, "computer", keyring=self.keyring, entries=[],
                                             installed=lambda: set(self.installed))
        sync.wifi = wifi.Wifi(sync.engine, sync.local, sync.hub.device, backend=self.nm)
        sync.system_settings = settings_sync.SystemSettings(sync.engine, sync.local, sync.hub.device, "computer", backend=self.backend,
                                                            home=self.home, tables=TABLES)
        return sync

    def cycles(self, count: int = 2) -> None:
        for _ in range(count):
            self.sync.recheck = True
            self.assertEqual(self.sync.cycle()["state"], "up_to_date", self.sync.last)

    def held_by(self, account: str, live: bool = False) -> dict:
        """Everything the account's server holds, opened with its own keys by its other device: {zone: {record: value}},
        an app's zone with the files of its current state, too."""
        member = self.members[account]
        member.account.refresh()
        names = {member.engine.zone_id(label): label for label in
                 ("apps", "keychain", "wifi", "continue", f"appdata:{OWNER}:{APP}", "device-profiles",
                  *(f"settings-{c}-{k}" for c in settings_sync.CATEGORIES for k in ("shared", "computer")))}
        out = {}
        for zone in member.engine.refresh_zones():
            label = names.get(zone, zone)
            if label == "device-profiles" and not live:
                continue
            rows = {name: value for name, value, *_ in member.engine.changes(zone, 0) if name}
            if label.startswith("appdata:") and rows.get("head"):
                manifest = member.appdata.remote_manifest(member.target(APP), rows["head"])
                rows["files"] = {name: self._content(member, zone, entry) for name, entry in manifest["files"].items() if entry["t"] == "f"}
            out[label] = rows
        return out

    def _content(self, member, zone: str, entry: dict) -> str:
        target = self.root / "assembled"
        member.appdata._assemble(zone, entry, target, {})
        text = target.read_text()
        target.unlink()
        return text

    def look(self, value: str | None = None) -> str:
        if value is not None:
            self.backend.write(LOOK, SCHEME, "s", f"'{value}'")
        return self.backend.read(LOOK, SCHEME)[1]

    def secrets(self) -> dict[str, str]:
        return {i["attributes"]["account"]: i["secret"] for i in self.keyring.items if "account" in i["attributes"]}

    def edit(self, name: str, secret: str) -> None:
        self.keyring.store(name, secret_item(name), secret)

    def first_account(self) -> dict:
        for name in ("keep", "edit", "delete"):
            self.keyring.add(name, secret_item(name), f"{name} of A")
        self.file("note.txt", "note of A")
        self.file("gone.txt", "deleted later")
        self.sign("sign-in of A")
        self.nm.make("Home of A")
        self.look("prefer-dark")
        self.sign_in(self.account)
        self.cycles()
        return self.held_by(self.account)

    def changes_under_the_other(self) -> None:
        self.edit("edit", "changed under B")
        self.keyring.delete(secret_item("delete"))
        self.keyring.add("mine-b", secret_item("mine-b"), "made under B")
        self.file("note.txt", "note changed under B")
        self.file("new.txt", "made under B")
        (self.home / ".var/app" / APP / "data/gone.txt").unlink()
        self.sign("sign-in of B")
        self.nm.make("Cafe of B")
        self.look("prefer-light")
        self.installed.add("flatpak:org.example.OnlyB")

    # -- 2. another account
    def test_nothing_of_one_account_reaches_the_other_there_and_back(self) -> None:
        a = self.first_account()
        self.assertEqual(a[f"appdata:{OWNER}:{APP}"]["files"], {"data/note.txt": "note of A", "data/gone.txt": "deleted later"})
        self.assertEqual(sorted(v["secret"] for n, v in a["keychain"].items() if n.startswith("item:") or "secret" in v),
                         ["delete of A", "edit of A", "keep of A"])
        self.sign_in(self.other)
        before = tree(self.home / ".var")
        self.cycles()
        self.changes_under_the_other()
        self.cycles()
        b = self.held_by(self.other, live=True)
        self.assertEqual(set(b), {"device-profiles"})
        self.assertNotIn("of A", json.dumps(b))
        self.assertEqual(self.held_by(self.account), a)
        self.assertEqual(before["app/" + APP + "/data/note.txt"], b"note of A")
        said = self.sync.state()["other_account"]
        self.assertEqual(said["passwords"], "These passwords belong to another Luma account, so they aren't syncing.")
        self.assertEqual(said["app_data"], "The app data on this device belongs to another Luma account, so it isn't syncing.")
        self.assertEqual(set(said), {"apps", "app_data", "sign_ins", "passwords", "wifi", "settings", "continue"})

        # 3. Back on A: nothing made under B is taken as A's, and nothing of it is lost.
        self.sign_in(self.account)
        self.cycles(3)
        now = self.held_by(self.account)
        for label in a:
            if label not in {"apps", "continue"}:
                self.assertEqual(now[label], a[label], label)
        self.assertNotIn("under B", json.dumps(now))
        self.assertNotIn("of B", json.dumps(now))
        self.assertNotIn("OnlyB", json.dumps(now))
        self.assertEqual({n: v for n, v in now["apps"].items() if not n.startswith("presence:")},
                         {n: v for n, v in a["apps"].items() if not n.startswith("presence:")})
        self.assertEqual(self.secrets(), {"keep": "keep of A", "edit": "changed under B", "delete": "delete of A", "mine-b": "made under B"})
        self.assertEqual((self.file("note.txt"), self.file("gone.txt"), self.file("new.txt")), ("note of A", "deleted later", None))
        kept = self.sync.appdata.kept_versions(APP)
        self.assertEqual(kept[0]["files"], ["data/new.txt", "data/note.txt"])
        copy = self.sync.appdata.versions_root / APP / kept[0]["label"]
        self.assertEqual((copy / "data/note.txt").read_text(), "note changed under B")
        self.assertEqual(self.portal[0]["secret"], "sign-in of B")
        self.assertEqual(self.look(), "'prefer-light'")
        self.assertEqual(self.sync.device_only_settings(), [f"{LOOK}/{SCHEME}"])
        self.assertEqual(self.sync.state()["other_account"], {})

        # A's own work goes on, and what stayed apart stays apart after one more sign-in to A.
        self.edit("keep", "keep 2 of A")
        self.file("note.txt", "note 2 of A")
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        text = json.dumps(self.held_by(self.account))
        self.assertIn("keep 2 of A", text)
        self.assertIn("note 2 of A", text)
        self.assertNotIn("under B", text)
        self.assertNotIn("of B", text)

    def test_the_account_changed_elsewhere_meanwhile_is_taken(self) -> None:
        self.first_account()
        member = self.members[self.account]
        self.sign_in(self.other)
        self.cycles()
        theirs = FakeKeyring()
        part = passwords.Passwords(member.engine, member.local, member.hub.device, "computer", keyring=theirs, entries=[], installed=set)
        member.account.refresh()
        part.run()
        theirs.store("keep", secret_item("keep"), "keep 2 of A")
        part.run()
        member.appdata.sync_app(member.target(APP), quiet=True)
        (member.root / "home/.var/app" / APP / "data/note.txt").write_text("note 2 of A, elsewhere")
        member.appdata.sync_app(member.target(APP), quiet=True)
        self.sign_in(self.account)
        self.cycles()
        self.assertEqual(self.secrets()["keep"], "keep 2 of A")
        self.assertEqual(self.file("note.txt"), "note 2 of A, elsewhere")
        self.assertEqual(self.sync.appdata.kept_versions(APP), [])

    def test_an_app_the_account_has_no_copy_of_stays_and_is_not_sent(self) -> None:
        self.installed.clear()
        self.sign_in(self.account)
        self.cycles()
        self.sign_in(self.other)
        self.cycles()
        self.file("note.txt", "made under B")
        self.sign_in(self.account)
        self.cycles()
        self.assertEqual(self.file("note.txt"), "made under B")
        self.assertNotIn("under B", json.dumps(self.held_by(self.account)))
        self.assertEqual(self.sync.appdata.info(APP)["state"], "local_only")

    # -- 4. the same account
    def test_the_same_account_again_goes_on_as_before(self) -> None:
        self.first_account()
        self.edit("edit", "edit 2 of A")
        self.file("note.txt", "note 2 of A")
        self.sign_in(self.account)
        self.keyring.add("more", secret_item("more"), "more of A")
        self.cycles()
        now = self.held_by(self.account)
        self.assertIn("more of A", json.dumps(now["keychain"]))
        self.assertEqual(now[f"appdata:{OWNER}:{APP}"]["files"]["data/note.txt"], "note 2 of A")
        self.assertEqual(self.sync.state()["other_account"], {})
        self.assertEqual(self.sync.local.get("foreign:app_data"), None)

    # -- the switch
    def test_a_switch_during_an_upload(self) -> None:
        self.first_account()
        old, posts = self.sync, []
        self.file("note.txt", "note 2 of A")
        self.edit("keep", "keep 2 of A")
        send = old.hub.post

        def post(path, body, **kw):
            if "/records" in path and not posts:
                posts.append(path)
                self.sign_in(self.other)
                old.hub.signed_in = lambda: False
            return send(path, body, **kw)
        old.hub.post, old.recheck = post, True
        try:
            old.cycle()
        except Exception as error:  # noqa: BLE001 - a retired sign-in's pass ends with an error
            self.assertNotIsInstance(error, AssertionError)
        self.assertTrue(posts)
        self.changes_under_the_other()
        self.cycles()
        self.assertEqual(set(self.held_by(self.other, live=True)), {"device-profiles"})
        self.sign_in(self.account)
        self.cycles()
        self.assertNotIn("under B", json.dumps(self.held_by(self.account)))

    def test_an_offline_switch_and_a_sign_in_that_never_joined(self) -> None:
        self.first_account()
        self.sign_in(self.other, join=False)        # no bundle, no request that worked
        self.changes_under_the_other()
        self.sign_in(self.account)
        self.cycles()
        self.assertNotIn("under B", json.dumps(self.held_by(self.account)))
        self.assertEqual(self.secrets()["mine-b"], "made under B")

    def test_a_keyring_locked_at_the_switch_and_at_the_return(self) -> None:
        a = self.first_account()
        self.keyring.locked = True
        self.sign_in(self.other)
        self.cycles()
        self.keyring.locked = False
        self.cycles()
        self.assertNotIn("keychain", self.held_by(self.other))
        self.changes_under_the_other()
        self.keyring.locked = True
        self.sign_in(self.account)
        self.cycles()
        self.keyring.locked = False
        self.cycles()
        self.assertEqual({n: v for n, v in self.held_by(self.account)["keychain"].items()}, a["keychain"])

    def test_a_crash_between_the_steps(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        self.changes_under_the_other()
        self.sign_in(self.account)
        with mock.patch.object(device_data.Owners, "_save", side_effect=OSError("cut")), self.assertRaises(OSError):
            self.sync.cycle()
        self.sync = self.start()
        with mock.patch.object(self.sync.engine, "save_many", side_effect=HubError(500, "cut", "cut")), \
                mock.patch.object(self.sync.appdata, "apply", side_effect=appdata.SnapshotAborted("cut")):
            try:
                self.sync.cycle()
            except HubError:
                pass
        self.sync = self.start()
        self.cycles()
        text = json.dumps(self.held_by(self.account))
        self.assertNotIn("under B", text)
        self.assertEqual(self.file("note.txt"), "note of A")
        self.assertEqual(self.secrets()["mine-b"], "made under B")

    def test_the_file_is_private_and_an_unreadable_one_holds_everything(self) -> None:
        a = self.first_account()
        path = self.home / ".local/state/luma/connect-sync/owners.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.account, path.read_text())
        path.write_text("{")
        self.sync = self.start()
        self.edit("keep", "keep 2 of A")
        self.cycles()
        self.assertEqual(self.held_by(self.account), a)
        self.assertEqual(self.sync.state()["other_account"]["passwords"],
                         "These passwords may belong to another Luma account, so they aren't syncing.")
        self.assertEqual(self.sync.claim_device_data("passwords"), ["passwords"])
        self.cycles()
        self.assertIn("keep 2 of A", json.dumps(self.held_by(self.account)["keychain"]))
        self.assertEqual({*self.sync.claim_device_data(), *device_data.SECRETS}, {*device_data.TYPES})
        self.cycles()
        self.assertEqual(set(self.sync.state()["other_account"]), {"wifi", "sign_ins"}, "never with the rest")
        for kind in ("wifi", "sign_ins"):
            self.assertEqual(self.sync.claim_device_data(kind), [kind])
        self.assertEqual(self.sync.state()["other_account"], {})

    def test_what_is_known_to_be_anothers_cannot_be_claimed(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        with self.assertRaises(HubError) as refused:
            self.sync.claim_device_data("passwords")
        self.assertEqual(refused.exception.code, "other_account")
        self.assertEqual(self.sync.claim_device_data(), [])
        with self.assertRaises(SyncStateError):
            self.sync.claim_device_data("nonsense")

    # -- 5. the first start of this version
    def forget_owners(self) -> None:
        (self.home / ".local/state/luma/connect-sync/owners.json").unlink()

    def test_upgrade_with_one_account_notices_nothing(self) -> None:
        self.first_account()
        self.sign_in(self.account)
        self.cycles()
        self.forget_owners()
        self.sync = self.start()
        self.edit("keep", "keep 2 of A")
        self.cycles()
        self.assertEqual(self.sync.state()["other_account"], {})
        self.assertIn("keep 2 of A", json.dumps(self.held_by(self.account)["keychain"]))

    def test_upgrade_right_after_a_switch_knows_whose_it_is(self) -> None:
        a = self.first_account()
        self.sign_in(self.other, join=False)
        self.forget_owners()
        self.sync = self.start()
        self.enter(self.other)
        self.cycles()
        self.assertEqual(set(self.held_by(self.other, live=True)), {"device-profiles"})
        self.assertIn("belong to", self.sync.state()["other_account"]["passwords"])
        with self.assertRaises(HubError):
            self.sync.claim_device_data("passwords")
        self.changes_under_the_other()
        self.sign_in(self.account)
        self.cycles()
        self.assertEqual(self.sync.state()["other_account"], {})
        self.assertEqual(self.held_by(self.account)["keychain"], a["keychain"])

    def test_upgrade_of_a_device_that_had_already_mixed_two_accounts_holds(self) -> None:
        self.first_account()
        with mock.patch("luma_connect_sync.device_data.Owners.held", lambda *_: ""):
            self.sign_in(self.other)                # what the version before did
            self.cycles()
        self.assertIn("keep of A", json.dumps(self.held_by(self.other)))
        for account in (self.other, self.account):
            self.forget_owners()
            if account == self.account:
                self.sign_in(account)
            before = self.held_by(account)
            self.sync = self.start()
            self.edit("keep", f"changed after the update, {account}")
            self.cycles()
            self.assertEqual(self.held_by(account), before)
            self.assertIn("may belong", self.sync.state()["other_account"]["passwords"])

    def test_upgrade_with_a_state_nobody_can_read_holds(self) -> None:
        self.first_account()
        odd = self.home / ".local/state/luma/connect-sync/old-device/state.sqlite"
        odd.parent.mkdir()
        odd.write_bytes(b"not a database, whatever it was before this test")
        self.forget_owners()
        self.sync = self.start()
        self.cycles()
        self.assertIn("may belong", self.sync.state()["other_account"]["passwords"])
        rows = {row["id"]: row for row in Overview(self.sync, prairie=dict).categories()}
        self.assertEqual({row["problem"]["reason"] for row in rows.values() if row["state"] == "held"}, {"owner-unknown"})
        self.assertIn("may belong", rows["passwords"]["problem"]["detail"])     # under its name in Luma Connect
        device, held = self.sync.state()["this_device"], self.sync.state()["held"]
        self.assertTrue(held["passwords"]["answers"])
        for answer, kinds, of in (("adopt", ["passwords"], "another sign-in"), ("keep", ["passwords", "nonsense"], device), ("yes", ["passwords"], device)):
            with self.assertRaises(SyncStateError):
                self.sync.answer_device_data(answer, kinds, of)
        self.assertEqual(self.sync.state()["held"], held)
        self.assertEqual(self.sync.answer_device_data("keep", ["passwords", "wifi"], device), ["passwords", "wifi"])
        self.cycles()
        self.assertEqual({kind for kind, row in self.sync.state()["held"].items() if row.get("answer") == "keep"}, {"passwords", "wifi"})
        rows = {row["id"]: row for row in Overview(self.sync, prairie=dict).categories()}
        self.assertEqual((rows["passwords"]["state"], rows["passwords"]["problem"]), ("held", None))
        self.assertEqual(held["sign_ins"]["local_count"], 0)        # named too: the account's don't come in either
        with self.assertRaises(SyncStateError):
            self.sync.answer_device_data("adopt", sorted(held), device)
        self.assertEqual({kind for kind in held if self.sync.owners.reason(kind)}, set(held), "nothing, not even the others")
        others = sorted(set(held) - set(device_data.SECRETS))
        self.assertEqual(self.sync.answer_device_data("adopt", others, device), others)
        self.cycles()
        self.assertEqual(set(self.sync.state()["held"]), set(device_data.SECRETS))
        self.assertEqual(self.sync.answer_device_data("adopt", sorted(device_data.SECRETS), device), sorted(device_data.SECRETS))   # changed their mind
        self.cycles()
        self.assertFalse([row for row in Overview(self.sync, prairie=dict).categories() if row["state"] == "held" or row["problem"]])

    def test_everything_held_is_named_under_its_category(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        problems = lambda: {row["id"]: (row["problem"] or {}).get("detail", "") for row in Overview(self.sync, prairie=dict).categories()}  # noqa: E731
        self.assertIn("belong", problems()["continue"])
        self.keyring.items.clear()              # no password is left here, and the account's don't come in either
        self.sync._count_held(again=True)
        self.assertIn("belong", problems()["passwords"])
        reason = type(self.sync.owners).reason
        with mock.patch.object(type(self.sync.owners), "reason", lambda owners, kind: reason(owners, kind) if kind == "sign_ins" else ""):
            for count in (0, 2):
                self.sync.local.put("held_counts", {"sign_ins": count})
                self.assertEqual("sign-ins" in problems()["app_data"], count > 0)

    # -- 6. two devices, one of them on the version before
    def test_the_other_device_on_the_version_before(self) -> None:
        self.first_account()
        member = self.members[self.account]
        theirs = FakeKeyring()
        part = passwords.Passwords(member.engine, member.local, member.hub.device, "computer", keyring=theirs, entries=[], installed=set)
        part.run()
        self.sign_in(self.other)
        self.cycles()
        self.changes_under_the_other()
        self.sign_in(self.account)
        self.cycles()
        member.account.refresh()
        part.run()
        self.assertEqual({i["label"]: i["secret"] for i in theirs.items}, {n: f"{n} of A" for n in ("keep", "edit", "delete")})
        theirs.store("edit", secret_item("edit"), "edit 2 of A")
        part.run()
        self.cycles()
        self.assertIn("edit 2 of A", json.dumps(self.held_by(self.account)["keychain"]))
        self.assertEqual(self.secrets()["edit"], "changed under B")


class EveryZoneTests(unittest.TestCase):
    """A data type added later can't sync before somebody decided whose it is."""

    def test_a_zone_nobody_decided_about_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            device_data.type_of("bookmarks")
        with self.assertRaises(ValueError):
            device_data.type_of("bookmarks-shared")
        self.assertIsNone(device_data.type_of("clipboard"))
        self.assertEqual(device_data.type_of("keychain", "portal:x:y"), "sign_ins")

    def test_every_zone_and_category_in_the_source_is_decided(self) -> None:
        package = Path(sync_module.__file__).parent
        labels = set()
        for path in package.rglob("*.py"):
            if path.name != "records.py":
                labels |= set(re.findall(r'^\w*ZONE\w*(?:, \w+)? = "([^"]+)"', path.read_text(), re.M))
        self.assertGreaterEqual(len(labels), 10)
        for label in labels | {"keychain-tv", f"appdata:{OWNER}:{APP}", "settings-dock-tv"}:
            device_data.type_of(label)
        for category in set(sync_module.CATEGORIES) - {"browser", "clipboard", *settings_sync.CATEGORIES}:
            self.assertIn(category, device_data.TYPES)

    def test_the_engine_asks_before_every_use_of_a_zone(self) -> None:
        from luma_connect_sync import engine
        one = engine.Engine(mock.Mock(), mock.Mock(), mock.Mock())
        one.refuses = lambda label, name="": "another account's"
        for call in (lambda: one.zone("apps"), lambda: one.save("apps", "a", 1), lambda: one.save_many("apps", {"a": 1}), lambda: one.delete_zone("apps")):
            with self.assertRaises(device_data.Held):
                call()
        self.assertEqual((one.fetch("apps"), one.all("apps"), one.get("apps", "a")), ([], {}, (0, None)))
        self.assertEqual(one.hub.mock_calls, [])


del AccountsBase        # its tests run where they belong


if __name__ == "__main__":
    unittest.main()
