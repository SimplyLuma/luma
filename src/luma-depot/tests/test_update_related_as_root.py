# SPDX-License-Identifier: Apache-2.0
"""An update that needs a new runtime has Luma add it as root, then runs; it never prompts."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gi.repository import GLib

from luma_depot import native
from luma_installer import depot_flatpak

THEME = 'runtime/org.gtk.Gtk3theme.Luma-dark/x86_64/3.22'


class UpdateAddsRelatedAsRoot(unittest.TestCase):
    def setUp(self):
        self.provider = native.NativeInstallation()
        self.prepared = []
        self.runs = []
        self.needs = [[THEME], []]  # first preparation needs the theme; after the root step, nothing

    def transaction(self, installation, source, cancellable=None, **_kwargs):
        tx = SimpleNamespace(luma_new_refs=[])
        tx.needs = self.needs.pop(0) if self.needs else [THEME]
        self.prepared.append(tx)
        return tx

    def fake_run(self, tx, *_args):
        self.runs.append(tx)
        if tx.needs:
            tx.luma_new_refs[:] = tx.needs
            raise GLib.Error('Aborted by user')

    def update(self, related):
        with patch.object(depot_flatpak, 'transaction', self.transaction), \
                patch.object(native.NativeInstallation, '_run', staticmethod(self.fake_run)), \
                patch('luma_installer.system_app_updates.install_related', related):
            return self.provider._update_adding_related(object(), object(), 'notes', None, None, 'a' * 64)

    def test_the_root_step_runs_and_the_update_is_prepared_again(self):
        calls = []
        tx = self.update(lambda: calls.append('root') or True)
        self.assertEqual(calls, ['root'])
        self.assertEqual(len(self.prepared), 2)
        self.assertIs(tx, self.prepared[1])

    def test_still_missing_after_the_root_step_fails_in_words(self):
        self.needs = [[THEME], [THEME]]
        with self.assertRaises(depot_flatpak.SourceUnavailable) as caught:
            self.update(lambda: False)
        self.assertIn('org.gtk.Gtk3theme.Luma-dark', str(caught.exception))
        self.assertEqual(len(self.prepared), 2)

    def test_any_other_failure_is_not_retried(self):
        def broken(tx, *_args):
            raise GLib.Error('Network unreachable')
        with patch.object(depot_flatpak, 'transaction', self.transaction), \
                patch.object(native.NativeInstallation, '_run', staticmethod(broken)), \
                patch('luma_installer.system_app_updates.install_related') as related:
            with self.assertRaises(GLib.Error):
                self.provider._update_adding_related(object(), object(), 'notes', None, None, 'a' * 64)
        related.assert_not_called()


if __name__ == '__main__':
    unittest.main()
