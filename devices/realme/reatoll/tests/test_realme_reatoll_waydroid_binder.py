# SPDX-License-Identifier: Apache-2.0
"""Binder-compat helper: permission model, failure modes, and boot wiring.

Defect (coordinator-verified): the pre-existing bin/luma-waydroid-binder-compat
creates /dev/binder* world read/write (mode 0666). Task 1 wired it to run
automatically at boot via a new service + %systemd_post without a
least-privilege/SELinux/udev review. The correction removes the automatic
boot wiring and documents the world-mode behavior for review rather than
silently enabling it. These rules pin both facts.
"""
import importlib.util
import stat
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
HELPER = ROOT / "src/luma-android/bin/luma-waydroid-binder-compat"
SPEC = ROOT / "packaging/rpm/luma-android-runtime.spec"
DATA = ROOT / "src/luma-android/data"
SYSEXT = ROOT / "config/mods/android/layer/sysext"


def load_helper():
    # The helper has no .py extension, so spec_from_file_location cannot pick a
    # loader; use SourceFileLoader explicitly.
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("binder_compat", str(HELPER))
    spec = importlib.util.spec_from_loader("binder_compat", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class BinderNotAutoEnabled(unittest.TestCase):
    """The helper must not run automatically at boot until least-privilege/
    SELinux/udev behavior is reviewed and tested."""

    def test_no_binder_compat_service_unit(self):
        self.assertFalse(
            (DATA / "luma-waydroid-binder-compat.service").exists(),
            "luma-waydroid-binder-compat.service must not exist (no auto-enable).",
        )

    def test_no_binder_compat_dropins(self):
        self.assertFalse(
            (DATA / "05-luma-binder-compat.conf").exists(),
            "unexpected data drop-in 05-luma-binder-compat.conf",
        )
        sysext_dropins = (list(SYSEXT.rglob("*binder-compat*.conf"))
                          if SYSEXT.exists() else [])
        self.assertEqual(sysext_dropins, [],
                         f"unexpected sysext drop-ins: {sysext_dropins}")

    def test_spec_does_not_systemd_enable_binder_compat(self):
        text = SPEC.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "binder-compat" in line and (
                    "systemd_post" in line or "systemd_preun" in line
                    or "_unitdir}/luma-waydroid-binder-compat.service" in line):
                self.fail(f"spec auto-enables binder-compat at boot: {line.strip()}")

    def test_helper_is_packaged_but_not_enabled(self):
        """The helper binary may be installed (baseline) but not boot-enabled."""
        text = SPEC.read_text(encoding="utf-8")
        self.assertIn("bin/luma-waydroid-binder-compat", text,
                      "helper should still be packaged (baseline) for manual/reviewed use")


class BinderWorldModeDocumented(unittest.TestCase):
    """Document the pre-existing world-mode (0666) node creation for review.

    Characterization test: pins current behavior so any least-privilege change
    is deliberate and reviewed, not silent.
    """

    def test_helper_currently_creates_world_rw_nodes(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("0o666", text,
                      "helper world-mode changed — re-review least-privilege/SELinux/udev")

    def test_helper_node_list_is_builtin_binder(self):
        mod = load_helper()
        self.assertEqual(tuple(mod.NODES), ("binder", "hwbinder", "vndbinder"))


class BinderFailureModes(unittest.TestCase):
    """Exercise repoint_waydroid failure/edge modes against a temp state tree."""

    def setUp(self):
        self.mod = load_helper()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "waydroid"
        self.dev = Path(self.tmp.name) / "dev"
        (self.state / "lxc/waydroid").mkdir(parents=True)
        self.dev.mkdir(parents=True)

    def _write_cfg(self, text):
        cfg = self.state / "waydroid.cfg"
        cfg.write_text(text, encoding="utf-8")
        return cfg

    def test_repoint_no_config_is_noop(self):
        changed = self.mod.repoint_waydroid(self.state, self.dev)
        self.assertEqual(changed, [])

    def test_repoint_only_when_binderfs_node_gone(self):
        cfg = self._write_cfg("[waydroid]\nbinder = anbox-binder\n")
        # dev root has neither anbox-binder nor binder -> anbox-binder is 'gone'
        changed = self.mod.repoint_waydroid(self.state, self.dev)
        self.assertIn(cfg, changed)
        self.assertIn("binder = binder", cfg.read_text(encoding="utf-8"))

    def test_repoint_leaves_node_when_binderfs_node_still_present(self):
        (self.dev / "anbox-binder").touch()
        cfg = self._write_cfg("[waydroid]\nbinder = anbox-binder\n")
        changed = self.mod.repoint_waydroid(self.state, self.dev)
        self.assertEqual(changed, [])
        self.assertIn("anbox-binder", cfg.read_text(encoding="utf-8"))

    def test_repoint_ignores_symlink_config(self):
        cfg = self._write_cfg("[waydroid]\nbinder = anbox-binder\n")
        cfg.unlink()
        cfg.symlink_to("/etc/passwd")  # symlink must not be rewritten
        changed = self.mod.repoint_waydroid(self.state, self.dev)
        self.assertEqual(changed, [])
        self.assertTrue(cfg.is_symlink())


if __name__ == "__main__":
    unittest.main()
