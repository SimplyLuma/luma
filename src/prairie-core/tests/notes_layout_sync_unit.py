# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_layout_sync import NotesLayoutSync


class Account:
    """One account's notes-layout collection, shared by every device."""
    def __init__(self):
        self.items, self.revision = {}, 0

    def request(self, method, path, value=None):
        assert path == 'collections/notes-layout'
        if method == 'POST':
            if value['base_revision'] != self.revision:
                return {'conflict': True}
            for change in value['changes']:
                if change['op'] == 'delete':
                    self.items.pop(change['uid'], None)
                else:
                    self.items[change['uid']] = change['data']
            self.revision += 1
        return {'revision': self.revision,
                'items': [{'uid': key, 'data': data} for key, data in self.items.items()]}


class FolderDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        self.account = Account()
        self.a = NotesStore(root / 'a.sqlite3')
        self.b = NotesStore(root / 'b.sqlite3')
        self.sync = NotesLayoutSync(self.account.request)

    def tearDown(self):
        self.a.close(); self.b.close(); self.tmp.cleanup()

    def names(self, store):
        return {folder.name for folder in store.list_folders()}

    def test_folder_deleted_on_one_device_is_deleted_everywhere(self):
        folder = self.a.create_folder('Trips')
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.assertIn('Trips', self.names(self.b))
        self.a.delete_folder(getattr(folder, 'id', folder))
        self.sync.run(self.a)
        self.assertNotIn('Trips', self.names(self.a))
        self.sync.run(self.b)
        self.assertNotIn('Trips', self.names(self.b))

    def test_a_new_page_put_somewhere_stays_there_everywhere(self):
        """The device that gets the page has no say in its place, and an entry too many is no reason to publish."""
        for title in ('one', 'two'):
            self.a.put_synced_note(title, title=title, body='', runs=(), folder_id=None, folder_name='', favorite=False,
                                   created_at='2026-12-13T08:00:00+00:00', modified_at='2026-12-13T08:00:00+00:00')
        order = lambda store: [item.id for item in store.root_items()]
        def have():
            for note in self.a.list_notes():
                if note.id not in order(self.b):
                    self.b.put_synced_note(note.id, title=note.title, body='', runs=(), folder_id=None, folder_name='',
                                           favorite=False, created_at=note.created_at, modified_at=note.modified_at)
        self.sync.run(self.a); have(); self.sync.run(self.b)
        new = self.a.create_note(title='new').id
        self.a.place_root('note', new, 'note:one')
        self.sync.run(self.a); have(); self.sync.run(self.b)
        self.assertEqual((order(self.a), order(self.b)), ([new, 'one', 'two'],) * 2)
        self.b.soft_delete_note('one')
        before = self.account.revision
        for _ in range(3):
            self.sync.run(self.b); self.sync.run(self.a)
        self.assertEqual(self.account.revision, before)
        self.b.place_root('note', 'two', 'note:' + new)
        self.sync.run(self.b)
        self.assertEqual(self.account.items['root']['order'], ['note:two', 'note:' + new])

    def test_folder_new_on_the_account_still_arrives(self):
        self.a.create_folder('Recipes')
        self.sync.run(self.b)
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.assertIn('Recipes', self.names(self.b))


if __name__ == '__main__':
    unittest.main()
