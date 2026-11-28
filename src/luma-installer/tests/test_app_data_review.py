# SPDX-License-Identifier: Apache-2.0
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('app_data_migration', Path(__file__).parents[1] / 'luma_installer/app_data_migration.py')
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)

CLOCK = 'org.projectluma.Clock'
CITIES = [{'uid': 'a1', 'label': 'Chicago', 'zone': 'America/Chicago'},
          {'uid': 'b2', 'label': 'Tokyo', 'zone': 'Asia/Tokyo'},
          {'uid': 'c3', 'label': 'Kansas City', 'zone': 'America/Chicago'}]


class ClockProfileReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.native = self.home / '.local/share/prairie/clock'
        self.sandbox = self.home / '.var/app' / CLOCK / 'data/prairie/clock'
        self.native.mkdir(parents=True); self.sandbox.mkdir(parents=True)
        self.state = self.home / '.local/state/luma/app-migration'
        self.write(self.sandbox / 'state.json', {'alarms': [], 'timers': [], 'world': CITIES})

    def tearDown(self): self.tmp.cleanup()

    def write(self, path, value): path.write_text(json.dumps(value))

    def cities(self):
        return [city['label'] for city in json.loads((self.sandbox / 'state.json').read_text())['world']]

    def stuck_device(self):
        """Sandbox from before the guard; the host keeps rewriting its scheduler file."""
        self.write(self.native / 'state.json', {'world': [], 'alarms': [], 'timers': [], 'world_setup_done': False})
        self.write(self.native / 'scheduler.json', {'checked_at': 1795877478.8, 'snoozes': {}, 'autostart': None, 'handoff': []})

    def test_stuck_device_keeps_sandbox_and_records_migration(self):
        self.stuck_device()
        self.assertFalse((self.state / (CLOCK + '.json')).exists())
        result = module.migrate(CLOCK, self.home)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(result['items'], [{'source': '.local/share/prairie/clock', 'destination': 'data/prairie/clock',
                                            'kept': 'sandbox', 'reason': 'native-defaults'}])
        self.assertEqual(self.cities(), ['Chicago', 'Tokyo', 'Kansas City'])
        self.assertFalse((self.sandbox / 'scheduler.json').exists())
        self.assertTrue((self.native / 'scheduler.json').exists())  # native inputs are retained
        self.assertTrue((self.state / (CLOCK + '.ready.json')).exists())
        self.assertEqual(module.migrate(CLOCK, self.home)['completed_unix'], result['completed_unix'])
        self.assertEqual(module.review(CLOCK, self.home)['state'], 'complete')

    def test_host_owned_alarms_and_empty_profile_are_not_user_data(self):
        self.write(self.native / 'state.json', {'world': [], 'alarms': [{'uid': 'x'}], 'timers': []})
        self.assertTrue(module.native_is_default(CLOCK, '.local/share/prairie/clock', self.native))
        (self.native / 'state.json').unlink()
        self.assertTrue(module.native_is_default(CLOCK, '.local/share/prairie/clock', self.native))
        self.assertEqual(module.review(CLOCK, self.home)['state'], 'clear')

    def test_unknown_or_changed_native_file_is_user_data(self):
        self.write(self.native / 'notes.json', {})
        self.assertFalse(module.native_is_default(CLOCK, '.local/share/prairie/clock', self.native))
        (self.native / 'notes.json').unlink()
        self.write(self.native / 'state.json', {'world': [], 'world_setup_done': True})
        self.assertFalse(module.native_is_default(CLOCK, '.local/share/prairie/clock', self.native))
        # Apps without declared defaults: any file counts.
        leaf = self.home / '.local/share/leaf'; leaf.mkdir(parents=True)
        self.write(leaf / 'scheduler.json', {})
        self.assertFalse(module.native_is_default('org.projectluma.Leaf', '.local/share/leaf', leaf))

    def conflict(self):
        self.write(self.native / 'state.json', {'world': [{'uid': 'd4', 'label': 'Lisbon', 'zone': 'Europe/Lisbon'},
                                                          {'uid': 'a1', 'label': 'Chicago', 'zone': 'America/Chicago'}],
                                                'alarms': [], 'timers': [], 'world_setup_done': True})
        self.write(self.native / 'scheduler.json', {'checked_at': 1})

    def test_conflict_refuses_with_review_and_lists_both_sides(self):
        self.conflict()
        with self.assertRaises(module.ReviewRequired):
            module.migrate(CLOCK, self.home)
        self.assertFalse((self.state / (CLOCK + '.json')).exists())
        self.assertEqual(list((self.state / 'recovery').iterdir()), [])
        review = module.review(CLOCK, self.home)
        self.assertEqual(review['state'], 'conflict')
        self.assertEqual(review['choices'], ['keep-sandbox', 'import-native', 'keep-both'])
        item = review['items'][0]
        self.assertEqual(item['sandbox']['entries'], ['Chicago', 'Tokyo', 'Kansas City'])
        self.assertEqual(item['native']['entries'], ['Lisbon', 'Chicago'])
        self.assertEqual((item['native']['noun'], item['native']['files']), ('world clock', 1))

    def test_keep_sandbox_choice(self):
        self.conflict()
        result = module.migrate(CLOCK, self.home, decision='keep-sandbox')
        self.assertEqual(result['items'][0]['reason'], 'person')
        self.assertEqual(self.cities(), ['Chicago', 'Tokyo', 'Kansas City'])

    def test_import_native_retains_sandbox_in_recovery(self):
        self.conflict()
        result = module.migrate(CLOCK, self.home, decision='import-native')
        self.assertEqual(self.cities(), ['Lisbon', 'Chicago'])
        retained = self.state / 'recovery' / result['snapshot'] / 'replaced-sandbox/data/prairie/clock/state.json'
        self.assertEqual(len(json.loads(retained.read_text())['world']), 3)

    def test_keep_both_merges_entries_by_id(self):
        self.conflict()
        module.migrate(CLOCK, self.home, decision='keep-both')
        self.assertEqual(self.cities(), ['Chicago', 'Tokyo', 'Kansas City', 'Lisbon'])
        self.assertFalse((self.sandbox / 'scheduler.json').exists())

    def test_keep_both_refused_without_merge_rule(self):
        leaf = self.home / '.local/share/leaf'; leaf.mkdir(parents=True)
        (leaf / 'annotations.json').write_text('native')
        out = self.home / '.var/app/org.projectluma.Leaf/data/leaf'; out.mkdir(parents=True)
        (out / 'annotations.json').write_text('sandbox')
        self.assertEqual(module.review('org.projectluma.Leaf', self.home)['choices'], ['keep-sandbox', 'import-native'])
        with self.assertRaises(module.MigrationError):
            module.migrate('org.projectluma.Leaf', self.home, decision='keep-both')
        self.assertEqual((out / 'annotations.json').read_text(), 'sandbox')


if __name__ == '__main__':
    unittest.main()
