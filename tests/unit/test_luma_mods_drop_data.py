# SPDX-License-Identifier: Apache-2.0
"""drop-data leaves nothing of the Mod in /var but what the person keeps."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_mods import data_refs


class DropData(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, self.root)
        builtin = self.root / 'builtin'
        builtin.mkdir()
        (builtin / 'android.json').write_text(json.dumps({
            'data': [{'name': 'images', 'ref': 'luma/mods/{major}/{arch}/android-images/{channel}',
                      'checkout': '/var/lib/luma/mods/android/images'}],
            'state_directories': ['/var/lib/lxc', '/var/lib/waydroid', '/var/lib/luma/mods/android/images'],
            'runtime_files': {'/var/lib/misc/dnsmasq.waydroid0.leases': 'leases'}}))
        self.var = self.root / 'var'
        for path in ('lib/luma/mods/android/images/abc', 'lib/luma/mods/builtin', 'lib/waydroid/lxc', 'lib/lxc',
                     'lib/misc'):
            (self.var / path).mkdir(parents=True)
        (self.var / 'lib/misc/dnsmasq.waydroid0.leases').write_text('')
        (self.var / 'lib/misc/other.leases').write_text('')
        (self.root / 'sysroot/ostree').mkdir(parents=True)
        for patch in (mock.patch.object(data_refs, 'BUILTIN', builtin),
                      mock.patch.object(data_refs, 'SYSROOT', self.root / 'sysroot'),
                      mock.patch.object(data_refs, 'VAR', self.var),
                      mock.patch.object(data_refs, 'stateroot_var', return_value=self.stateroot_var()),
                      mock.patch.object(data_refs, 'booted_origin', return_value=('', '', '')),
                      mock.patch.object(data_refs, 'ostree'), mock.patch.object(data_refs, 'run')):
            patch.start()
            self.addCleanup(patch.stop)

    def stateroot_var(self):
        return self.var

    def test_keep_data_drops_the_checkout_and_its_empty_parent(self):
        data_refs.drop_data('android')
        self.assertFalse((self.var / 'lib/luma/mods/android').exists())
        self.assertTrue((self.var / 'lib/luma/mods/builtin').is_dir())
        self.assertTrue((self.var / 'lib/waydroid/lxc').is_dir())
        # Run-time files go either way; other files in the shared directory stay.
        self.assertEqual(sorted(p.name for p in (self.var / 'lib/misc').iterdir()), ['other.leases'])

    def test_delete_data_drops_declared_state(self):
        data_refs.drop_data('android', delete_data=True)
        self.assertEqual(sorted(p.name for p in (self.var / 'lib').iterdir()), ['luma', 'misc'])
        self.assertEqual(sorted(p.name for p in (self.var / 'lib/misc').iterdir()), ['other.leases'])
        self.assertEqual([p.name for p in (self.var / 'lib/luma/mods').iterdir()], ['builtin'])


class SeparateVar(DropData):
    """/var is a subvolume or file system of its own and hides the stateroot's."""

    def stateroot_var(self):
        hidden = self.root / 'stateroot/var'
        hidden.mkdir(parents=True)
        return hidden

    def test_the_checkout_is_a_copy_in_the_running_var(self):
        listing = mock.Mock(stdout='d00755 0 0      0 /data\n-00644 0 0   1000 /data/system.img\n')
        calls = []

        def ostree(_repo, *args, **_kwargs):
            calls.append(args)
            if '--require-hardlinks' in args:
                raise data_refs.DataError('hardlinking: Invalid cross-device link')
            return listing
        target = self.var / 'lib/luma/mods/android/images/.abc.partial'
        self.assertEqual(data_refs.running_var(), self.var)
        with mock.patch.object(data_refs, 'ostree', ostree), \
                mock.patch.object(data_refs.shutil, 'disk_usage') as usage:
            usage.return_value.free = data_refs.ROOM + 1000
            data_refs.checkout_data('repo', 'abc', '/data', target)
            self.assertEqual(calls[-1], ('checkout', '--subpath=/data', 'abc', str(target)))
            usage.return_value.free -= 1
            with self.assertRaisesRegex(data_refs.DataError, 'no room'):
                data_refs.checkout_data('repo', 'abc', '/data', target)


if __name__ == '__main__':
    unittest.main()
