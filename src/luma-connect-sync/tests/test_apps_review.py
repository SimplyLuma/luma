# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the adversarial review of Connect Sync for apps (connect-sync-apps-review-20261125.md).
One class per finding; each test failed on 463b4440."""
from __future__ import annotations

import fcntl
import json
import os
import random
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import apps_testkit as kit
from apps_harness import APP, DAY, AppsBase, Keys, value_of
from luma_connect_sync.apps_api import api as api_mod
from luma_connect_sync.apps_api import beneath, identity, metrics, model
from luma_connect_sync.apps_api import registry as reg
from luma_connect_sync.apps_api.limits import MAX_QUEUED_CALLS, ApiError, CallGate


class C1ReportsCarryNothingTheHubSees(AppsBase):
    def test_no_exact_usage_and_one_randomized_bucket(self):
        self.ready()
        for i in range(37):
            self.a.api.save(self.a.ctx(), "saves", [[f"s{i}", b"x" * 1000, ""]], {})
        self.a.sync()
        day = metrics.today()
        body = self.a.api.metrics.report_body(day, self.keys.owner, APP)
        self.assertEqual(body["v"], 2)
        self.assertNotIn("usage", body)
        self.assertEqual(set(body["estimate"]), {"field", "bucket"})
        self.assertIn(body["estimate"]["field"], metrics.LDP_FIELDS)
        self.assertTrue(0 <= body["estimate"]["bucket"] < metrics.LDP_BUCKETS)
        self.assertEqual(set(body["health"]), {"conflicts", "siblings_resolved", "too_many_siblings", "held_writes", "refusals", "errors"})
        self.assertTrue(set(body["health"]["refusals"]) <= set(metrics.API_REFUSALS))
        writes = {k: v for k, v in body["reads"].items() if k in metrics.WRITE_METHODS}
        self.assertEqual(writes, {}, "calls that make Hub writes are never reported exactly")

    def test_randomized_response_is_unbiased_and_bounded(self):
        rng = random.Random(7)
        truth = [3] * 3000 + [8] * 1000                 # 75 % of devices in bucket 3, 25 % in bucket 8
        counts = [0] * metrics.LDP_BUCKETS
        for bucket in truth:
            counts[metrics.randomized_response(bucket, rng=rng)] += 1
        estimate = metrics.ldp_estimate(counts)
        self.assertAlmostEqual(estimate[3] / len(truth), 0.75, delta=0.06)
        self.assertAlmostEqual(estimate[8] / len(truth), 0.25, delta=0.06)
        p = metrics.math.exp(metrics.LDP_EPSILON) / (metrics.math.exp(metrics.LDP_EPSILON) + metrics.LDP_BUCKETS - 1)
        q = 1 / (metrics.math.exp(metrics.LDP_EPSILON) + metrics.LDP_BUCKETS - 1)
        self.assertAlmostEqual(p / q, metrics.math.exp(metrics.LDP_EPSILON))   # no report is more than e^eps likelier from one device

    def test_buckets_are_coarse(self):
        self.assertEqual([metrics.ldp_bucket(v) for v in (0, 1, 3, 4, 15, 16, 1000, 10**12)], [0, 1, 1, 2, 2, 3, 5, 15])

    def test_luma_version_is_coarse(self):
        self.assertEqual(metrics.coarse_version("44.20261124.3"), "44.2026w48")
        self.assertEqual(metrics.coarse_version("44"), "44")
        self.assertEqual(metrics.coarse_version("weird/../"), "0")


class H1OffIsNotAbandoned(AppsBase):
    def test_an_app_switched_off_for_31_days_keeps_its_data(self):
        self.ready()
        self.a.api.save(self.a.ctx(), "saves", [["s", b"keep me", ""]], {})
        self.a.sync()
        self.b.sync()
        self.a.cycle.set_enabled(self.keys.owner, APP, False)
        later = lambda: int(time.time() * 1000) + 31 * DAY  # noqa: E731
        for device in (self.a, self.b):
            device.api.wall = later
        self.publish(expires_in=60 * DAY)
        self.refresh()
        self.a.sync()
        self.b.sync()
        self.assertTrue(any((z.get("owner") or "").startswith("t") for acct in self.fake.accounts.values() for z in acct["zones"].values()),
                        "nothing was purged")

    def test_installed_is_refreshed_whatever_the_sync_state(self):
        self.ready(self.a)
        self.a.ctx()
        self.a.sync()
        self.a.permissions.set("luma", "sync", APP, ["off"])
        record = self.a.api.directory.get(self.keys.owner, APP)
        before = record["devices"][self.a.dev.hub.device]["t"]
        self.a.api.wall = lambda: int(time.time() * 1000) + 2 * DAY
        self.a.sync()
        record = self.a.api.directory.get(self.keys.owner, APP)
        self.assertGreater(record["devices"][self.a.dev.hub.device]["t"], before)
        self.assertTrue(record["devices"][self.a.dev.hub.device]["on"])

    def test_installed_nowhere_for_31_days_is_abandoned(self):
        self.ready()
        self.a.api.save(self.a.ctx(), "saves", [["s", b"x", ""]], {})
        self.a.sync()
        self.b.sync()
        for device in (self.a, self.b):
            del device.installed[APP]
            device.sync()
            device.sync()                            # two cycles without it (review L7)
        later = lambda: int(time.time() * 1000) + 31 * DAY  # noqa: E731
        self.a.api.wall = later
        self.publish(expires_in=60 * DAY)
        self.refresh(self.a)
        self.a.sync()
        self.assertFalse(any((z.get("owner") or "").startswith("t") for acct in self.fake.accounts.values() for z in acct["zones"].values()))


class H2AssetIdsAreNeverPaths(AppsBase):
    def test_a_member_device_cant_write_outside_the_store(self):
        from luma_connect_sync.apps_api import directory as dirmod
        self.ready()
        v = self.b.api.save(self.b.ctx(), "saves", [["slot", b"m", ""]], {})[0]["record"]["version"]
        self.b.api.put_asset(self.b.ctx(), "saves", "slot", "x", self.memfd(b"payload"), v, {})
        self.b.sync()
        # b turns hostile: it writes the record again, straight to the Hub, with a path for the asset's id.
        zone = self.b.dev.engine.zone(dirmod.zone_label(self.keys.owner, APP, "saves"), create=False)["zone"]
        row = self.b.ctx().store.row("saves", "slot")
        hostile = json.loads(json.dumps(row["hub"]))
        escape = self.root / "escaped"
        hostile[0]["a"]["x"]["id"] = os.path.relpath(escape, self.a.ctx().store.folder / "files")
        saved, *_ = self.b.dev.engine.write(zone, "slot", model.record_body(hostile), row["hub_version"], pad=True)
        self.assertTrue(saved)
        self.a.sync()
        self.assertFalse(escape.exists(), "nothing written outside the store")
        self.assertIsNone(self.a.api.get(self.a.ctx(), "saves", "slot"), "the forged version is dropped")
        self.assertFalse(model.parse_record(model.record_body(hostile)))

    def test_malformed_asset_fields_drop_the_version(self):
        good = {"i": "a" * 32, "v": "", "w": "dev", "t": 1, "c": 0, "x": [],
                "a": {"n": {"id": "b" * 32, "s": 3, "h": "c" * 64, "salt": "A" * 22, "o": False, "p": ["d" * 64], "f": []}}}
        self.assertEqual(len(model.parse_record({"k": 1, "vs": [good]})), 1)
        for change in ({"s": -1}, {"h": "zz"}, {"salt": "../x"}, {"p": ["../" + "d" * 61]}, {"id": "B" * 32}, {"o": "yes"}):
            bad = json.loads(json.dumps(good))
            bad["a"]["n"].update(change)
            self.assertEqual(model.parse_record({"k": 1, "vs": [bad]}), [], change)
        for name in ("a\x00b", "x" * 256):
            bad = json.loads(json.dumps(good))
            bad["a"] = {name: good["a"]["n"]}
            self.assertEqual(model.parse_record({"k": 1, "vs": [bad]}), [], repr(name))

    def test_a_symlink_in_the_store_is_never_followed(self):
        self.ready(self.a)
        store = self.a.ctx().store
        target = self.root / "outside"
        target.write_bytes(b"secret")
        os.symlink(target, store.folder / "files" / ("e" * 32))
        store.add_file("e" * 32, 6, "0" * 64, "cache")
        self.assertIsNone(store.file("e" * 32))
        with self.assertRaises(OSError):
            store.open_file("e" * 32)


class M1TokenKeys(AppsBase):
    def setUp(self):
        super().setUp()
        self.ready(self.a)

    def snapshot(self, keys):
        snap = self.a.api.registry.current()
        snap.tokens = {"issuer": "hub.simplyluma.com", "keys": keys}
        return snap

    def test_a_key_seen_for_less_than_a_week_is_not_used(self):
        self.a.api.metrics._put_kv("token_keys_seen", {})
        self.assertEqual(self.a.api.metrics.eligible_keys(self.a.api.registry.current()), [])

    def test_more_than_two_keys_or_a_short_key_are_refused(self):
        now = int(time.time() * 1000)
        key = dict(self.a.api.registry.current().tokens["keys"][0])
        many = [{**key, "id": f"{i:064x}"} for i in range(3)]
        self.a.api.metrics._put_kv("token_keys_seen", {k["id"]: now - 8 * DAY for k in many})
        self.assertEqual(self.a.api.metrics.eligible_keys(self.snapshot(many)), [])
        short = [{**key, "not_after": key["not_before"] + 10 * DAY}]
        self.assertEqual(self.a.api.metrics.eligible_keys(self.snapshot(short)), [])

    def test_a_new_key_must_overlap_the_last_one_used(self):
        now = int(time.time() * 1000)
        key = dict(self.a.api.registry.current().tokens["keys"][0])
        self.a.api.metrics._put_kv("token_key_last", {"id": "f" * 64, "not_after": key["not_before"] - DAY})
        self.a.api.metrics._put_kv("token_keys_seen", {key["id"]: now - 8 * DAY})
        self.assertEqual(self.a.api.metrics.eligible_keys(self.snapshot([key])), [])


class M2ReportsSpreadOut(AppsBase):
    def test_overdue_reports_are_rescheduled_not_sent_together(self):
        self.ready(self.a)
        m = self.a.api.metrics
        for app in ("org.example.One", "org.example.Two", "org.example.Three"):
            m.db.execute("INSERT INTO reports VALUES(?,?,?,?,?,0)", ("2026-11-20", self.keys.owner, app, time.time() - 7200, "due"))
        self.assertEqual(m.due(), [])
        dues = [r[0] for r in m.db.execute("SELECT due FROM reports").fetchall()]
        self.assertTrue(all(d > time.time() for d in dues))
        self.assertGreater(max(dues) - min(dues), 1, "each gets its own time")


class M6OneBadEntryDoesntFreezeTheRegistry(unittest.TestCase):
    def test_bad_entries_and_keys_are_skipped(self):
        body = json.loads((Path(__file__).parent / "vectors/apps-registry/registry.json").read_text())
        body["apps"].append({"owner": "not an owner", "app": "x", "state": "approved"})
        body["apps"][1]["keys"] = ["AAAA"]          # the revoked entry's key is unreadable: the revocation still holds
        body["tokens"]["keys"].append({"id": "nope"})
        snap = reg.parse(json.dumps(body).encode())
        self.assertEqual(len(snap.apps), 3)
        notes = snap.entries_for("org.example.Notes")[0]
        self.assertEqual((notes["state"], notes["purge"], notes["fingerprints"]), ("revoked", True, frozenset()))
        self.assertEqual(len(snap.tokens["keys"]), 1)


class M7Load(AppsBase):
    def test_the_gate_refuses_before_any_work(self):
        gate = CallGate()
        for _ in range(MAX_QUEUED_CALLS):
            gate.enter("k")
        with self.assertRaises(ApiError) as caught:
            gate.enter("k")
        self.assertEqual(caught.exception.limit, "in_flight")

    def test_usage_totals_match_a_full_count(self):
        self.ready()
        rng = random.Random(3)
        ctx = self.a.ctx()
        versions = {}
        for i in range(60):
            name = f"r{rng.randrange(15)}"
            if rng.random() < 0.2 and name in versions:
                self.a.api.delete(ctx, "saves", [[name, versions.pop(name)]])
            else:
                out = self.a.api.save(ctx, "saves", [[name, os.urandom(rng.randrange(1, 3000)), versions.get(name, "")]], {})[0]
                versions[name] = out["record"]["version"]
        self.a.sync()
        store = ctx.store
        fast = store.usage()
        store.recount()
        self.assertEqual(fast, store.usage())

    def test_seen_is_not_written_on_every_call(self):
        self.ready(self.a)
        store = self.a.ctx().store
        first = store.meta("seen")
        self.a.ctx()
        self.assertEqual(store.meta("seen"), first)


class M8MetainfoIsReadSafely(AppsBase):
    def test_a_link_to_dev_zero_or_a_fifo_is_not_read(self):
        caller = self.a.install()
        folder = caller.app_path / "share/metainfo"
        folder.mkdir(parents=True)
        os.symlink("/dev/zero", folder / f"{APP}.metainfo.xml")
        os.mkfifo(folder / f"{APP}.appdata.xml")
        started = time.monotonic()
        self.assertEqual(api_mod.app_version(caller), "0")
        self.assertLess(time.monotonic() - started, 2)


class M9OpenCopies(AppsBase):
    def test_a_large_asset_opens_as_a_private_file_not_memory(self):
        self.ready(self.a)
        v = self.a.api.save(self.a.ctx(), "saves", [["slot", b"m", ""]], {})[0]["record"]["version"]
        big = os.urandom(5 * 1024 * 1024)
        self.a.api.put_asset(self.a.ctx(), "saves", "slot", "big", self.memfd(big), v, {})
        state, _info, fd = self.a.api.open_asset(self.a.ctx(), "saves", "slot", "big", "")
        try:
            self.assertEqual(state, "here")
            self.assertIsNone(_seals(fd), "not a memfd")
            self.assertEqual(os.fstat(fd).st_nlink, 0, "an unnamed file")
            self.assertEqual(os.pread(fd, 16, 0), big[:16])
            with self.assertRaises(OSError):
                os.write(fd, b"x")
        finally:
            os.close(fd)

    def test_open_bytes_are_capped(self):
        self.ready(self.a)
        v = self.a.api.save(self.a.ctx(), "saves", [["slot", b"m", ""]], {})[0]["record"]["version"]
        self.a.api.put_asset(self.a.ctx(), "saves", "slot", "x", self.memfd(b"y" * 1000), v, {})
        from luma_connect_sync.apps_api.limits import Bucket
        self.a.api.open_budget[self.a.ctx().store.key] = Bucket(3600.0, 1500.0)
        fd = self.a.api.open_asset(self.a.ctx(), "saves", "slot", "x", "")[2]
        os.close(fd)
        with self.assertRaises(ApiError) as caught:
            self.a.api.open_asset(self.a.ctx(), "saves", "slot", "x", "")
        self.assertEqual(caught.exception.limit, "open_bytes")


class L1LocalQuotas(AppsBase):
    def test_reads_create_no_zone_and_writes_check_the_zone_limit(self):
        self.publish([self.entry(limits={"zones": 1}, labels=["saves", "library"])])
        self.ready(self.a)
        ctx = self.a.ctx()
        self.a.api.get(ctx, "library", "x")
        self.a.api.fetch_changes(ctx, "library", "", 10)
        self.assertEqual(ctx.store.labels(), [])
        self.a.api.save(ctx, "saves", [["s", b"x", ""]], {})
        with self.assertRaises(ApiError) as caught:
            self.a.api.save(ctx, "library", [["s", b"x", ""]], {})
        self.assertEqual(caught.exception.limit, "zones")

    def test_revoked_local_writes_are_bounded_and_held_bytes_capped(self):
        self.publish([self.entry(state="suspended", limits={"records": 1})])
        self.ready(self.a)
        ctx = self.a.ctx()
        self.assertEqual(self.a.api.save(ctx, "saves", [["a", b"x", ""]], {})[0]["outcome"], "local")
        with self.assertRaises(ApiError):
            self.a.api.save(ctx, "saves", [["b", b"x", ""]], {})
        from luma_connect_sync.apps_api import api as a
        old = a.MAX_HELD_PER_APP
        a.MAX_HELD_PER_APP = 10
        try:
            v = self.a.api.get(ctx, "saves", "a")["version"]
            with self.assertRaises(ApiError) as caught:
                self.a.api.put_asset(ctx, "saves", "a", "rom", self.memfd(b"x" * 100), v, {"on_demand": True})
            self.assertEqual(caught.exception.limit, "held_bytes")
            self.assertEqual(os.listdir(ctx.store.folder / "files"), [], "refused before a byte was copied")
        finally:
            a.MAX_HELD_PER_APP = old


class L2L3RegistryFloor(unittest.TestCase):
    def test_a_lost_state_file_cant_allow_a_rollback(self):
        folder = Path(tempfile.mkdtemp())
        vectors = Path(__file__).parent / "vectors/apps-registry"
        r = reg.Registry(folder, public_key=(vectors / "registry.pub").read_text(), seed=None)
        now = json.loads((vectors / "expected.json").read_text())["now_for_checks"]
        r.accept((vectors / "registry.json").read_bytes(), (vectors / "registry.json.minisig").read_bytes(), now)
        (folder / "state.json").write_text("{tor")
        r2 = reg.Registry(folder, public_key=(vectors / "registry.pub").read_text(), seed=None)
        with self.assertRaises(reg.RegistryError):
            r2.accept((vectors / "invalid/older/registry.json").read_bytes(), (vectors / "invalid/older/registry.json.minisig").read_bytes(), now)

    def test_the_floor_belongs_to_its_key(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "state.json").write_text(json.dumps({"highest": 10**9, "key": "00" * 8}))
        vectors = Path(__file__).parent / "vectors/apps-registry"
        r = reg.Registry(folder, public_key=(vectors / "registry.pub").read_text(), seed=None)
        now = json.loads((vectors / "expected.json").read_text())["now_for_checks"]
        snap = r.accept((vectors / "registry.json").read_bytes(), (vectors / "registry.json.minisig").read_bytes(), now)
        self.assertEqual(snap.version, 412, "a floor from another key doesn't block this one")


class L4NoWritesForUnknownRevokedApps(AppsBase):
    def test_a_revoked_app_this_account_never_used_writes_nothing(self):
        self.publish([self.entry(), self.entry(owner=self.keys.other_owner, app="org.example.Never", state="revoked", purge=True,
                                               keys=[kit.b64url(self.keys.other["key"])])])
        self.ready(self.a)
        self.a.sync()
        self.assertIsNone(self.a.api.directory.get(self.keys.other_owner, "org.example.Never"))


class M10PurgeNeedsTwoRegistries(AppsBase):
    def zones_left(self) -> int:
        return sum(1 for acct in self.fake.accounts.values() for z in acct["zones"].values() if (z.get("owner") or "").startswith("t"))

    def test_a_purge_waits_for_a_second_registry_twelve_hours_later(self):
        self.ready()
        self.a.api.save(self.a.ctx(), "saves", [["s", b"x", ""]], {})
        self.a.sync()
        self.publish([self.entry(state="revoked", purge=True)])
        self.refresh()
        self.a.sync()
        self.assertEqual(self.a.ctx().status, "revoked", "stopped at once")
        self.assertGreater(self.zones_left(), 0, "but nothing deleted on one registry")
        self.publish([self.entry(state="revoked", purge=True)], issued_offset=2 * 3_600_000)
        self.refresh()
        self.a.sync()
        self.assertGreater(self.zones_left(), 0, "a second registry only 2 hours later isn't enough")
        self.publish([self.entry(state="revoked", purge=True)], issued_offset=13 * 3_600_000)
        self.refresh()
        self.a.sync()
        self.assertEqual(self.zones_left(), 0, "two registries 13 hours apart: purged")

    def test_a_purge_withdrawn_in_between_never_happens(self):
        self.ready()
        self.a.api.save(self.a.ctx(), "saves", [["s", b"x", ""]], {})
        self.a.sync()
        self.publish([self.entry(state="revoked", purge=True)])
        self.refresh()
        self.a.sync()
        self.publish([self.entry(state="suspended")], issued_offset=6 * 3_600_000)
        self.refresh()
        self.a.sync()
        self.publish([self.entry(state="revoked", purge=True)], issued_offset=13 * 3_600_000)
        self.refresh()
        self.a.sync()
        self.assertGreater(self.zones_left(), 0, "the count starts again after a registry without the purge")


class L7RemovalIsCareful(AppsBase):
    def test_one_miss_or_an_unreadable_installation_removes_nothing(self):
        self.ready(self.a)
        self.a.api.save(self.a.ctx(), "saves", [["s", b"x", ""]], {})
        self.a.sync()
        del self.a.installed[APP]
        self.a.sync()
        self.assertEqual(len(self.a.api.known_stores()), 1, "one miss keeps the store")
        self.a.cycle.installed = lambda: None
        self.a.sync()
        self.assertEqual(len(self.a.api.known_stores()), 1, "unreadable installations keep it too")

    def test_local_only_versions_survive_removal(self):
        self.publish([self.entry(state="suspended")])
        self.ready(self.a)
        self.a.api.save(self.a.ctx(), "saves", [["mine", b"keep", ""]], {})
        del self.a.installed[APP]
        self.a.sync()
        self.a.sync()
        store = self.a.api.store(self.keys.owner, APP)
        self.assertEqual(value_of({"value": model.unb64(store.view(store.row("saves", "mine"))[0]["v"])}), b"keep")


class L10Sha1Refused(unittest.TestCase):
    def test_a_sha1_signature_does_not_verify(self):
        keys = Keys.get()
        commit = kit.make_commit(APP)
        with tempfile.NamedTemporaryFile() as f:
            f.write(commit)
            f.flush()
            sig = keys.gpg.run("--local-user", keys.other["primary"], "--digest-algo", "SHA1", "--detach-sign", "--output", "-", f.name)
        c = identity.Commit(commit, [sig], [f"app/{APP}/x86_64/stable"], APP)
        self.assertEqual(identity.verify_signatures(c, keys.other["key"]), [])
        good = keys.gpg.sign(keys.other["primary"], commit)
        self.assertEqual(identity.verify_signatures(identity.Commit(commit, [good], [], APP), keys.other["key"]), [keys.other["primary"]])


def _seals(fd: int):
    try:
        return fcntl.fcntl(fd, fcntl.F_GET_SEALS)
    except OSError:
        return None


if __name__ == "__main__":
    unittest.main()
