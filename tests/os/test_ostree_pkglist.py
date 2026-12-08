#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""rpmostree.rpmdb.pkglist is exactly the tree's rpm database.

rpm-ostree diffs a commit's package list against the rpm database of each
deployment it layers on that commit; packages listed but missing there count as
removed, and `rpm-ostree install --apply-live` (sudo dnf install) refuses to
apply ("packages would be removed: N"). Built-in Mods (build-mod-layers.py)
take their packages out of the rpm database, so the list must leave them out
(nightly 20261207: the 10 Android Mod packages).

Run: python3 -m unittest discover -s tests/os -p test_ostree_pkglist.py
"""
import importlib.util
import io
import json
from contextlib import redirect_stderr
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('ostree_metadata', ROOT / 'scripts/os/lib/ostree_metadata.py')
meta = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(meta)

INVENTORY = ('bash\t0\t5.3\t1.fc44\tx86_64\tsha\tbash.src.rpm\tGPL\n'
             'gpg-pubkey\t0\tabc\tdef\t(none)\n'
             'waydroid\t0\t1.6.3\t1.fc44\tnoarch\tsha\twaydroid.src.rpm\tGPL\n'
             'shadow-utils\t2\t4.18\t1.fc44\tx86_64\tsha\tshadow.src.rpm\tBSD\n')
RPMDB = [('bash', '0', '5.3', '1.fc44', 'x86_64'), ('shadow-utils', '2', '4.18', '1.fc44', 'x86_64')]


class PkglistTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.inventory = self.dir / 'packages-installed.tsv'
        self.inventory.write_text(INVENTORY)
        self.mods = self.dir / 'builtin'
        self.mods.mkdir()
        (self.mods / 'android.json').write_text(json.dumps(
            {'name': 'android', 'packages': [{'name': 'waydroid', 'epoch': '0'}]}))

    def test_list_without_mods_keeps_every_package(self):
        self.assertEqual(meta.pkglist(self.inventory),
                         "@a(sssss) [('bash', '0', '5.3', '1.fc44', 'x86_64'), "
                         "('shadow-utils', '2', '4.18', '1.fc44', 'x86_64'), "
                         "('waydroid', '0', '1.6.3', '1.fc44', 'noarch')]")

    def test_list_leaves_out_builtin_mod_packages(self):
        self.assertEqual(meta.pkglist(self.inventory, self.mods),
                         "@a(sssss) [('bash', '0', '5.3', '1.fc44', 'x86_64'), "
                         "('shadow-utils', '2', '4.18', '1.fc44', 'x86_64')]")

    def test_rpmdb_check_passes_only_when_the_list_is_the_database(self):
        with mock.patch.object(meta, 'rpmdb_rows', return_value=RPMDB), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(meta.rpmdb_check(self.inventory, self.dir, self.mods), 0)
            self.assertEqual(meta.rpmdb_check(self.inventory, self.dir), 1)
        self.assertIn('listed, not in the rpm database: waydroid-1.6.3-1.fc44.noarch', err.getvalue())
        with mock.patch.object(meta, 'rpmdb_rows', return_value=RPMDB[:1]), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(meta.rpmdb_check(self.inventory, self.dir, self.mods), 1)
        self.assertIn('shadow-utils-2:4.18-1.fc44.x86_64', err.getvalue())

    def test_export_checks_the_list_against_the_tree_database(self):
        export = (ROOT / 'scripts/os/export-ostree.sh').read_text()
        self.assertIn('ostree_metadata.py" rpmdb-check', export)
        self.assertIn('/usr/share/luma/mods/builtin', export)


if __name__ == '__main__':
    unittest.main()
