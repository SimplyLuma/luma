# SPDX-License-Identifier: Apache-2.0
"""What a person added in an app's old copy after its data had moved.

The operating system image carries older copies of some applications, each with
storage of its own. The first start of the signed application copies that
storage once (app_data_migration). When the old copy is used again afterwards,
because the application was removed for a while or its command was typed, what
is added there stays behind. This module finds it and adds it.

Three states are compared: the old storage as it was when it was last looked at
(the base), the old storage now, and the application's own data now. Only what
is new since the base counts, so an entry that was deleted in the application
does not return. New entries are added without a question, because adding them
changes nothing else. Anything that would change an existing entry, and
anything that cannot be told from an earlier deletion, is asked first.

The old storage is only ever read. The application's own file is changed in
one SQLite transaction or by one rename, so a power cut or a full disk leaves
either the state before or the state after, and a repeated attempt finds the
added entries already there.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile


class Unreadable(ValueError):
    """The old storage cannot be read, now or ever; it stays where it is."""


@contextlib.contextmanager
def _own():
    """The application's own data being unreadable says nothing about the old storage."""
    try: yield
    except Unreadable as error: raise OSError(f'The application has unreadable data: {error}') from error


@dataclass
class Plan:
    """What the old copy has that the application does not."""
    new: dict[str, dict[str, str]] = field(default_factory=dict)       # kind -> id -> label
    changed: dict[str, dict[str, str]] = field(default_factory=dict)
    ask: bool = False
    known: dict[str, dict[str, str]] = field(default_factory=dict)     # all the old copy has: the next base

    def __bool__(self) -> bool:
        return any(self.new.values()) or any(self.changed.values())

    def add(self, kind, key, label, *, changed=False) -> None:
        (self.changed if changed else self.new).setdefault(kind, {})[key] = str(label or '')


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


def _regular(path: Path) -> bool:
    """True for this user's own regular file, False when there is none."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise Unreadable('Application data has an unsafe owner, link or type.')
    return True


def _sync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


@contextlib.contextmanager
def _replacement(path: Path):
    """Write beside ``path`` and rename over it; nothing is left behind on failure."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.adding-', dir=path.parent)
    os.close(fd)
    try:
        yield Path(name)
        with open(name, 'rb') as stream: os.fsync(stream.fileno())
        os.replace(name, path)
        _sync_folder(path.parent)
    finally:
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(name + suffix).unlink(missing_ok=True)


class Documents:
    """One JSON document with entries that have an identity of their own."""

    def __init__(self, file, key, *, kind, label, entries, newest=None, quiet=False, union=None):
        self.file, self.key, self.kind, self.label = file, key, kind, label
        self.entries = entries      # the member that holds them, unless the document is the list itself
        self.newest = newest        # the member that says when an entry last changed
        self.quiet = quiet          # a later state of an entry replaces an earlier one unasked
        self.union = union          # a list inside an entry whose items have an id

    files = property(lambda self: (self.file,))

    def _read(self, root: Path):
        """(document, {id: entry}, entries are a mapping); an absent file is an empty document."""
        path = root / self.file
        if not _regular(path): return None, {}, False
        try: document = json.loads(path.read_text(encoding='utf-8'))
        except (ValueError, UnicodeError) as error: raise Unreadable('The document is damaged.') from error
        holder = document
        if isinstance(document, dict): holder = document.get(self.entries, [])
        if isinstance(holder, dict):
            return document, {str(key): value for key, value in holder.items() if isinstance(value, dict)}, True
        if not isinstance(holder, list): raise Unreadable('The document has another form.')
        return document, {str(entry[self.key]): entry for entry in holder
                          if isinstance(entry, dict) and self.key in entry}, False

    def inventory(self, root, work):
        return {self.kind: {key: _hash(entry) for key, entry in self._read(root)[1].items()}}

    def plan(self, native, sandbox, base, work):
        plan = Plan()
        with _own(): ours = self._read(sandbox)[1]
        known = None if base is None else base.get(self.kind, {})
        there = plan.known[self.kind] = {}
        for key, entry in self._read(native)[1].items():
            before = None if known is None else known.get(key)
            mark = there[key] = _hash(entry)
            if before == mark: continue
            label = entry.get(self.label, '')
            if key not in ours:
                plan.add(self.kind, key, label)
                # Changed there after it had moved, and gone here: deleted or not?
                plan.ask |= known is None or before is not None
            elif self._later(entry, ours[key], before):
                plan.add(self.kind, key, label, changed=True)
                plan.ask |= not self.quiet
        return plan

    def _later(self, theirs, ours, before):
        if theirs == ours: return False
        if self.union:
            here = {item.get('id') for item in ours.get(self.union, []) if isinstance(item, dict)}
            if any(isinstance(item, dict) and item.get('id') not in here for item in theirs.get(self.union, [])):
                return True
        if self.newest:
            return float(theirs.get(self.newest) or 0) > float(ours.get(self.newest) or 0)
        return before is not None and _hash(ours) == before

    def combine(self, native, sandbox, plan, work):
        source, theirs, _ = self._read(native)
        with _own(): document, ours, mapping = self._read(sandbox)
        if document is None:
            mapping = isinstance(source, dict) and isinstance(source.get(self.entries), dict)
            document = [] if isinstance(source, list) else {
                **({'version': source['version']} if 'version' in source else {}), self.entries: {} if mapping else []}
        holder = document if isinstance(document, list) else document.setdefault(self.entries, [])
        for key in plan.new.get(self.kind, {}):
            if key not in theirs: continue
            if mapping: holder[key] = theirs[key]
            else: holder.append(theirs[key])
        for key in plan.changed.get(self.kind, {}):
            if key not in theirs or key not in ours: continue
            merged = {**ours[key], **theirs[key]}
            if self.union:
                here = [item for item in ours[key].get(self.union, []) if isinstance(item, dict)]
                seen = {item.get('id') for item in here}
                merged[self.union] = here + [item for item in theirs[key].get(self.union, [])
                                             if isinstance(item, dict) and item.get('id') not in seen]
            if mapping: holder[key] = merged
            else: holder[holder.index(ours[key])] = merged
        with _replacement(sandbox / self.file) as temporary:
            temporary.write_text(json.dumps(document, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')


class Database:
    """One SQLite library. Subclasses say which rows are entries of a person."""

    file = ''
    seed = ()       # tables whose rows a new, empty library needs

    files = property(lambda self: (self.file, self.file + '-wal'))

    def _copy(self, root: Path, work: Path) -> Path | None:
        """A consistent copy of a library that may still be open, with its write-ahead log."""
        path = root / self.file
        if not _regular(path): return None
        for suffix in ('-wal', '-shm', '-journal'): _regular(Path(str(path) + suffix))
        fd, name = tempfile.mkstemp(prefix='library-', dir=work); os.close(fd)
        original = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
        copy = sqlite3.connect(name)
        try:
            original.backup(copy)
            if copy.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise Unreadable('The library is damaged.')
            copy.execute('PRAGMA journal_mode=DELETE')
        except sqlite3.OperationalError: raise
        except sqlite3.DatabaseError as error: raise Unreadable('The library is damaged.') from error
        finally:
            copy.close(); original.close()
        return Path(name)

    @contextlib.contextmanager
    def _both(self, native: Path, library: Path):
        """The application's library with the old one attached read-only as ``old``."""
        db = sqlite3.connect(library.as_uri(), uri=True, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA synchronous=FULL')
            db.execute('ATTACH DATABASE ? AS old', (native.as_uri() + '?mode=ro',))
            if (db.execute('PRAGMA old.user_version').fetchone()[0]
                    > db.execute('PRAGMA main.user_version').fetchone()[0]):
                raise sqlite3.NotSupportedError('The old library is from a later version than the application.')
            yield db
        finally: db.close()

    def _columns(self, db, schema, table):
        return [row[1] for row in db.execute(f'PRAGMA {schema}.table_info({table})')]

    def _insert(self, db, table, row, **values):
        """Copy a row by the columns both versions have; an entry already there stays."""
        columns = [name for name in self._columns(db, 'main', table) if name in row.keys()]
        return db.execute(f"INSERT INTO main.{table} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))}) "
                          'ON CONFLICT DO NOTHING', [values.get(name, row[name]) for name in columns]).rowcount

    def _empty(self, native: Path, path: Path) -> None:
        """A library of the old version without entries, for an application without one."""
        with _replacement(path) as temporary:
            db = sqlite3.connect(temporary, isolation_level=None)
            try:
                db.execute('ATTACH DATABASE ? AS old', (str(native),))
                db.execute('BEGIN')
                for kind, name, sql in db.execute(
                        "SELECT type,name,sql FROM old.sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                        "ORDER BY type='table' DESC").fetchall():
                    db.execute(sql)
                for table in self.seed:
                    if self._columns(db, 'old', table):
                        db.execute(f'INSERT INTO main.{table} SELECT * FROM old.{table}')
                version = db.execute('PRAGMA old.user_version').fetchone()[0]
                db.execute(f'PRAGMA main.user_version={int(version)}')
                db.execute('COMMIT')
            finally: db.close()

    def inventory(self, root, work):
        copy = self._copy(root, work)
        if copy is None: return {}
        db = sqlite3.connect(copy); db.row_factory = sqlite3.Row
        try: return {kind: {key: _hash(value) for key, (value, _label) in rows.items()}
                     for kind, rows in self.entries(db, 'main').items()}
        except sqlite3.Error as error: raise Unreadable('The library has another form.') from error
        finally: db.close(); copy.unlink()

    def plan(self, native, sandbox, base, work):
        theirs = self._copy(native, work)
        if theirs is None: return Plan()
        with _own(): ours = self._copy(sandbox, work)
        if ours is None:
            ours = work / 'empty'; self._empty(theirs, ours)
        try:
            with self._both(theirs, ours) as db: return self.compare(db, base)
        finally: theirs.unlink(missing_ok=True); ours.unlink(missing_ok=True)

    def combine(self, native, sandbox, plan, work):
        theirs = self._copy(native, work)
        library = sandbox / self.file
        try:
            if not _regular(library): self._empty(theirs, library)
            with self._both(theirs, library) as db:
                db.execute('BEGIN IMMEDIATE')
                try:
                    self.apply(db, plan)
                    if db.execute('PRAGMA main.foreign_key_check').fetchone() is not None:
                        raise sqlite3.IntegrityError('The combined library is incomplete.')
                except BaseException:
                    with contextlib.suppress(sqlite3.Error): db.execute('ROLLBACK')
                    raise
                db.execute('COMMIT')
                with contextlib.suppress(sqlite3.Error): db.execute('PRAGMA main.wal_checkpoint(TRUNCATE)')
        finally: theirs.unlink(missing_ok=True)

    def entries(self, db, schema):
        """kind -> id -> (what counts as a change, label)."""
        raise NotImplementedError

    def compare(self, db, base):
        plan = Plan()
        ours = self.entries(db, 'main')
        still = {}      # kind -> what the old copy has not touched since the base
        for kind, rows in self.entries(db, 'old').items():
            known = None if base is None else base.get(kind, {})
            there = plan.known[kind] = {}
            for key, (value, label) in rows.items():
                before = None if known is None else known.get(key)
                there[key] = _hash(value)
                if before == there[key]: still.setdefault(kind, set()).add(key)
                if before == there[key] or key in ours[kind]: continue
                plan.add(kind, key, label)
                plan.ask |= known is None or before is not None
        self.changes(db, plan, still)
        return plan

    def changes(self, db, plan, still): pass
    def apply(self, db, plan): raise NotImplementedError


class Leaf(Database):
    """Books, highlights, bookmarks, collections and libraries on a server.

    Reading position, shelf and notes carry the time they changed; the later
    one is the one that counts, as when two devices sync. Page settings belong
    to each copy.
    """
    file = 'library.sqlite3'

    def entries(self, db, schema):
        def rows(sql): return db.execute(sql.replace('@', schema + '.')).fetchall()
        # A deleted highlight is no entry: a deletion in the old copy is not carried over.
        marks = '(SELECT title FROM @books WHERE @books.id=book_id)'.replace('@', schema + '.')
        return {
            'book': {r['id']: ([r['shelf'], r['position']], r['title']) for r in rows('SELECT * FROM @books')},
            'highlight': {r['id']: ([r['colour'], r['note']], r['label']) for r in
                          rows(f'SELECT *, {marks} AS label FROM @highlights WHERE deleted=0')},
            'bookmark': {r['id']: ([], r['label']) for r in
                         rows(f'SELECT *, {marks} AS label FROM @bookmarks WHERE deleted=0')},
            'collection': {r['id']: ([], r['name']) for r in rows('SELECT * FROM @collections')},
            'member': {r['collection_id'] + '\n' + r['book_id']: ([], '') for r in rows('SELECT * FROM @collection_books')},
            'library': {r['id']: ([r['kind'], r['url'], r['username']], r['name']) for r in rows('SELECT * FROM @sources')},
        }

    #: columns that change together, by the column that says when
    LATER = {'books': (('position_at', ('position', 'position_at', 'position_device')), ('shelf_at', ('shelf', 'shelf_at'))),
             'highlights': (('updated_at', ('colour', 'note', 'updated_at')),)}

    def _later(self, db, table):
        """(id, columns to take) for each row the old copy changed last."""
        both = set(self._columns(db, 'main', table)) & set(self._columns(db, 'old', table))
        alive = 'AND n.deleted=0 AND o.deleted=0' if table == 'highlights' else ''
        for moment, columns in self.LATER[table]:
            if moment not in both: continue
            for row in db.execute(f'SELECT n.id FROM main.{table} n JOIN old.{table} o ON o.id=n.id '
                                  f'WHERE COALESCE(o.{moment},0) > COALESCE(n.{moment},0) AND o.{columns[0]} IS NOT NULL {alive} '
                                  f'AND ({" OR ".join(f"o.{c} IS NOT n.{c}" for c in columns[:-1])})').fetchall():
                yield row['id'], columns

    def changes(self, db, plan, still):
        titles = {r['id']: r['title'] for r in db.execute('SELECT id,title FROM old.books UNION SELECT id,title FROM main.books')}
        books = {r['id']: r['book_id'] for r in db.execute('SELECT id,book_id FROM main.highlights')}
        for table, kind in (('books', 'book'), ('highlights', 'highlight')):
            for key, _columns in self._later(db, table):
                if key in still.get(kind, ()): continue
                plan.add(kind, key, titles.get(key if kind == 'book' else books.get(key), ''), changed=True)
                plan.ask = True
        # A note in a book that is gone here brings the book along, but only when asked.
        here = {r[0] for r in db.execute('SELECT id FROM main.books')} | set(plan.new.get('book', {}))
        for kind in ('highlight', 'bookmark'):
            for key in plan.new.get(kind, {}):
                book = db.execute(f'SELECT book_id FROM old.{kind}s WHERE id=?', (key,)).fetchone()[0]
                if book not in here:
                    plan.add('book', book, titles.get(book, '')); here.add(book); plan.ask = True
        collections = {r[0] for r in db.execute('SELECT id FROM main.collections')} | set(plan.new.get('collection', {}))
        members = {key: '' for key in plan.new.pop('member', {})
                   if key.split('\n')[0] in collections and key.split('\n')[1] in here}
        if members: plan.new['member'] = members
        # The same server under another identity is the same server.
        same = {tuple(r) for r in db.execute('SELECT kind,url,username FROM main.sources')}
        for key in list(plan.new.get('library', {})):
            row = db.execute('SELECT kind,url,username FROM old.sources WHERE id=?', (key,)).fetchone()
            if tuple(row) in same: del plan.new['library'][key]

    def apply(self, db, plan):
        servers = {r['theirs']: r['ours'] for r in db.execute(
            'SELECT o.id AS theirs, n.id AS ours FROM old.sources o JOIN main.sources n '
            'ON n.kind=o.kind AND n.url=o.url AND n.username=o.username')}
        def copy(table, kind, **values):
            for key in plan.new.get(kind, {}):
                row = db.execute(f'SELECT * FROM old.{table} WHERE id=?', (key,)).fetchone()
                if row is not None: self._insert(db, table, row, **values)
        copy('sources', 'library')
        for key in plan.new.get('book', {}):
            row = db.execute('SELECT * FROM old.books WHERE id=?', (key,)).fetchone()
            if row is not None: self._insert(db, 'books', row, source=servers.get(row['source'], row['source']))
        copy('highlights', 'highlight'); copy('bookmarks', 'bookmark'); copy('collections', 'collection')
        for key in plan.new.get('member', {}):
            db.execute('INSERT INTO main.collection_books VALUES (?,?) ON CONFLICT DO NOTHING', key.split('\n'))
        for table, kind in (('books', 'book'), ('highlights', 'highlight')):
            for key, columns in list(self._later(db, table)):
                if key not in plan.changed.get(kind, {}): continue
                db.execute(f"UPDATE main.{table} SET ({','.join(columns)})=(SELECT {','.join(columns)} "
                           f'FROM old.{table} WHERE id=?) WHERE id=?', (key, key))


class Tide(Database):
    """Music sources, playlists, favorites and corrected names.

    Songs belong to their sources and are read from them again; they come
    along where a source, a playlist or a favorite needs them. Play counts, the
    queue and downloads belong to each copy.
    """
    file = 'library.db'
    seed = ('session', 'schema_state')

    def entries(self, db, schema):
        def rows(sql): return db.execute(sql.replace('@', schema + '.')).fetchall()
        order: dict[str, list] = {}
        for row in rows('SELECT playlist_id,track_id FROM @playlist_items ORDER BY playlist_id,position'):
            order.setdefault(row[0], []).append(row[1])
        return {
            'source': {r['id']: ([], r['name']) for r in rows('SELECT * FROM @sources')},
            'playlist': {r['id']: ([r['name'], order.get(r['id'], [])], r['name']) for r in rows('SELECT * FROM @playlists')},
            'favorite': {r['id']: ([], r['title']) for r in rows('SELECT id,title FROM @tracks WHERE favorite=1')},
            'correction': {r['track_id'] + '\n' + r['field']: ([r['value']], '') for r in rows('SELECT * FROM @corrections')},
        }

    def _songs(self, db, schema, playlist):
        return [r[0] for r in db.execute(f'SELECT track_id FROM {schema}.playlist_items WHERE playlist_id=? ORDER BY position',
                                         (playlist,))]

    def changes(self, db, plan, still):
        for row in db.execute('SELECT o.id,o.name,o.updated_at>n.updated_at AS later FROM old.playlists o '
                              'JOIN main.playlists n ON n.id=o.id').fetchall():
            if row['id'] in still.get('playlist', ()): continue
            if row['later'] and set(self._songs(db, 'old', row['id'])) - set(self._songs(db, 'main', row['id'])):
                plan.add('playlist', row['id'], row['name'], changed=True); plan.ask = True
        same = {r[0] for r in db.execute('SELECT uri FROM main.sources')}
        for key in list(plan.new.get('source', {})):
            if db.execute('SELECT uri FROM old.sources WHERE id=?', (key,)).fetchone()[0] in same:
                del plan.new['source'][key]
        songs = {r[0] for r in db.execute('SELECT id FROM main.tracks')}
        for key in list(plan.new.get('correction', {})):
            if key.split('\n')[0] not in songs: del plan.new['correction'][key]

    def _bring(self, db, tracks):
        """Songs with the copies of them that a source here has."""
        for track in tracks:
            row = db.execute('SELECT * FROM old.tracks WHERE id=?', (track,)).fetchone()
            if row is None: continue
            self._insert(db, 'tracks', row, favorite=0)
            if db.execute('SELECT 1 FROM main.tracks WHERE id=?', (track,)).fetchone() is None: continue
            for copy in db.execute('SELECT * FROM old.copies WHERE track_id=? AND source_id IN (SELECT id FROM main.sources)',
                                   (track,)).fetchall():
                self._insert(db, 'copies', copy)
            for table in ('track_artists', 'track_album_artists'):
                if self._columns(db, 'old', table) and self._columns(db, 'main', table):
                    for credit in db.execute(f'SELECT * FROM old.{table} WHERE track_id=?', (track,)).fetchall():
                        self._insert(db, table, credit)

    def _append(self, db, playlist, tracks):
        position = db.execute('SELECT COALESCE(MAX(position)+1,0) FROM main.playlist_items WHERE playlist_id=?',
                              (playlist,)).fetchone()[0]
        for track in tracks:
            if db.execute('SELECT 1 FROM main.tracks WHERE id=?', (track,)).fetchone() is None: continue
            db.execute('INSERT INTO main.playlist_items(playlist_id,position,track_id) VALUES(?,?,?)', (playlist, position, track))
            position += 1

    def _free_name(self, db, name):
        """Two playlists cannot share a name; both stay whole."""
        taken = {r[0].casefold() for r in db.execute('SELECT name FROM main.playlists')}
        result, number = name, 2
        while result.casefold() in taken:
            result = f'{name} {number}'; number += 1
        return result

    def apply(self, db, plan):
        for key in plan.new.get('source', {}):
            row = db.execute('SELECT * FROM old.sources WHERE id=?', (key,)).fetchone()
            if row is not None and self._insert(db, 'sources', row):
                self._bring(db, [r[0] for r in db.execute('SELECT DISTINCT track_id FROM old.copies WHERE source_id=?', (key,))])
        for key in plan.new.get('playlist', {}):
            row = db.execute('SELECT * FROM old.playlists WHERE id=?', (key,)).fetchone()
            if row is None: continue
            songs = self._songs(db, 'old', key)
            self._bring(db, songs)
            if self._insert(db, 'playlists', row, name=self._free_name(db, row['name'])): self._append(db, key, songs)
        for key in plan.changed.get('playlist', {}):
            have = set(self._songs(db, 'main', key))
            songs = [track for track in self._songs(db, 'old', key) if track not in have]
            self._bring(db, songs); self._append(db, key, songs)
        self._bring(db, plan.new.get('favorite', {}))
        for key in plan.new.get('favorite', {}):
            db.execute('UPDATE main.tracks SET favorite=1 WHERE id=?', (key,))
        for key in plan.new.get('correction', {}):
            row = db.execute('SELECT * FROM old.corrections WHERE track_id=? AND field=?', key.split('\n')).fetchone()
            if row is not None: self._insert(db, 'corrections', row)


# Applications whose old copy writes a storage of its own, by the path that
# app_data_migration.PATHS copies.
WATCHED = {
    'org.projectluma.Leaf': {'.local/share/leaf': Leaf()},
    'org.projectluma.Tide': {'.local/share/luma-tide': Tide()},
    'org.projectluma.Clock': {'.local/share/prairie/clock':
        Documents('state.json', 'uid', kind='world clock', label='label', entries='world')},
    'org.projectluma.Weather': {'.local/share/prairie/weather':
        Documents('places.json', 'uid', kind='city', label='name', entries='places')},
    # A recent file's later page and time replace its earlier ones, as in Viewer.
    'org.projectluma.Viewer': {'.local/share/luma-viewer':
        Documents('recents.json', 'path', kind='recent file', label='name', entries='files', newest='opened_at', quiet=True)},
    'org.projectluma.Contacts': {'.local/share/luma/contacts':
        Documents('sharing.json', '', kind='sharing choice', label='', entries='contacts', newest='updated')},
    'org.projectluma.Tasks': {'.local/share/luma/tasks':
        Documents('local.json', '', kind='task detail', label='', entries='tasks', union='comments')},
}
# Everything else that is copied once, and why nothing stays behind there.
NOT_WATCHED = {
    'org.projectluma.Depot': 'its command opens the signed application; the host service writes this folder all the time',
    'org.projectluma.Notes': 'its command opens the signed application, and refuses when that is gone',
    'com.rhyme.viola': 'its command opens the signed application, and refuses when that is gone',
    'org.projectluma.Calendar': 'only safety copies of calendars that both copies share',
    'org.projectluma.Displays': 'the image has no old copy',
    'org.projectluma.Imager': 'the image has no old copy; downloads only',
    'org.projectluma.Grid': 'the image has no old copy',
    'org.projectluma.Session': 'the image has no old copy',
    'org.projectluma.Reel': 'the image has no old copy',
}
# kind -> (one, several); a kind without words travels with another.
WORDS = {
    'book': ('book', 'books'), 'highlight': ('highlight', 'highlights'), 'bookmark': ('bookmark', 'bookmarks'),
    'collection': ('collection', 'collections'), 'library': ('library on a server', 'libraries on servers'),
    'member': None, 'source': ('music source', 'music sources'), 'playlist': ('playlist', 'playlists'),
    'favorite': ('favorite song', 'favorite songs'), 'correction': ('corrected name', 'corrected names'),
    'world clock': ('world clock', 'world clocks'), 'city': ('city', 'cities'), 'recent file': ('recent file', 'recent files'),
    'sharing choice': ('sharing choice', 'sharing choices'), 'task detail': ('task’s details', 'tasks’ details'),
}


def _count(kind, number):
    one, several = WORDS[kind] or ('other change', 'other changes')
    return f'{number} {one if number == 1 else several}'


def words(plan: Plan) -> tuple[str, int]:
    """("2 books and changes to 1 playlist", how many things that is)."""
    new = {kind: rows for kind, rows in plan.new.items() if rows and WORDS[kind]}
    changed = {kind: rows for kind, rows in plan.changed.items() if rows and WORDS[kind]}
    if not new and not changed: new = {kind: rows for kind, rows in plan.new.items() if rows}
    parts = [_count(kind, len(rows)) for kind, rows in new.items()]
    parts += ['changes to ' + _count(kind, len(rows)) for kind, rows in changed.items()]
    text = parts[0] if len(parts) == 1 else ', '.join(parts[:-1]) + ' and ' + parts[-1]
    return text, sum(map(len, new.values())) + (2 if changed else 0)


def combinable(root: Path, store) -> bool:
    """The old storage holds nothing but what ``store`` knows how to add."""
    known = {*store.files, *(name + '-shm' for name in store.files)}
    return any(_regular(root / name) for name in store.files) and all(
        path.name in known or path.suffix == '.lock' or path.name == 'sources-changed' for path in root.iterdir())


def signature(root: Path, store) -> list:
    """Whether the old storage changed at all: two ``stat`` calls, on every start."""
    result = []
    for name in store.files:
        try: info = (root / name).lstat()
        except (FileNotFoundError, NotADirectoryError): continue
        if name.endswith('-wal') and not info.st_size: continue
        result.append([name, info.st_size, info.st_mtime_ns])
    return result
