# SPDX-License-Identifier: Apache-2.0
"""A deleted page or folder stays deleted: autosave and folder sync never bring it back.

Two devices share one account's notes-layout list. Device A deletes a folder; device B still shows
pages in it (the page deletions have not reached it, or connect_guard held them back). B's folder
sync must not publish the folder again, or A takes it back as new on its next sync.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_layout_sync import NotesLayoutSync
from notes_layout_sync_unit import Account


class DeleteStaysTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        self.account = Account()
        self.a = NotesStore(root / 'a.sqlite3')
        self.b = NotesStore(root / 'b.sqlite3')
        self.sync = NotesLayoutSync(self.account.request)

    def tearDown(self):
        self.a.close(); self.b.close(); self.tmp.cleanup()

    def folders(self, store):
        return {folder.id for folder in store.list_folders()}

    def shared_folder_with_page_on_b(self):
        folder = self.a.create_folder('Prompts').id
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.assertIn(folder, self.folders(self.b))
        page = self.b.create_note(folder_id=folder, title='Kept on B')
        return folder, page

    def test_folder_deleted_on_a_is_not_published_again_by_b(self):
        folder, _page = self.shared_folder_with_page_on_b()
        self.a.trash_folder(folder)
        self.sync.run(self.a)
        self.assertNotIn(folder, self.account.items)
        self.sync.run(self.b)
        self.assertIn(folder, self.folders(self.b), 'B keeps the folder while it shows pages in it')
        self.assertNotIn(folder, self.account.items, 'B published the deleted folder again')
        self.sync.run(self.a)
        self.assertNotIn(folder, self.folders(self.a), 'the deleted folder came back on A')
        # Later syncs on both sides change nothing.
        self.sync.run(self.b); self.sync.run(self.a)
        self.assertNotIn(folder, self.folders(self.a))
        self.assertNotIn(folder, self.account.items)

    def test_b_removes_the_folder_once_its_pages_are_gone(self):
        folder, page = self.shared_folder_with_page_on_b()
        self.a.trash_folder(folder)
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.b.soft_delete_note(page.id)
        self.sync.run(self.b)
        self.assertNotIn(folder, self.folders(self.b))
        self.assertNotIn(folder, self.account.items)

    def test_folder_made_on_b_inside_the_deleted_folder_keeps_the_account_layout_valid(self):
        folder, _page = self.shared_folder_with_page_on_b()
        self.a.trash_folder(folder)
        self.sync.run(self.a)
        child = self.b.create_folder('Inside', parent_id=folder).id
        self.sync.run(self.b)
        self.assertNotIn(child, self.account.items)
        NotesLayoutSync.validate([{'uid': key, 'data': data} for key, data in self.account.items.items()])
        self.sync.run(self.a)
        self.assertNotIn(folder, self.folders(self.a))

    def test_folder_new_on_b_is_still_published(self):
        self.sync.run(self.a)
        self.sync.run(self.b)
        fresh = self.b.create_folder('Recipes').id
        self.sync.run(self.b)
        self.sync.run(self.a)
        self.assertIn(fresh, self.folders(self.a))

    def test_folder_restored_on_a_comes_back_everywhere(self):
        folder, _page = self.shared_folder_with_page_on_b()
        trashed = self.a.trash_folder(folder)
        self.sync.run(self.a)
        self.sync.run(self.b)
        self.a.restore_trashed_folder(trashed)
        self.sync.run(self.a)
        self.assertIn(folder, self.account.items)
        self.sync.run(self.b)
        self.assertIn(folder, self.folders(self.b))

    def test_autosave_of_a_deleted_page_does_not_restore_it(self):
        page = self.a.create_note(title='Draft')
        self.a.soft_delete_note(page.id)
        with self.assertRaises(KeyError):
            self.a.update_note(page.id, title='Draft', body='typed after delete')
        self.assertIsNotNone(self.a.get_note(page.id).deleted_at)
        self.assertNotIn(page.id, {note.id for note in self.a.list_notes()})


if __name__ == '__main__':
    unittest.main()
