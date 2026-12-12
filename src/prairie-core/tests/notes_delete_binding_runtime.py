# SPDX-License-Identifier: Apache-2.0
"""Every save lands on the note it was made for (a real Notes window, a real library, live pages).

Deleting notes one after another, the open one and its neighbours, nested ones and ones in a folder, and
switching between them never writes one note's title, text or handwriting into another note's row or into
another note's live document; a note's ink layer id never passes to another note.

The account's live service (luma-coeditd) is a fake that keeps one document per page, as the account does.
"""
import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GLib, Gtk  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]

from luma_appkit.ink import InkLayer, StrokeBuilder  # noqa: E402
from prairie_apps import notes_crdt, notes_live  # noqa: E402
from prairie_apps.notes import NotesApplication  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_ink import ink_run, read_layer, write_run  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow, Toast as notes_lumaui_toast  # noqa: E402


def pump(seconds=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def stroke(x):
    builder = StrokeBuilder('pen', 'ink', 2.0)
    for step in range(5):
        builder.add(x + step * 3, 10 + step, 0.5, 0.0, step * 16)
    return builder.finish()


class Account:
    """The account's copy of each live page's document."""

    def __init__(self):
        self.docs = {}

    def commit(self, note_id, state):
        if note_id in self.docs:
            self.docs[note_id].apply_update(state)
        else:
            self.docs[note_id] = notes_crdt.PageDoc(state)

    def title(self, note_id):
        return str(self.docs[note_id].title)


ACCOUNT = Account()


class FakeChannel:
    """org.projectluma.Coedit1 as luma-coeditd answers it; answers arrive later, like D-Bus replies."""

    def __init__(self, on_signal):
        self.on_signal = on_signal

    def call(self, method, values, reply, done=None, timeout=15000):
        args = values.unpack() if values is not None else ()
        answer = None
        if method == 'Join':
            doc = ACCOUNT.docs.get(args[0])
            state = base64.urlsafe_b64encode(doc.state()).decode().rstrip('=') if doc is not None else ''
            answer = json.dumps({'device': 'surface', 'name': 'Surface', 'fetched': True, 'peers': [], 'state': state})
        elif method == 'Commit':
            ACCOUNT.commit(args[0], bytes(args[1]))
            answer = json.dumps({'saved': True})
        if done is not None:
            GLib.timeout_add(5, lambda: (done(answer, None), GLib.SOURCE_REMOVE)[1])

    def call_sync(self, method, values, timeout=3000):
        if method == 'Commit':
            args = values.unpack()
            ACCOUNT.commit(args[0], bytes(args[1]))
        return None

    def close(self):
        pass


@unittest.skipUnless(notes_crdt.available(), 'pycrdt is not installed')
class DeleteBinding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.DeleteBinding')
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()

    def setUp(self):
        ACCOUNT.docs.clear()
        self.data = Path(tempfile.mkdtemp(prefix='notes-delete-binding-'))
        self.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_DATA_DIR': str(self.data),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
            'LUMA_NOTES_PEN_TOOLS': str(self.data / 'pen-tools.json'),
            'LUMA_NOTES_LIVE': '1',
        })
        self.env.start()
        os.environ.pop('LUMA_NOTES_FIXTURE', None)
        self.channel = mock.patch.object(notes_live, 'Channel', FakeChannel)
        self.channel.start()
        store = NotesStore()
        attachments = self.data / 'attachments'
        attachments.mkdir(parents=True, exist_ok=True)

        def inked(*xs):
            layer = InkLayer(width=600.0)
            for x in xs:
                layer.add(stroke(x))
            return (write_run(layer, attachments),)

        folder = store.create_folder('Prompts')
        self.ids = {}
        self.ids['sessions'] = store.create_note(folder_id=folder.id, title='Sessions', body='Session notes').id
        self.ids['inspo'] = store.create_note(folder_id=folder.id, title='Inspo', body='Look at this').id
        self.ids['scratch'] = store.create_note(title='Scratch', body='scratch text').id
        self.ids['testing'] = store.create_note(title='Testing this out', body='\ntest hello!', runs=inked(10, 40)).id
        self.ids['empty'] = store.create_note(title='', body='').id
        self.ids['parent'] = store.create_note(title='Hive', body='', first=True).id
        self.ids['hive'] = store.create_note(title='Hive', body='The main page\nwith text',
                                             parent_id=self.ids['parent'], runs=inked(5, 25, 45, 65)).id
        self.ids['other'] = store.create_note(title='Other ink', body='more', runs=inked(90)).id
        store.connection.close()
        with mock.patch.object(NotesLumaWindow, '_watch_store', lambda _self: None):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(1180, 740)
        self.w.present()
        pump(.5)
        # Pages written here while live: the library keeps each one's document with the versions saved.
        for key in ('hive', 'testing', 'inspo', 'other'):
            self.open(key)
            buffer = self.w.page.buffer
            buffer.insert(buffer.get_end_iter(), ' edited')
            pump(.2)
            self.w._flush_save()
            self.assertIsNotNone(self.w.store.page_state(self.ids[key]))
        self.before = self.rows()

    def tearDown(self):
        self.w._flush_save()
        self.w.destroy()
        pump(.2)
        self.channel.stop()
        self.env.stop()

    def rows(self):
        """Every row as content: title, body, formatting, and its ink layer's id and strokes."""
        out = {}
        for note in self.w.store.list_notes() + self.w.store.list_notes(deleted=True):
            run = ink_run(note.runs)
            layer = read_layer(run, self.w._ink_directory()) if run else None
            out[note.id] = (note.title, note.body,
                            tuple(r for r in note.runs if r.get('style') != 'ink'),
                            run and run.get('id'), tuple(sorted(layer.items)) if layer else ())
        return out

    def open(self, key):
        self.assertTrue(self.w._open_note(self.w.store.get_note(self.ids[key])))
        pump(1.2)
        self.assertEqual(self.w.current.id, self.ids[key])

    def delete(self, key):
        self.w._delete_specific(self.w.store.get_note(self.ids[key]))
        pump(1.2)

    def assert_untouched(self):
        after = self.rows()
        for key, note_id in self.ids.items():
            self.assertEqual(after[note_id], self.before[note_id], f'{key} ({note_id[:8]}) changed')
        for key, note_id in self.ids.items():
            if note_id in ACCOUNT.docs:
                title, body, runs = ACCOUNT.docs[note_id].materialize()
                self.assertEqual((title, body), self.before[note_id][:2], f'the live document of {key} changed')
                run = ink_run(runs)
                self.assertEqual(run and run.get('id'), self.before[note_id][3],
                                 f'the live document of {key} names another ink layer')

    def test_deleting_notes_in_a_row_writes_nothing_into_another_note(self):
        self.open('hive')
        self.assertIsNotNone(self.w.live.active())
        # Tap a note, delete it while it is open (the next note opens in its place), again and again.
        for key in ('testing', 'scratch', 'empty'):
            self.open(key)
            self.delete(key)
        # Neighbours deleted from the list while the main page is open.
        self.open('hive')
        self.delete('other')
        self.delete('sessions')
        # A note in a folder, opened then deleted; then the nested page's parent; then the main page itself.
        self.open('inspo')
        self.delete('inspo')
        self.delete('parent')
        self.open('hive')
        self.delete('hive')
        pump(1.5)
        self.assert_untouched()
        # Undo brings each page back as it was.
        self.w._undo_delete(self.ids['testing'])
        pump(1.2)
        self.w._undo_delete(self.ids['hive'])
        pump(1.5)
        self.assert_untouched()

    def test_an_ink_layer_id_never_passes_to_another_note(self):
        self.open('hive')
        self.open('scratch')
        ink = self.w.page.ink
        ink.layer.add(stroke(30))
        self.w.page.changed()
        pump(1.2)
        self.w._flush_save()
        scratch = self.w.store.get_note(self.ids['scratch'])
        ids = {key: (ink_run(self.w.store.get_note(note_id).runs) or {}).get('id') for key, note_id in self.ids.items()}
        self.assertIsNotNone(ids['scratch'])
        self.assertEqual(len({value for value in ids.values() if value}), sum(1 for value in ids.values() if value),
                         f'two notes share an ink layer: {ids}')
        self.assertEqual(scratch.title, 'Scratch')
        # And the page left behind is as it was.
        self.open('hive')
        pump(1.2)
        after, before = self.rows()[self.ids['hive']], self.before[self.ids['hive']]
        self.assertEqual(after, before)

    def test_a_duplicate_has_its_own_ink_layer(self):
        self.open('testing')
        duplicate = self.w._duplicate_specific(self.w.store.get_note(self.ids['testing']), notify=False)
        pump(1.2)
        original = ink_run(self.w.store.get_note(self.ids['testing']).runs)
        copy = ink_run(self.w.store.get_note(duplicate.id).runs)
        self.assertNotEqual(copy['id'], original['id'])
        self.assertEqual(sorted(read_layer(copy, self.w._ink_directory()).items),
                         sorted(read_layer(original, self.w._ink_directory()).items))


class FolderDelete(unittest.TestCase):
    """A folder's menu deletes it (its pages to Recently Deleted, with Undo); an empty folder opens sanely;
    blank sidebar space offers New folder."""

    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.FolderDelete')
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()

    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='notes-folder-delete-'))
        self.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_DATA_DIR': str(self.data),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
            'LUMA_NOTES_PEN_TOOLS': str(self.data / 'pen-tools.json'),
            'LUMA_NOTES_LIVE': '0',
        })
        self.env.start()
        os.environ.pop('LUMA_NOTES_FIXTURE', None)
        store = NotesStore()
        self.prompts = store.create_folder('Prompts', mark={'kind': 'dot', 'hue': 220})
        self.inner = store.create_folder('Inner', parent_id=self.prompts.id)
        self.bs = store.create_folder('BS')
        self.first = store.create_note(folder_id=self.prompts.id, title='Sessions', body='one').id
        self.second = store.create_note(folder_id=self.inner.id, title='Deep', body='two').id
        self.old = store.create_note(folder_id=self.prompts.id, title='Old', body='was deleted').id
        store.soft_delete_note(self.old)
        gone = store.create_note(folder_id=self.bs.id, title='Gone', body='')
        store.soft_delete_note(gone.id)
        store.set_folder_expanded(self.bs.id, False)
        self.keep = store.create_note(title='Keep', body='outside').id
        store.connection.close()
        with mock.patch.object(NotesLumaWindow, '_watch_store', lambda _self: None):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(1180, 740)
        self.w.present()
        pump(.4)

    def tearDown(self):
        self.w._flush_save()
        self.w.destroy()
        pump(.2)
        self.env.stop()

    def labels(self, registry):
        return [command.label for group in registry.groups for command in group.commands]

    def test_delete_folder_moves_its_pages_to_recently_deleted_and_undo_brings_all_back(self):
        store = self.w.store
        self.w._open_note(store.get_note(self.first))
        pump(.3)
        keep_before = store.get_note(self.keep)
        commands = self.w.folder_commands(store.get_folder(self.prompts.id))
        self.assertIn('Delete folder', self.labels(commands))
        undo = []
        real_show = notes_lumaui_toast.show
        with mock.patch.object(notes_lumaui_toast, 'show',
                               side_effect=lambda *a, **k: (undo.append(k.get('undo')), real_show(*a, **k))[1]):
            next(c for g in commands.groups for c in g.commands if c.id == 'folder.delete').execute()
            pump(.4)
        ids = {folder.id for folder in store.list_folders()}
        self.assertNotIn(self.prompts.id, ids)
        self.assertNotIn(self.inner.id, ids)
        deleted = {note.id for note in store.list_notes(deleted=True)}
        self.assertTrue({self.first, self.second, self.old} <= deleted)
        self.assertEqual(self.w.current.id, self.keep)       # the open page went: the next one is open
        after = store.get_note(self.keep)
        self.assertEqual((after.title, after.body, after.runs), (keep_before.title, keep_before.body, keep_before.runs))
        self.assertNotIn(self.prompts.id, self.w.folder_rows)
        callback = next(item for item in reversed(undo) if item)
        callback()
        pump(.4)
        self.assertEqual(store.get_folder(self.prompts.id).name, 'Prompts')
        self.assertEqual(store.folder_parents().get(self.inner.id), self.prompts.id)
        self.assertEqual(store.get_note(self.first).folder_id, self.prompts.id)
        self.assertIsNone(store.get_note(self.first).deleted_at)
        self.assertEqual(store.get_note(self.second).folder_id, self.inner.id)
        self.assertIsNone(store.get_note(self.second).deleted_at)
        self.assertIsNotNone(store.get_note(self.old).deleted_at)   # deleted before stays deleted
        self.assertEqual(store.get_note(self.old).folder_id, self.prompts.id)
        self.assertIn(self.prompts.id, self.w.folder_rows)

    def test_a_folder_of_deleted_notes_is_deleted_from_its_menu(self):
        self.w._open_note(self.w.store.get_note(self.keep))
        commands = self.w.folder_commands(self.w.store.get_folder(self.bs.id))
        next(c for g in commands.groups for c in g.commands if c.id == 'folder.delete').execute()
        pump(.3)
        self.assertNotIn(self.bs.id, {folder.id for folder in self.w.store.list_folders()})
        self.assertEqual(self.w.current.id, self.keep)

    def test_tapping_an_empty_folder_opens_it_once_and_keeps_it_chosen(self):
        self.w._open_note(self.w.store.get_note(self.keep))
        pump(.2)
        calls = []
        real = self.w.store.set_folder_expanded
        self.w.store.set_folder_expanded = lambda fid, value: (calls.append(value), real(fid, value))[1]
        row = self.w.folder_rows[self.bs.id]
        self.w.sidebar_list.select_row(row)
        self.w.sidebar_list.emit('row-activated', row)
        pump(1.0)
        self.assertEqual(calls, [True])
        self.assertTrue(self.w.store.get_folder(self.bs.id).expanded)
        self.assertIs(self.w.sidebar_list.get_selected_row(), self.w.folder_rows[self.bs.id])
        names = []
        child = self.w.sidebar_list.get_first_child()
        while child is not None:
            names.append(child.get_name())
            child = child.get_next_sibling()
        self.assertIn('nt-folder-empty-' + self.bs.id, names)
        self.assertEqual(self.w.current.id, self.keep)
        # The keyboard's activate (the kit row toggles itself) closes it once too.
        calls.clear()
        self.w.folder_rows[self.bs.id].emit('activate')
        pump(1.0)
        self.assertEqual(calls, [False])
        self.assertFalse(self.w.store.get_folder(self.bs.id).expanded)

    def test_blank_sidebar_space_offers_new_folder(self):
        shown = []
        with mock.patch.object(self.w, 'show_menu', side_effect=lambda registry, *a: shown.append(registry)):
            self.w._sidebar_context(Gtk.GestureClick(), 1, 10, 10_000)
        self.assertEqual(len(shown), 1)
        self.assertEqual(self.labels(shown[0]), ['New note', 'New folder'])
        command = next(c for g in shown[0].groups for c in g.commands if c.id == 'folders.new')
        self.assertEqual(command.execute, self.w._new_folder_form)   # the New folder form, not a page

    def _assert_menu_at(self, menu, widget, x, y):
        from gi.repository import Graphene
        from luma_appkit.context_menu import EDGE_MARGIN, ContextMenu
        from luma_appkit.structure_layers import LayerHost
        self.assertIsInstance(menu, ContextMenu)
        host = LayerHost.window_host(widget)
        ok, point = widget.compute_point(host, Graphene.Point().init(float(x), float(y)))
        self.assertTrue(ok)
        rect = menu.get_pointing_to()
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (round(point.x), round(point.y), 1, 1))
        ok, bounds = menu.compute_bounds(host)
        self.assertTrue(ok)
        self.assertGreaterEqual(bounds.get_y(), EDGE_MARGIN - .5)
        self.assertLessEqual(bounds.get_y() + bounds.get_height(), host.get_height() - EDGE_MARGIN + .5)
        self.assertGreaterEqual(bounds.get_x(), EDGE_MARGIN - .5)
        menu.close()
        pump(.1)

    def test_sidebar_row_and_folder_menus_open_at_the_press_point(self):
        """A pen's barrel press low in the sidebar opens the menu there, clear of the bottom gesture band."""
        shown = []
        real = self.w.show_menu
        with mock.patch.object(self.w, 'show_menu', side_effect=lambda *a: shown.append(real(*a)) or shown[-1]):
            sidebar = self.w.sidebar_list
            y = sidebar.get_height() - 4
            self.assertTrue(self.w._sidebar_context(None, 1, 30, y))
            pump(.2)
            self._assert_menu_at(shown[-1], sidebar, 30, y)
            folder_row = self.w.folder_rows[self.bs.id]
            folder_row._context(None, 1, 12, 6)
            pump(.2)
            self._assert_menu_at(shown[-1], folder_row, 12, 6)
            note_row = next(r for r in self.w.note_rows.values() if r.get_mapped())
            note_row._context(None, 1, 20, 8)
            pump(.2)
            self.assertIn('nt-command-note-delete', [b.get_name() for b in shown[-1].buttons])
            self._assert_menu_at(shown[-1], note_row, 20, 8)

if __name__ == '__main__':
    unittest.main()
