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
                      mock.patch.object(data_refs, 'stateroot_var', return_value=self.var),
                      mock.patch.object(data_refs, 'booted_origin', return_value=('', '', '')),
                      mock.patch.object(data_refs, 'ostree'), mock.patch.object(data_refs, 'run')):
            patch.start()
            self.addCleanup(patch.stop)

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


if __name__ == '__main__':
    unittest.main()
