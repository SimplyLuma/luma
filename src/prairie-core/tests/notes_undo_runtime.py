#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Undo in an open note ends where the note was opened: pressed again and again it never takes out what the
note held then, and nothing like that is ever saved (a real Notes window, a real library)."""
import unittest

from notes_deleted_runtime import Gdk, Window, pump, pump_until

CONTROL, SHIFT = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK


class UndoTests(Window):
    def fill(self):
        pass                                    # nothing deleted: three ordinary pages

    def show(self, note):
        w = self.window or self.open()
        stored = w.store.get_note(note.id)
        w._phone_open(stored) if w.phone else w._open_note(stored)
        pump(.3)
        w.editor.grab_focus()
        pump(.1)
        return w

    def write(self, text):
        w = self.window
        w.buffer.place_cursor(w.buffer.get_end_iter())
        w.buffer.begin_user_action()
        w.editor.emit('insert-at-cursor', text)
        w.buffer.end_user_action()

    def press(self, times=12, redo=False):
        for _ in range(times):
            self.assertTrue(self.window._key_pressed(None, Gdk.KEY_z, 0, CONTROL | SHIFT if redo else CONTROL))
            pump(.02)

    def saved(self):
        self.assertTrue(pump_until(lambda: not self.window.save_source))
        pump(.2)
        return [(n.id, n.title, n.body, n.runs) for n in self.seed.list_notes()]

    def test_never_past_the_page_as_opened(self):
        before = self.saved_library()
        for note in (self.hills, self.kept):
            w = self.show(note)
            opened = w.page.serialize()
            self.press()                        # nothing typed yet
            self.assertEqual(w.page.serialize(), opened)
            self.write('more')
            self.assertNotEqual(w.page.serialize(), opened)
            self.press()
            self.assertEqual(w.page.serialize(), opened)
            self.assertEqual(self.saved(), before)
            self.press(1, redo=True)
            self.assertTrue(w.page.serialize()[0].rstrip('\n').endswith('more'))
            self.press()
            self.assertEqual(w.page.serialize(), opened)
        self.assertEqual(self.saved(), before)

    def saved_library(self):
        return [(n.id, n.title, n.body, n.runs) for n in self.seed.list_notes()]

    def test_the_text_views_own_undo(self):
        """The menu of the text and of the title."""
        before = self.saved_library()
        w = self.show(self.hills)
        opened = w.page.serialize()
        for _ in range(12):
            w.editor.activate_action('text.undo', None)
            w.title_entry.get_delegate().activate_action('text.undo', None)
            pump(.02)
        self.assertEqual((w.page.serialize(), w.title_entry.get_text()), (opened, 'Hills'))
        self.assertEqual(self.saved(), before)

    def test_saved_typing_can_still_be_undone(self):
        w = self.show(self.kept)
        self.write(' and more')
        self.saved()
        self.assertEqual(self.stored(self.kept).body, 'Still here and more')
        self.press()
        self.saved()
        self.assertEqual(self.stored(self.kept).body, 'Still here')

    def test_another_page_and_back(self):
        """Nothing of one page comes into the next."""
        w = self.show(self.kept)
        self.write(' and more')
        self.show(self.paint)
        self.press()
        self.press(redo=True)
        self.assertEqual(w.page.serialize()[0], 'Two litres')
        self.show(self.kept)
        self.press()
        self.assertEqual(w.page.serialize()[0], 'Still here and more')

    def test_a_version_from_elsewhere(self):
        """The page is shown anew with another device's change: that is where undo ends now."""
        w = self.show(self.kept)
        self.write(' and more')
        self.saved()
        self.seed.update_note(self.kept.id, title='Kept', body='From elsewhere', runs=())
        self.assertTrue(pump_until(lambda: w.page.serialize()[0] == 'From elsewhere'))
        self.press()
        self.assertEqual(w.page.serialize()[0], 'From elsewhere')
        self.saved()
        self.assertEqual(self.stored(self.kept).body, 'From elsewhere')


class PhoneUndoTests(UndoTests):
    size = (402, 874)


if __name__ == '__main__':
    unittest.main()
