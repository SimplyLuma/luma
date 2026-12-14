# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from prairie_apps.connect_sync import ConnectError
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_layout_sync import NotesLayoutSync, _sound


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


class LooseAccount(Account):
    """As the Hub: a change is taken whatever revision it was made against, and a deleted folder that is
    written again is back. ``meanwhile`` runs between a device's look and its send."""
    meanwhile = None
    stop = False

    def request(self, method, path, value=None):
        if method == 'POST':
            act, self.meanwhile = self.meanwhile, None
            if act:
                act()
            if self.stop:
                raise ConnectError('stopped')
            value = dict(value, base_revision=self.revision)
        return super().request(method, path, value)


class DeletedFoldersTests(FolderDeleteTests):
    def setUp(self):
        super().setUp()
        self.account = LooseAccount()
        self.sync = NotesLayoutSync(self.account.request)

    def quiet(self, *stores):
        for _ in range(3):
            for store in stores or (self.a, self.b):
                try:
                    self.sync.run(store)
                except ConnectError:
                    pass
        before = self.account.revision, [store.connection.total_changes for store in stores or (self.a, self.b)]
        for store in stores or (self.a, self.b):
            self.sync.run(store)
        self.assertEqual((self.account.revision, [store.connection.total_changes for store in stores or (self.a, self.b)]), before)

    def page(self, store, note_id, folder, name):
        store.put_synced_note(note_id, title=note_id, body='', runs=(), folder_id=folder, folder_name=name, favorite=False,
                              created_at='2026-12-13T08:00:00+00:00', modified_at='2026-12-13T08:00:00+00:00')

    def test_a_broken_tree_is_the_same_sound_one_from_any_order(self):
        rows = {key: {'kind': 'folder', 'id': key, 'name': key, 'parent': parent, 'mark': None, 'order': 0, 'favorite': False}
                for key, parent in {'a': 'b', 'b': 'c', 'c': 'a', 'd': 'a', 'e': 'gone', 'f': 'e', 'g': 'g'}.items()}
        expected = {'a': None, 'b': 'c', 'c': 'a', 'd': 'a', 'e': None, 'f': 'e', 'g': None}
        for seed in range(50):
            keys = list(rows); random.Random(seed).shuffle(keys)
            sound = _sound({key: rows[key] for key in keys})
            self.assertEqual({key: item['parent'] for key, item in sound.items()}, expected)
            self.assertEqual(_sound(sound), sound)

    def test_two_folders_put_in_each_other(self):
        one, two = self.a.create_folder('One').id, self.a.create_folder('Two').id
        self.quiet()
        self.a.move_folder(one, two); self.b.move_folder(two, one)
        self.quiet()
        self.assertEqual(self.a.folder_parents(), self.b.folder_parents())
        self.assertEqual(self.names(self.a), {'One', 'Two'})
        self.a.trash_folder(two); self.quiet()
        self.assertNotIn('Two', self.names(self.b))

    def test_an_account_already_broken_heals_and_then_follows_a_deletion(self):
        one, two, old = (self.a.create_folder(name).id for name in ('One', 'Two', 'Old'))
        self.quiet()
        for key, parent in ((one, two), (two, one), (old, 'gone')):
            self.account.items[key]['parent'] = parent
        self.account.revision += 1
        self.b.trash_folder(old)
        self.quiet()
        for store in (self.a, self.b):
            self.assertEqual(self.names(store), {'One', 'Two'})
        self.assertEqual(NotesLayoutSync.validate([{'uid': k, 'data': v} for k, v in self.account.items.items()]),
                         self.account.items)

    def test_a_folder_that_came_with_a_page_is_not_published_after_it_was_deleted(self):
        folder = self.a.create_folder('Old').id
        self.a.create_folder('Kept')
        self.sync.run(self.a)
        self.page(self.b, 'one', folder, 'Old')       # and the pass stops before the folders
        self.a.trash_folder(folder); self.sync.run(self.a)
        self.b.soft_delete_note('one')
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Kept'}, {'Kept'}))

    def test_a_pass_that_stopped_does_not_make_folders_new(self):
        folder = self.a.create_folder('Old').id
        self.sync.run(self.a)
        self.b.create_folder('Other')
        self.account.stop = True
        with self.assertRaises(ConnectError):
            self.sync.run(self.b)
        self.account.stop = False
        self.a.trash_folder(folder); self.sync.run(self.a)
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Other'}, {'Other'}))

    def test_written_by_another_device_while_it_was_deleted(self):
        folder, other = self.a.create_folder('Old').id, self.a.create_folder('Other').id
        self.quiet()
        self.a.trash_folder(folder)
        self.b.reorder_folder(folder, other); self.b.set_folder_favorite(folder, True)
        self.account.meanwhile = lambda: self.sync.run(self.a)
        with self.assertRaises(ConnectError):       # asks for another pass
            self.sync.run(self.b)
        self.assertIn(folder, self.account.items)
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Other'}, {'Other'}))

    def test_deleted_here_before_the_folders_were_ever_exchanged(self):
        folder = self.a.create_folder('Old').id
        self.sync.run(self.a)
        self.page(self.b, 'one', folder, 'Old')
        self.b.trash_folder(folder)
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), (set(), set()))

    def test_undone_after_the_deletion_was_sent(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        trashed = self.a.trash_folder(folder); self.quiet()
        self.assertEqual(self.names(self.b), set())
        self.a.restore_trashed_folder(trashed); self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Old'}, {'Old'}))

    def test_changed_on_two_devices_is_one_folder_with_both_changes(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        self.a.rename_folder(folder, 'New'); self.b.set_folder_favorite(folder, True)
        self.quiet()
        for store in (self.a, self.b):
            self.assertEqual([(item.name, item.favorite) for item in store.list_folders()], [('New', True)])

    def test_a_folder_with_a_page_stays_and_can_be_renamed_for_all(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        self.page(self.b, 'late', folder, 'Old')
        self.a.trash_folder(folder); self.quiet()
        self.assertEqual(self.b.get_note('late').folder_id, folder)
        self.page(self.a, 'late', folder, 'Old'); self.quiet()
        self.assertIn(folder, self.account.items)
        self.b.rename_folder(folder, 'Again'); self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Again'}, {'Again'}))

    def test_an_order_the_person_changes_again_and_again_is_always_sent(self):
        one, two = self.a.create_folder('One').id, self.a.create_folder('Two').id
        self.quiet()
        order = lambda store: [item.id for item in store.root_items()]
        for turn in range(12):
            store, first, then = (self.a, one, two) if turn % 2 else (self.b, two, one)
            store.place_root('folder', first, 'folder:' + then)
            self.quiet()
            self.assertEqual((order(self.a), order(self.b)), ([first, then],) * 2, turn)

    def test_a_folder_that_came_back_with_a_page_is_the_same_on_every_device(self):
        outer, folder, other = (self.a.create_folder(name).id for name in ('Outer', 'Old', 'Other'))
        self.a.move_folder(folder, outer)
        self.quiet()
        self.b.set_folder_favorite(folder, True); self.sync.run(self.b)
        self.page(self.b, 'late', folder, 'Old')
        self.a.trash_folder(outer); self.sync.run(self.a); self.sync.run(self.b)
        self.page(self.a, 'late', folder, 'Old'); self.quiet()
        self.b.place_root('folder', folder, 'folder:' + other); self.quiet()
        self.assertEqual(NotesLayoutSync.snapshot(self.a), NotesLayoutSync.snapshot(self.b))
        self.assertEqual(self.names(self.a), {'Old', 'Other'})

    def test_a_page_the_account_does_not_have_brings_no_folder_back(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        self.page(self.b, 'mine', folder, 'Old')
        self.a.trash_folder(folder); self.sync.run(self.a)
        for _ in range(2):
            self.sync.run(self.b, pages=(set(), set()))
        self.assertNotIn(folder, self.account.items)
        self.assertEqual(self.names(self.b), {'Old'})

    def test_what_was_deleted_while_another_account_was_signed_in_is_not_deleted_from_this_one(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        self.b.trash_folder(folder)
        self.sync.run(self.b, account_wins=True)
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Old'}, {'Old'}))

    def test_a_library_that_goes_to_another_account_deletes_nothing_there(self):
        folder = self.a.create_folder('Old').id
        self.quiet()
        self.b.trash_folder(folder)
        self.b.forget_layout()
        self.quiet()
        self.assertEqual((self.names(self.a), self.names(self.b)), ({'Old'}, {'Old'}))

    def test_an_order_that_is_always_put_back_is_not_answered_for_ever(self):
        self.page(self.a, 'one', None, ''); self.page(self.a, 'two', None, '')
        self.sync.run(self.a)
        for _ in range(10):
            self.account.items['root'] = {'kind': 'root', 'id': 'root', 'order': ['note:two']}
            self.account.revision += 1; before = self.account.revision
            self.sync.run(self.a)
        self.assertEqual(self.account.revision, before)


if __name__ == '__main__':
    unittest.main()
