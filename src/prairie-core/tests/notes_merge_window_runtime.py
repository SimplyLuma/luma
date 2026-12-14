#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A page that changes on another device while it is written here, in the window that ships (NotesLumaWindow), at
desktop and at phone width: merged line by line, or both versions kept, and what was typed is always saved. Made-up
text. Also the cases of notes_live_reload_runtime for the same thing."""
import random
import sys
import time
import unittest
from unittest import mock

import notes_live_reload_runtime as base
from notes_live_reload_runtime import pump, pump_until
from prairie_apps import notes as notes_module, notes_merge
from prairie_apps.notes_lumaui import NotesLumaWindow

SHARED = ("test_an_unedited_open_page_shows_the_new_version", "test_an_edited_open_page_keeps_the_text_and_one_copy",
          "test_a_list_changed_elsewhere_while_a_line_is_written", "test_the_caret_stays_on_its_line")
WANT = "Text of page 00 and more\nsecond line\nfrom the phone"


class Desktop(unittest.TestCase):
    SIZE = (1100, 700)
    FORCE_POLL = False
    app = property(lambda _self: base.LiveReloadTests.app)

    @classmethod
    def setUpClass(cls):
        base.LiveReloadTests.setUpClass()

    def setUp(self):
        self.errors = []
        hook = sys.excepthook
        sys.excepthook = lambda kind, error, trace: (self.errors.append(repr(error)), hook(kind, error, trace))
        self.addCleanup(setattr, sys, "excepthook", hook)

        def window(application):
            made = NotesLumaWindow(application)
            made.set_default_size = lambda *_: type(made).set_default_size(made, *self.SIZE)
            return made
        with mock.patch.object(notes_module, "NotesWindow", window):
            base.LiveReloadTests.setUp(self)
        self.assertEqual(self.window.phone, self.SIZE[0] < 600)
        self.show(self.ids[0])

    def tearDown(self):
        self.assertEqual(self.errors, [])
        base.LiveReloadTests.tearDown(self)

    def show(self, note_id):
        note = self.window.store.get_note(note_id)
        (self.window._phone_open if self.window.phone else self.window._open_note)(note)
        pump(.3)
        self.opened = note_id

    def both(self, theirs="Text of page 00\nsecond line\nfrom the phone", mine=" and more"):
        """Typed here and not saved yet when the phone's version arrives."""
        buffer = self.window.buffer
        buffer.place_cursor(buffer.get_iter_at_offset(len("Text of page 00")))
        buffer.insert_at_cursor(mine)
        self.take_from_elsewhere(self.opened, "Page 00", theirs)

    def saved(self):
        return self.sync.get_note(self.opened).body

    def all_saved(self, body):
        self.assertTrue(pump_until(lambda: self.saved() == body, 6), (self.saved(), self.errors))

    def both_kept(self):
        typed = "Text of page 00 and more\nsecond line"
        self.all_saved(typed)
        pump(.5)
        self.assertEqual([note.body for note in self.copies()], ["Text of page 00\nsecond line\nfrom the phone"])
        self.assertEqual(self.editor_text(), typed)
        self.window.buffer.insert(self.window.buffer.get_end_iter(), "!")
        self.all_saved(typed + "!")
        self.assertEqual(len(self.copies()), 1)

    def test_merged_while_typing(self):
        self.both()
        self.all_saved(WANT)
        self.assertEqual((self.editor_text(), self.copies()), (WANT, []))
        buffer = self.window.buffer
        self.assertEqual(buffer.get_iter_at_mark(buffer.get_insert()).get_offset(), len("Text of page 00 and more"))

    def test_then_the_window_is_closed(self):
        self.both()
        self.window.close()
        pump(.5)
        self.assertEqual((self.saved(), self.copies()), (WANT, []))

    def test_then_another_page_is_opened(self):
        self.both()
        first = self.opened
        self.show(self.ids[5])
        pump(1)
        self.assertEqual(self.sync.get_note(first).body, WANT)
        self.assertEqual(self.window.current.id, self.ids[5])
        self.assertEqual(self.editor_text(), "Text of page 05\nsecond line")

    def test_undo_and_redo_after_it(self):
        self.both()
        self.all_saved(WANT)
        buffer = self.window.buffer
        while buffer.get_can_undo():
            buffer.undo()
        pump(1.5)
        self.assertEqual(self.saved(), WANT)
        buffer.insert_at_cursor("!")
        buffer.undo()
        buffer.redo()
        self.all_saved(WANT.replace("more", "more!"))

    def test_merging_fails(self):
        with mock.patch.object(notes_merge, "merge", side_effect=TypeError("made by the test")):
            self.both()
            self.both_kept()

    def test_merging_fails_as_the_window_closes(self):
        with mock.patch.object(notes_merge, "merge", side_effect=TypeError("made by the test")):
            self.both()
            self.window.close()
            pump(.5)
        self.assertEqual(self.saved(), "Text of page 00 and more\nsecond line")
        self.assertEqual(len(self.copies()), 1)

    def test_showing_the_merged_page_fails(self):
        real, left = self.window.page.load, [1]

        def load(body, runs):
            if left:
                left.pop()
                real("half of it", ())
                raise ValueError("made by the test")
            return real(body, runs)
        with mock.patch.object(self.window.page, "load", load):
            self.both()
            self.both_kept()
        self.assertEqual(left, [])

    def test_a_save_fails(self):
        real, left = self.window.store.update_note, [1]

        def update(*arguments, **named):
            if left:
                left.pop()
                raise ValueError("made by the test")
            return real(*arguments, **named)
        with mock.patch.object(self.window.store, "update_note", update):
            self.window.buffer.insert(self.window.buffer.get_end_iter(), "!")
            self.all_saved("Text of page 00\nsecond line!")

    def test_long_pages(self):
        """How long the window stands still for the merge and the caret; showing a page takes what it always took."""
        rng = random.Random(1)
        words = [f"word{n}" for n in range(300)] + ["the", "a", "of"] * 30
        for size in (10_000, 30_000, 200_000):
            text = " ".join(rng.choice(words) for _ in range(size // 5))[:size]
            self.window._flush_save()
            self.take_from_elsewhere(self.opened, "Page 00", text)
            self.assertTrue(pump_until(lambda: self.editor_text() == text, 30))
            pump(.5)
            took = {"merge": 0.0, "moved": 0.0}

            def timed(name, real):
                def call(*arguments, **named):
                    start = time.perf_counter()
                    try:
                        return real(*arguments, **named)
                    finally:
                        took[name] = max(took[name], time.perf_counter() - start)
                return call
            with mock.patch.object(notes_merge, "merge", timed("merge", notes_merge.merge)), \
                    mock.patch.object(notes_merge, "moved", timed("moved", notes_merge.moved)):
                self.window.buffer.insert(self.window.buffer.get_end_iter(), " typed")
                self.take_from_elsewhere(self.opened, "Page 00", "new\n" + text[:size // 2] + " new " + text[size // 2:])
                self.assertTrue(pump_until(lambda: self.saved().endswith(" typed"), 60))
            print(f"\n  {size} letters: merge {took['merge'] * 1000:.0f} ms, caret {took['moved'] * 1000:.0f} ms",
                  file=sys.stderr)
            self.assertLess(max(took.values()), .25, size)
            pump(.5)


class Phone(Desktop):
    SIZE = (402, 874)


for name, member in vars(base.LiveReloadTests).items():
    if name in SHARED or callable(member) and not name.startswith(("test_", "_", "setUp", "tearDown")):
        setattr(Desktop, name, member)


if __name__ == "__main__":
    unittest.main()
