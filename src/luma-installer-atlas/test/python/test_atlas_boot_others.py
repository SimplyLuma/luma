# SPDX-License-Identifier: LGPL-2.1-or-later
"""atlas-boot-others: which systems it finds on other partitions, and what it writes for them."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

source = Path(os.environ.get('ATLAS_BOOT_OTHERS_SOURCE', Path(__file__).resolve().parents[2] / 'libexec/atlas-boot-others'))
loader = importlib.machinery.SourceFileLoader('tested_atlas_boot_others', str(source))
spec = importlib.util.spec_from_loader(loader.name, loader)
others = importlib.util.module_from_spec(spec)
loader.exec_module(others)


def part(name, fs='ext4', **more):
    return {'name': name, 'path': '/dev/' + name, 'fs': fs, 'uuid': f'uuid-{name}', 'partuuid': f'p-{name}',
            'label': '', 'disk': name.rstrip('0123456789'), 'active': False, 'mounts': [], **more}


class Survey(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def put(self, path, text='x'):
        target = self.dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def system(self, root, name, fstab=''):
        self.put(f'{root}/etc/os-release', f'NAME=x\nPRETTY_NAME="{name}"\n')
        self.put(f'{root}/etc/fstab', fstab)

    def grub(self, directory):
        self.put(f'{directory}/grub.cfg')
        self.put(f'{directory}/i386-pc/core.img')

    def survey(self, *parts, erased=()):
        def mounted(item):
            path = self.dir / item['name']
            return str(path) if path.is_dir() else None
        return others.survey(list(parts), set(erased), mounted)

    def test_boot_on_the_root_partition(self):
        self.system('sda2', 'Arch Linux')
        self.grub('sda2/boot/grub')
        (found,) = self.survey(part('sda2'))
        self.assertEqual((found['name'], found['method'], found['uuid'], found['path']),
                         ('Arch Linux', 'grub', 'uuid-sda2', '/boot/grub/i386-pc/core.img'))

    def test_separate_boot_partition_by_each_fstab_spelling(self):
        self.grub('sda1/grub2')
        for spelling in ('UUID=uuid-sda1', 'PARTUUID=p-sda1', '/dev/sda1', 'LABEL=start'):
            with self.subTest(spelling):
                self.system('sda2', 'Fedora', f'# c\n/dev/sda2 / ext4 defaults 0 1\n{spelling} /boot ext4 defaults 0 2\n')
                (found,) = self.survey(part('sda1', label='start'), part('sda2'))
                self.assertEqual((found['devices'], found['uuid'], found['path']),
                                 (['sda2', 'sda1'], 'uuid-sda1', '/grub2/i386-pc/core.img'))

    def test_btrfs_subvolume(self):
        self.system('sda2/@', 'Arch Linux', 'UUID=uuid-sda2 / btrfs subvol=/@ 0 0\n')
        self.grub('sda2/@/boot/grub')
        (found,) = self.survey(part('sda2', 'btrfs'))
        self.assertEqual(found['path'], '/@/boot/grub/i386-pc/core.img')

    def test_an_older_luma(self):
        self.system('sda2/ostree/deploy/luma/deploy/abc.0', 'Luma')
        self.grub('sda2/boot/grub2')
        (found,) = self.survey(part('sda2'))
        self.assertEqual((found['name'], found['path']), ('Luma', '/boot/grub2/i386-pc/core.img'))

    def test_a_system_without_a_bios_grub_is_listed_as_not_startable(self):
        self.system('sda2', 'Other')
        self.put('sda2/boot/grub/grub.cfg')  # a UEFI installation has no core.img for BIOS
        (found,) = self.survey(part('sda2'))
        self.assertIsNone(found['method'])
        self.assertEqual(others.menu([found]), '')

    def test_grub_of_a_locked_system_is_still_offered(self):
        self.grub('sda1/grub')
        (found,) = self.survey(part('sda1'), part('sda2', 'crypto_LUKS'))
        self.assertEqual((found['name'], found['method']), ('Linux (sda1)', 'grub'))

    def test_leaves_out_luma_the_medium_and_what_is_erased(self):
        for name in ('sda2', 'sda3', 'sdb1', 'sdc1'):
            self.system(name, name)
            self.grub(f'{name}/boot/grub')
        found = self.survey(part('sda2'), part('sda3', mounts=['/mnt/sysimage']), part('sdb1', mounts=['/run/install/repo']),
                            part('sdc1'), erased=['sdc'])
        self.assertEqual([item['name'] for item in found], ['sda2'])

    def test_links_never_lead_out_of_the_partition(self):
        self.put('outside/i386-pc/core.img')
        self.put('outside/grub.cfg')
        self.system('sda2', 'Odd')
        (self.dir / 'sda2/boot').mkdir()
        (self.dir / 'sda2/boot/grub').symlink_to(self.dir / 'outside')
        (found,) = self.survey(part('sda2'))
        self.assertIsNone(found['method'])

    def test_mounting_replays_no_journal(self):
        # A read-only mount alone still replays one, which writes to the other system.
        skip = {'ext3': 'noload', 'ext4': 'noload', 'xfs': 'norecovery', 'btrfs': 'rescue=nologreplay'}
        for filesystem, options in others.MOUNT_OPTIONS.items():
            self.assertIn('ro', options.split(','), filesystem)
            if filesystem != 'ext2':
                self.assertIn(skip[filesystem], options.split(','), filesystem)

    def test_windows_only_on_the_active_partition(self):
        sector = self.dir / 'sector'
        sector.write_bytes(b'\xeb\x52\x90NTFS' + b'BOOTMGR is missing'.ljust(503, b'\0') + b'\x55\xaa')
        self.assertEqual(self.survey(part('sda1', 'ntfs', path=str(sector))), [])
        (found,) = self.survey(part('sda1', 'ntfs', path=str(sector), active=True))
        self.assertEqual((found['name'], found['method']), ('Windows', 'windows'))
        self.assertIn('chainloader +1', others.menu([found]))


class Menu(unittest.TestCase):
    def test_names_cannot_leave_their_quotes(self):
        text = others.menu([{'name': "A' { reboot }\n\\ B", 'method': 'grub', 'uuid': 'u-1', 'path': '/grub/i386-pc/core.img'}])
        self.assertEqual(text.count("'"), 2)
        self.assertEqual(sum(line.startswith('menuentry') for line in text.splitlines()), 1)
        self.assertIn('set timeout_style=menu', text)
        self.assertIn('multiboot /grub/i386-pc/core.img', text)

    def test_never_replaces_an_existing_file(self):
        with tempfile.TemporaryDirectory() as boot:
            os.mkdir(boot + '/grub2')
            with self.assertRaises(OSError):
                others.write(boot, 'x')
            Path(boot, 'grub2/grub.cfg').write_text('x')
            text = others.menu([{'name': 'A', 'method': 'grub', 'uuid': 'u-1', 'path': '/grub/i386-pc/core.img'}])
            self.assertEqual(Path(others.write(boot, text)).read_text(), text)
            with self.assertRaises(OSError):
                others.write(boot, text)

    @unittest.skipUnless(shutil.which('grub2-script-check'), 'grub2-script-check is not installed')
    def test_grub_accepts_it(self):
        text = others.menu([{'name': "L'autre", 'method': 'grub', 'uuid': 'u-1', 'path': '/@/boot/grub/i386-pc/core.img'},
                            {'name': 'Windows', 'method': 'windows', 'uuid': '01AB'}])
        subprocess.run(['grub2-script-check'], input=text, text=True, check=True)


if __name__ == '__main__':
    unittest.main()
