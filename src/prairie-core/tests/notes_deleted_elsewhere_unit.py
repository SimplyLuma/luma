#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""What the Notes window says and does when pages are deleted on another device, without GTK: its own methods,
read from its source, over a real library and as much of a window and a toast as they use."""
from __future__ import annotations

import ast
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from prairie_apps import connect_notes, notes_clearing
from prairie_apps.connect_notes import keep_other_copy
from prairie_apps.connect_notes_deletions import deletion_notice
from prairie_apps.notes_backend import NotesStore, _clean_note_title, _content

FUTURE = __import__("__future__").annotations.compiler_flag


class FakeWidget:
    """As much of a GTK widget as a toast that stays needs."""
    def __init__(self, **_options) -> None:
        self.parent, self.children, self.handlers, self.mapped = None, [], {}, True

    def connect(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)
        return handler

    def disconnect(self, handler):
        for handlers in self.handlers.values():
            handlers[:] = [item for item in handlers if item is not handler]

    def emit(self, name) -> None:
        for handler in list(self.handlers.get(name, [])):
            handler(self, None) if name.startswith("notify") else handler(self)

    def append(self, child) -> None:
        self.children.append(child)
        child.parent = self

    def get_root(self):
        return self

    def get_mapped(self):
        return self.mapped

    def get_parent(self):
        return self.parent

    def get_first_child(self):
        return self.children[0] if self.children else None

    def get_next_sibling(self):
        place = self.parent.children.index(self) + 1
        return self.parent.children[place] if place < len(self.parent.children) else None

    def __getattr__(self, name):
        if name.startswith(("set_", "add_css", "update_property")):
            return lambda *_: None
        raise AttributeError(name)


class FakeToast(FakeWidget):
    """The kit's toast: one in a region, a new one takes the place of the one showing."""
    @classmethod
    def show(cls, region, title, *, kind, action=None):
        toast = cls()
        toast.title, toast.action, toast.held = title, action, False
        toast.children = []
        toast.append(FakeWidget())
        toast.append(FakeWidget())
        for old in [child for child in region.children if isinstance(child, cls)]:
            old.dismiss()
        region.append(toast)
        return toast

    def hold(self) -> None:
        self.held = True

    def dismiss(self) -> None:
        if self.parent is not None:
            self.parent.children.remove(self)
            self.parent = None
            self.emit("notify::parent")

    def press(self) -> None:
        self.dismiss()
        self.action[1]()


class FakeGLib:
    SOURCE_REMOVE = False

    def __init__(self) -> None:
        self.waiting = []

    def timeout_add(self, _milliseconds, call, *arguments):
        self.waiting.append((call, arguments))
        return len(self.waiting)

    def idle_add(self, call, *arguments):
        return self.timeout_add(0, call, *arguments)

    def source_remove(self, _source) -> None:
        pass

    def pass_time(self) -> None:
        waiting, self.waiting = self.waiting, []
        for call, arguments in waiting:
            call(*arguments)


def from_source(name: str, wanted: dict, names: dict) -> dict:
    """Classes of an app module with only the methods given (None: all), without the GTK the module needs."""
    for node in ast.parse((Path(connect_notes.__file__).parent / name).read_text()).body:
        if isinstance(node, ast.ClassDef) and node.name in wanted:
            if wanted[node.name] is not None:
                node.bases, node.body = [], [item for item in node.body if getattr(item, "name", "") in wanted[node.name]]
            exec(compile(ast.Module([node], []), name, "exec", flags=FUTURE, dont_inherit=True), names)  # noqa: S102
    return names


class WindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "notes.sqlite3"
        self.store = NotesStore(self.path)
        self.addCleanup(lambda: self.store.close())
        self.time, self.region, self.list = FakeGLib(), FakeWidget(), FakeWidget()
        self.phone, self.unsaved, self.opened = False, False, []
        self.window = self.open()

    def open(self):
        names = {"GLib": self.time, "Toast": FakeToast, "icons": SimpleNamespace(image=lambda _name: None),
                 "Gtk": SimpleNamespace(Button=FakeWidget, Align=SimpleNamespace(CENTER=0),
                                        AccessibleProperty=SimpleNamespace(LABEL=0)),
                 "Pango": SimpleNamespace(EllipsizeMode=SimpleNamespace(NONE=0)), "sqlite3": sqlite3, "sys": sys,
                 "notes_clearing": notes_clearing, "deletion_notice": deletion_notice, "keep_other_copy": keep_other_copy, "_content": _content,
                 "_clean_note_title": _clean_note_title}
        from_source("notes_lumaui.py", {"_ToastBridge": None, "_KeptToast": None}, names)
        from_source("notes.py", {"NotesWindow": {
            "_say_deleted_elsewhere", "_answer_deleted_elsewhere", "_deletion_notice_shown", "_keep_in_recently_deleted", "_close_deleted_page",
            "_take_change_from_elsewhere", "_undo_delete", "_has_local_edits"}}, names)
        case = self

        class Window(names["NotesWindow"]):
            def __init__(self) -> None:
                self.store, self.live, self.save_source, self._deletion_toast = case.store, None, 0, None
                self.current, self._page_note_id, self._saved_state, self.typed = None, None, None, None
                self.toast_overlay = names["_ToastBridge"](case.region, lambda: case.list if case.phone else case.region)

            def _open_note(self, note) -> None:
                self.current, self._page_note_id = note, note.id
                self._saved_state = self.typed = (note.title, note.body, note.runs)

            def _page_state(self):
                return self.typed

            def _show_deleted(self, note_id=None) -> bool:
                if case.unsaved:
                    return False
                case.opened.append(note_id)
                return True

            def _save(self) -> None:
                assert self._keep_in_recently_deleted(self.typed, None)

            def _in_body(self) -> bool:
                return False

            def _reload_sidebar(self, **_keywords) -> None:
                pass

            def _show_empty(self) -> None:
                self.current = None
            _refresh_semantics = _leave_live_page = _refresh_sidebar_in_place = lambda self: None
        return Window()

    def deleted_elsewhere(self, *titles: str, notice: str = "edited") -> list[str]:
        ids = []
        for title in titles:
            note = self.store.create_note(title=title, body="text")
            self.store.trash_synced_note(note.id, expected=note, notice=notice,
                                         deletion={"scope": "s", "rev": 1, "etag": "e"})
            ids.append(note.id)
        return ids

    def shown(self, region=None) -> list[str]:
        return [toast.title for toast in (region or self.region).children if hasattr(toast, "title")]

    def restart(self) -> None:
        self.store.close()
        self.store = NotesStore(self.path)
        self.region.children.clear()
        self.window = self.open()
        self.window._say_deleted_elsewhere()

    def test_it_stays_until_answered_also_over_a_restart(self) -> None:
        self.deleted_elsewhere("Plan")
        said = ["“Plan” was deleted on another device. Your changes are in Recently Deleted."]
        for _ in range(2):
            self.restart()
            self.assertEqual(self.shown(), said)
            self.assertTrue(self.region.children[0].held, "no time limit")
            self.assertEqual(self.region.children[0].action[0], "Show")
        self.region.children[0].children[-1].emit("clicked")     # ✕
        self.assertEqual(self.shown(), [])
        self.restart()
        self.assertEqual(self.shown(), [])
        self.assertEqual(len(self.store.list_notes()), 0, "and the page stays deleted")

    def test_one_line_for_all_and_show_opens_the_list(self) -> None:
        ids = self.deleted_elsewhere("Plan")
        self.window._say_deleted_elsewhere()
        ids += self.deleted_elsewhere("Two", "Three")
        self.window._say_deleted_elsewhere()
        self.assertEqual(self.shown(), ["3 pages were deleted on another device. Your changes are in Recently Deleted."])
        self.region.children[0].press()
        self.assertEqual(self.opened, [None])
        self.assertEqual(len(self.store.list_notes(deleted=True)), len(ids), "only Restore in there brings one back")
        self.time.pass_time()
        self.restart()
        self.assertEqual(self.shown(), [])

    def test_another_toast_takes_its_place_and_it_comes_back(self) -> None:
        self.deleted_elsewhere("Plan")
        self.window._say_deleted_elsewhere()
        other = FakeToast.show(self.region, "Picture copied", kind="done")
        for _ in range(3):
            self.time.pass_time()
            self.assertEqual(self.shown(), ["Picture copied"], "the person is reading that one")
        other.dismiss()
        self.time.pass_time()
        self.assertEqual(len(self.shown()), 1)
        self.assertIn("“Plan”", self.shown()[0])
        self.time.pass_time()
        self.assertEqual(len(self.shown()), 1)

    def test_before_the_window_is_shown_and_on_a_phone(self) -> None:
        self.deleted_elsewhere("Plan")
        self.phone, self.list.mapped = True, False
        self.window._say_deleted_elsewhere()
        self.assertEqual(self.shown(self.list), [])
        page = self.store.list_notes(deleted=True)[0].id
        self.assertEqual(notes_clearing.days_left(self.store), {page: 90}, "nobody was told yet")
        self.list.mapped = True
        self.list.emit("map")
        self.time.pass_time()
        self.assertEqual((len(self.shown(self.list)), self.shown()), (1, []))
        self.assertEqual(notes_clearing.days_left(self.store), {page: 37})

    def test_answered_in_another_window_or_back_by_itself(self) -> None:
        first, second = self.deleted_elsewhere("Plan", "Two")
        self.window._say_deleted_elsewhere()
        self.store.restore_note(first)
        self.window._say_deleted_elsewhere()
        self.assertEqual(self.shown(), ["“Two” was deleted on another device. Your changes are in Recently Deleted."])
        self.store.answer_deletion_notices([second])
        self.window._say_deleted_elsewhere()
        self.time.pass_time()
        self.assertEqual(self.shown(), [])

    def test_what_was_being_typed_goes_with_the_page_and_is_said(self) -> None:
        other = self.store.create_note(title="Other")
        page = self.store.create_note(title="Plan", body="text")
        self.window._open_note(page)
        self.window.typed = ("Plan", "text, still typing", ())
        self.store.trash_synced_note(page.id, expected=page, notice="", deletion={"scope": "s", "rev": 1, "etag": "e"})
        self.window._take_change_from_elsewhere()
        self.assertEqual(self.store.get_note(page.id).body, "text, still typing")
        self.assertIsNone(self.window.current, "no other page under the person's typing")
        self.time.pass_time()
        self.assertEqual(self.shown(), ["“Plan” was deleted on another device. Your changes are in Recently Deleted."])
        self.region.children[0].press()
        self.assertEqual(self.opened, [page.id])
        self.assertEqual([note.id for note in self.store.list_notes()], [other.id])

    def test_what_could_not_be_shown_is_asked_again(self) -> None:
        self.deleted_elsewhere("Plan")
        self.window._say_deleted_elsewhere()
        self.unsaved = True         # the open page's edits cannot be saved now: it stays open
        self.region.children[0].press()
        self.assertEqual(len(self.shown()), 1)
        self.unsaved = False
        self.region.children[0].press()
        self.assertEqual(self.shown(), [])


class SaveTests(unittest.TestCase):
    """What a save does when the open page is not among the pages any more."""
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = NotesStore(Path(folder.name) / "notes.sqlite3")
        self.addCleanup(self.store.close)
        self.page = self.store.create_note(title="Plan", body="text")
        methods = {"_save", "_save_later", "_in_library", "_save_as_own_page", "_folder_there", "_bring_back",
                   "_keep_in_recently_deleted", "_keep_version_from_elsewhere"}
        names = {"GLib": SimpleNamespace(SOURCE_REMOVE=False), "Adw": mock.MagicMock(), "__name__": "prairie_apps.notes",
                 "__package__": "prairie_apps", "sqlite3": sqlite3, "sys": sys,
                 "keep_other_copy": keep_other_copy, "_content": _content, "_clean_note_title": _clean_note_title}
        from_source("notes.py", {"NotesWindow": methods}, names)
        self.window = window = mock.MagicMock()
        for name in methods:
            setattr(window, name, getattr(names["NotesWindow"], name).__get__(window))
        window.store, window.current, window._page_note_id = self.store, self.page, self.page.id
        window._saved_state, window._own_pages = ("Plan", "text", ()), {}
        window._page_state = lambda: ("Plan", "text and more", ())
        window._losses = lambda _state: []
        window.page.without_missing_files = lambda: 0
        window.live = None

    def live(self) -> None:
        self.window.live = mock.MagicMock()
        self.window.live.active.return_value = SimpleNamespace(note_id=self.page.id, saving=lambda *_: None)

    def pages(self) -> list[tuple]:
        return [(note.id == self.page.id, note.body, note.deleted_at is not None)
                for note in (*self.store.list_notes(), *self.store.list_notes(deleted=True))]

    def test_only_in_recently_deleted(self) -> None:
        """Moved there in another window here, the page comes back, live or not: no second page."""
        for live in (False, True):
            with self.subTest(live=live):
                if live:
                    self.live()
                    self.window._saved_state = ("Plan", "text", ())
                self.store.soft_delete_note(self.page.id)
                self.window._save()
                self.assertEqual(self.pages(), [(True, "text and more", False)])

    def test_moved_there_while_it_is_saved(self) -> None:
        real = self.store.update_note

        def update(*arguments, **keywords):
            self.store.update_note = real
            self.store.soft_delete_note(self.page.id)
            return real(*arguments, **keywords)
        self.store.update_note = update
        self.window._save()
        self.assertEqual(self.pages(), [(True, "text and more", False)])

    def test_cleared(self) -> None:
        for live in (False, True):
            with self.subTest(live=live):
                if live:
                    self.live()
                    self.window._saved_state = ("Plan", "text", ())
                self.store.soft_delete_note(self.window.current.id)
                self.store.clear_deleted(self.store.deleted_stamps())
                self.window._save()
                self.assertEqual(self.pages(), [(False, "text and more", False)])


if __name__ == "__main__":
    unittest.main()
