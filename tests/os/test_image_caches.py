#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""image-caches: which starts rebuild a cache the image already carries."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
ROOTFS = REPO / 'image/luma-desktop/rootfs'
PROGRAM = ROOTFS / 'usr/libexec/luma-os/image-caches'
UNITS = ROOTFS / 'usr/lib/systemd/system'
RUN, SKIP = 0, 1


class ImageCaches(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for base in ('etc', 'usr/etc'):
            self.write(f'{base}/ld.so.cache', 'image cache')
            self.write(f'{base}/ld.so.conf', 'include ld.so.conf.d/*.conf\n')
            self.write(f'{base}/ld.so.conf.d/jack.conf', '/usr/lib64/jack\n')
            (self.root / base / 'extensions').mkdir()
            os.symlink('/usr/lib/luma/mods/available/sysext/android.raw', self.root / base / 'extensions/android.raw')
        self.write('usr/lib/udev/hwdb.bin', 'image hwdb')
        self.write('usr/lib/luma-os/ld.so.inputs', self.call('ld-inputs').stdout)
        self.deploy('a' * 64)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def deploy(self, commit):
        (self.root / f'sysroot/ostree/deploy/luma/deploy/{commit}.0').mkdir(parents=True, exist_ok=True)
        link = self.root / 'sysroot/ostree/boot.1'
        link.unlink(missing_ok=True)
        os.symlink(f'deploy/luma/deploy/{commit}.0', link)
        self.write('proc/cmdline', 'BOOT_IMAGE=/x rhgb quiet ostree=/ostree/boot.1 root=UUID=1\n')

    def call(self, *arguments):
        return subprocess.run(['bash', str(PROGRAM), *arguments], capture_output=True, text=True,
                              env={**os.environ, 'LUMA_IMAGE_CACHES_ROOT': str(self.root)})

    def status(self, *arguments):
        return self.call(*arguments).returncode

    def test_the_images_own_set_keeps_the_images_linker_cache(self):
        self.assertEqual(self.status('ld'), SKIP)
        self.write('etc/ld.so.cache', 'rebuilt here by an earlier release')
        self.assertEqual(self.status('ld'), SKIP)
        self.assertEqual((self.root / 'etc/ld.so.cache').read_text(), 'image cache')
        self.assertEqual(sorted(path.name for path in (self.root / 'etc').iterdir()),
                         ['extensions', 'ld.so.cache', 'ld.so.conf', 'ld.so.conf.d'])
        (self.root / 'etc/ld.so.cache').unlink()
        self.assertEqual(self.status('ld'), SKIP)
        self.assertEqual((self.root / 'etc/ld.so.cache').read_text(), 'image cache')

    def test_anything_else_rebuilds_the_linker_cache(self):
        def another_mod():
            os.symlink('/var/lib/kde.raw', self.root / 'etc/extensions/kde.raw')

        def removed_mod():
            (self.root / 'etc/extensions/android.raw').unlink()

        def another_image():
            removed_mod()
            os.symlink('/elsewhere/android.raw', self.root / 'etc/extensions/android.raw')

        changes = {
            'mod': another_mod, 'removed': removed_mod, 'image': another_image,
            'run': lambda: self.write('run/extensions/luma-mods-caches/x', ''),
            'var': lambda: self.write('var/lib/extensions/nvidia.raw', ''),
            'confext': lambda: self.write('var/lib/confexts/x.raw', ''),
            'directory': lambda: self.write('etc/ld.so.conf.d/atlas.conf', '/usr/lib64/atlas\n'),
            'layered': lambda: [self.write(f'{base}/ld.so.conf.d/atlas.conf', '/x\n') for base in ('etc', 'usr/etc')],
            'conf': lambda: self.write('etc/ld.so.conf', '/opt/lib\n'),
            'no record': lambda: (self.root / 'usr/lib/luma-os/ld.so.inputs').unlink(),
            'no image cache': lambda: (self.root / 'usr/etc/ld.so.cache').unlink(),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.setUp()
                self.assertEqual(self.status('ld'), SKIP)
                change()
                self.write('etc/ld.so.cache', 'mine')
                self.assertEqual(self.status('ld'), RUN)
                self.assertEqual((self.root / 'etc/ld.so.cache').read_text(), 'mine')

    def test_a_hardware_database_in_etc_is_for_local_rules_only(self):
        stale = self.write('etc/udev/hwdb.bin', 'of the first start')
        self.assertEqual(self.status('hwdb'), SKIP)
        self.assertFalse(stale.exists())
        self.write('etc/udev/hwdb.d/90-mine.hwdb', 'evdev:...')
        self.assertEqual(self.status('hwdb'), RUN)
        self.setUp()
        (self.root / 'usr/lib/udev/hwdb.bin').unlink()
        self.assertEqual(self.status('hwdb'), RUN)

    def test_once_per_release_and_set_of_extensions(self):
        self.assertEqual(self.status('once', 'mandb-update'), RUN)
        self.assertEqual(self.status('once', 'mandb-update'), RUN)  # it did not finish
        self.assertEqual(self.status('done', 'mandb-update'), 0)
        self.assertEqual(self.status('once', 'mandb-update'), SKIP)
        self.assertEqual(self.status('once', 'appstream-cache-refresh'), RUN)
        os.symlink('/var/lib/kde.raw', self.root / 'etc/extensions/kde.raw')
        self.assertEqual(self.status('once', 'mandb-update'), RUN)
        self.assertEqual(self.status('done', 'mandb-update'), 0)
        self.deploy('b' * 64)
        self.assertEqual(self.status('once', 'mandb-update'), RUN)
        self.write('proc/cmdline', 'root=UUID=1\n')
        self.assertEqual(self.status('done', 'mandb-update'), 0)
        self.assertEqual(self.status('once', 'mandb-update'), RUN)

    def test_the_units_ask(self):
        self.assertTrue(os.access(PROGRAM, os.X_OK))
        self.assertEqual(self.status('nonsense'), RUN)
        for unit, words in (('ldconfig', 'ld'), ('systemd-hwdb-update', 'hwdb')):
            text = (UNITS / f'{unit}.service.d/50-luma-image-cache.conf').read_text()
            self.assertIn(f'ExecCondition=/usr/libexec/luma-os/image-caches {words}\n', text)
            self.assertIn('[Unit]\nConditionNeedsUpdate=\n', text)
        for name in ('mandb-update', 'appstream-cache-refresh'):
            unit = f'fedora-atomic-desktop-{name}'
            text = (UNITS / f'{unit}.service.d/50-luma-once-idle.conf').read_text()
            self.assertIn(f'ExecCondition=/usr/libexec/luma-os/image-caches once {name}\n', text)
            self.assertIn(f'ExecStartPost=/usr/libexec/luma-os/image-caches done {name}\n', text)
            self.assertTrue((UNITS / f'{unit}.timer').is_file())


if __name__ == '__main__':
    unittest.main()
