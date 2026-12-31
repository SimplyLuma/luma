# SPDX-License-Identifier: Apache-2.0
"""Isolated regression tests for package-owned legacy-file migration."""
import importlib.machinery
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PLATFORM = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-reatoll-migrate-stale"
RMTFS = ROOT / "src/rmtfs-reatoll/luma-rmtfs-migrate-stale"


def load_migration(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run_migration(script, root, *args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-B", str(script), "--root", str(root), *args],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def put(root, relative, text="legacy\n", mode=0o600):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def backups(self, kind):
        parent = self.root / "var/lib/luma-reatoll-migration" / kind
        return list(parent.iterdir()) if parent.exists() else []

    def test_platform_dry_run_changes_nothing(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        result = run_migration(PLATFORM, self.root, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would back up and remove /etc/systemd/system/luma-boot-logger.service", result.stdout)
        self.assertTrue(legacy.exists())
        self.assertEqual(self.backups("platform"), [])

    def test_platform_backs_up_files_and_symlinks_then_is_idempotent(self):
        relative = "etc/systemd/system/luma-boot-logger.service"
        legacy = put(self.root, relative, "root-only legacy\n", 0o600)
        wants_relative = "etc/systemd/system/multi-user.target.wants/luma-boot-logger.service"
        wants = self.root / wants_relative
        wants.parent.mkdir(parents=True, exist_ok=True)
        wants.symlink_to("/etc/systemd/system/luma-boot-logger.service")
        unrelated = put(self.root, "etc/systemd/system/administrator.service", "keep\n")
        unrelated_dropin = put(
            self.root,
            "etc/systemd/system/fprintd.service.d/99-administrator.conf",
            "keep\n",
        )

        result = run_migration(PLATFORM, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(legacy))
        self.assertFalse(os.path.lexists(wants))
        self.assertEqual(unrelated.read_text(), "keep\n")
        self.assertEqual(unrelated_dropin.read_text(), "keep\n")
        backups = self.backups("platform")
        self.assertEqual(len(backups), 1)
        saved = backups[0] / relative
        self.assertEqual(saved.read_text(), "root-only legacy\n")
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        saved_wants = backups[0] / wants_relative
        self.assertTrue(saved_wants.is_symlink())
        self.assertEqual(
            os.readlink(saved_wants), "/etc/systemd/system/luma-boot-logger.service"
        )

        again = run_migration(PLATFORM, self.root)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("no known legacy paths present", again.stdout)
        self.assertEqual(len(self.backups("platform")), 1)

    def test_backup_failure_removes_nothing(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        directory = self.root / "etc/systemd/system/luma-cal-stage.service"
        directory.mkdir(parents=True)
        (directory / "unexpected").write_text("keep\n")
        result = run_migration(PLATFORM, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing unexpected legacy directory", result.stderr)
        self.assertTrue(legacy.exists(), "phase 2 must not start after a backup failure")
        self.assertTrue((directory / "unexpected").exists())
        self.assertNotIn("removed /", result.stdout)

    def test_backup_parent_symlink_is_refused(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        outside = self.root / "outside"
        outside.mkdir()
        parent = self.root / "var/lib/luma-reatoll-migration"
        parent.parent.mkdir(parents=True, exist_ok=True)
        parent.symlink_to(outside, target_is_directory=True)
        result = run_migration(PLATFORM, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup parent contains a symlink", result.stderr)
        self.assertTrue(legacy.exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_rmtfs_migration_is_separately_scoped(self):
        first = "etc/rmtfs.service.d/10-oppostanvbk.conf"
        second = "etc/systemd/system/rmtfs.service.d/10-oppostanvbk.conf"
        put(self.root, first, "old override\n")
        put(self.root, second, "old standard override\n")
        unrelated = put(self.root, "etc/rmtfs.service.d/99-administrator.conf", "keep\n")
        platform_file = put(self.root, "etc/systemd/system/luma-boot-logger.service", "keep\n")
        result = run_migration(RMTFS, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / first).exists())
        self.assertFalse((self.root / second).exists())
        self.assertEqual(unrelated.read_text(), "keep\n")
        self.assertEqual(platform_file.read_text(), "keep\n")
        backups = self.backups("rmtfs")
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / first).read_text(), "old override\n")
        self.assertEqual((backups[0] / second).read_text(), "old standard override\n")

    def test_every_allowlisted_platform_path_is_backed_up(self):
        module = load_migration(PLATFORM, "migration_all_paths")
        self.assertEqual(len(module.LEGACY_PATHS), len(set(module.LEGACY_PATHS)))
        expected = {}
        for index, relative in enumerate(module.LEGACY_PATHS):
            text = f"legacy-{index}\n"
            expected[relative] = text
            put(self.root, relative, text)
        result = run_migration(PLATFORM, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        backups = self.backups("platform")
        self.assertEqual(len(backups), 1)
        for relative, text in expected.items():
            self.assertFalse(os.path.lexists(self.root / relative), relative)
            self.assertEqual((backups[0] / relative).read_text(), text, relative)

    def test_final_symlink_target_outside_root_survives(self):
        relative = "etc/systemd/system/luma-wifi-mac.service"
        with tempfile.TemporaryDirectory() as other:
            target = Path(other) / "target"
            target.write_text("do not delete\n")
            link = self.root / relative
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
            result = run_migration(PLATFORM, self.root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(os.path.lexists(link))
            self.assertEqual(target.read_text(), "do not delete\n")
            saved = self.backups("platform")[0] / relative
            self.assertTrue(saved.is_symlink())
            self.assertEqual(os.readlink(saved), str(target))

    def test_source_parent_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "outside"
            outside.mkdir()
            target = outside / "luma-boot-logger.service"
            target.write_text("outside\n")
            (self.root / "etc/systemd").mkdir(parents=True)
            (self.root / "etc/systemd/system").symlink_to(
                outside, target_is_directory=True
            )
            result = run_migration(PLATFORM, self.root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("escapes migration root", result.stderr)
            self.assertEqual(target.read_text(), "outside\n")
            self.assertEqual(self.backups("platform"), [])

    def test_fifo_is_refused_before_any_unlink(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        fifo = self.root / "etc/systemd/system/multi-user.target.wants/luma-boot-logger.service"
        fifo.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(fifo)
        result = run_migration(PLATFORM, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing unexpected legacy file type", result.stderr)
        self.assertTrue(legacy.exists())
        self.assertTrue(os.path.lexists(fifo))
        self.assertNotIn("removed /", result.stdout)

    def test_group_writable_backup_parent_is_refused(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        parent = self.root / "var/lib/luma-reatoll-migration/platform"
        parent.mkdir(parents=True)
        parent.chmod(0o777)
        result = run_migration(PLATFORM, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("group/world writable", result.stderr)
        self.assertTrue(legacy.exists())
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o777)

    def test_var_lib_symlink_is_refused(self):
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service")
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "var").mkdir()
        (self.root / "var/lib").symlink_to(outside, target_is_directory=True)
        result = run_migration(PLATFORM, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup parent contains a symlink", result.stderr)
        self.assertTrue(legacy.exists())

    def test_inode_replacement_after_backup_aborts_unlink(self):
        module = load_migration(PLATFORM, "migration_inode_check")
        legacy = put(self.root, "etc/systemd/system/luma-boot-logger.service", "original\n")
        original_backup = module.backup_one

        def replace_after_backup(root, source, destination):
            metadata = original_backup(root, source, destination)
            source.write_text("replacement\n")
            return metadata

        old_umask = os.umask(0o077)
        try:
            with mock.patch.object(module, "backup_one", side_effect=replace_after_backup), \
                    mock.patch.object(sys, "argv", [str(PLATFORM), "--root", str(self.root)]):
                with self.assertRaisesRegex(RuntimeError, "changed during migration"):
                    module.main()
        finally:
            os.umask(old_umask)
        self.assertEqual(legacy.read_text(), "replacement\n")
        saved = self.backups("platform")[0] / "etc/systemd/system/luma-boot-logger.service"
        self.assertEqual(saved.read_text(), "original\n")

    def test_directory_fsync_precedes_first_unlink(self):
        module = load_migration(PLATFORM, "migration_fsync_order")
        put(self.root, "etc/systemd/system/luma-boot-logger.service")
        events = []
        original_fsync = module.fsync_directory
        original_unlink = Path.unlink

        def tracked_fsync(path):
            events.append(("fsync", path))
            return original_fsync(path)

        def tracked_unlink(path):
            events.append(("unlink", path))
            return original_unlink(path)

        old_umask = os.umask(0o077)
        try:
            with mock.patch.object(module, "fsync_directory", side_effect=tracked_fsync), \
                    mock.patch.object(Path, "unlink", new=tracked_unlink), \
                    mock.patch.object(sys, "argv", [str(PLATFORM), "--root", str(self.root)]):
                self.assertEqual(module.main(), 0)
        finally:
            os.umask(old_umask)
        kinds = [kind for kind, _ in events]
        self.assertIn("fsync", kinds)
        self.assertIn("unlink", kinds)
        self.assertLess(kinds.index("fsync"), kinds.index("unlink"))

    def test_payload_canaries_and_allowlist_intersection(self):
        for path in (
            ROOT / "packaging/rpm/luma-reatoll-platform.spec",
            ROOT / "packaging/rpm/rmtfs-reatoll.spec",
            ROOT / "scripts/mobile/build-reatoll-platform.sh",
            ROOT / "scripts/mobile/build-rmtfs-reatoll.sh",
        ):
            text = path.read_text()
            self.assertIn("migration_dry_run", text, str(path))
            self.assertIn("would back up and remove /", text, str(path))
            self.assertIn("grep -q '^would back up and remove /'", text, str(path))
            self.assertIn("overlaps", text, str(path))

        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            shutil.copytree(
                ROOT / "src/luma-reatoll-platform/root",
                payload,
                symlinks=True,
                dirs_exist_ok=True,
            )
            (payload / "usr/bin").mkdir(parents=True, exist_ok=True)
            shutil.copy2(RMTFS, payload / "usr/bin/luma-rmtfs-migrate-stale")
            dropin = payload / "usr/lib/systemd/system/rmtfs.service.d/10-oppostanvbk.conf"
            dropin.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "src/rmtfs-reatoll/rmtfs.service.d/10-oppostanvbk.conf", dropin)

            for script in (PLATFORM, RMTFS):
                module = load_migration(script, f"payload_intersection_{script.stem}")
                selected = [
                    relative for relative in module.LEGACY_PATHS
                    if os.path.lexists(payload / relative)
                ]
                self.assertEqual(selected, [], script)
                result = run_migration(script, payload, "--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("would back up and remove /", result.stdout)

            # Positive control: the same intersection must detect a legacy file.
            put(payload, "etc/systemd/system/luma-boot-logger.service")
            module = load_migration(PLATFORM, "payload_intersection_positive")
            selected = [
                relative for relative in module.LEGACY_PATHS
                if os.path.lexists(payload / relative)
            ]
            self.assertIn("etc/systemd/system/luma-boot-logger.service", selected)
            result = run_migration(PLATFORM, payload, "--dry-run")
            self.assertIn("would back up and remove /", result.stdout)

    def test_rmtfs_payload_check_uses_the_spec_sbindir(self):
        script = (ROOT / "scripts/mobile/build-rmtfs-reatoll.sh").read_text()
        self.assertIn("sbindir=$(rpm --eval '%{_sbindir}')", script)
        self.assertIn('binary=$payload_dir$sbindir/rmtfs-reatoll', script)
        self.assertIn('"$payload_dir$sbindir/luma-rmtfs-migrate-stale"', script)
        self.assertNotIn('"$payload_dir/usr/sbin/luma-rmtfs-migrate-stale"', script)


if __name__ == "__main__":
    unittest.main()
