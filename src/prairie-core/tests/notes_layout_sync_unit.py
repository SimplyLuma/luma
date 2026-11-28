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

    def test_folder_new_on_the_account_still_arrives(self):
        self.a.create_folder('Recipes')
        self.sync.run(self.b)
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.assertIn('Recipes', self.names(self.b))


if __name__ == '__main__':
    unittest.main()
