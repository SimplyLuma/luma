# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the first-boot oneshot and extended cleanup helper."""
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

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PLATFORM = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-reatoll-migrate-stale"
RMTFS = ROOT / "src/rmtfs-reatoll/luma-rmtfs-migrate-stale"
EXTENDED = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-reatoll-etc-cleanup-extended"
UNIT = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system/luma-reatoll-etc-cleanup.service"
PRESET = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system-preset/90-luma-reatoll.preset"
WANTS = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system/multi-user.target.wants/luma-reatoll-etc-cleanup.service"
PLATFORM_SPEC = ROOT / "packaging/rpm/luma-reatoll-platform.spec"
RMTFS_SPEC = ROOT / "packaging/rpm/rmtfs-reatoll.spec"

# Intentional admin masks from audit section 1.4.4 — must NEVER be cleaned.
INTENTIONAL_MASKS = (
    "etc/systemd/system/firewalld.service",
    "etc/systemd/system/greenboot-healthcheck.service",
    "etc/systemd/system/luma-app-baseline.service",
    "etc/systemd/system/luma-app-baseline-bundles.service",
    "etc/systemd/system/luma-app-baseline-fetch.service",
    "etc/systemd/system/luma-device-layer.service",
    "etc/systemd/system/luma-greenboot-fallback.service",
    "etc/systemd/system/luma-ssc-sensor-ready.service",
    "etc/systemd/system/luma-update-check.service",
    "etc/systemd/system/luma-updated.service",
    "etc/systemd/system/luma-updated.timer",
    "etc/systemd/system/plymouth-start.service",
)


def load_helper(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run_helper(script, root, *args):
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


def put_symlink(root, relative, target):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


class ExtendedCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def backups(self):
        parent = self.root / "var/lib/luma-reatoll-migration" / "etc-cleanup"
        return list(parent.iterdir()) if parent.exists() else []

    def test_extended_dry_run_changes_nothing(self):
        legacy = put(self.root, "etc/systemd/system/luma-gdm-autostart.service")
        result = run_helper(EXTENDED, self.root, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "would back up and remove /etc/systemd/system/luma-gdm-autostart.service",
            result.stdout,
        )
        self.assertTrue(legacy.exists())
        self.assertEqual(self.backups(), [])

    def test_extended_backs_up_files_and_symlinks_then_is_idempotent(self):
        relative = "etc/systemd/system/luma-touch-bringup.service"
        legacy = put(self.root, relative, "root-only legacy\n", 0o600)
        wants_relative = "etc/systemd/system/multi-user.target.wants/luma-touch-bringup.service"
        wants = put_symlink(self.root, wants_relative, "/etc/systemd/system/luma-touch-bringup.service")
        unrelated = put(self.root, "etc/systemd/system/administrator.service", "keep\n")

        result = run_helper(EXTENDED, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(legacy))
        self.assertFalse(os.path.lexists(wants))
        self.assertEqual(unrelated.read_text(), "keep\n")
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        saved = backups[0] / relative
        self.assertEqual(saved.read_text(), "root-only legacy\n")
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        saved_wants = backups[0] / wants_relative
        self.assertTrue(saved_wants.is_symlink())
        self.assertEqual(
            os.readlink(saved_wants), "/etc/systemd/system/luma-touch-bringup.service"
        )

        again = run_helper(EXTENDED, self.root)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("no known legacy paths present", again.stdout)
        self.assertEqual(len(self.backups()), 1)

    def test_extended_handles_dev_null_masks_as_symlinks(self):
        """Masks to /dev/null are symlinks; they must be backed up as symlinks."""
        gdm_mask = "etc/systemd/system/gdm.service.d/50-reatoll-sensors.conf"
        dm_mask = "etc/systemd/system/display-manager.service.d/20-luma-app-baseline.conf"
        put_symlink(self.root, gdm_mask, "/dev/null")
        put_symlink(self.root, dm_mask, "/dev/null")

        result = run_helper(EXTENDED, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(self.root / gdm_mask))
        self.assertFalse(os.path.lexists(self.root / dm_mask))
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        saved_gdm = backups[0] / gdm_mask
        saved_dm = backups[0] / dm_mask
        self.assertTrue(saved_gdm.is_symlink())
        self.assertTrue(saved_dm.is_symlink())
        self.assertEqual(os.readlink(saved_gdm), "/dev/null")
        self.assertEqual(os.readlink(saved_dm), "/dev/null")

    def test_extended_never_touches_intentional_masks(self):
        """Audit section 1.4.4 intentional admin masks must survive cleanup."""
        for mask in INTENTIONAL_MASKS:
            put_symlink(self.root, mask, "/dev/null")
        # Also put a real stale file to ensure the run actually does something.
        put(self.root, "etc/systemd/system/nosuspend.service")

        result = run_helper(EXTENDED, self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        for mask in INTENTIONAL_MASKS:
            self.assertTrue(
                os.path.lexists(self.root / mask),
                f"intentional mask was removed: {mask}",
            )
            self.assertEqual(os.readlink(self.root / mask), "/dev/null")

    def test_extended_allowlist_excludes_intentional_masks(self):
        module = load_helper(EXTENDED, "extended_allowlist_check")
        for mask in INTENTIONAL_MASKS:
            self.assertNotIn(mask, module.LEGACY_PATHS, mask)

    def test_extended_allowlist_no_duplicates(self):
        module = load_helper(EXTENDED, "extended_no_duplicates")
        self.assertEqual(len(module.LEGACY_PATHS), len(set(module.LEGACY_PATHS)))

    def test_extended_allowlist_disjoint_from_platform(self):
        ext = load_helper(EXTENDED, "extended_disjoint_ext")
        plat = load_helper(PLATFORM, "extended_disjoint_plat")
        overlap = set(ext.LEGACY_PATHS) & set(plat.LEGACY_PATHS)
        self.assertEqual(overlap, set(), f"overlap with platform: {overlap}")

    def test_extended_allowlist_disjoint_from_rmtfs(self):
        ext = load_helper(EXTENDED, "extended_disjoint_rmtfs_ext")
        rmtfs = load_helper(RMTFS, "extended_disjoint_rmtfs_rmtfs")
        overlap = set(ext.LEGACY_PATHS) & set(rmtfs.LEGACY_PATHS)
        self.assertEqual(overlap, set(), f"overlap with rmtfs: {overlap}")

    def test_extended_covers_all_audit_1_4_2_orphans(self):
        """Every orphaned stale path from audit section 1.4.2 must be covered."""
        module = load_helper(EXTENDED, "extended_coverage")
        required = {
            "etc/systemd/system/gdm.service.d/50-reatoll-sensors.conf",
            "etc/systemd/system/display-manager.service.d/20-luma-app-baseline.conf",
            "etc/systemd/system/luma-gdm-autostart.service",
            "etc/systemd/system/multi-user.target.wants/luma-gdm-autostart.service",
            "etc/systemd/system/luma-touch-bringup.service",
            "etc/systemd/system/luma-serial-console.service",
            "etc/systemd/system/nosuspend.service",
            "etc/systemd/system/luma-grow-root.service",
            "etc/systemd/system/luma-audio-bootguard.service.d/50-fast-card-bind.conf",
            "etc/systemd/system/luma-pas-module.service.d/30-after-rmtfs.conf",
        }
        missing = required - set(module.LEGACY_PATHS)
        self.assertEqual(missing, set(), f"missing from extended allow-list: {missing}")

    def test_extended_backup_failure_removes_nothing(self):
        legacy = put(self.root, "etc/systemd/system/nosuspend.service")
        directory = self.root / "etc/systemd/system/luma-grow-root.service"
        directory.mkdir(parents=True)
        (directory / "unexpected").write_text("keep\n")
        result = run_helper(EXTENDED, self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing unexpected legacy directory", result.stderr)
        self.assertTrue(legacy.exists(), "phase 2 must not start after a backup failure")
        self.assertNotIn("removed /", result.stdout)

    def test_extended_source_parent_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "outside"
            outside.mkdir()
            target = outside / "nosuspend.service"
            target.write_text("outside\n")
            (self.root / "etc/systemd").mkdir(parents=True)
            (self.root / "etc/systemd/system").symlink_to(outside, target_is_directory=True)
            result = run_helper(EXTENDED, self.root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("escapes migration root", result.stderr)
            self.assertEqual(target.read_text(), "outside\n")

    def test_extended_final_symlink_target_outside_root_survives(self):
        relative = "etc/systemd/system/luma-serial-console.service"
        with tempfile.TemporaryDirectory() as other:
            target = Path(other) / "target"
            target.write_text("do not delete\n")
            link = self.root / relative
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
            result = run_helper(EXTENDED, self.root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(os.path.lexists(link))
            self.assertEqual(target.read_text(), "do not delete\n")

    def test_extended_payload_intersection_is_empty(self):
        """The extended allow-list must not select any packaged payload path."""
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            shutil.copytree(
                ROOT / "src/luma-reatoll-platform/root",
                payload,
                symlinks=True,
                dirs_exist_ok=True,
            )
            module = load_helper(EXTENDED, "extended_payload_intersection")
            selected = [
                relative
                for relative in module.LEGACY_PATHS
                if os.path.lexists(payload / relative)
            ]
            self.assertEqual(selected, [], f"payload overlap: {selected}")
            result = run_helper(EXTENDED, payload, "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("would back up and remove /", result.stdout)


class OneshotUnitTests(unittest.TestCase):
    def test_unit_file_exists_and_has_required_sections(self):
        self.assertTrue(UNIT.is_file())
        text = UNIT.read_text()
        self.assertIn("[Unit]", text)
        self.assertIn("[Service]", text)
        self.assertIn("[Install]", text)
        self.assertIn("Type=oneshot", text)

    def test_unit_conditions(self):
        text = UNIT.read_text()
        # hw_platform verified present on the live phone (contains "IDP").
        self.assertIn(
            "ConditionPathExists=/usr/share/device-realme-reatoll/socinfo/hw_platform",
            text,
        )
        self.assertIn("ConditionPathExists=/run/ostree-booted", text)
        self.assertIn(
            "ConditionPathExists=!/var/lib/luma-reatoll-etc-cleanup/.done", text
        )

    def test_unit_ordering(self):
        text = UNIT.read_text()
        self.assertIn("After=local-fs.target", text)
        self.assertIn("systemd-tmpfiles-setup.service", text)
        for before in (
            "fprintd.service",
            "rmtfs.service",
            "gdm.service",
            "display-manager.service",
        ):
            self.assertIn(before, text)

    def test_unit_exec_start_invokes_all_three_helpers(self):
        text = UNIT.read_text()
        self.assertIn("ExecStart=/usr/sbin/luma-reatoll-migrate-stale --root /", text)
        # rmtfs helper is invoked with the '-' prefix (tolerates absence).
        self.assertIn("luma-rmtfs-migrate-stale --root /", text)
        self.assertIn(
            "ExecStart=/usr/sbin/luma-reatoll-etc-cleanup-extended --root /", text
        )

    def test_unit_state_directory_and_stamp(self):
        text = UNIT.read_text()
        self.assertIn("StateDirectory=luma-reatoll-etc-cleanup", text)
        self.assertIn("StateDirectoryMode=0700", text)
        self.assertIn(
            "ExecStartPost=/usr/bin/touch /var/lib/luma-reatoll-etc-cleanup/.done",
            text,
        )
        self.assertIn("ExecStartPost=/usr/bin/systemctl daemon-reload", text)

    def test_unit_no_success_exit_status_override(self):
        """SuccessExitStatus=0 1 would create the .done stamp even on failure."""
        text = UNIT.read_text()
        self.assertNotIn("SuccessExitStatus", text)

    def test_unit_wanted_by_multi_user(self):
        text = UNIT.read_text()
        self.assertIn("WantedBy=multi-user.target", text)

    def test_wants_symlink_exists_and_points_correctly(self):
        self.assertTrue(WANTS.is_symlink())
        self.assertEqual(os.readlink(WANTS), "../luma-reatoll-etc-cleanup.service")

    def test_preset_enables_oneshot(self):
        self.assertTrue(PRESET.is_file())
        text = PRESET.read_text()
        self.assertIn("enable luma-reatoll-etc-cleanup.service", text)

    def test_unit_spdx_header(self):
        text = UNIT.read_text()
        self.assertTrue(text.startswith("# SPDX-License-Identifier: Apache-2.0"))


class SpecPostSafetyTests(unittest.TestCase):
    """Verify neither spec's %post writes to /var or invokes migration helpers."""

    def _extract_post(self, spec_path):
        text = spec_path.read_text()
        lines = text.splitlines()
        in_post = False
        body = []
        for line in lines:
            if line.strip() == "%post":
                in_post = True
                continue
            if in_post and line.startswith("%") and not line.startswith("%{"):
                break
            if in_post:
                body.append(line)
        return "\n".join(body)

    def _non_comment_lines(self, body):
        return "\n".join(
            line for line in body.splitlines() if not line.strip().startswith("#")
        )

    def test_platform_post_no_migration_helpers(self):
        body = self._non_comment_lines(self._extract_post(PLATFORM_SPEC))
        for helper in (
            "luma-reatoll-migrate-stale",
            "luma-rmtfs-migrate-stale",
            "luma-reatoll-etc-cleanup-extended",
        ):
            self.assertNotIn(helper, body, f"%post references {helper}")

    def test_platform_post_no_var_writes(self):
        body = self._non_comment_lines(self._extract_post(PLATFORM_SPEC))
        for pattern in ("/var/lib/", "/var/tmp/", "/var/cache/"):
            self.assertNotIn(pattern, body, f"%post writes to {pattern}")

    def test_platform_post_keeps_daemon_reload_and_dconf(self):
        body = self._non_comment_lines(self._extract_post(PLATFORM_SPEC))
        self.assertIn("systemctl daemon-reload", body)
        self.assertIn("dconf update", body)

    def test_rmtfs_post_no_migration_helper(self):
        body = self._non_comment_lines(self._extract_post(RMTFS_SPEC))
        self.assertNotIn("luma-rmtfs-migrate-stale", body)

    def test_rmtfs_post_no_var_writes(self):
        body = self._non_comment_lines(self._extract_post(RMTFS_SPEC))
        for pattern in ("/var/lib/", "/var/tmp/", "/var/cache/"):
            self.assertNotIn(pattern, body, f"%post writes to {pattern}")

    def test_rmtfs_post_keeps_daemon_reload(self):
        body = self._non_comment_lines(self._extract_post(RMTFS_SPEC))
        self.assertIn("systemctl daemon-reload", body)

    def test_platform_spec_lists_new_files(self):
        text = PLATFORM_SPEC.read_text()
        self.assertIn("/usr/sbin/luma-reatoll-etc-cleanup-extended", text)
        self.assertIn("%{_unitdir}/luma-reatoll-etc-cleanup.service", text)
        self.assertIn(
            "%{_unitdir}/multi-user.target.wants/luma-reatoll-etc-cleanup.service",
            text,
        )
        self.assertIn("/usr/lib/systemd/system-preset/90-luma-reatoll.preset", text)

    def test_platform_spec_release_bumped(self):
        text = PLATFORM_SPEC.read_text()
        self.assertIn("Release:        14.luma.1%{?dist}", text)

    def test_rmtfs_spec_release_bumped(self):
        text = RMTFS_SPEC.read_text()
        self.assertIn("Release:        2.luma.1%{?dist}", text)

    def test_rmtfs_spec_still_packages_migration_helper(self):
        text = RMTFS_SPEC.read_text()
        self.assertIn("%{_sbindir}/luma-rmtfs-migrate-stale", text)

    def test_platform_spec_still_packages_migration_helper(self):
        text = PLATFORM_SPEC.read_text()
        self.assertIn("/usr/sbin/luma-reatoll-migrate-stale", text)


if __name__ == "__main__":
    unittest.main()
