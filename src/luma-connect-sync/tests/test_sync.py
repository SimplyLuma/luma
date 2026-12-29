# SPDX-License-Identifier: Apache-2.0
"""Unit and fault tests against the fake Hub (ADR-054 Phase 1, test 1).

Set LUMA_SYNC_TEST_HUB=http://127.0.0.1:PORT and LUMA_SYNC_TEST_ENROL=<url>
to run the same tests against a real local Hub (tests/integration).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
import tempfile
import unittest
import unittest.mock
import uuid
from pathlib import Path

from harness import enrol_fake, make_device, temporary_root, tree

from luma_connect_sync import appdata, crypto
from luma_connect_sync.account import SyncStateError
from luma_connect_sync.hub import HubError
from fake_hub import FakeHub, serve
from luma_connect_sync.sync import recovery_notice

CANARY = os.environ.get("LUMA_SYNC_CANARY") or "luma-canary-" + uuid.uuid4().hex


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.root = temporary_root()
        self.account = "acct-" + uuid.uuid4().hex[:12]
        external = os.environ.get("LUMA_SYNC_TEST_HUB")
        if external:
            self.fake, self.server, self.url = None, None, external.rstrip("/")
        else:
            self.fake = FakeHub()
            self.server = serve(self.fake)
            self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        shutil.rmtree(self.root, ignore_errors=True)

    def need_fake(self) -> None:
        if self.fake is None:
            self.skipTest("inspects the fake Hub's storage")

    def device(self, name: str, device_id: str | None = None):
        device, token = enrol_fake(self.url, self.account, name, device_id)
        return make_device(name, self.url, device, token, self.root / name)

    def joined(self, approver, newcomer):
        view = newcomer.account.request_join()
        self.assertEqual(view.state, "waiting")
        requests = approver.account.join_requests()       # posts the approvers' half
        self.assertEqual(len(requests), 1)
        view = newcomer.account.join_view()               # reveals the device half
        self.assertEqual(view.state, "code")
        card = approver.account.join_requests()[0]
        self.assertEqual(card["code"], view.code, "both devices show the same code")
        approver.account.approve(card["id"], view.code)
        self.assertEqual(newcomer.account.join_view().state, "code", "nothing is taken before the person confirms here")
        self.assertEqual(newcomer.account.confirm_join(True).state, "approved")
        return view.code


class InstallScopeTests(unittest.TestCase):
    """Installs run in their own transient scope, so their memory and I/O aren't the sync service's."""

    def test_scoped_under_a_user_manager(self) -> None:
        from luma_connect_sync import apps
        with tempfile.TemporaryDirectory() as runtime:
            os.makedirs(f"{runtime}/systemd")
            open(f"{runtime}/systemd/private", "w").close()
            with unittest.mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}), \
                    unittest.mock.patch.object(apps.shutil, "which", return_value="/usr/bin/systemd-run"):
                argv = apps.scoped(["flatpak", "install", "x"], "org.example.App")
        self.assertEqual(argv[:4], ["systemd-run", "--user", "--scope", "--quiet"])
        self.assertTrue(any(a.startswith("--unit=luma-sync-install-org.example.App-") for a in argv))
        self.assertEqual(argv[argv.index("--") + 1:], ["flatpak", "install", "x"])

    def test_as_is_without_one(self) -> None:
        from luma_connect_sync import apps
        with tempfile.TemporaryDirectory() as runtime, unittest.mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}):
            self.assertEqual(apps.scoped(["flatpak", "install", "x"], "org.example.App"), ["flatpak", "install", "x"])
        self.assertTrue(apps.scoped(["true"], "a b/c;d")[-1] == "true")


class DeviceClassTests(unittest.TestCase):
    def classify(self, dmi: str | None, tree: bytes | None, info: str = "") -> str:
        from luma_connect_sync import sync
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            paths = {"DMI_CHASSIS": root / "dmi", "DEVICE_TREE_CHASSIS": root / "dt", "MACHINE_INFO": root / "info"}
            if dmi is not None:
                paths["DMI_CHASSIS"].write_text(dmi + "\n")
            if tree is not None:
                paths["DEVICE_TREE_CHASSIS"].write_bytes(tree)
            if info:
                paths["MACHINE_INFO"].write_text(info)
            with unittest.mock.patch.multiple(sync, **paths), unittest.mock.patch.dict(os.environ, {"LUMA_DEVICE_CLASS": ""}):
                return sync.device_class()

    def test_classes(self) -> None:
        self.assertEqual(self.classify(None, b"handset\0"), "handheld", "a phone has no DMI")
        self.assertEqual(self.classify("9", b"tablet\0"), "computer", "a detachable laptop with a device tree is a computer")
        self.assertEqual(self.classify("30", None), "handheld")
        self.assertEqual(self.classify("10", None), "computer")
        self.assertEqual(self.classify(None, b"embedded\0"), "computer")
        self.assertEqual(self.classify("3", None, 'PRETTY_HOSTNAME="TV"\nCHASSIS="tv"\n'), "tv")
        self.assertEqual(self.classify(None, None), "computer")


class CryptoTests(unittest.TestCase):
    def test_recovery_words(self) -> None:
        entropy = crypto.new_recovery_entropy()
        words = crypto.recovery_words(entropy)
        self.assertEqual(len(words), 24)
        self.assertEqual(crypto.recovery_entropy(crypto.normalise_words(" ".join(w.upper() for w in words))), entropy)
        # Two words swapped fail the checksum. With random words that fails only 255 times in 256, so a fixed key
        # whose swap is known to be caught.
        fixed = crypto.recovery_words(bytes(range(32)))
        swapped = fixed[:]
        swapped[0], swapped[1] = swapped[1], swapped[0]
        with self.assertRaises(crypto.CryptoError):
            crypto.recovery_entropy(swapped)
        with self.assertRaises(crypto.CryptoError):
            crypto.recovery_entropy(words[:23])

    def test_seal_binds_associated_data(self) -> None:
        key = os.urandom(32)
        sealed = crypto.seal(key, b"hello", b"zone-a")
        self.assertEqual(crypto.open_sealed(key, sealed, b"zone-a"), b"hello")
        with self.assertRaises(crypto.CryptoError):
            crypto.open_sealed(key, sealed, b"zone-b")
        tampered = bytearray(sealed)
        tampered[-1] ^= 1
        with self.assertRaises(crypto.CryptoError):
            crypto.open_sealed(key, bytes(tampered), b"zone-a")

    def test_bundle_chain_and_envelope(self) -> None:
        keys = crypto.DeviceKeys.generate()
        recovery = crypto.recovery_keys(crypto.new_recovery_entropy(), "acct")
        bundle = crypto.Bundle.first("acct", recovery, "dev", keys)
        sealed = crypto.wrap(bundle, "dev", keys.box_pub)
        self.assertEqual(crypto.unwrap(sealed, keys.box, "acct", "dev", 1).ask, bundle.ask)
        with self.assertRaises(crypto.CryptoError):
            crypto.unwrap(sealed, keys.box, "acct", "other", 1)
        nxt = bundle.successor({"dev": keys.entry()}, [], "dev", keys, ["dev"])
        self.assertTrue(nxt.follows(bundle))
        forged = crypto.Bundle.from_bytes(nxt.to_bytes())
        forged.ask = os.urandom(32)
        self.assertFalse(forged.follows(bundle), "a new key not signed as made is refused")
        self.assertEqual(bundle.zone_id("apps"), nxt.zone_id("apps"), "zone ids survive a new account key")


class KeyTests(Base):
    def test_replace_the_recovery_key_keeps_every_device(self) -> None:
        """A key that was seen (a screenshot): new words, a new epoch, every device it knows keeps syncing, and the
        old words join nothing any more."""
        a, b, c = (self.device(n) for n in ("Desktop", "Laptop", "Spare"))
        pending = a.account.begin_setup()
        a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(a, b)
        a.engine.save("apps", "flatpak:org.example.One", {"kind": "flatpak", "id": "org.example.One"})
        self.assertEqual(a.account.replace_recovery_preview(), (sorted([a.hub.device, b.hub.device]), []), "a preview changes nothing")
        self.assertEqual(a.account.bundle().epoch, 1)
        epoch, words, left_out = a.account.replace_recovery()
        self.assertEqual((epoch, left_out), (2, []))
        self.assertNotEqual(words, pending.words)
        self.assertEqual(a.account.recovery_words(), words)
        self.assertEqual(b.account.refresh(), "member")
        self.assertEqual(b.account.bundle().epoch, 2, "the other device took the new key")
        b.engine.fetch("apps")
        self.assertEqual(b.engine.get("apps", "flatpak:org.example.One")[1]["id"], "org.example.One", "data stays readable")
        self.assertTrue(a.local.get("recovery_replaced"), "the person is asked to write the new words down")
        attention = recovery_notice(a.local.get("recovery_replaced"))
        self.assertEqual((attention["reason"], attention["why"]), ("new_recovery_key", "asked"))
        self.assertTrue(attention["detail"].startswith("You made a new recovery key."), "no removal it didn't have")
        with self.assertRaises(SyncStateError):
            c.account.join_with_recovery(pending.words)
        c.account.join_with_recovery(words)
        self.assertEqual(c.account.refresh(), "member")

    def test_setup_join_deny_recover_revoke(self) -> None:
        a, b, c, d = (self.device(n) for n in ("Desktop", "Laptop", "Phone", "ThinkPad"))
        self.assertEqual(a.account.refresh(), "new")
        pending = a.account.begin_setup()
        with self.assertRaises(SyncStateError):
            a.account.finish_setup(pending, {i: "wrong" for i in pending.check})
        a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.assertEqual(a.account.refresh(), "member")
        self.assertEqual(a.account.recovery_words(), pending.words)
        # Approval by code.
        b.account.request_join()
        a.account.join_requests()
        code = b.account.join_view().code
        card = a.account.join_requests()[0]
        with self.assertRaises(SyncStateError):
            a.account.approve(card["id"], "000000" if code != "000000" else "111111")
        a.account.approve(card["id"], code)
        self.assertEqual(b.account.confirm_join(True).state, "approved")
        self.assertEqual(b.account.bundle().ask, a.account.bundle().ask)
        self.assertEqual(a.account.join_requests(), [], "the card clears once answered")
        # Not me.
        c.account.request_join()
        b.account.join_requests()
        c.account.join_view()
        b.account.deny(b.account.join_requests()[0]["id"])
        self.assertEqual(c.account.join_view().state, "denied")
        self.assertIsNone(c.account.bundle())
        # Recovery key.
        wrong = crypto.recovery_words(crypto.new_recovery_entropy())
        with self.assertRaises(SyncStateError) as raised:
            d.account.join_with_recovery(wrong)
        self.assertEqual(str(raised.exception), "That key doesn't match this account")
        d.account.join_with_recovery(pending.words)
        self.assertEqual(d.account.refresh(), "member")
        # Zones written before the revocation stay readable by those who remain.
        a.engine.save("apps", "flatpak:org.example.One", {"kind": "flatpak", "id": "org.example.One"})
        old_ask = a.account.bundle().ask
        epoch, _words = a.account.revoke(b.hub.device)
        self.assertEqual(epoch, 2)
        self.assertNotEqual(a.account.bundle().ask, old_ask)
        self.assertEqual(d.account.refresh(), "member")
        self.assertEqual(d.account.bundle().epoch, 2, "the remaining device took the chained key")
        d.engine.fetch("apps")
        self.assertEqual(d.engine.get("apps", "flatpak:org.example.One")[1]["id"], "org.example.One")
        with self.assertRaises(HubError) as revoked:
            b.account.state()
        self.assertEqual(revoked.exception.status, 401)
        # New writes use the new zone key generation.
        if self.fake is None:
            return
        a.engine.refresh_zones()
        a.engine.save("apps", "flatpak:org.example.Two", {"kind": "flatpak", "id": "org.example.Two"})
        zone = a.engine.zone_id("apps")
        row = next(r for r in self.fake.accounts[self.account]["zones"][zone]["records"].values() if r["version"] == 1 and r["seq"] > 0 and r["generation"] == 2)
        self.assertEqual(row["generation"], 2)

    def test_a_device_that_changed_class_after_joining_says_so(self) -> None:
        """TV Mode turned on after the join: the other devices see the new class after the device's next full cycle."""
        a, b = self.device("Desktop"), self.device("Living room")
        pending = a.account.begin_setup()
        a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        b.account.join_with_recovery(pending.words)

        def seen() -> tuple[str, str]:
            row = next(d for d in a.account.state()["devices"] if d["device"] == b.hub.device)
            return row["class"], row["state"]
        keys = b.account.keys().sign_pub
        self.assertEqual((b.account.refresh(), seen()), ("member", ("computer", "member")))
        b.account.device_class = "tv"
        self.assertEqual(b.account.refresh(), "member")
        self.assertEqual(seen(), ("tv", "member"), "the same member with the same keys, another class")
        self.assertEqual(b.account.keys().sign_pub, keys)
        sequence = b.account.state()["seq"]
        b.account.refresh()
        self.assertEqual(b.account.state()["seq"], sequence, "said once")
        # A row with other keys is never answered with this device's: joining again is the person's decision.
        with unittest.mock.patch.object(b.account, "_put_self") as put:
            b.account._publish_class({"class": "computer", "sign_pub": "other", "box_pub": "other"})
        put.assert_not_called()

    def test_apps_hear_when_the_hub_stops_admitting_the_account(self) -> None:
        from types import SimpleNamespace
        from luma_connect_sync.sync import Sync
        sync = Sync.__new__(Sync)
        sync.local, sync.events, sync.last = self.device("Desktop").local, [], {}
        sync.apps_api = SimpleNamespace(events=[], status_seen={"store": "available"})
        sync._record("up_to_date", "")
        self.assertEqual((sync.hub_refuses(), sync.apps_api.events), (False, []))
        sync._record("attention", "", code="not_enabled")
        sync._record("attention", "", code="not_enabled")
        self.assertEqual((sync.hub_refuses(), sync.apps_api.events), (True, [("store", "StatusChanged", "", {})]), "told once")
        sync._record("up_to_date", "")
        self.assertEqual((sync.hub_refuses(), len(sync.apps_api.events)), (False, 2))

    def test_the_command_line_joins_with_the_services_class(self) -> None:
        from luma_connect_sync import sync as sync_module
        cls = sync_module.Sync
        device = self.device("Living room")

        def made(service: bool, environment: str) -> str:
            sync = cls.__new__(cls)
            sync.local = device.local
            with unittest.mock.patch.object(sync_module, "device_class", return_value=environment):
                return sync._device_class(service)
        self.assertEqual(made(False, "computer"), "computer", "before the service ever ran, its own")
        self.assertEqual(made(True, "tv"), "tv")
        self.assertEqual(made(False, "computer"), "tv")
        self.assertEqual(made(True, "computer"), "computer")
        self.assertEqual(made(False, "computer"), "computer")

    def test_an_approval_that_arrives_while_nothing_asks_finishes_the_join(self) -> None:
        """Approved on another device after this one's service restarted (Settings closed): the next cycle takes the
        key from the saved join, never "join again"."""
        from harness import make_device
        a, b = self.device("Desktop"), self.device("Laptop")
        pending = a.account.begin_setup()
        a.account.setup(pending.entropy)
        b.account.request_join()
        a.account.join_requests()
        code = b.account.join_view().code
        b.account.confirm_join(True)                       # the person compared the code here first
        restarted = make_device("Laptop", self.url, b.hub.device, b.hub.registration.token, b.root)
        a.account.approve(a.account.join_requests()[0]["id"], code)
        self.assertEqual(restarted.account.refresh(), "member")
        self.assertEqual(restarted.account.bundle().ask, a.account.bundle().ask)
        self.assertIsNone(restarted.local.get("join"), "the finished join is cleared")

    def test_an_approval_before_the_person_confirms_here_waits_for_them(self) -> None:
        from harness import make_device
        a, b = self.device("Desktop"), self.device("Laptop")
        pending = a.account.begin_setup()
        a.account.setup(pending.entropy)
        b.account.request_join()
        a.account.join_requests()
        code = b.account.join_view().code
        a.account.approve(a.account.join_requests()[0]["id"], code)
        restarted = make_device("Laptop", self.url, b.hub.device, b.hub.registration.token, b.root)
        self.assertEqual(restarted.account.refresh(), "pending", "joining, with the code to compare: not attention")
        self.assertIsNone(restarted.account.bundle())
        self.assertEqual(restarted.account.waiting_join(), "compare")
        again = restarted.account.request_join()            # Sync turned on again in Settings: the same request and code
        self.assertEqual((again.state, again.code, again.approved), ("code", code, True))
        restarted.account.cancel_join()                    # Esc on that sheet: approved already, so the code stays
        self.assertEqual(restarted.account.waiting_join(), "compare")
        self.assertEqual(restarted.account.confirm_join(True).state, "approved")
        self.assertEqual(restarted.account.waiting_join(), "")
        self.assertEqual(restarted.account.refresh(), "member")

    def test_a_request_goes_on_until_it_is_over_and_then_a_new_one_is_made(self) -> None:
        a, b = self.device("Desktop"), self.device("Laptop")
        a.account.setup(a.account.begin_setup().entropy)
        first = b.account.request_join()
        self.assertEqual((first.state, b.account.waiting_join()), ("waiting", "waiting"))
        a.account.join_requests()
        code = b.account.join_view().code
        self.assertEqual((b.account.request_join().join, b.account.request_join().code), (first.join, code), "asked again: the same")
        a.account.deny(first.join)
        self.assertEqual((b.account.refresh(), b.account.waiting_join()), ("pending", "denied"))
        self.assertNotEqual(b.account.request_join().join, first.join)

    def test_approved_with_another_code_says_what_to_do(self) -> None:
        a, b = self.device("Desktop"), self.device("Laptop")
        a.account.setup(a.account.begin_setup().entropy)
        b.account.request_join()
        a.account.join_requests()
        a.account.approve(a.account.join_requests()[0]["id"], b.account.join_view().code)
        self.assertEqual(b.account.confirm_join(False).state, "tampered")
        with self.assertRaises(SyncStateError) as stopped:
            b.account.request_join()
        self.assertEqual(stopped.exception.code, "already_member")

    def test_forged_approver_half_is_refused(self) -> None:
        self.need_fake()
        a, b = self.device("Desktop"), self.device("Laptop")
        pending = a.account.begin_setup()
        a.account.setup(pending.entropy)
        b.account.request_join()
        # The Hub (here: the test) posts its own half before any member does.
        join = next(iter(self.fake.accounts[self.account]["joins"].values()))
        join["approver_nonce"] = crypto.b64(os.urandom(32))
        b.account.join_view()
        card = a.account.join_requests()[0]
        self.assertTrue(card["tampered"])
        with self.assertRaises(SyncStateError):
            a.account.approve(card["id"], b.account.join_view().code)


class DataTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        pending = self.a.account.begin_setup()
        self.a.account.setup(pending.entropy)
        self.joined(self.a, self.b)

    def fill(self, folder: Path) -> None:
        (folder / "config/glib-2.0/settings").mkdir(parents=True)
        (folder / "config/glib-2.0/settings/keyfile").write_text(f"[org/example/app]\ntheme='dark'\nnote='{CANARY}'\n")
        (folder / "data/documents").mkdir(parents=True)
        (folder / "data/documents/recipe.txt").write_text(f"Bread\n{CANARY}\n")
        (folder / "data/big.bin").write_bytes(os.urandom(6 * 1024 * 1024) + CANARY.encode())
        db = sqlite3.connect(folder / "data/state.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t(v TEXT)")
        db.execute("INSERT INTO t VALUES(?)", (CANARY,))
        db.commit()
        db.close()
        (folder / "cache").mkdir()
        (folder / "cache/thumbs.bin").write_bytes(b"cache")
        (folder / "data/app.lock").write_text("1")
        os.symlink("documents/recipe.txt", folder / "data/latest")

    def test_own_writes_wake_nothing_and_reads_trust_a_current_listing(self) -> None:
        """The long-poll answers every change, this device's own included (a Continue snapshot every 15 s while windows
        move). A write on top of a current listing moves the listing with it: its answer wakes nothing, and reading
        the zone costs no request. A change from another device in between is never taken for one's own."""
        engine, label = self.b.engine, "continue-test"
        self.a.engine.save(label, "seed", {"v": 0})
        engine.zone(label)
        seq = self.b.account.state()["seq"]
        engine.refresh_zones()
        self.assertFalse(engine.heard(seq), "a new sequence is news")
        engine.listed_for = seq                     # as Sync.list_zones after that answer
        engine.fetch(label)
        engine.save(label, "mine", {"v": 1})
        seq = self.b.account.state()["seq"]
        self.assertTrue(engine.heard(seq), "its own write wakes nothing")
        requests = self.b.hub.requests
        self.assertEqual(engine.fetch(label), [])
        self.assertEqual(self.b.hub.requests, requests, "nothing newer to read: no request")

        self.a.engine.save(label, "theirs", {"v": 2})
        engine.save(label, "mine", {"v": 3})        # after the other device's change: not right after the listing
        seq = self.b.account.state()["seq"]
        self.assertFalse(engine.heard(seq), "another device's change in between is news")
        self.assertFalse(engine.listing_current())
        engine.refresh_zones()
        engine.listed_for = seq
        self.assertIn("theirs", [name for name, _value, _writer in engine.fetch(label)])

    def test_closed_app_state_round_trip_and_canary(self) -> None:
        ta, tb = self.a.target("org.example.Kiln"), self.b.target("org.example.Kiln")
        self.fill(ta.folder)
        self.assertEqual(self.a.appdata.sync_app(ta, quiet=True), "synced")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        expected = {k: v for k, v in tree(ta.folder).items() if not k.startswith("cache/") and not k.endswith(".lock")}
        self.assertEqual(tree(tb.folder), expected)
        self.assertEqual(os.readlink(tb.folder / "data/latest"), "documents/recipe.txt")
        self.assertFalse((tb.folder / "cache").exists(), "caches never sync")
        if self.fake is not None:
            self.assertNotIn(CANARY.encode(), self.fake.everything(), "the Hub holds no plaintext")
        # A change on A while B is open waits, then arrives at B's next quiet point.
        time.sleep(0.01)
        (ta.folder / "data/documents/recipe.txt").write_text("Bread v2\n")
        self.assertEqual(self.a.appdata.sync_app(ta, quiet=True), "synced")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=False), "waiting")
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), f"Bread\n{CANARY}\n")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), "Bread v2\n")
        # Nothing changed: nothing is written.
        writes = self.b.hub.requests
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertLess(self.b.hub.requests - writes, 4, "an idle check costs a request or two")

    def test_files_an_app_wrote_by_itself_take_the_newest_without_a_card(self) -> None:
        """Changed on two devices, but the person opened the app on only one: no card; the newest copy is in use and
        the other is still kept."""
        ta, tb = self.a.target("org.example.Kiln"), self.b.target("org.example.Kiln")
        self.fill(ta.folder)
        self.a.appdata.sync_app(ta, quiet=True)
        self.b.appdata.sync_app(tb, quiet=True)
        (ta.folder / "data/documents/recipe.txt").write_text("written by the app on A\n")   # nobody opened it on A
        self.a.appdata.sync_app(ta, quiet=True)
        time.sleep(0.02)
        self.b.appdata.mark_opened(tb.app)
        (tb.folder / "data/documents/recipe.txt").write_text("from B, newer\n")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), "from B, newer\n")
        self.assertFalse(self.b.local.get("conflicts"), "no card for a change the person never made")
        self.assertFalse(self.b.appdata.info("org.example.Kiln").get("conflict"))
        self.assertEqual([p.read_text() for p in self.b.appdata.versions_root.rglob("recipe.txt")], ["written by the app on A\n"],
                         "the other copy is still kept")

    def test_both_changed_keeps_both(self) -> None:
        ta, tb = self.a.target("org.example.Kiln"), self.b.target("org.example.Kiln")
        self.fill(ta.folder)
        self.a.appdata.sync_app(ta, quiet=True)
        self.b.appdata.sync_app(tb, quiet=True)
        self.a.appdata.mark_opened(ta.app)                  # the person used it on both devices
        (ta.folder / "data/documents/recipe.txt").write_text("from A\n")
        (ta.folder / "data/only-a.txt").write_text("a\n")
        self.a.appdata.sync_app(ta, quiet=True)
        time.sleep(0.02)
        self.b.appdata.mark_opened(tb.app)
        (tb.folder / "data/documents/recipe.txt").write_text("from B, newer\n")
        (tb.folder / "data/only-b.txt").write_text("b\n")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), "from B, newer\n")
        self.assertTrue((tb.folder / "data/only-a.txt").exists() and (tb.folder / "data/only-b.txt").exists())
        kept = list(self.b.appdata.versions_root.rglob("recipe.txt"))
        self.assertEqual([p.read_text() for p in kept], ["from A\n"], "the other side's copy is kept")
        self.a.appdata.sync_app(ta, quiet=True)
        self.assertEqual(tree(ta.folder).get("data/only-b.txt"), b"b\n")
        self.assertEqual((ta.folder / "data/documents/recipe.txt").read_text(), "from B, newer\n")
        self.assertTrue(self.b.local.get("conflicts"))
        siblings = self.a.appdata.siblings(ta)
        self.assertEqual([(v["path"], v["label"].startswith("Version from Desktop")) for v in siblings], [("data/documents/recipe.txt", True)],
                         "the losing copy is a labelled sibling on every device, never silently overwritten")
        # Settings' versions page: the kept copy is listed, and Use this one… swaps it in, keeping what it replaces.
        rows = self.b.appdata.kept_versions("org.example.Kiln")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["files"], ["data/documents/recipe.txt"])
        self.assertEqual(rows[0]["kept_until"] - rows[0]["at"], 30 * 86400)
        self.b.appdata.use_version(tb, rows[0]["label"])
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), "from A\n")
        after = self.b.appdata.kept_versions("org.example.Kiln")
        self.assertEqual([r["files"] for r in after], [["data/documents/recipe.txt"]], "the replaced copy is kept in turn")
        self.assertEqual([p.read_text() for p in self.b.appdata.versions_root.rglob("recipe.txt")], ["from B, newer\n"])
        with self.assertRaises(Exception):
            self.b.appdata.use_version(tb, "../../escape")

    def test_opt_out_and_delete(self) -> None:
        ta = self.a.target("org.example.Kiln")
        self.fill(ta.folder)
        self.a.appdata.set_info(ta.app, enabled=False)
        self.assertEqual(self.a.appdata.sync_app(ta, quiet=True), "off")
        self.assertIsNone(self.a.engine.zone(ta.zone, create=False))
        self.a.appdata.set_info(ta.app, enabled=True)
        self.a.appdata.sync_app(ta, quiet=True)
        self.assertIsNotNone(self.a.engine.zone(ta.zone, create=False))
        self.a.appdata.delete_synced(ta)
        self.assertIsNone(self.a.engine.refresh_zones().get(self.a.engine.zone_id(ta.zone)))
        self.assertTrue((ta.folder / "data/documents/recipe.txt").exists(), "local data stays")

    def test_deny_list_and_exclusions(self) -> None:
        self.assertTrue(appdata.denied("org.mozilla.firefox"))
        self.assertFalse(appdata.denied("org.gnome.TextEditor"))
        patterns = appdata.excludes()
        for rel in ("cache/x", ".cache/y", "tmp/z", "data/a.lock", "data/SingletonLock", "config/GPUCache/data_0"):
            self.assertTrue(appdata.is_excluded(rel, patterns), rel)
        self.assertFalse(appdata.is_excluded("data/documents/recipe.txt", patterns))

    def test_this_devices_own_state_stays(self) -> None:
        """Window places, Flatpak's linker cache and Depot's history describe one device; they never sync."""
        patterns = appdata.excludes()
        for rel in (".local/state/luma/windows/org.projectluma.Ari.json", ".local/state/luma/windows",
                    ".ld.so/989395ab4536945261a7c13d14c788d8108f9e6e50b0ab27481ee0b4b36bd664",
                    "config/pulse/cookie", ".config/pulse/cookie"):
            self.assertTrue(appdata.is_excluded(rel, patterns), rel)
        for rel in (".local/state/luma/depot-notes.json", "data/windows/plan.txt", ".local/state/luma/windowsill.txt",
                    "data/.local/state/luma/windows/kept.json",
                    "config/pulse/client.conf", "data/config/pulse/cookie"):
            self.assertFalse(appdata.is_excluded(rel, patterns), f"{rel}: only the folder's own state, by its path from the top")
        self.assertTrue(appdata.denied("org.projectluma.Depot"))
        self.assertEqual(appdata.flatpak_name("org.example.NoSuchApp"), "org.example.NoSuchApp")

    def test_identity_apps_and_sessions_stay(self) -> None:
        """A chat app's folder is its sign-in on this device; Chromium's cookies are sealed with this device's keyring."""
        for app in ("org.signal.Signal", "com.discordapp.Discord", "im.riot.Riot", "com.jetbrains.PyCharm-Community",
                    "com.usebottles.bottles"):
            self.assertTrue(appdata.denied(app), app)
        patterns = appdata.excludes()
        for rel in ("config/Electron/Cookies", "config/discord/Cookies-journal", "config/x/Network Persistent State",
                    "config/x/Local Storage/leveldb/LOCK", "config/x/Service Worker/CacheStorage/a", "data/machine-id",
                    "data/.minecraft/launcher_msa_credentials.bin"):
            self.assertTrue(appdata.is_excluded(rel, patterns), rel)
        for rel in ("config/x/Local Storage/leveldb/000003.log", "data/cookies.txt", "data/.minecraft/saves/World/level.dat"):
            self.assertFalse(appdata.is_excluded(rel, patterns), rel)

    def test_what_this_device_never_syncs_never_lands_here(self) -> None:
        """A device whose list is older sends Flatpak's linker cache; this one keeps its own and doesn't echo it."""
        ta, tb = self.a.target("org.example.Kiln"), self.b.target("org.example.Kiln")
        self.fill(ta.folder)
        (ta.folder / ".ld.so").mkdir()
        (ta.folder / ".ld.so/ld.so.cache").write_bytes(b"x86_64 cache")
        (tb.folder / ".ld.so").mkdir(parents=True)
        (tb.folder / ".ld.so/ld.so.cache").write_bytes(b"aarch64 cache")
        self.a.appdata.patterns = [p for p in self.a.appdata.patterns if p != ".ld.so"]     # an older device
        self.assertEqual(self.a.appdata.sync_app(ta, quiet=True), "synced")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual((tb.folder / ".ld.so/ld.so.cache").read_bytes(), b"aarch64 cache")
        self.assertEqual((tb.folder / "data/documents/recipe.txt").read_text(), f"Bread\n{CANARY}\n")
        writes = self.b.hub.requests
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertLess(self.b.hub.requests - writes, 4, "nothing to send back")

    def test_an_app_removed_here_stays_removed(self) -> None:
        from types import SimpleNamespace
        from luma_connect_sync import apps
        from luma_connect_sync.sync import Sync
        record = {"kind": "flatpak", "id": "org.example.Kiln", "branch": "stable", "remote": "flathub",
                  "url": "https://dl.flathub.org/repo/", "hold": False, "class": "computer", "from": "dev-a"}
        other = {**record, "id": "org.example.Tide"}
        self.b.engine.save("apps", "flatpak:org.example.Kiln", record)
        self.b.engine.save("apps", "flatpak:org.example.Tide", other)
        installed = {"flatpak:org.example.Kiln", "flatpak:org.example.Tide"}
        fake = SimpleNamespace(engine=self.b.engine, local=self.b.local, hub=SimpleNamespace(device="dev-b"),
                               device_class="computer", emit=lambda *a: None, appdata=SimpleNamespace(info=lambda app: {}))
        fake._same = Sync._same
        fake._kv_prefix = lambda prefix: {k: self.b.local.get(k) for k in ("install:flatpak:org.example.Kiln",
                                                                            "install:flatpak:org.example.Tide") if self.b.local.get(k)}
        fake._install_state = lambda *a, **k: Sync._install_state(fake, *a, **k)
        fake._publish_presence = lambda *a: Sync._publish_presence(fake, *a)
        fake._apps_in_use = lambda records: Sync._apps_in_use(fake, records)
        fake._member_devices = lambda: None
        fake.settings = lambda: {"apps_follow": "on"}
        for method in ("_send_targets", "_targets", "_offer_used", "_kept_removed", "_android_instead", "_take_used"):
            setattr(fake, method, getattr(Sync, method).__get__(fake))
        installs = []
        with unittest.mock.patch("luma_connect_sync.apps_used.local_records", lambda *_a: {}), \
                unittest.mock.patch("luma_connect_sync.apps_used.present", lambda: set()), \
                unittest.mock.patch.object(apps, "local_records", return_value={}), \
                unittest.mock.patch.object(apps, "installed_names", side_effect=lambda: set(installed)), \
                unittest.mock.patch.object(apps, "listable_kinds", return_value={"flatpak", "store"}), \
                unittest.mock.patch.object(apps, "image_apps", return_value=set()), \
                unittest.mock.patch.object(apps, "install", side_effect=lambda value: installs.append(value["id"])):
            Sync.sync_apps(fake)
            self.assertEqual(self.b.local.get("install:flatpak:org.example.Kiln")["state"], "ready")
            installed.clear()                            # nothing readable at once: an unreadable installation
            Sync.sync_apps(fake)
            self.assertEqual((installs, self.b.local.get("install:flatpak:org.example.Kiln")["state"]), ([], "ready"))
            installed.add("flatpak:org.example.Tide")   # the person removed Kiln here
            Sync.sync_apps(fake)
            Sync.sync_apps(fake)
            self.assertEqual(installs, [], "never installed again on the device it was removed from")
            self.assertEqual(self.b.local.get("install:flatpak:org.example.Kiln")["state"], "removed")
            self.assertNotIn("org.example.Kiln", [row["app"] for row in Sync.restore(fake)])
            installed.add("flatpak:org.example.Kiln")   # installed here again by hand: it is the person's again
            Sync.sync_apps(fake)
            self.assertEqual(self.b.local.get("install:flatpak:org.example.Kiln")["state"], "ready")

    def test_restore_rows_name_the_source_and_the_size(self) -> None:
        ta, tb = self.a.target("org.example.Kiln"), self.b.target("org.example.Kiln")
        self.fill(ta.folder)
        self.assertEqual(self.a.appdata.sync_app(ta, quiet=True), "synced")
        self.assertEqual(self.b.appdata.sync_app(tb, quiet=True), "synced")
        expected = sum(p.stat().st_size for p in tb.folder.rglob("*") if p.is_file() and not p.is_symlink())
        self.assertEqual(self.b.appdata.info("org.example.Kiln")["total"], expected)
        # Sync.restore() reads the install record and the app's data state; no Hub needed.
        from types import SimpleNamespace
        from luma_connect_sync.sync import Sync
        installs = {"install:flatpak:org.example.Kiln": {"state": "ready", "id": "org.example.Kiln", "name": "Kiln", "kind": "flatpak",
                                                       "record": {"id": "org.example.Kiln", "from": "dev-a"}},
                    "install:flatpak:org.example.Tide": {"state": "installing", "id": "org.example.Tide", "kind": "flatpak",
                                                       "record": {"id": "org.example.Tide", "from": "dev-a"}}}
        data = {"org.example.Kiln": {"state": "restoring", "progress": 0.44, "total": 410}}
        fake = SimpleNamespace(_kv_prefix=lambda prefix: installs, appdata=SimpleNamespace(info=lambda app: data.get(app, {})))
        rows = {r["app"]: r for r in Sync.restore(fake)}
        self.assertEqual(rows["org.example.Kiln"], {"app": "org.example.Kiln", "name": "Kiln", "kind": "flatpak", "state": "restoring",
                                                    "progress": 0.44, "reason": "", "watching": False, "previous": False, "from": "dev-a", "bytes": 410})
        self.assertEqual((rows["org.example.Tide"]["state"], rows["org.example.Tide"]["bytes"], rows["org.example.Tide"]["from"]),
                         ("installing", None, "dev-a"))

    def test_state_says_set_up_member_and_name(self) -> None:
        """Settings reads these to choose between the recovery key and joining, and to name the device."""
        from types import SimpleNamespace
        from luma_connect_sync.sync import Sync
        b = self.device("ThinkPad")

        def state(dev):
            dev.account._state = None
            fake = SimpleNamespace(local=dev.local, account=dev.account, hub=dev.hub,
                                   settings=lambda: {"enabled": True, "categories": {}})
            return Sync.state(fake)

        # The account has Sync (self.a set it up); this device isn't in it yet. Before the person turns Sync on here,
        # GetState makes no Hub request at all, so it can't say; ProbeAccount (turning Sync on) asks once: it joins.
        if self.fake:
            before = self.fake.requests
            self.assertEqual((state(b)["set_up"], state(b)["member"], state(b)["device_name"]), (False, False, "ThinkPad"))
            self.assertEqual(self.fake.requests, before, "inert until turned on")
        probe = Sync.probe_account(SimpleNamespace(account=b.account, hub=b.hub))
        self.assertEqual(probe, {"set_up": True, "member": False})
        self.assertFalse(b.account.activated(), "a probe doesn't turn Sync on")
        self.assertTrue(state(self.a)["member"])
        self.joined(self.a, b)
        self.assertTrue(state(b)["member"])

    def test_apps_zone_union(self) -> None:
        self.a.engine.save("apps", "flatpak:org.example.One", {"kind": "flatpak", "id": "org.example.One", "from": "a"})
        self.b.engine.fetch("apps")
        ok, _ = self.b.engine.save("apps", "flatpak:org.example.Two", {"kind": "flatpak", "id": "org.example.Two", "from": "b"})
        self.assertTrue(ok)
        stale_ok, current = self.a.engine.save("apps", "flatpak:org.example.One", {"kind": "flatpak", "id": "org.example.One", "from": "a", "hold": True})
        self.assertTrue(stale_ok)
        self.a.engine.fetch("apps")
        self.assertEqual(set(self.a.engine.all("apps")), {"flatpak:org.example.One", "flatpak:org.example.Two"})


if __name__ == "__main__":
    unittest.main()
