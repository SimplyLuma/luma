# SPDX-License-Identifier: Apache-2.0
"""Rebuild ownership regressions for the reatoll §5.4 device-fix inventory."""
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PLATFORM_ROOT = ROOT / "src/luma-reatoll-platform/root"
PLATFORM_SPEC = ROOT / "packaging/rpm/luma-reatoll-platform.spec"


def load_android_generator():
    path = ROOT / "src/luma-android/bin/luma-android-policy-generator"
    loader = importlib.machinery.SourceFileLoader(
        "reatoll_android_policy_generator", str(path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FixOwnership(unittest.TestCase):
    def test_exactly_one_boot_logger_and_no_retired_unit_sources(self):
        shipped_roots = [ROOT / "src", ROOT / "config", ROOT / "scripts"]
        loggers = [
            path for root in shipped_roots for path in root.rglob("luma-boot-logger.service")
        ]
        self.assertEqual(
            loggers,
            [PLATFORM_ROOT / "usr/lib/systemd/system/luma-boot-logger.service"],
        )
        for name in (
            "luma-wifi-mac.service",
            "luma-cal-stage.service",
            "fprintd-heal.service",
            "fprintd-heal.timer",
        ):
            self.assertEqual(
                [path for root in shipped_roots for path in root.rglob(name)], [], name
            )
        self.assertFalse((DEVICE / "fixes").exists())
        unit = loggers[0].read_text()
        self.assertIn("UMask=0077", unit)
        self.assertIn("-mtime +7 -delete", unit)
        self.assertIn("WantedBy=multi-user.target", unit)

    def test_initramfs_has_native_ostree_and_no_v24_appliers(self):
        init = (ROOT / "scripts/mobile/fp6-native-init-functions.sh").read_text()
        for required in (
            "luma_prepare_ostree_root()",
            "/usr/lib/ostree/ostree-prepare-root",
            "/etc/luma-fp6-ostree",
        ):
            self.assertIn(required, init)
        for forbidden in (
            "luma-boot-logger.service",
            "luma-wifi-mac",
            "luma-cal-stage",
            "luma-gdm-autostart",
            "/physical/var/lib/luma-modules",
            "authorized_keys",
            "ln -sfn /dev/null /sysroot/etc/systemd/system/gdm.service.d",
            "display-manager.service.d/20-luma-app-baseline.conf",
        ):
            self.assertNotIn(forbidden, init, forbidden)
        builder = (ROOT / "scripts/mobile/build-reatoll-boot-image.sh").read_text()
        for required in (
            "usr/lib/luma/ostree-boot.sh",
            "hooks-extra/50-luma-ostree-default.sh",
            "usr/lib/ostree/ostree-prepare-root",
            "etc/luma-fp6-ostree",
        ):
            self.assertIn(required, builder)

    def test_platform_spec_owns_runtime_fixes_and_migration(self):
        spec = PLATFORM_SPEC.read_text()
        active = spec.split("%changelog", 1)[0]
        for required in (
            "Requires:       rmtfs-reatoll",
            "Requires:       kernel-modules-luma-reatoll",
            "Requires:       tqftpserv",
            "Requires:       python3",
            "/usr/share/luma/display-geometry.json",
            "/usr/sbin/luma-mobile-profile",
            "/usr/sbin/luma-bt-addr.sh",
            "%{_unitdir}/luma-bt-addr.service",
            "%{_unitdir}/multi-user.target.wants/luma-bt-addr.service",
            "%{_unitdir}/luma-boot-logger.service",
            "%{_unitdir}/multi-user.target.wants/luma-boot-logger.service",
            "%{_unitdir}/fprintd.service.d/10-luma-no-idle-exit.conf",
            "%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf",
            "%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf",
            "/usr/sbin/luma-reatoll-migrate-stale",
            "/usr/sbin/luma-reatoll-migrate-stale --root /",
        ):
            self.assertIn(required, active, required)
        self.assertIn(
            "ExecStart=/usr/sbin/rmtfs-reatoll -r -P -s -v",
            (ROOT / "src/rmtfs-reatoll/rmtfs.service.d/10-oppostanvbk.conf").read_text(),
        )

    def test_luma_update_owns_device_layer_and_preset(self):
        spec = (ROOT / "packaging/rpm/luma-update.spec").read_text()
        for required in (
            "install -D -m 0755 bin/luma-device-layer",
            "data/systemd/$unit",
            "%{_libexecdir}/luma-device-layer",
            "%{_unitdir}/luma-device-layer.service",
            "%{_presetdir}/80-luma-update.preset",
            "test -f %{buildroot}%{python3_sitelib}/luma_update/device_layer.py",
            "test -f %{buildroot}%{_unitdir}/luma-device-layer.service",
            "python3 -m unittest discover -v -s tests -p 'test_*.py'",
        ):
            self.assertIn(required, spec, required)
        self.assertTrue((ROOT / "src/luma-update/luma_update/device_layer.py").is_file())
        preset = (ROOT / "src/luma-update/data/presets/80-luma-update.preset").read_text()
        self.assertIn("enable luma-device-layer.service", preset)
        unit = (ROOT / "src/luma-update/data/systemd/luma-device-layer.service").read_text()
        self.assertIn("ExecStart=/usr/libexec/luma-device-layer apply", unit)

    def test_android_generator_enables_binder_but_not_fp6_helpers(self):
        generator = load_android_generator()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            filesystems = root / "filesystems"
            filesystems.write_text("nodev\tsysfs\nnodev\tproc\n")
            sys_root = root / "sys"
            for name in ("binder", "hwbinder", "vndbinder"):
                (sys_root / name).mkdir(parents=True)
                (sys_root / name / "dev").write_text("10:60\n")
            with mock.patch.dict(os.environ, {
                "LUMA_BINDER_COMPAT": "",
                "LUMA_PROC_FILESYSTEMS": str(filesystems),
                "LUMA_BINDER_SYS_ROOT": str(sys_root),
            }):
                self.assertTrue(generator.needs_builtin_binder_compat())

            compatible = root / "compatible"
            compatible.write_bytes(b"realme,reatoll\0")
            with mock.patch.dict(os.environ, {
                "LUMA_FP6_GRAPHICS_COMPAT": "",
                "LUMA_DEVICE_TREE_COMPATIBLE": str(compatible),
            }):
                self.assertFalse(generator.needs_fp6_graphics_compat())
            compatible.write_bytes(b"fairphone,fp6\0")
            with mock.patch.dict(os.environ, {
                "LUMA_FP6_GRAPHICS_COMPAT": "",
                "LUMA_DEVICE_TREE_COMPATIBLE": str(compatible),
            }):
                self.assertTrue(generator.needs_fp6_graphics_compat())

            output = root / "output"
            output.mkdir()
            with mock.patch.dict(os.environ, {
                "LUMA_DEVICE_CLASS": "handheld",
                "LUMA_ANDROID_PROFILE_ROOT": str(ROOT / "config/android/profiles"),
                "LUMA_BINDER_COMPAT": "force",
                "LUMA_FP6_GRAPHICS_COMPAT": "off",
            }):
                self.assertEqual(generator.main(["generator", str(output)]), 0)
            dropin = (output / "waydroid-container.service.d/40-luma-resource-policy.conf").read_text()
            self.assertIn("ExecStartPre=/usr/libexec/luma-waydroid-binder-compat", dropin)
            self.assertNotIn("fp6-graphics-compat", dropin)
            self.assertNotIn("fp6-gpu-watchdog", dropin)
            self.assertIn("MemoryMax=", dropin)
            mask = output / "dev-binderfs.mount"
            self.assertTrue(mask.is_symlink())
            self.assertEqual(os.readlink(mask), "/dev/null")

    def test_android_runtime_spec_owns_binder_and_cutout_support(self):
        spec = (ROOT / "packaging/rpm/luma-android-runtime.spec").read_text()
        for required in (
            "Requires:       waydroid >= 1.6.3",
            "bin/luma-waydroid-binder-compat",
            "%{_libexecdir}/luma-waydroid-binder-compat",
            "%{_prefix}/lib/systemd/system-generators/luma-android-policy-generator",
            "avoids the Realme 6 Pro camera cutout in every rotation",
        ):
            self.assertIn(required, spec, required)
        engine = (ROOT / "src/luma-android/luma_android/engine.py").read_text()
        self.assertIn("display-cutout clearance", engine)
        self.assertTrue((ROOT / "src/luma-android/tests/test_status_bar_inset.py").is_file())


if __name__ == "__main__":
    unittest.main()
