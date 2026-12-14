# SPDX-License-Identifier: Apache-2.0
"""App data: a merge that isn't published, databases after a killed app, and devices whose never-sync lists differ."""
import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_stays as stays
import test_appdata_big_files as big
from luma_connect_sync import appdata
APP = big.APP


class Killed(BaseException):
    pass


class AppDataHistoriesTests(big.test_sync.Base):
    put, sync, at = big.BigFileTests.put, big.BigFileTests.sync, stays.StaysTests.at

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(appdata, "MAX_FILE", 1000), mock.patch.object(appdata, "dconf_paths", lambda _app: [])):
            patch.start()
            self.addCleanup(patch.stop)
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def heads(self, d):
        return d.engine.get(d.target(APP).zone, "head")[1]["snapshot"]

    def settles(self, rounds=6):
        applied, seen = [], []
        real = appdata.AppData.apply
        with mock.patch.object(appdata.AppData, "apply", lambda s, *a, **k: (applied.append(s.device), real(s, *a, **k))[1]):
            for _ in range(rounds):
                n = len(applied)
                self.sync(self.a, self.b)
                seen.append((len(applied) - n, self.heads(self.a)[:6]))
        self.assertEqual(seen[-1][0], 0, f"never settles: {seen}")

    def link(self, d, rel, to):
        p = self.at(d, rel); p.parent.mkdir(parents=True, exist_ok=True); p.symlink_to(to); return p

    def test_links_out_on_both(self):
        self.put(self.a, "data/list", b"1")
        self.link(self.a, "data/prefix/dosdevices/z:", "/")
        self.sync(self.a, self.b)
        self.link(self.b, "data/prefix/dosdevices/z:", "/")      # the app on B makes its own
        self.settles()

    def test_link_out_on_one(self):
        self.put(self.a, "data/list", b"1")
        self.link(self.a, "data/prefix/dosdevices/z:", "/")
        self.sync(self.a, self.b)
        self.put(self.b, "data/list", b"22")
        self.settles()

    def test_link_out_against_file(self):
        self.put(self.a, "data/list", b"1")
        l = self.link(self.a, "data/cur", "/usr")
        self.sync(self.a, self.b)
        self.put(self.b, "data/cur", b"B's")
        self.sync(self.b); self.sync(self.a); self.settles()

    def test_shm_left(self):
        self.put(self.a, "data/lib.db", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/lib.db-shm", b"shm")
        self.put(self.a, "data/lib.db", b"22")
        self.sync(self.a, self.b)
        self.assertEqual(self.at(self.b, "data/lib.db").read_bytes(), b"22")

    def test_link_where_large(self):
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        mine = self.put(self.b, "data/disk", b"x" * 5000)
        l = self.link(self.a, "data/disk", "list")
        self.sync(self.a, self.b, self.a)
        self.assertTrue(l.is_symlink(), "A's link deleted, nobody did that")
        self.assertTrue(mine.is_symlink())
        self.assertEqual([p.stat().st_size for p in self.root.rglob(".*.luma-sync-large/*")], [5000])

    def test_top_folder_read_only(self):
        self.put(self.a, "list", b"1"); self.sync(self.a, self.b)
        self.put(self.b, "cache/c", b"c"); self.put(self.a, "list", b"22")
        os.chmod(self.b.target(APP).folder, 0o555)
        self.sync(self.a, self.b, self.b)
        self.assertTrue(self.at(self.b, "cache/c").is_file())

    def test_cache_made_again_strands_the_others(self):
        self.put(self.a, "data/list", b"1"); self.sync(self.a, self.b)
        self.put(self.b, "cache/c", b"c"); self.put(self.b, "data/keyrings/k", b"secrets")
        self.put(self.a, "data/list", b"22"); self.sync(self.a)
        def killed(*a): raise Killed()
        with mock.patch.object(self.b.appdata, "_finish", killed), mock.patch.object(self.b.appdata, "_recover", lambda t: None):
            with self.assertRaises(Killed): self.sync(self.b)
        self.put(self.b, "cache/c", b"new")          # the app starts
        self.sync(self.b)
        self.assertTrue(self.at(self.b, "data/keyrings/k").is_file(), [str(p) for p in self.root.rglob("keyrings/k")])

    def test_shm_after_a_killed_app(self):
        """Real SQLite: the app on B is killed (flatpak apps usually are), its -shm stays; A then changes the database."""
        patch = mock.patch.object(appdata, "MAX_FILE", 1_000_000); patch.start(); self.addCleanup(patch.stop)
        killed = stays.StaysTests.killed_writer
        killed(self, self.at(self.a, "data/lib.sqlite"), 2, 50)
        self.sync(self.a, self.b)
        killed(self, self.at(self.b, "data/lib.sqlite"), 2, 50)
        self.sync(self.b)
        self.sync(self.a, self.b)                       # A has its own -shm: the update must arrive
        self.assertEqual(self.at(self.a, "data/lib.sqlite-wal").read_bytes(), self.at(self.b, "data/lib.sqlite-wal").read_bytes())

    def third(self):
        c = self.device("Third"); self.joined(self.a, c); return c

    def lists(self, d, *more):
        d.appdata.patterns = [*appdata.excludes(), *more]

    def edit(self, d, name, data):
        time.sleep(0.01); return self.put(d, name, data)

    def test_another_device_is_faster_after_a_merge(self):
        """A publishes while B applies its merge: B's own new file is in the next merge too."""
        self.put(self.a, "data/list", b"1"); self.sync(self.a, self.b)
        self.edit(self.a, "data/list", b"22"); self.sync(self.a)
        self.edit(self.b, "data/new", b"only on B")
        real, raced = self.b.appdata.apply, []

        def apply(*args, **kwargs):
            done = real(*args, **kwargs)
            if not raced:
                raced.append(1); self.edit(self.a, "data/list", b"333"); self.sync(self.a)
            return done
        with mock.patch.object(self.b.appdata, "apply", apply):
            self.sync(self.b)
        self.sync(self.a, self.b)
        for device in (self.a, self.b):
            self.assertEqual(self.at(device, "data/new").read_bytes(), b"only on B")
            self.assertEqual(self.at(device, "data/list").read_bytes(), b"333")

    def test_list_three_devices_delete(self):
        c = self.third()
        self.put(self.a, "data/list", b"1"); self.sync(self.a, self.b, c)
        self.lists(self.a, "*.foo")
        f = self.edit(self.b, "data/x.foo", b"B's"); self.sync(self.b, self.a)
        self.edit(self.a, "data/list", b"22"); self.sync(self.a, c, self.b)
        self.assertTrue(f.exists())
        self.edit(c, "data/list", b"333"); self.sync(c, self.b)
        self.assertTrue(f.exists(), "B's file deleted, nobody did that")

    def test_list_three_devices_old_content(self):
        c = self.third()
        self.put(self.b, "data/x.foo", b"v1"); self.put(self.b, "data/list", b"1"); self.sync(self.b, self.a, c)
        self.lists(self.a, "*.foo")
        self.edit(self.b, "data/x.foo", b"v2 of B"); self.sync(self.b, self.a)
        self.edit(self.a, "data/list", b"22"); self.sync(self.a, c, self.b)
        self.edit(c, "data/list", b"333"); self.sync(c, self.b)
        self.assertIn(b"v2 of B", [p.read_bytes() for p in self.root.rglob("x.foo")])

    def test_list_two_devices_settle(self):
        self.put(self.b, "data/x.foo", b"v1"); self.put(self.b, "data/d/y.foo", b"v1"); self.put(self.b, "data/list", b"1"); self.sync(self.b, self.a)
        self.lists(self.a, "*.foo")
        self.settles()
        self.edit(self.b, "data/x.foo", b"v2"); self.settles()
        shutil.rmtree(self.at(self.a, "data/d")); self.settles()
        self.at(self.b, "data/x.foo").unlink(); self.settles()
        self.assertTrue(self.at(self.a, "data/x.foo").exists() and self.at(self.b, "data/d/y.foo").exists())

    def test_publish_fails_after_a_merge(self):
        """The connection drops (or the service stops) between applying a merge and publishing it."""
        self.put(self.a, "data/list", b"1"); self.sync(self.a, self.b)
        self.edit(self.a, "data/list", b"22"); self.sync(self.a)
        self.edit(self.b, "data/new", b"only on B")
        with mock.patch.object(self.b.appdata, "publish", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError): self.sync(self.b)
        self.sync(self.b, self.a)
        self.assertIn(b"only on B", [p.read_bytes() for p in self.root.rglob("new")])

    def test_list_never_lands(self):
        self.lists(self.a, "*.foo", "jar"); c = self.third()
        self.put(self.b, "data/x.foo", b"B"); self.put(self.b, "data/jar/c", b"B"); self.put(self.a, "data/x.foo", b"A's own")
        self.put(self.b, "data/both", b"b"); self.put(self.a, "data/both", b"a")
        self.sync(self.b, self.a, c, self.b); self.edit(self.b, "data/x.foo", b"B2"); self.edit(c, "data/x.foo", b"C2"); self.edit(self.a, "data/both", b"a2")
        self.sync(self.b, c, self.a, self.b, c, self.a); self.settles()
        self.assertEqual(self.at(self.a, "data/x.foo").read_bytes(), b"A's own"); self.assertFalse(self.at(self.a, "data/jar").exists())
        self.assertEqual([p for p in self.a.appdata.versions_root.rglob("x.foo")], [])
        self.lists(self.a); self.sync(self.a, self.b, c); self.settles()          # the list shrinks again
        every = [p.read_bytes() for d in (self.a, self.b, c) for p in (d.target(APP).folder / "data/x.foo",
                 *(d.appdata.open_version(d.target(APP), row["id"]) / "data/x.foo" for row in d.appdata.versions(d.target(APP)))) if p.exists()]
        for data in (b"A's own", b"C2"): self.assertIn(data, every)
        self.assertEqual(self.at(self.a, "data/jar/c").read_bytes(), b"B")

    def test_list_folder_became_a_link(self):
        self.put(self.b, "data/d/y.foo", b"v1"); self.put(self.b, "data/list", b"1"); self.sync(self.b, self.a)
        self.lists(self.a, "*.foo")
        shutil.rmtree(self.at(self.a, "data/d")); self.link(self.a, "data/d", "list"); self.edit(self.a, "data/list", b"22")
        self.sync(self.a)
        for _ in range(2):
            try: self.sync(self.b)
            except Exception: pass
        self.assertEqual(self.at(self.b, "data/list").read_bytes(), b"22", "updates never arrive")

    def test_list_folder_became_a_file(self):
        self.put(self.b, "data/d/y.foo", b"v1"); self.put(self.b, "data/list", b"1"); self.sync(self.b, self.a)
        self.lists(self.a, "*.foo")
        shutil.rmtree(self.at(self.a, "data/d")); self.edit(self.a, "data/d", b"file"); self.edit(self.a, "data/list", b"22")
        self.sync(self.a)
        for _ in range(2):
            try: self.sync(self.b)
            except Exception as e: err = e
        self.assertEqual(self.at(self.b, "data/list").read_bytes(), b"22", "updates never arrive")

    def test_list_other_cpu_and_malformed(self):
        self.b.appdata.arch = "aarch64"
        elf = lambda m: b"ELF" + bytes(12) + m.to_bytes(2, "little") + b"z" * 40
        self.a.appdata.arch = "x86_64"
        self.put(self.a, "data/t.foo", elf(62)).chmod(0o755); self.put(self.a, "data/list", b"1"); self.sync(self.a, self.b)
        self.put(self.b, "data/t.foo", elf(183)).chmod(0o755); self.sync(self.b, self.a)
        self.lists(self.b, "*.foo"); self.edit(self.b, "data/list", b"22"); self.sync(self.b, self.a)
        self.assertEqual(self.at(self.a, "data/t.foo").read_bytes(), elf(62)); self.settles()


if __name__ == "__main__":
    unittest.main()
