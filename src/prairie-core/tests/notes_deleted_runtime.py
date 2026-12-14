#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Recently Deleted in a real Notes window: the row, the list, a page read only, Restore, what sync does meanwhile."""
from datetime import datetime, timedelta, timezone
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

from luma_appkit import DestructiveDialog  # noqa: E402
from prairie_apps import notes as notes_module  # noqa: E402
from prairie_apps import notes_clearing  # noqa: E402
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


def picture(colour=0x6f9f86ff) -> str:
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    pixbuf.fill(colour)
    ok, data = pixbuf.save_to_bufferv('png', [], [])
    assert ok
    return store_picture(bytes(data))


class Window(unittest.TestCase):
    size = (1100, 760)
    live = '0'
    clearing = False

    def setUp(self):
        global app
        for name, value in (('CLEARING', self.clearing), ('clock_now', lambda: self.clock)):
            change = mock.patch.object(notes_clearing, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.clock = notes_clearing.Clock('boot', 1000.0, None)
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


class OpenPageClearedTests(NoticeTests):
    """The open page goes for good, on another device or in another window, before its words are saved."""
    test_waiting_at_the_start_and_show_opens_the_page = test_show_opens_the_list_for_several = test_dismiss = None
    test_most_of_the_library_without_changes = None

    def write(self, note):
        w = self.open()
        w._phone_open(w.store.get_note(note.id)) if w.phone else w._open_note(w.store.get_note(note.id))
        pump(.3)
        w.editor.grab_focus()
        w.buffer.place_cursor(w.buffer.get_end_iter())
        w.editor.emit('insert-at-cursor', ', typed before')
        return w

    def cleared(self, note):
        self.deleted_elsewhere(note, '')
        stamps = self.seed.deleted_stamps()
        self.assertEqual(self.seed.clear_deleted({note.id: stamps[note.id]}), [note.id])

    def bodies(self):
        return sorted(note.body for note in self.seed.list_notes())

    def test_typing_goes_on_in_a_page_of_its_own(self):
        w = self.write(self.kept)
        self.cleared(self.kept)
        w.editor.emit('insert-at-cursor', ' and after')
        self.assertTrue(pump_until(lambda: w.current is not None and w.current.id != self.kept.id))
        page, caret = w.current.id, w.buffer.get_property('cursor-position')
        self.assertEqual(self.stored(w.current).body, 'Still here, typed before and after')
        w.editor.emit('insert-at-cursor', ', later')
        self.assertEqual(w.buffer.get_property('cursor-position'), caret + 7)
        self.assertTrue(pump_until(lambda: 'later' in self.seed.get_note(page).body))
        self.assertEqual((w.current.id, w.deleted, w.editor.get_editable()), (page, None, True))
        self.assertEqual(self.bodies().count('Still here, typed before and after, later'), 1)
        self.assertFalse([body for body in self.bodies() if body.startswith('Still') and not body.endswith('later')])

    def test_the_title(self):
        w = self.write(self.kept)
        self.cleared(self.kept)
        w.title_entry.set_text('Another title')
        w._flush_save()
        self.assertEqual([note.body for note in self.seed.list_notes() if note.title == 'Another title'],
                         ['Still here, typed before'])

    def test_renamed_in_the_list(self):
        w = self.write(self.kept)
        self.cleared(self.kept)
        w._finish_note_rename(self.kept, 'Another title')
        w._flush_save()
        self.assertEqual([note.body for note in self.seed.list_notes() if note.title == 'Another title'],
                         ['Still here, typed before'])

    def test_closing_the_window(self):
        w = self.write(self.kept)
        self.cleared(self.kept)
        w.close()
        self.assertIn('Still here, typed before', self.bodies())

    def test_going_to_another_page(self):
        w = self.write(self.kept)
        other = next(note for note in self.seed.list_notes() if note.id != self.kept.id) if len(
            self.seed.list_notes()) > 1 else self.seed.create_note(title='Other', body='Other')
        self.cleared(self.kept)
        w._open_note(other)
        self.assertEqual(w.current.id, other.id)
        self.assertIn('Still here, typed before', self.bodies())

    def test_a_recording_that_ends_then(self):
        w = self.write(self.kept)
        self.cleared(self.kept)
        w._flush_save()
        page = w.current.id
        metadata = {'src': 'a' * 64 + '.ogg', 'name': 'Recording', 'size': 10, 'mime': 'audio/ogg'}
        w._note_file_ready(self.kept.id, metadata, None)        # it began on the page that is gone
        self.assertEqual([run['src'] for run in self.seed.get_note(page).runs if run['style'] == 'file'], [metadata['src']])
        w._note_file_ready('a page cleared while another is open', metadata, None)
        self.assertEqual(sum(run['style'] == 'file' for note in self.seed.list_notes() for run in note.runs), 2)

    def test_its_picture_handwriting_and_recording(self):
        """The files went with the page: the picture and the handwriting are written again, the recording is gone."""
        from luma_appkit.ink import InkLayer, StrokeBuilder
        from prairie_apps.notes_ink import write_run
        beside = self.seed.path.parent
        sound = {'src': 'c' * 64 + '.ogg', 'name': 'Recording', 'size': 5, 'mime': 'audio/ogg'}
        (beside / 'files').mkdir(exist_ok=True)
        (beside / 'files' / sound['src']).write_bytes(b'sound')
        layer, stroke = InkLayer(width=600.0), StrokeBuilder('pen', 'ink', 2.0)
        for step in range(5):
            stroke.add(10 + step * 3, 10 + step, .5, 0.0, step * 16)
        layer.add(stroke.finish())
        page = self.seed.create_note(title='Files', body='A \ufffc and \ufffc end', runs=(
            {'start': 2, 'end': 3, 'style': 'image', 'src': picture(0x86506fff), 'width': 300},
            dict(sound, start=8, end=9, style='file'), write_run(layer, beside / 'attachments')))
        w = self.write(page)
        w._flush_save()
        files = lambda: {run['style']: beside / ('files' if run['style'] == 'file' else 'attachments') / run['src']
                         for run in self.seed.get_note(w.current.id).runs if 'src' in run}
        before = files()
        self.assertEqual(before.keys(), {'image', 'file', 'ink'})
        self.cleared(page)
        self.assertFalse([path for path in before.values() if path.exists()])
        w.editor.emit('insert-at-cursor', ' and after')
        self.assertTrue(pump_until(lambda: w.current is not None and w.current.id != page.id))
        for later in ('', ' and later'):
            w.editor.emit('insert-at-cursor', later)
            w._flush_save()
            now = files()
            self.assertEqual(now.keys(), {'image', 'ink'})
            self.assertTrue(all(path.exists() for path in now.values()))
            self.assertEqual(self.seed.get_note(w.current.id).body,
                             'A \ufffc and  end, typed before and after' + later)
        shown = GdkPixbuf.Pixbuf.new_from_file(str(now['image']))
        self.assertEqual((shown.get_width(), shown.get_height()), (320, 200))
        self.assertTrue([text for text in self.notices() if 'without the files that are gone' in text])

    def test_a_stroke(self):
        w = self.write(self.kept)
        w._flush_save()
        self.cleared(self.kept)
        ink, saved = {'start': 0, 'end': 0, 'style': 'ink', 'src': 'b' * 64 + '.ink', 'id': 'layer'}, w._page_state
        with mock.patch.object(w, '_page_state', lambda: (*saved()[:2], (*saved()[2], ink))):
            w._content_changed()
            w._flush_save()
            runs = self.seed.get_note(w.current.id).runs
        self.assertNotEqual(w.current.id, self.kept.id)
        self.assertEqual([run['src'] for run in runs if run['style'] == 'ink'], [ink['src']])


class QuietTests(Window):
    """An open window nobody touches: any write in the library's folder starts a sync."""
    clearing = True

    def fill(self):
        pass                                    # nothing in Recently Deleted

    def test_it_writes_nothing(self):
        w = self.open()
        w._open_note(w.store.get_note(self.hills.id))
        pump(1.5)
        folder = self.seed.path.parent
        files = lambda: {str(path.relative_to(folder)): (path.stat().st_size, path.stat().st_ctime_ns)
                         for path in (folder, *folder.rglob('*')) if not path.name.endswith('-shm')}
        before = files()
        for _ in range(8):
            self.clock = notes_clearing.Clock('boot', self.clock.running + 3600, None)
            w._clear_tick()
            pump(.4)
        self.assertEqual(files(), before)


class PhoneOpenPageClearedTests(OpenPageClearedTests):
    size = (402, 874)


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


class ClearingTests(Window):
    """Pages leave for good: Delete Now, Delete All, and after 30 days (notes_clearing.CLEARING)."""
    clearing = True

    def test_a_notice_gives_its_page_a_week_more(self):
        """In the view at once. (A phone shows the notice in its list, so the view is not open then.)"""
        w = self.open()
        if not w.phone:
            w._show_deleted(self.hills.id)
        pump(.3)
        self.seed.trash_synced_note(self.kept.id, expected=self.seed.get_note(self.kept.id), notice='edited',
                                    deletion={'scope': 's', 'rev': 1, 'etag': 'e'})
        self.assertTrue(pump_until(lambda: notes_clearing.days_left(self.seed).get(self.kept.id) == 37))
        self.assertTrue(w.phone or pump_until(lambda: w.deleted.days.get(self.kept.id) == 37))
        for _ in range(6):
            self.look(6)
        self.assertIn(self.kept.id, self.seed.deleted_stamps())
        self.look(1)
        self.assertNotIn(self.kept.id, self.seed.deleted_stamps())

    def days_pass(self, days):
        self.clock = notes_clearing.Clock('boot', self.clock.running + days * notes_clearing.DAY, None)

    def look(self, days=0):
        self.days_pass(days)
        self.window._clear_soon()
        pump(.3)

    def question(self):
        return next((part for part in _descendants(self.window) if isinstance(part, DestructiveDialog)
                     and part.get_mapped()), None)

    def ask(self, button):
        button.emit('clicked')
        self.assertTrue(pump_until(lambda: self.question() is not None))
        return self.question()

    def ask_now(self):
        return self.ask(next(c for c in _children(self.window.format_toolbar.bar_row) if c.get_name() == 'nt-delete-now'))

    def ask_all(self):
        return self.ask(self.window.deleted_all if not self.window.phone else
                        next(iter(_children(self.window.deleted_list_bar.bar_row))))

    def answer(self, button):
        button.emit('clicked')
        self.assertTrue(pump_until(lambda: self.question() is None))
        pump(.2)

    def gone(self, note):
        return note.id not in self.seed.deleted_stamps()

    def list(self):
        if self.window.phone:
            return [card.deleted_id for card in _children(self.window.deleted_cards)]
        return self.rows()

    def test_delete_now(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        self.assertEqual(self.bar(), ['Restore', 'Delete Now'])
        question = self.ask_now()
        self.assertEqual((question.title_label.get_label(), question.body_label.get_label(),
                          question.action_button.get_label()),
                         ('Delete \u201cHills\u201d?', 'This can\u2019t be undone.', 'Delete Now'))
        self.answer(question.action_button)
        self.assertTrue(self.gone(self.hills))
        self.assertFalse(self.gone(self.paint))
        self.assertEqual(self.list(), [self.paint.id])
        if w.phone:
            self.assertEqual((w.phone_page, w.phone_lists.get_visible_child_name()), ('list', 'deleted'))
            w._phone_open_deleted(self.paint.id)
        self.assertEqual(w.title_entry.get_text(), 'Paint')
        self.answer(self.ask_now().action_button)       # the last one: back to the pages
        self.assertIsNone(w.deleted)
        self.assertIsNone(self.entry())
        self.assertEqual(set(self.seed.cleared_pages()), {self.hills.id, self.paint.id})

    def test_cancel(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        self.answer(self.ask_now().cancel_button)
        self.assertEqual((w.deleted.open_id, self.gone(self.hills)), (self.hills.id, False))
        if w.phone:
            w._phone_back()
            pump()
        self.answer(self.ask_all().cancel_button)
        self.assertEqual(set(self.list()), {self.hills.id, self.paint.id})

    def test_delete_all(self):
        w = self.open()
        w._show_deleted()
        pump()
        question = self.ask_all()
        self.assertEqual((question.title_label.get_label(), question.action_button.get_label()),
                         ('Delete all 2 pages?', 'Delete All'))
        self.answer(question.action_button)
        self.assertTrue(self.gone(self.hills) and self.gone(self.paint))
        self.assertIsNone(w.deleted)
        self.assertEqual(self.stored(self.kept).body, 'Still here')

    def test_the_question_says_when_it_reaches_the_other_devices(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        with mock.patch.object(notes_clearing, 'reaches_every_device', return_value=True):
            question = self.ask_now()
            self.assertEqual(question.body_label.get_label(),
                             'This deletes it from all your devices. It\u00a0can\u2019t\u00a0be\u00a0undone.')
            self.answer(question.cancel_button)
            if w.phone:
                w._phone_back()
                pump()
            question = self.ask_all()
            self.assertEqual(question.body_label.get_label(),
                             'This deletes them from all your devices. It\u00a0can\u2019t\u00a0be\u00a0undone.')
            self.answer(question.cancel_button)

    def test_what_changed_while_asked_stays(self):
        w = self.open()
        w._show_deleted()
        pump()
        question = self.ask_all()
        self.seed.restore_note(self.hills.id)           # restored on another device, and one more deleted there
        self.seed.soft_delete_note(self.kept.id)
        self.assertTrue(pump_until(lambda: w.deleted.page(self.hills.id) is None))
        self.answer(question.action_button)
        self.assertIsNone(self.stored(self.hills).deleted_at)
        self.assertFalse(self.gone(self.kept))
        self.assertTrue(self.gone(self.paint))
        self.assertEqual(self.list(), [self.kept.id])
        if w.phone:                                     # and one that got other words
            w._phone_open_deleted(self.kept.id)
            pump()
        question = self.ask_now()
        with self.seed.connection:
            self.seed.connection.execute("UPDATE notes SET body='New words',modified_at=modified_at||'+' WHERE id=?",
                                         (self.kept.id,))
        self.answer(question.action_button)
        self.assertEqual(self.stored(self.kept).body, 'New words')

    def test_undo_of_a_page_deleted_for_good_says_so(self):
        w = self.open()
        self.seed.clear_deleted(self.seed.deleted_stamps())
        pump()
        w._undo_delete(self.hills.id)
        pump()
        self.assertTrue(any(isinstance(part, Toast) for part in _descendants(w)))

    def test_thirty_days_with_the_page_open(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        self.assertIn('30 days left', w._deleted_said(w.deleted.page(self.hills.id)))
        self.look(6)
        self.look(6)
        self.look(6)
        self.look(6)
        self.look(5)
        page = w.deleted.page(self.hills.id)
        if not w.phone:
            line = next(label for label in _children(w.meta) if label.get_name() == 'nt-deleted-line')
            self.assertTrue(line.get_label().endswith('1 day left'), line.get_label())
        self.assertTrue(w._deleted_said(page).endswith('1 day left'))
        question = self.ask_now()                       # it goes while the question about it is open
        self.look(1)
        self.assertTrue(self.gone(self.hills) and self.gone(self.paint))
        self.assertIsNone(w.deleted)
        if question.get_mapped():
            self.answer(question.action_button)
        self.assertEqual([note.title for note in self.seed.list_notes()], ['Kept'])

    def test_the_count_starts_with_the_deletion(self):
        w = self.open()
        self.look(20)
        self.seed.soft_delete_note(self.kept.id)
        pump(.5)
        self.assertEqual(notes_clearing.days_left(self.seed)[self.kept.id], 30)

    def test_a_library_that_cannot_be_written(self):
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        w.store.connection.execute('PRAGMA query_only=ON')
        self.look(1)
        self.look(1)
        self.answer(self.ask_now().action_button)
        self.assertFalse(self.gone(self.hills))
        self.assertEqual(w.deleted.open_id, self.hills.id)
        w.store.connection.execute('PRAGMA query_only=OFF')

    def test_the_day_changes(self):
        with self.seed.connection:
            self.seed.connection.execute("UPDATE notes SET deleted_at=? WHERE id=?", (
                datetime.now(timezone.utc).isoformat(timespec='microseconds'), self.hills.id))
        w = self.open()
        w._show_deleted(self.hills.id)
        pump()
        self.assertTrue(w._deleted_said(w.deleted.page(self.hills.id)).startswith('Deleted today'))

        class Tomorrow(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=1)
        with mock.patch('prairie_apps.notes_deleted.datetime', Tomorrow), \
                mock.patch('prairie_apps.notes_deleted_view.datetime', Tomorrow):
            self.look()
            if w.phone:
                self.assertIn('Yesterday', ' '.join(label.get_label() for label in _descendants(w.deleted_cards)
                                                    if isinstance(label, Gtk.Label)))
            else:
                line = next(label for label in _children(w.meta) if label.get_name() == 'nt-deleted-line')
                self.assertTrue(line.get_label().startswith('Deleted yesterday'), line.get_label())


class PhoneClearingTests(ClearingTests):
    size = (402, 874)


class ManyClearingTests(ClearingTests):
    """Three thousand deleted pages: no step of it holds the window up."""
    count = 3000
    LONGEST = 1.0

    for _name in [name for name in dir(ClearingTests) if name.startswith('test_')]:
        locals()[_name] = None
    del _name

    def fill(self):
        at = '2026-12-01T10:00:00.000000+00:00'
        with self.seed.connection:
            self.seed.connection.executemany(
                'INSERT INTO notes(id,title,body,created_at,modified_at,sort_order,deleted_at) VALUES(?,?,?,?,?,?,?)',
                [(f'p{n}', f'Page {n:04d}', 'One line of text\nand another', at, at, n, at) for n in range(self.count)])

    def timed(self, what, call):
        started = time.monotonic()
        call()
        took = longest = time.monotonic() - started
        end = started + took + 1
        while time.monotonic() < end:           # and what it left for later, the longest the window is held up
            step = time.monotonic()
            context.iteration(False)
            longest = max(longest, time.monotonic() - step)
        self.took.append((what, round(longest * 1000)))
        return longest

    def test_no_step_takes_long(self):
        self.took = []
        w = self.open()
        self.timed('first look', self.window._clear_soon)
        self.timed('open', w._show_deleted)
        self.assertTrue(pump_until(lambda: len(self.list()) == self.count, 60))
        self.timed('one page', lambda: (w._phone_open_deleted if w.phone else w._open_deleted)('p1500'))
        self.timed('look', lambda: self.look(1))
        self.timed('delete one', lambda: w._delete_for_good({'p1500': self.seed.deleted_stamps()['p1500']}, False))
        self.assertEqual(len(self.list()), self.count - 1)
        self.timed('delete all', lambda: w._delete_for_good(self.seed.deleted_stamps(), False))
        self.assertIsNone(w.deleted)
        self.assertEqual(self.seed.deleted_stamps(), {})
        print(f'{self.count} deleted pages, longest step in ms: {self.took}', file=sys.stderr)
        self.assertLess(max(ms for _what, ms in self.took), self.LONGEST * 1000)


class PhoneManyClearingTests(ManyClearingTests):
    size = (402, 874)


if __name__ == '__main__':
    unittest.main()
