import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from luma_installer.depot_inventory import visible_applications, removal_arguments


class App:
    def __init__(self, identity, name='App', show=True, **metadata):
        self.identity, self.name, self.show, self.metadata = identity, name, show, metadata
    def get_id(self): return self.identity
    def get_name(self): return self.name
    def get_display_name(self): return self.name
    def should_show(self): return self.show
    def get_string(self, key): return self.metadata.get(key)


class InventoryTests(unittest.TestCase):
    def test_turned_off_mod_lists_kept_apps_as_needing_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('active', 'available', 'data/applications'):
                (root / name).mkdir(parents=True)
            (root / 'available/android.json').write_text(json.dumps(
                {'kind': 'android', 'name': 'Android', 'mod': 'Android on Luma',
                 'module': 'luma_android.app_format', 'desktop_prefix': 'waydroid.'}))
            apps = root / 'data/applications'
            (apps / 'waydroid.org.example.Kept.desktop').write_text(
                '[Desktop Entry]\nName=Kept\nTryExec=/usr/bin/luma-android\n[Desktop Action x]\nName=Other\n')
            (apps / 'waydroid.org.example.Hidden.desktop').write_text('[Desktop Entry]\nName=H\nNoDisplay=true\n')
            environment = {'LUMA_APP_FORMAT_HANDLERS': str(root / 'active'),
                           'LUMA_APP_FORMAT_HANDLERS_AVAILABLE': str(root / 'available'),
                           'XDG_DATA_HOME': str(root / 'data')}
            with patch.dict(os.environ, environment):
                # An older launcher without TryExec still reaches GIO; it is listed once, as kept.
                result = visible_applications([App('waydroid.org.example.Kept.desktop', 'Kept'),
                                               App('a.desktop', 'A')])
                self.assertEqual([(a.desktop_id, a.provider, a.management, a.can_review_removal) for a in result],
                                 [('a.desktop', 'System or external package', 'Managed by its package provider',
                                   False),
                                  ('waydroid.org.example.Kept.desktop', 'Needs Android on Luma',
                                   'Get Android on Luma in Depot → Mods', False)])
                self.assertEqual(result[1].name, 'Kept')
                (root / 'active/android.json').write_text((root / 'available/android.json').read_text())
                result = visible_applications([App('waydroid.org.example.Kept.desktop', 'Kept')])
                self.assertEqual([(a.provider, a.can_review_removal) for a in result], [('Android', True)])

    def test_matches_filer_visibility_and_identity_deduplication(self):
        apps = [App('b.desktop', 'B'), App('a.desktop', 'A'), App('a.desktop', 'duplicate'),
                App(None), App('hidden.desktop', show=False)]
        result = visible_applications(apps)
        self.assertEqual([a.name for a in result], ['A', 'B'])
        self.assertTrue(all(not a.can_review_removal for a in result))

    def test_flatpak_can_open_existing_removal_review(self):
        app = visible_applications([App('org.app.Name.desktop', **{'X-Flatpak': 'org.app.Name'})])[0]
        self.assertEqual(app.provider, 'Flatpak')
        self.assertEqual(removal_arguments(app), ['luma-installer', '--remove', 'org.app.Name.desktop'])

    def test_snap_without_exact_receipt_is_protected(self):
        apps = [App('spotify_spotify.desktop', **{'X-SnapInstanceName': 'spotify'})]
        app = visible_applications(apps)[0]
        self.assertFalse(app.can_review_removal)
        with self.assertRaises(ValueError): removal_arguments(app)
        record = {'format': 'snap', 'package_name': 'spotify', 'system_receipt': 'receipt'}
        self.assertTrue(visible_applications(apps, [record])[0].can_review_removal)
        self.assertFalse(visible_applications(apps, [record, record])[0].can_review_removal)

    def test_managed_native_record_not_app_name_controls_review(self):
        apps = [App('org.projectluma.Installed.test.desktop', 'System'), App('other.desktop', 'System')]
        record = {'application_id': 'test', 'format': 'rpm'}
        result = visible_applications(apps, [record])
        by_id = {a.desktop_id: a for a in result}
        self.assertTrue(by_id[apps[0].get_id()].can_review_removal)
        self.assertFalse(by_id['other.desktop'].can_review_removal)

    def test_invalid_desktop_id_not_forwarded_to_process(self):
        for identity in ('../app.desktop', '-option.desktop', 'no-suffix'):
            app = visible_applications([App(identity, **{'X-Flatpak': 'org.app.Name'})])[0]
            with self.subTest(identity=identity), self.assertRaises(ValueError): removal_arguments(app)


if __name__ == '__main__': unittest.main()
