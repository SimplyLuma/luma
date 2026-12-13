#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Recently Deleted in a real Notes window: the row, the list, a page read only, Restore, what sync does meanwhile."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault('GSK_RENDERER', 'cairo')
os.environ.setdefault('PRAIRIE_EDS_MODE', 'disabled')
_home = tempfile.mkdtemp(prefix='notes-deleted-')
for variable, leaf in (('HOME', ''), ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                       ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache')):
    os.environ[variable] = os.path.join(_home, leaf)
    os.makedirs(os.environ[variable], exist_ok=True)

import gi  # noqa: E402

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from prairie_apps import notes as notes_module  # noqa: E402
from prairie_apps.notes_attachments import store_picture  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow, Toast, _children, _descendants  # noqa: E402

mock.patch('luma_appkit.widgets._prefers_dark', lambda: Adw.StyleManager.get_default().get_dark()).start()
context = GLib.MainContext.default()
app = None


def pump(seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(.005)


def pump_until(condition, seconds=6.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not condition():
        pump(.02)
    return condition()


def picture() -> str:
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    pixbuf.fill(0x6f9f86ff)
    ok, data = pixbuf.save_to_bufferv('png', [], [])
    assert ok
    return store_picture(bytes(data))


class Window(unittest.TestCase):
    size = (1100, 760)
    live = '0'

    def setUp(self):
        global app
        if app is None:
            app = notes_module.NotesApplication()
            app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
            assert app.register(None)
            notes_module.install_appkit()
            notes_module._install_notes_style()
        os.environ['XDG_DATA_HOME'] = tempfile.mkdtemp(prefix='library-', dir=_home)
        os.environ['LUMA_NOTES_LIVE'] = self.live
        self.seed = NotesStore()
        self.folder = self.seed.create_folder('Trips')
        self.kept = self.seed.create_note(title='Kept', body='Still here')
        body = 'Pack\n\ufffc\nThe stove\nDry socks\n'
        self.hills = self.seed.create_note(folder_id=self.folder.id, title='Hills', body=body)
        runs = ({'start': 0, 'end': 4, 'style': 'bold'},
                {'start': 5, 'end': 6, 'style': 'image', 'src': picture(), 'width': 300},
                {'start': 7, 'end': 16, 'style': 'checklist'}, {'start': 17, 'end': 26, 'style': 'checklist'})
        self.seed.update_note(self.hills.id, title='Hills', body=body, runs=runs)
        self.paint = self.seed.create_note(title='Paint', body='Two litres')
        self.fill()
        self.window = None

    def fill(self):
        self.delete(self.paint, '2026-12-01T10:00:00.000000+00:00')
        self.delete(self.hills, '2026-12-02T10:00:00.000000+00:00')

    def delete(self, note, at=None):
        self.seed.soft_delete_note(note.id)
        if at:
            with self.seed.connection:
                self.seed.connection.execute('UPDATE notes SET deleted_at=? WHERE id=?', (at, note.id))

    def open(self):
        self.window = w = NotesLumaWindow(app)
        w.set_default_size(*self.size)
        w.present()
        pump(.9)
        return w

    def tearDown(self):
        if self.window is not None:
            self.window._close_notes(self.window)
            self.window.destroy()
        self.seed.close()
        pump(.1)

    def rows(self):
        return [row.deleted_id for row in _children(self.window.sidebar_list) if hasattr(row, 'deleted_id')]

    def entry(self):
        return next((row for row in _children(self.window.sidebar_list) if getattr(row, 'opens_deleted', False)), None)

    def bar(self):
        return [c.bar_item.label for c in _children(self.window.format_toolbar.bar_row) if getattr(c, 'bar_item', None)]

    def stored(self, note):
        return self.seed.get_note(note.id)


class DesktopTests(Window):
    def test_the_row_is_last_and_only_while_something_is_deleted(self):
        w = self.open()
        row = self.entry()
        self.assertIsNotNone(row)
        self.assertIsNone(row.get_next_sibling())
        w._undo_delete(self.paint.id); w._undo_delete(self.hills.id)
        self.assertIsNone(self.entry())
        w._delete_specific(w.store.get_note(self.paint.id))
        self.assertIsNotNone(self.entry())

    def test_rows_breathe_on_one_edge_and_can_be_read_in_the_dark(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump(.5)
        row = w.sidebar_list.get_selected_row()
        labels = {name: next(part for part in _descendants(row) if part.has_css_class('lumaui-row-' + name))
                  for name in ('title', 'subtitle', 'meta')}
        box = {name: label.compute_bounds(row)[1] for name, label in labels.items()}
        whole = row.compute_bounds(row)[1]
        self.assertGreaterEqual(box['title'].get_x() - whole.get_x(), 8)
        self.assertGreaterEqual(box['title'].get_y() - whole.get_y(), 6)
        self.assertGreaterEqual(whole.get_y() + whole.get_height() - box['subtitle'].get_y() - box['subtitle'].get_height(), 6)
        glyph = w.deleted_heading.back_glyph.compute_bounds(w)[1]
        self.assertAlmostEqual(glyph.get_x() + glyph.get_width() * 9 / 24,     # the chevron's own left edge
                               labels['title'].compute_bounds(w)[1].get_x(), delta=1.5)

        def light(colour):
            return sum(share * (part / 12.92 if part <= .04045 else ((part + .055) / 1.055) ** 2.4)
                       for share, part in zip((.2126, .7152, .0722), (colour.red, colour.green, colour.blue)))
        manager = Adw.StyleManager.get_default()
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            pump(.4)
            for ground in ('luma_chip', 'luma_window'):     # the selected row, the others
                found, colour = row.get_style_context().lookup_color(ground)
                self.assertTrue(found)
                for name in ('subtitle', 'meta'):
                    dark, bright = sorted((light(labels[name].get_color()), light(colour)))
                    self.assertGreaterEqual((bright + .05) / (dark + .05), 4.5, (scheme, ground, name))
        manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        pump(.2)

    def test_the_list_and_back(self):
        w = self.open()
        self.assertEqual(w.current.id, self.kept.id)
        w.sidebar_list.emit('row-activated', self.entry())
        pump()
        self.assertEqual(self.rows(), [self.hills.id, self.paint.id])
        self.assertTrue(w.deleted_heading.get_visible())
        self.assertEqual(w.deleted.open_id, self.hills.id)
        self.assertEqual(w.sidebar_list.get_selected_row().deleted_id, self.hills.id)
        self.assertEqual(self.bar(), ['Restore'])
        w.deleted_heading.back.emit('clicked')
        pump()
        self.assertIsNone(w.deleted)
        self.assertEqual(w.current.id, self.kept.id)
        self.assertFalse(w.deleted_heading.get_visible())
        self.assertTrue(w.editor.get_editable() and w.title_entry.get_editable() and w.kids.get_visible())
        self.assertIsNotNone(self.entry())

    def test_the_page_shows_as_it_was_and_takes_no_input(self):
        w = self.open()
        before = self.stored(self.hills)
        w._show_deleted(self.hills.id)
        pump()
        self.assertEqual(w.title_entry.get_text(), 'Hills')
        self.assertEqual(w.page.serialize()[0], before.body)
        self.assertEqual(len(w.page.pictures), 1)
        line = w.meta.get_first_child()
        self.assertTrue(line.get_label().startswith('Deleted '))
        self.assertIsNone(line.get_next_sibling())
        self.assertIsNone(w.corner)
        self.assertFalse(w.kids.get_visible())
        # Typing, a tick, a picture, a pen, a finger, a paste and every command of a page: nothing.
        self.assertFalse(w.editor.get_editable() or w.title_entry.get_editable())
        w.editor.grab_focus()
        w.editor.emit('insert-at-cursor', 'typed')
        w.page._check_clicked(mock.Mock(), 1, 4, w.editor.get_iter_location(
            w.buffer.get_iter_at_line(2)[1]).y + 4)
        w.page.ink.set_markup(True)
        w.page.ink._pen(True)
        self.assertFalse(w.page.ink.tools_shown())
        x, y = w.page.ink.frame.get_width() / 2, 60
        self.assertEqual(w.page.ink.touch_tap(x, y), 'none')
        w.page.pictures[0]._released(mock.Mock(get_current_button=lambda: Gdk.BUTTON_PRIMARY), 1, 5, 5)
        self.assertIsNone(w.page.chosen)
        for command in (w._start_recording, w._toggle_draw, w._insert_menu, lambda: w._tool('bold'),
                        lambda: w._set_block_style('heading'), w.delete_current):
            command()
        for key in (Gdk.KEY_z, Gdk.KEY_b, Gdk.KEY_s):
            w._key_pressed(None, key, 0, Gdk.ModifierType.CONTROL_MASK)
        pump(1.2)
        w._flush_save()
        self.assertEqual(w.page.serialize()[0], before.body)
        self.assertEqual(self.stored(self.hills), before)

    def test_a_canvas_page_keeps_its_layout_and_its_blocks(self):
        w = self.open()
        w._open_note(w.store.get_note(self.kept.id))
        w._set_ink_layout('canvas')
        w.page.ink.place_text(120, 160)
        w.buffer.insert_at_cursor('Beside')
        pump(.5)
        w.delete_current()
        before = self.stored(self.kept)
        w._show_deleted(self.kept.id)
        pump(.5)
        ink = w.page.ink
        self.assertEqual(ink.layout, 'canvas')
        boxes = ink.block_boxes()
        self.assertTrue(boxes)
        scale, (dx, dy) = ink.frame.scale, ink.frame.offset
        gesture = mock.Mock(get_current_button=lambda: 1, get_device=lambda: None)
        edges = [(box[2] - 4, box[5] + box[7] + 8) for box in boxes]
        self.assertTrue(any(ink.block_edge(*edge) for edge in edges), 'a page that can be changed has a handle here')
        for vx, vy in edges + [(300, 400), (130, 165)]:
            point = ink.frame.from_sheet(vx + dx, vy + dy)
            ink._edge_begin(gesture, *point)
            self.assertIn(ink._edge and ink._edge[0], (None, 'select'))
            ink._edge_update(gesture, 40, 40)
            ink._edge_end(gesture, 0, 0)
            ink._edge_hover(None, *point)
            self.assertIsNone(ink.frame.handle)
            ink.touch_tap(*point)
        pump(.5)
        self.assertEqual([box[:4] for box in ink.block_boxes()], [box[:4] for box in boxes])
        self.assertEqual(self.stored(self.kept), before)
        self.assertFalse(ink.tools_shown())

    def test_restore_opens_the_page_in_its_folder(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        button = w.format_toolbar.bar_row.get_first_child()
        self.assertEqual(button.get_name(), 'nt-restore')
        button.emit('clicked')
        pump()
        self.assertIsNone(w.deleted)
        self.assertEqual((w.current.id, w.current.folder_id), (self.hills.id, self.folder.id))
        self.assertTrue(w.editor.get_editable())
        self.assertIn(self.hills.id, w.note_rows)
        self.assertIsNone(self.stored(self.hills).deleted_at)
        self.assertIsNotNone(w.corner)
        self.assertGreater(len(self.bar()), 4)

    def test_restore_when_the_folder_is_gone(self):
        self.seed.delete_folder(self.folder.id)
        w = self.open()
        w._show_deleted(self.hills.id)
        w._restore_deleted()
        pump()
        self.assertEqual((w.current.id, w.current.folder_id), (self.hills.id, None))

    def test_arrows_enter_and_escape(self):
        w = self.open()
        w._show_deleted()
        pump()
        first, second = [row for row in _children(w.sidebar_list) if hasattr(row, 'deleted_id')]
        self.assertTrue(first.is_focus() or first.has_focus() or w.get_focus() is first)
        w.sidebar_list.emit('move-cursor', Gtk.MovementStep.DISPLAY_LINES, 1, False, False)
        self.assertIs(w.sidebar_list.get_focus_child(), second)
        w.sidebar_list.emit('activate-cursor-row')
        pump()
        self.assertEqual(w.deleted.open_id, self.paint.id)
        self.assertEqual(w.title_entry.get_text(), 'Paint')
        self.assertTrue(w._key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0)))
        self.assertIsNone(w.deleted)

    def test_a_search_is_of_the_pages(self):
        w = self.open()
        w._show_deleted()
        w.search.set_text('Two litres')
        pump()
        self.assertIsNone(w.deleted)
        self.assertEqual((self.rows(), list(w.note_rows), self.entry()), ([], [], None))

    def test_a_new_page_leaves_the_view(self):
        w = self.open()
        w._show_deleted()
        w.create_note()
        pump()
        self.assertIsNone(w.deleted)
        self.assertTrue(w.editor.get_editable())
        self.assertIn(w.current.id, w.note_rows)

    def test_sync_restores_the_open_page_and_then_the_last(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        self.seed.restore_note(self.hills.id)
        self.assertTrue(pump_until(lambda: w.deleted is not None and w.deleted.open_id == self.paint.id))
        self.assertEqual((self.rows(), w.title_entry.get_text()), ([self.paint.id], 'Paint'))
        self.seed.restore_note(self.paint.id)
        self.assertTrue(pump_until(lambda: w.deleted is None))
        self.assertEqual(w.current.id, self.kept.id)
        self.assertIsNone(self.entry())

    def test_sync_deletes_another_page_meanwhile(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        self.delete(self.kept)
        self.assertTrue(pump_until(lambda: len(self.rows()) == 3))
        self.assertEqual((self.rows()[0], w.deleted.open_id), (self.kept.id, self.hills.id))
        w._close_deleted()
        pump()
        self.assertIsNone(w.current)
        self.assertTrue(w.empty_state.get_visible())
        self.assertIsNotNone(self.entry())

    def test_restore_of_a_page_sync_already_restored(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        self.seed.restore_note(self.hills.id)
        w._restore_deleted()
        self.assertEqual(w.deleted.open_id, self.paint.id)

    def test_what_was_being_written_is_saved_before(self):
        w = self.open()
        w.buffer.insert(w.buffer.get_end_iter(), ' and more')
        w._show_deleted()
        self.assertEqual(self.stored(self.kept).body.strip(), 'Still here and more')

    def test_closing_the_window_in_the_view(self):
        w = self.open()
        before = self.stored(self.hills)
        w._show_deleted(self.hills.id)
        pump()
        self.assertFalse(w._close_notes(w))
        self.assertEqual(self.stored(self.hills), before)
        w.destroy()
        self.window = None


class ManyTests(Window):
    def fill(self):
        at = '2026-12-01T10:00:00.000000+00:00'
        with self.seed.connection:
            self.seed.connection.executemany(
                'INSERT INTO notes(id,title,body,created_at,modified_at,sort_order,deleted_at) VALUES(?,?,?,?,?,?,?)',
                [(f'p{n}', f'Page {n:03d}', 'One line of text\nand another', at, at, n, at) for n in range(600)])

    def test_six_hundred_pages(self):
        w = self.open()
        started = time.monotonic()
        w._show_deleted()
        opened = time.monotonic() - started
        self.assertLess(len(self.rows()), 100)
        self.assertTrue(pump_until(lambda: len(self.rows()) == 600, 20))
        print(f'600 deleted pages: open in {opened * 1000:.0f} ms, all rows after '
              f'{(time.monotonic() - started) * 1000:.0f} ms', file=sys.stderr)
        self.assertLess(opened, 1.0)
        w._close_deleted()
        self.assertEqual(self.rows(), [])


class LiveTests(Window):
    live = '1'

    def test_no_live_document_for_a_deleted_page(self):
        with mock.patch('prairie_apps.notes_live.LiveNotes.start') as start:
            w = self.open()
            live = start.return_value
            live.active.return_value = None
            opened = [call.args[0].id for call in live.open.call_args_list]
            w._show_deleted(self.hills.id)
            w._open_deleted(self.paint.id)
            pump()
            self.assertEqual([call.args[0].id for call in live.open.call_args_list], opened)
            self.assertTrue(live.close_page.called)
            w._restore_deleted()
            self.assertEqual(live.open.call_args.args[0].id, self.paint.id)


class PhoneTests(Window):
    size = (402, 874)

    def cards(self):
        return [c.get_name() for c in _children(self.window.deleted_cards)]

    def test_row_list_page_and_back(self):
        w = self.open()
        self.assertTrue(w.phone)
        w._phone_folders()
        pump()
        self.assertEqual([row.get_name() for row in w._deleted_phone_rows() if row], ['nt-phone-deleted'])
        w._show_deleted()
        pump(.6)
        self.assertEqual(w.phone_lists.get_visible_child_name(), 'deleted')
        self.assertEqual(self.cards(), ['nt-deleted-card-' + self.hills.id, 'nt-deleted-card-' + self.paint.id])
        self.assertTrue(w.phone_island.get_visible())
        self.assertEqual((w.phone_island.title, w.phone_island.lead), ('Recently Deleted', 'back'))
        self.assertEqual(w.layout.showing, 'list')
        w.deleted_cards.get_first_child().emit('clicked')
        pump(.6)
        self.assertEqual((w.layout.showing, w.deleted.open_id), ('detail', self.hills.id))
        self.assertTrue(w.phone_island.subtitle.startswith('Deleted '))
        self.assertFalse(w.meta.get_visible())
        self.assertEqual(self.bar(), ['Restore'])
        w.phone_island.title_button.emit('clicked')
        self.assertFalse(w.phone_island.grown)
        w.phone_island.lead_button.emit('clicked')
        pump(.6)
        self.assertEqual((w.layout.showing, w.deleted.open_id), ('list', None))
        w.phone_island.lead_button.emit('clicked')
        pump(.6)
        self.assertIsNone(w.deleted)
        self.assertEqual(w.phone_lists.get_visible_child_name(), 'notes')
        self.assertFalse(w.phone_island.get_visible())

    def test_restore_shows_the_page(self):
        w = self.open()
        w._show_deleted()
        w._phone_open_deleted(self.hills.id)
        w._restore_deleted()
        pump(.5)
        self.assertEqual((w.layout.showing, w.phone_page, w.current.id), ('detail', 'note', self.hills.id))
        self.assertEqual(w.phone_island.title, 'Trips')
        w.phone_island.lead_button.emit('clicked')
        pump(.5)
        self.assertEqual((w.phone_lists.get_visible_child_name(), w.layout.showing), ('notes', 'list'))

    def test_the_open_page_leaves(self):
        w = self.open()
        w._show_deleted()
        w._phone_open_deleted(self.hills.id)
        self.seed.restore_note(self.hills.id)
        self.assertTrue(pump_until(lambda: w.layout.showing == 'list'))
        self.assertEqual(self.cards(), ['nt-deleted-card-' + self.paint.id])
        self.seed.restore_note(self.paint.id)
        self.assertTrue(pump_until(lambda: w.deleted is None))
        self.assertEqual(w.phone_lists.get_visible_child_name(), 'notes')
        self.assertEqual(w._deleted_phone_rows(), [])

    def test_the_window_grows_and_shrinks_in_the_view(self):
        w = self.open()
        w._show_deleted()
        w._set_phone(False)
        self.assertEqual((w.deleted.open_id, self.rows()), (self.hills.id, [self.hills.id, self.paint.id]))
        self.assertTrue(w.meta.get_visible())
        w._set_phone(True)
        self.assertEqual((w.deleted.open_id, w.phone_lists.get_visible_child_name()), (None, 'deleted'))

    def test_wide_and_back_shows_the_home_list(self):
        w = self.open()
        w._set_phone(False)
        pump(.3)
        self.assertFalse(w.phone_list_host.get_visible())
        w._set_phone(True)
        pump(.6)
        self.assertEqual(w.phone_lists.get_visible_child_name(), 'notes')
        self.assertTrue(w.phone_list_host.get_mapped())


class NoticeTests(Window):
    """Pages deleted on another device with changes made here: one notice, which leads into the view."""
    def fill(self):
        pass

    def deleted_elsewhere(self, note, notice='edited'):
        self.seed.trash_synced_note(note.id, expected=self.seed.get_note(note.id), notice=notice,
                                    deletion={'scope': 's', 'rev': 1, 'etag': 'e'})

    def notices(self):
        """{its text: its buttons} of the toasts on screen."""
        return {toast.get_first_child().get_next_sibling().get_label():
                {button.get_label() or button.get_tooltip_text(): button for button in _children(toast)
                 if isinstance(button, Gtk.Button)}
                for toast in _descendants(self.window) if isinstance(toast, Toast) and toast.get_mapped()}

    def one_notice(self):
        self.assertTrue(pump_until(self.notices))
        (text, buttons), = self.notices().items()
        self.assertEqual(list(buttons), ['Show', 'Dismiss'])
        return text, buttons

    def test_waiting_at_the_start_and_show_opens_the_page(self):
        self.deleted_elsewhere(self.hills)
        w = self.open()
        text, buttons = self.one_notice()
        self.assertEqual(text, '“Hills” was deleted on another device. Your changes are in Recently Deleted.')
        buttons['Show'].emit('clicked')
        pump(.5)
        self.assertEqual((w.deleted.open_id, w.title_entry.get_text()), (self.hills.id, 'Hills'))
        self.assertEqual((self.seed.deletion_notices(), self.notices()), ({}, {}))
        if w.phone:
            self.assertEqual((w.layout.showing, w.phone_page), ('detail', 'note'))
        w._restore_deleted()
        pump(.5)
        self.assertEqual(w.current.id, self.hills.id)
        self.assertIsNone(self.stored(self.hills).deleted_at)

    def test_show_opens_the_list_for_several(self):
        for note in (self.hills, self.paint, self.kept):
            self.deleted_elsewhere(note)
        w = self.open()
        text, buttons = self.one_notice()
        self.assertEqual(text, '3 pages were deleted on another device. Your changes are in Recently Deleted.')
        buttons['Show'].emit('clicked')
        pump(.5)
        self.assertEqual(len(w.deleted.pages), 3)
        self.assertEqual(w.layout.showing, 'list' if w.phone else w.layout.showing)
        self.assertEqual(self.seed.deletion_notices(), {})

    def test_most_of_the_library_without_changes(self):
        """Says nothing about changes, and leads to the list like the others."""
        for note in [self.seed.create_note(title=f'Page {n}', body='Text') for n in range(46)]:
            self.deleted_elsewhere(note, 'many')
        w = self.open()
        text, buttons = self.one_notice()
        self.assertEqual(text, '46 pages were deleted on another device.')
        buttons['Show'].emit('clicked')
        pump(.5)
        self.assertEqual((len(w.deleted.pages), self.seed.deletion_notices()), (46, {}))

    def test_dismiss(self):
        self.deleted_elsewhere(self.hills)
        w = self.open()
        self.one_notice()[1]['Dismiss'].emit('clicked')
        pump(.5)
        self.assertEqual((w.deleted, self.seed.deletion_notices(), self.notices()), (None, {}, {}))
        self.assertIsNotNone(self.stored(self.hills).deleted_at)


class PhoneNoticeTests(NoticeTests):
    size = (402, 874)

    def test_the_list_while_pages_disappear(self):
        w = self.open()
        cards = lambda: [card.get_name() for card in _children(w.phone_cards)]  # noqa: E731
        for note, notice in ((self.paint, ''), (self.hills, 'edited'), (self.kept, '')):
            self.assertIn('nt-card-' + note.id, cards())
            self.deleted_elsewhere(note, notice)
            self.assertTrue(pump_until(lambda: 'nt-card-' + note.id not in cards()))
        self.assertEqual(cards(), ['nt-phone-empty'])
        self.one_notice()
        toast = next(part for part in _descendants(w) if isinstance(part, Toast) and part.get_mapped())
        _ok, box = toast.compute_bounds(w)
        self.assertGreaterEqual(box.get_x(), 0)
        self.assertLessEqual(box.get_x() + box.get_width(), w.get_width())
        text = toast.get_first_child().get_next_sibling()
        for scale in (1, 1.3):                  # the box grows with its lines, and with larger text
            Gtk.Settings.get_default().props.gtk_xft_dpi = int(96 * 1024 * scale)
            pump(.4)
            inner = text.compute_bounds(toast)[1]
            self.assertGreater(inner.get_height(), 36)
            self.assertGreaterEqual(inner.get_y(), 10)
            self.assertGreaterEqual(toast.get_height() - inner.get_y() - inner.get_height(), 10)
        Gtk.Settings.get_default().props.gtk_xft_dpi = 96 * 1024


class OpenPageDeletedTests(NoticeTests):
    """The open page goes on another device."""
    test_waiting_at_the_start_and_show_opens_the_page = test_show_opens_the_list_for_several = test_dismiss = None
    test_most_of_the_library_without_changes = None

    def type_while_it_goes(self, note):
        w = self.open()
        w._phone_open(w.store.get_note(note.id)) if w.phone else w._open_note(w.store.get_note(note.id))
        pump(.3)
        w.editor.grab_focus()
        w.buffer.place_cursor(w.buffer.get_end_iter())
        w.editor.emit('insert-at-cursor', ', typed before')
        self.deleted_elsewhere(note, '')
        w.editor.emit('insert-at-cursor', ' and after')
        self.assertTrue(pump_until(lambda: w.current is None))
        w.editor.emit('insert-at-cursor', ' later')
        pump(1.2)
        self.assertIsNone(w.current)            # no other page under the typing
        self.assertFalse(w.empty_state.get_mapped())
        self.assertEqual(self.stored(note).body, note.body + ', typed before and after')
        self.assertEqual(len(self.seed.list_notes()), 2)
        return w

    def test_typed_in(self):
        """It stays in sight with what was typed, read only, in the view."""
        w = self.type_while_it_goes(self.kept)
        self.assertEqual(w.deleted.open_id, self.kept.id)
        self.assertEqual(w.page.serialize()[0], 'Still here, typed before and after')
        self.assertFalse(w.editor.get_editable())
        self.one_notice()
        pump(.5)
        toast = next(part for part in _descendants(w) if isinstance(part, Toast) and part.get_mapped())
        notice, bar = (part.compute_bounds(w)[1] for part in (toast, w.format_toolbar))
        self.assertLessEqual(notice.get_y() + notice.get_height(), bar.get_y() + 1, 'Restore is not covered')
        self.assertFalse(w.editor.get_cursor_visible())
        self.assertFalse(w.editor.has_focus())
        w._caret_back()                         # a scroll just before
        w.page.choose_picture(None)             # a press on the page
        self.assertFalse(w.editor.get_cursor_visible())
        self.one_notice()[1]['Show'].emit('clicked')
        pump(.5)
        self.assertEqual((w.deleted.open_id, self.seed.deletion_notices(), self.notices()), (self.kept.id, {}, {}))
        w._restore_deleted()
        pump(.5)
        self.assertEqual((w.current.id, w.current.body), (self.kept.id, 'Still here, typed before and after'))
        self.assertTrue(w.editor.get_editable())

    def test_the_title_typed_in(self):
        """The keyboard in the title, saved a moment ago: what follows lands in no other page's title."""
        w = self.open()
        w._phone_open(w.store.get_note(self.kept.id)) if w.phone else w._open_note(w.store.get_note(self.kept.id))
        pump(.3)
        titles = {note.id: note.title for note in self.seed.list_notes()}
        w.title_entry.grab_focus()
        w.title_entry.set_position(-1)
        text = w.title_entry.get_delegate()
        text.emit('insert-at-cursor', ' new')
        self.assertTrue(pump_until(lambda: not w._has_local_edits() and not w.save_source))
        titles[self.kept.id] += ' new'
        self.deleted_elsewhere(self.seed.get_note(self.kept.id), '')
        self.assertTrue(pump_until(lambda: w.current is None or w.current.id != self.kept.id))
        focus = w.get_focus()
        self.assertFalse(focus is not None and focus.is_ancestor(w.title_entry))
        text.emit('insert-at-cursor', 'kitchen ')
        pump(1.2)
        self.assertIsNone(w.current)
        self.assertEqual({note.id: note.title for note in self.seed.list_notes() + self.seed.list_notes(deleted=True)
                          if note.id in titles}, titles)

    def test_restored_without_asking_the_notice(self):
        w = self.type_while_it_goes(self.kept)
        self.one_notice()
        if w.phone:
            w._show_deleted(self.kept.id)
        w._restore_deleted()
        pump(.5)
        self.assertEqual(w.current.id, self.kept.id)
        self.assertFalse([text for text in self.notices() if 'was deleted' in text])

    def test_only_read(self):
        """Nothing was being written: the next page, as when one is deleted here."""
        w = self.open()
        w._open_note(w.store.get_note(self.kept.id))
        w.set_focus(None)
        self.deleted_elsewhere(self.kept, '')
        self.assertTrue(pump_until(lambda: w.current is None or w.current.id != self.kept.id))
        pump(.3)
        self.assertEqual((w.deleted, w.current is None), (None, False))


class PhoneOpenPageDeletedTests(OpenPageDeletedTests):
    size = (402, 874)
    test_only_read = None

    def test_typed_in(self):
        """Back to the list, where the notice is."""
        w = self.type_while_it_goes(self.hills)
        self.assertEqual((w.phone_page, w.layout.showing, w.deleted), ('list', 'list', None))
        self.assertTrue(w.phone_list_host.get_mapped())
        self.one_notice()[1]['Show'].emit('clicked')
        pump(.5)
        self.assertEqual((w.deleted.open_id, w.phone_page), (self.hills.id, 'note'))
        self.assertEqual(w.page.serialize()[0], self.stored(self.hills).body)

    def test_read_on_the_phone(self):
        w = self.open()
        w._phone_open(w.store.get_note(self.hills.id))
        pump(.3)
        self.deleted_elsewhere(self.hills)
        self.assertTrue(pump_until(lambda: w.phone_page == 'list'))
        self.one_notice()


if __name__ == '__main__':
    unittest.main()
