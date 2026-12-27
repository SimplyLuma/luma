# SPDX-License-Identifier: Apache-2.0
"""What was added in an app's old copy after its data had moved is brought along.

The libraries are made by Leaf's and Tide's own code. All data is synthetic.
"""
import contextlib
import errno
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

SOURCES = Path(__file__).parents[2]
sys.path[:0] = [str(SOURCES / 'luma-leaf'), str(SOURCES / 'luma-tide')]
from luma_installer import app_data_leftovers as leftovers
from luma_installer import app_data_migration as module
from luma_leaf.store import Library
from luma_tide.model import LibraryStore

LEAF, TIDE, CLOCK = 'org.projectluma.Leaf', 'org.projectluma.Tide', 'org.projectluma.Clock'
WEATHER, VIEWER = 'org.projectluma.Weather', 'org.projectluma.Viewer'
CONTACTS, TASKS = 'org.projectluma.Contacts', 'org.projectluma.Tasks'
OLD = {LEAF: 'leaf', TIDE: 'luma-tide', CLOCK: 'prairie/clock', WEATHER: 'prairie/weather', VIEWER: 'luma-viewer',
       CONTACTS: 'luma/contacts', TASKS: 'luma/tasks'}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.state = self.home / '.local/state/luma/app-migration'

    def old(self, app): return self.home / '.local/share' / OLD[app]
    def new(self, app): return self.home / '.var/app' / app / 'data' / OLD[app]

    def start(self, app, **options):
        """What the first lines of the signed application do."""
        with contextlib.redirect_stderr(io.StringIO()) as self.journal:
            return module.migrate(app, self.home, **options)

    def asked(self, app):
        with self.assertRaises(module.ReviewRequired): self.start(app)
        review = module.review(app, self.home)
        self.assertEqual((review['state'], review['choices']), ('conflict', ['keep-sandbox', 'keep-both']))
        return review['items'][0]['left_behind']['words']

    def tree(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*'))
                if p.is_file() and not p.name.endswith('-shm') and not (p.name.endswith('-wal') and not p.stat().st_size)}

    def settled(self, app):
        """The next start neither asks nor writes anything."""
        before = {p: p.stat().st_mtime_ns for p in self.state.rglob('*') if p.is_file()}
        mine = self.tree(self.new(app))
        with mock.patch.object(module.os, 'fsync', side_effect=AssertionError('a start waited for the disk')):
            self.start(app)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.state.rglob('*') if p.is_file()})
        self.assertEqual(mine, self.tree(self.new(app)))
        self.assertEqual(module.review(app, self.home)['state'], 'complete')
        self.assertEqual([p.name for p in self.state.iterdir() if '-work-' in p.name], [])


class LeafCase(Case):
    @contextlib.contextmanager
    def leaf(self, root):
        library = Library(root / 'library.sqlite3')
        try: yield library
        finally: library.db.close()

    def book(self, library, name):
        library.upsert_book(id=name, title=name.title(), authors=['A. Writer'], language='en', identifier='',
                            path=f'/books/{name}.epub', cover=None, stats=None)

    def books(self, root):
        with self.leaf(root) as library: return {b.id for b in library.books()}

    def moved(self, *books):
        with self.leaf(self.old(LEAF)) as library:
            for name in books or ('emma',): self.book(library, name)
        self.start(LEAF)


class Leaf(LeafCase):
    def test_books_added_in_the_old_copy_come_along_without_a_question(self):
        self.moved('emma')
        with self.leaf(self.new(LEAF)) as library: self.book(library, 'dracula')
        with self.leaf(self.old(LEAF)) as library:
            for name in ('persuasion', 'walden'): self.book(library, name)
            library.add_highlight('walden', 'r1', 'y', 'words', 1, 'a note')
            library.add_bookmark('walden', 'p1', 'words', 1)
            shelf = library.add_collection('Summer')
            library.set_in_collection(shelf.id, 'walden', True)
        before = self.tree(self.old(LEAF))
        self.start(LEAF)
        self.assertIn('added 2 books, 1 highlight, 1 bookmark and 1 collection', self.journal.getvalue())
        with self.leaf(self.new(LEAF)) as library:
            self.assertEqual({b.id for b in library.books()}, {'emma', 'dracula', 'persuasion', 'walden'})
            self.assertEqual([h.note for h in library.highlights('walden')], ['a note'])
            self.assertEqual(len(library.bookmarks('walden')), 1)
            self.assertEqual([(c.name, c.books) for c in library.collections()], [('Summer', ['walden'])])
        self.assertEqual(self.tree(self.old(LEAF)), before)
        self.settled(LEAF)

    def test_a_computer_that_has_them_today_and_a_second_and_third_round(self):
        self.moved('emma')
        for name in ('persuasion', 'walden', 'dracula'):
            with self.leaf(self.old(LEAF)) as library: self.book(library, name)
            self.start(LEAF)
            self.assertIn(name, self.books(self.new(LEAF)))
            self.settled(LEAF)

    def test_a_book_deleted_in_the_application_does_not_return(self):
        self.moved('emma', 'walden')
        with self.leaf(self.new(LEAF)) as library, library.db: library.db.execute("DELETE FROM books WHERE id='walden'")
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'dracula')
        self.start(LEAF)
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'dracula'})
        with self.leaf(self.new(LEAF)) as library, library.db: library.db.execute("DELETE FROM books WHERE id='dracula'")
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'persuasion')
        self.start(LEAF)
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'persuasion'})

    def test_reading_on_in_the_old_copy_is_asked_and_the_later_position_wins(self):
        self.moved('emma')
        with self.leaf(self.old(LEAF)) as library:
            self.book(library, 'walden')
            library.set_position('emma', 'cfi-far', device='old')
        self.assertEqual(self.asked(LEAF), '1 book and changes to 1 book')
        self.assertEqual(self.books(self.new(LEAF)), {'emma'})
        self.start(LEAF, decision='keep-both')
        with self.leaf(self.new(LEAF)) as library:
            self.assertEqual(library.book('emma').position, 'cfi-far')
            self.assertIsNotNone(library.book('walden'))
        self.settled(LEAF)

    def test_an_older_position_there_is_no_reason_to_ask(self):
        self.moved('emma')
        with self.leaf(self.old(LEAF)) as library: library.set_position('emma', 'cfi-old', device='old', at=1000.)
        with self.leaf(self.new(LEAF)) as library: library.set_position('emma', 'cfi-new', device='new', at=2000.)
        self.start(LEAF)
        with self.leaf(self.new(LEAF)) as library: self.assertEqual(library.book('emma').position, 'cfi-new')
        self.settled(LEAF)

    def test_no_is_an_answer_until_something_else_is_added(self):
        self.moved('emma')
        with self.leaf(self.old(LEAF)) as library: library.set_position('emma', 'cfi-far', device='old')
        self.asked(LEAF)
        self.start(LEAF, decision='keep-sandbox')
        with self.leaf(self.new(LEAF)) as library: self.assertIsNone(library.book('emma').position)
        self.settled(LEAF)
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'walden')
        self.start(LEAF)
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'walden'})

    def test_a_note_in_a_book_that_is_gone_here_is_asked(self):
        self.moved('emma', 'walden')
        with self.leaf(self.new(LEAF)) as library, library.db: library.db.execute("DELETE FROM books WHERE id='walden'")
        with self.leaf(self.old(LEAF)) as library: library.add_highlight('walden', 'r', 'y', 'words', 1)
        self.assertEqual(self.asked(LEAF), '1 highlight and 1 book')
        self.start(LEAF, decision='keep-both')
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'walden'})

    def test_data_deleted_with_the_application_brings_only_the_later_books(self):
        self.moved('emma')
        shutil.rmtree(self.home / '.var/app' / LEAF)
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'walden')
        self.start(LEAF)
        self.assertEqual(self.books(self.new(LEAF)), {'walden'})
        self.settled(LEAF)

    def test_the_old_copy_is_still_open(self):
        self.moved('emma')
        with self.leaf(self.old(LEAF)) as library:
            self.book(library, 'walden')            # still in the write-ahead log
            self.start(LEAF)
            self.assertEqual(self.books(self.new(LEAF)), {'emma', 'walden'})
            self.book(library, 'dracula')
        self.start(LEAF)
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'walden', 'dracula'})
        self.settled(LEAF)

    def test_the_same_server_twice_is_one_server(self):
        self.moved('emma')
        with self.leaf(self.new(LEAF)) as library:
            mine = library.add_source('opds', 'Shelf', 'https://books.example.org', 'ann')
        with self.leaf(self.old(LEAF)) as library:
            other = library.add_source('opds', 'Shelf', 'https://books.example.org', 'ann')
            library.upsert_book(id='far', title='Far', authors=[], language='en', identifier='', path=None,
                                source=other.id, remote_url='https://books.example.org/far', cover=None, stats=None)
        self.start(LEAF)
        with self.leaf(self.new(LEAF)) as library:
            self.assertEqual([s.id for s in library.sources()], [mine.id])
            self.assertEqual(library.book('far').source, mine.id)

    def test_both_have_data_and_nothing_was_ever_imported(self):
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'emma')
        with self.leaf(self.new(LEAF)) as library: self.book(library, 'walden')
        with self.assertRaises(module.ReviewRequired): self.start(LEAF)
        self.assertIn('keep-both', module.review(LEAF, self.home)['choices'])
        self.start(LEAF, decision='keep-both')
        self.assertEqual(self.books(self.new(LEAF)), {'emma', 'walden'})
        self.settled_after_first(LEAF)

    def settled_after_first(self, app):
        self.start(app)
        self.settled(app)

    def test_an_earlier_no_with_an_unknown_base_is_asked_not_assumed(self):
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'emma')
        with self.leaf(self.new(LEAF)) as library: self.book(library, 'walden')
        self.start(LEAF, decision='keep-sandbox')
        self.settled_after_first(LEAF)
        # The same on a computer where the update finds a later addition.
        for name in ('.old-copy.json', '.old-copy-known.json'): (self.state / (LEAF + name)).unlink()
        time.sleep(.02)
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'dracula')
        self.assertEqual(self.asked(LEAF), '2 books')

    def test_rollback_and_the_old_code_see_what_they_know(self):
        self.moved('emma')
        receipt, ready = (self.state / (LEAF + s) for s in ('.json', '.ready.json'))
        before = receipt.read_bytes(), ready.read_bytes()
        with self.leaf(self.old(LEAF)) as library: self.book(library, 'walden')
        self.start(LEAF)
        self.assertEqual((receipt.read_bytes(), ready.read_bytes()), before)
        self.assertEqual(self.books(self.old(LEAF)), {'emma', 'walden'})


class Interrupted(LeafCase):
    def setUp(self):
        super().setUp()
        self.moved('emma')
        with self.leaf(self.old(LEAF)) as library:
            for number in range(40): self.book(library, f'book-{number}')
        self.old_before = self.tree(self.old(LEAF))

    def test_power_cut_at_every_step(self):
        """A process that dies at the n-th wait for the disk, for every n, then a normal start."""
        saved = self.home / 'saved'
        shutil.copytree(self.home / '.var', saved / 'var'); shutil.copytree(self.state, saved / 'state')
        for step in range(1, 30):
            shutil.rmtree(self.home / '.var'); shutil.rmtree(self.state)
            shutil.copytree(saved / 'var', self.home / '.var'); shutil.copytree(saved / 'state', self.state)
            child = os.fork()
            if not child:
                calls = [0]
                def cut(name):
                    real = getattr(os, name)
                    def call(*arguments, **options):
                        calls[0] += 1
                        if calls[0] == step: os._exit(9)
                        return real(*arguments, **options)
                    return call
                os.fsync, os.replace = cut('fsync'), cut('replace')
                try: self.start(LEAF)
                finally: os._exit(0)
            died = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            self.assertIn(len(self.books(self.new(LEAF))), (1, 41))
            self.start(LEAF)
            self.assertEqual(len(self.books(self.new(LEAF))), 41)
            self.assertEqual(self.tree(self.old(LEAF)), self.old_before)
            self.settled(LEAF)
            if died == 0: return
        self.fail('the steps never ended')

    def test_killed_inside_the_transaction(self):
        child = os.fork()
        if not child:
            real = leftovers.Leaf.apply
            def half(store, db, plan):
                real(store, db, plan); os._exit(9)
            leftovers.Leaf.apply = half
            try: self.start(LEAF)
            finally: os._exit(0)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 9)
        self.assertEqual(self.books(self.new(LEAF)), {'emma'})
        self.start(LEAF)
        self.assertEqual(len(self.books(self.new(LEAF))), 41)
        self.settled(LEAF)

    def test_full_disk_opens_the_application_as_it_was(self):
        def full(*_arguments): raise OSError(errno.ENOSPC, 'No space left on device')
        for target, name in ((leftovers.Database, '_copy'), (leftovers.Leaf, 'apply'), (module, '_atomic_json')):
            with mock.patch.object(target, name, full): self.start(LEAF)
            self.assertIn('No space left', self.journal.getvalue())
        shutil.rmtree(self.home / '.var/app' / LEAF)
        with mock.patch.object(leftovers.Leaf, '_empty', full): self.start(LEAF)
        self.assertEqual(self.tree(self.old(LEAF)), self.old_before)
        self.start(LEAF)
        self.assertEqual(len(self.books(self.new(LEAF))), 40)

    def test_a_full_disk_in_the_middle_of_the_transaction_leaves_the_library(self):
        def limited(store, db, plan, real=leftovers.Leaf.apply):
            db.execute('PRAGMA main.max_page_count=1')
            db.execute('CREATE TABLE main.filler(x)'); real(store, db, plan)
        with mock.patch.object(leftovers.Leaf, 'apply', limited): self.start(LEAF)
        self.assertIn('full', self.journal.getvalue())
        self.assertEqual(self.books(self.new(LEAF)), {'emma'})
        self.start(LEAF)
        self.assertEqual(len(self.books(self.new(LEAF))), 41)

    def test_two_starts_at_once(self):
        children = []
        for _ in range(4):
            child = os.fork()
            if not child:
                code = 1
                try: self.start(LEAF); code = 0
                except module.MigrationError as error: code = 0 if 'already migrating' in str(error) else 2
                finally: os._exit(code)
            children.append(child)
        self.assertEqual({os.waitstatus_to_exitcode(os.waitpid(c, 0)[1]) for c in children}, {0})
        self.start(LEAF)
        self.assertEqual(len(self.books(self.new(LEAF))), 41)
        self.settled(LEAF)

    def test_not_compared_while_the_application_runs(self):
        with self.leaf(self.new(LEAF)):
            self.start(LEAF, compare=False)
        self.assertEqual(self.books(self.new(LEAF)), {'emma'})
        self.start(LEAF)
        self.assertEqual(len(self.books(self.new(LEAF))), 41)

    def test_a_damaged_old_library_does_not_keep_the_application_closed(self):
        with (self.old(LEAF) / 'library.sqlite3').open('r+b') as stream: stream.write(b'x' * 4096)
        for suffix in ('-wal', '-shm'): (self.old(LEAF) / ('library.sqlite3' + suffix)).unlink(missing_ok=True)
        self.start(LEAF)
        self.assertIn('cannot be read and stays', self.journal.getvalue())
        self.settled(LEAF)

    def test_a_link_in_place_of_the_library_is_never_followed(self):
        library = self.new(LEAF) / 'library.sqlite3'
        outside = self.home / 'outside.sqlite3'
        shutil.move(library, outside); library.symlink_to(outside)
        before = outside.read_bytes()
        self.start(LEAF)
        self.assertEqual(outside.read_bytes(), before)
        self.assertTrue(library.is_symlink())


class TideLibrary(Case):
    def song(self, store, source, number):
        with store.transaction() as db:
            db.execute("INSERT INTO tracks(id,identity_kind,identity_value,title,artist,album,album_artist,duration_ns,"
                       "disc_number,track_number,year,genre,search_text,added_at) VALUES(?,'digest',?,?,'','','',1,1,1,2020,'','',1)",
                       (f't{number}', f'd{number}', f'Song {number}'))
            db.execute("INSERT INTO copies(id,track_id,source_id,uri,content_digest,format,bitrate,sample_rate,channels,size,"
                       "mtime_ns,availability,last_seen) VALUES(?,?,?,?,'','flac',1,1,2,1,1,'available',1)",
                       (f'c{number}', f't{number}', source, f'file:///music/{number}.flac'))

    def source(self, store, name, local=1):
        with store.transaction() as db:
            db.execute("INSERT INTO sources(id,name,kind,uri,local,state,created_at,auth_ref) VALUES(?,?,'folder',?,?,'online',1,?)",
                       (name, name, 'file:///' + name, local, None if local else 'ref-' + name))

    def playlist(self, store, key, name, songs, at=1):
        with store.transaction() as db:
            db.execute('INSERT INTO playlists VALUES(?,?,1,?) ON CONFLICT(id) DO UPDATE SET updated_at=?', (key, name, at, at))
            db.execute('DELETE FROM playlist_items WHERE playlist_id=?', (key,))
            for position, song in enumerate(songs): db.execute('INSERT INTO playlist_items VALUES(?,?,?)', (key, position, song))

    def setUp(self):
        super().setUp()
        with LibraryStore(self.old(TIDE) / 'library.db') as store:
            self.source(store, 'music')
            for number in range(3): self.song(store, 'music', number)
            self.playlist(store, 'p1', 'Morning', ['t0', 't1'])
        self.start(TIDE)

    def rows(self, sql):
        with LibraryStore(self.new(TIDE) / 'library.db') as store:
            return [tuple(row) for row in store._connection.execute(sql)]

    def test_accounts_playlists_and_favorites_come_along(self):
        with LibraryStore(self.new(TIDE) / 'library.db') as store: self.playlist(store, 'mine', 'Evening', ['t2'])
        with LibraryStore(self.old(TIDE) / 'library.db') as store:
            self.source(store, 'server', local=0); self.song(store, 'server', 7)
            self.playlist(store, 'p2', 'Evening', ['t7', 't0', 't7'])
            with store.transaction() as db: db.execute("UPDATE tracks SET favorite=1, play_count=9 WHERE id='t1'")
        self.start(TIDE)
        self.assertIn('added 1 music source, 1 playlist and 1 favorite song', self.journal.getvalue())
        self.assertEqual(self.rows("SELECT id,auth_ref FROM sources ORDER BY id"), [('music', None), ('server', 'ref-server')])
        self.assertEqual(self.rows("SELECT name FROM playlists ORDER BY name"), [('Evening',), ('Evening 2',), ('Morning',)])
        self.assertEqual(self.rows("SELECT track_id FROM playlist_items WHERE playlist_id='p2' ORDER BY position"),
                         [('t7',), ('t0',), ('t7',)])
        self.assertEqual(self.rows("SELECT id FROM tracks WHERE favorite=1"), [('t1',)])
        self.assertEqual(self.rows("SELECT id FROM copies WHERE source_id='server'"), [('c7',)])
        self.settled(TIDE)

    def test_playing_music_there_is_nothing_to_ask_about(self):
        with LibraryStore(self.old(TIDE) / 'library.db') as store, store.transaction() as db:
            db.execute('UPDATE tracks SET play_count=5')
            db.execute("INSERT INTO queue VALUES(0,'t1',NULL,5)")
        self.start(TIDE)
        self.settled(TIDE)

    def test_a_longer_playlist_is_asked(self):
        with LibraryStore(self.old(TIDE) / 'library.db') as store: self.playlist(store, 'p1', 'Morning', ['t0', 't2'], at=99)
        self.assertEqual(self.asked(TIDE), 'changes to 1 playlist')
        self.start(TIDE, decision='keep-both')
        self.assertEqual(self.rows("SELECT track_id FROM playlist_items WHERE playlist_id='p1' ORDER BY position"),
                         [('t0',), ('t1',), ('t2',)])
        self.settled(TIDE)

    def test_an_application_without_a_library_gets_one_it_can_open(self):
        shutil.rmtree(self.home / '.var/app' / TIDE)
        with LibraryStore(self.old(TIDE) / 'library.db') as store: self.playlist(store, 'p2', 'Evening', ['t1'])
        self.start(TIDE)
        self.assertEqual(self.rows('SELECT name FROM playlists'), [('Evening',)])
        self.assertEqual(self.rows('SELECT count(*) FROM session'), [(1,)])


class SmallDocuments(Case):
    def write(self, root, name, value):
        root.mkdir(parents=True, exist_ok=True); (root / name).write_text(json.dumps(value))

    def check(self, app, name, first, later, mine, expected, asked=None):
        with self.subTest(app=app):
            self.write(self.old(app), name, first)
            self.start(app)
            self.write(self.new(app), name, mine)
            self.write(self.old(app), name, later)
            before = self.tree(self.old(app))
            if asked:
                self.assertEqual(self.asked(app), asked)
                self.assertEqual(json.loads((self.new(app) / name).read_text()), mine)
                self.start(app, decision='keep-both')
            else: self.start(app)
            self.assertEqual(json.loads((self.new(app) / name).read_text()), expected)
            self.assertEqual(self.tree(self.old(app)), before)
            self.settled(app)

    def test_every_other_application_with_storage_of_its_own(self):
        a, b, c, d = ({'uid': u, 'label': u, 'zone': 'UTC'} for u in 'abcd')
        self.check(CLOCK, 'state.json', {'world': [a, b], 'alarms': []}, {'world': [a, b, c], 'alarms': [{'uid': 'x'}]},
                   {'world': [b, d], 'world_setup_done': True}, {'world': [b, d, c], 'world_setup_done': True})
        a, b, c = ({'uid': u, 'name': u, 'latitude': 1.0} for u in 'abc')
        self.check(WEATHER, 'places.json', [a], [a, b], [c], [c, b])
        def file(path, at): return {'path': path, 'name': path, 'opened_at': at, 'page': int(at)}
        self.check(VIEWER, 'recents.json', {'version': 1, 'files': [file('a', 1.), file('b', 1.)]},
                   {'version': 1, 'files': [file('a', 9.), file('b', 1.), file('c', 5.)]},
                   {'version': 1, 'files': [file('b', 4.), file('a', 2.)]},
                   {'version': 1, 'files': [file('b', 4.), file('a', 9.), file('c', 5.)]})
        def share(at, on): return {'share_mobile': on, 'updated': at}
        self.check(CONTACTS, 'sharing.json', {'version': 1, 'contacts': {'a': share(1, True)}},
                   {'version': 1, 'contacts': {'a': share(5, False), 'b': share(3, True)}},
                   {'version': 1, 'contacts': {'a': share(2, True)}},
                   {'version': 1, 'contacts': {'a': share(5, False), 'b': share(3, True)}},
                   asked='1 sharing choice and changes to 1 sharing choice')
        def note(*ids): return {'comments': [{'id': i, 'text': i} for i in ids]}
        self.check(TASKS, 'local.json', {'version': 1, 'tasks': {'a': note('1')}},
                   {'version': 1, 'tasks': {'a': note('1', '2'), 'b': {'flag': True}}},
                   {'version': 1, 'tasks': {'a': note('1', '3')}},
                   {'version': 1, 'tasks': {'a': note('1', '3', '2'), 'b': {'flag': True}}},
                   asked='1 task’s details and changes to 1 task’s details')

    def test_a_first_storage_written_after_the_first_start(self):
        self.start(WEATHER)
        self.write(self.old(WEATHER), 'places.json', {'places': [{'uid': 'a', 'name': 'A'}]})
        self.start(WEATHER)
        self.assertEqual(json.loads((self.new(WEATHER) / 'places.json').read_text()), {'places': [{'uid': 'a', 'name': 'A'}]})
        self.settled(WEATHER)

    def test_a_cache_is_never_a_question(self):
        for root in ('.cache/prairie-weather', f'.var/app/{WEATHER}/cache/prairie-weather'):
            self.write(self.home / root, 'forecast.json', {})
        self.start(WEATHER)
        self.assertEqual(module.review(WEATHER, self.home)['state'], 'complete')

    def test_every_copied_storage_is_watched_or_says_why_not(self):
        for app, paths in module.PATHS.items():
            durable = [path for path, _ in paths if not path.startswith('.cache/')]
            if app in leftovers.WATCHED: self.assertEqual(set(leftovers.WATCHED[app]), set(durable), app)
            elif paths: self.assertTrue(leftovers.NOT_WATCHED.get(app), app)
        self.assertFalse(set(leftovers.WATCHED) & set(leftovers.NOT_WATCHED))


if __name__ == '__main__':
    unittest.main()
