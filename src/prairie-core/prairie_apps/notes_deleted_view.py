# SPDX-License-Identifier: Apache-2.0
"""Recently Deleted in the Notes window.

The sidebar ends with a "Recently Deleted" row while there are deleted pages. It turns the sidebar into
their list, under the kit's navigation trail (its chevron goes back, as Esc does); on a phone the row is in the folder
dropdown and the list is a screen of its own, the page another, with Back in the title island.

A deleted page shows on the note's own surface, so it looks as it did. Nothing can reach the library from
it: no page is current (`current` and `_page_note_id` are None), so there is no autosave, no live document
and no page command; the text, the title and the ink (NoteInk.read_only) take no input. Opening any page
(`_open_note`: Restore, New note, Back, a search) leaves the view.

Delete Now (the page's bar) and Delete All (the list's heading; on a phone the list's bar) ask once, as nothing
brings the pages back. A page goes by itself after 30 days (notes_clearing); its line says how many are left.
All of that only while notes_clearing.CLEARING is on.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3
import sys

from gi.repository import Gdk, GLib, Gtk, Pango

from luma_appkit import (ActionCenter, BarAction, DestructiveDialog, MarkButton, NavigationTrail, NavigationTrailBar, PanelRow, Place, RowLead, ScrollView,
                         SidebarRow, Toast, ToastHost, apply_type, icons)

from . import notes_clearing
from .notes_deleted import DeletedView, count_deleted, deleted_day, deleted_line

TITLE, ICON = "Recently Deleted", "trash-2"
# Rows made at once; the rest of a long list follows while the window is idle.
FIRST_ROWS, MORE_ROWS = 40, 25
# v71 phone: the list starts under the title island (the list screen is 44 below the window's top).
PHONE_LIST_TOP = 70
# The last card clears the bar (it floats 34 up), when there is one.
PHONE_LIST_FOOT, PHONE_LIST_END = 112, 16


def _children(widget) -> list:
    """Its children, as they are now: some may be removed on the way."""
    found, child = [], widget.get_first_child()
    while child is not None:
        found.append(child)
        child = child.get_next_sibling()
    return found


class _Filler:
    """Puts a long list's rows in, the first ones now and the rest in idle time."""

    def __init__(self, append, make) -> None:
        self.append, self.make = append, make
        self.items, self.done, self.source = (), 0, 0

    def fill(self, items, first: int = FIRST_ROWS) -> None:
        self.stop()
        self.items, self.done = tuple(items), 0
        self._put(max(FIRST_ROWS, first))
        if self.done < len(self.items):
            self.source = GLib.idle_add(self._more, priority=GLib.PRIORITY_LOW)

    def stop(self) -> None:
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0

    def _put(self, count: int) -> None:
        for item in self.items[self.done:self.done + count]:
            self.append(self.make(item))
        self.done = min(len(self.items), self.done + count)

    def _more(self) -> bool:
        self._put(MORE_ROWS)
        if self.done < len(self.items):
            return GLib.SOURCE_CONTINUE
        self.source = 0
        return GLib.SOURCE_REMOVE

    def drop(self, items, widgets, key) -> None:
        """Some of the items left: take out their rows and keep the others, however many there are."""
        here = {item.id for item in items}
        for widget in widgets:
            if getattr(widget, key, None) not in here and getattr(widget, key, None) is not None:
                widget.get_parent().remove(widget)
                self.done -= 1
        self.items = tuple(items)


class NotesDeleted:
    """Mixed into NotesLumaWindow."""

    deleted: DeletedView | None = None          # the view while it is open
    _deleted_from: str | None = None            # the page that was open before it

    # ── setup ─────────────────────────────────────────────────────────────

    def _build_deleted_heading(self) -> None:
        self._deleted_trail = NavigationTrail(Place('notes', 'Notes'))
        self._deleted_trail.add_listener(lambda _place, way: self._close_deleted() if way == 'back' else None)
        self.deleted_heading = NavigationTrailBar(self._deleted_trail)
        self.deleted_heading.set_name('nt-deleted-heading')
        self.deleted_heading.set_visible(False)
        self.deleted_heading.title.set_hexpand(True)
        self.deleted_all = Gtk.Button(label='Delete All', valign=Gtk.Align.CENTER)
        self.deleted_all.add_css_class('lumaui-filter-heading-button')      # the kit's word beside a list's heading
        self.deleted_all.set_name('nt-delete-all')
        self.deleted_all.set_visible(notes_clearing.CLEARING)
        self.deleted_all.connect('clicked', lambda _b: self._ask_delete_all())
        self.deleted_heading.append(self.deleted_all)
        self.sidebar.append_header(self.deleted_heading)
        self._deleted_rows = _Filler(self.sidebar_list.append, self._deleted_row)

    def _build_deleted_phone(self) -> Gtk.Widget:
        """The phone's list screens: home, and the deleted pages pushed over it."""
        self.deleted_cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=16, margin_end=16,
                                     margin_top=PHONE_LIST_TOP,
                                     margin_bottom=PHONE_LIST_FOOT if notes_clearing.CLEARING else PHONE_LIST_END)
        self.deleted_cards.set_name('nt-deleted-cards')
        self._deleted_cards = _Filler(self.deleted_cards.append, self._deleted_card)
        self._deleted_cards_shown = None
        self.deleted_scroll = ScrollView(self.deleted_cards, vexpand=True, hexpand=True)
        self.deleted_scroll.set_name('nt-deleted-scroll')
        self.deleted_list_host = ToastHost(self.deleted_scroll)
        self.deleted_list_host.set_hexpand(True)
        self.deleted_list_bar = ActionCenter().attach(self.deleted_list_host)
        self.deleted_list_bar.set_name('nt-deleted-bar')
        if notes_clearing.CLEARING:
            self.deleted_list_bar.show_bar([BarAction('trash-2', 'Delete All', self._ask_delete_all, danger=True,
                                                      keep_label=True)])
        self.phone_lists = Gtk.Stack(hexpand=True, vexpand=True,
                                     transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
                                     transition_duration=self.layout.stack.get_transition_duration())
        self.phone_lists.add_named(self.phone_list_host, 'notes')
        self.phone_lists.add_named(self.deleted_list_host, 'deleted')
        return self.phone_lists

    # ── opening and leaving ───────────────────────────────────────────────

    def _show_deleted(self, note_id: str | None = None) -> bool:
        """Open the view, at `note_id` when given. False when there is nothing deleted or the open page's
        edits could not be saved."""
        if not self._can_leave_document():
            return False
        view = DeletedView(self.store)
        if not view.pages:
            return False
        if getattr(self, '_recorder', None) is not None:
            self._finish_recording()            # kept in the page it was made for
        if self._in_page():
            self.set_focus(None)                # what is still being typed goes nowhere, and no caret stays drawn
        if self.deleted is None:
            self._deleted_from = self.current.id if self.current is not None else None
        self._leave_live_page()
        self._page_note_id = self.current = self.current_folder = None
        self.deleted = view
        self._deleted_trail.open(Place('deleted', TITLE))
        self.deleted_heading.set_visible(True)
        if self.search.get_text():
            self.search.set_text('')
        shown = view.page(note_id)
        if shown is None and not self.phone:
            shown = view.pages[0]
        if self.phone:
            self.phone_page = 'note' if shown is not None else 'list'
        if shown is not None:
            self._open_deleted(shown.id)
        else:
            self._render_tools()
        self._reload_sidebar()
        if self.phone:
            self._show_phone_page()
        elif note_id is None:
            if not self.sidebar_toggle.get_active():
                self.sidebar_toggle.set_active(True)
            if (row := self.sidebar_list.get_selected_row()) is not None:
                row.grab_focus()
        self._refresh_semantics()
        return True

    def _close_deleted(self) -> None:
        """Back to the pages, at the one that was open before."""
        if self.deleted is None:
            return
        notes = self.store.list_notes()
        target = next((note for note in notes if note.id == self._deleted_from), next(iter(notes), None))
        if target is not None:
            self._open_note(target)
        else:
            self._leave_deleted()
            self._clear_page()
            self._reload_sidebar()
            self._show_empty()
        if self.phone:
            self.phone_page = 'list'
            self._show_phone_page()
        self._refresh_semantics()

    def _leave_deleted(self) -> None:
        """Any page opening (or none left): the surface is the open note's again."""
        if self.deleted is None:
            return
        self.deleted, self._deleted_from = None, None
        self._deleted_rows.stop()
        self._deleted_cards.stop()
        self._deleted_trail.start(Place('notes', 'Notes'))
        self.deleted_heading.set_visible(False)
        self.kids.set_visible(True)
        self.mark.set_can_target(True)
        self.mark.set_focusable(True)
        self.page.caret = True
        self.editor.set_cursor_visible(True)
        self.editor.set_editable(True)
        self.title_entry.set_editable(True)
        self.phone_island.set_grow(self._phone_details, 'details')
        self.phone_lists.set_visible_child_name('notes')

    def _restore_deleted(self) -> None:
        """Restore: the page opens as any page, in its folder (the top level when that is gone)."""
        if self.deleted is None or self.deleted.open_id is None:
            return
        note_id = self.deleted.open_id
        self._follow_deleted()                  # restored or deleted for good meanwhile: nothing to do here
        if self.deleted is None or self.deleted.open_id != note_id:
            self._reload_sidebar()
            return
        self._undo_delete(note_id)
        self._say_deleted_elsewhere()           # a notice about this page is answered
        if self.phone and self.deleted is None:
            self.phone_page = 'note'
            self._show_phone_page()

    def _deleted_said(self, page) -> str:
        return deleted_line(page.deleted_at, days=self.deleted.days.get(page.id) if self.deleted is not None else None)

    # ── for good ──────────────────────────────────────────────────────────

    def _ask_delete_now(self) -> None:
        page = self.deleted.page(self.deleted.open_id) if self.deleted is not None else None
        if page is None:
            return
        title = page.display_title if len(page.display_title) <= 60 else page.display_title[:59].rstrip() + '\u2026'
        self._ask_for_good(self.editor, f'Delete \u201c{title}\u201d?', 'Delete Now', (page.id,))

    def _ask_delete_all(self) -> None:
        if self.deleted is None:
            return
        pages = tuple(page.id for page in self.deleted.pages)
        self._ask_for_good(self.deleted_list_host if self.phone else self.editor, f'Delete all {len(pages)} pages?' if len(pages) > 1
                           else 'Delete 1 page?', 'Delete All', pages)

    def _ask_for_good(self, where, title, action, ids) -> None:
        """Ask; what is deleted is what was there when asked, so a page that came or changed meanwhile stays."""
        stamps = {i: stamp for i, stamp in self.store.deleted_stamps().items() if i in ids}
        everywhere = notes_clearing.reaches_every_device(self.store, stamps)
        DestructiveDialog.ask(where, title=title, body=self._for_good_body(len(ids), everywhere), action=action,
                              on_confirm=lambda _checked: self._delete_for_good(stamps, everywhere))

    @staticmethod
    def _for_good_body(count: int, everywhere: bool) -> str:
        if everywhere:
            # no-break spaces: the last sentence wraps whole, never its last word alone
            return (f'This deletes {"it" if count == 1 else "them"} from all your devices. '
                    'It\u00a0can\u2019t\u00a0be\u00a0undone.')
        return 'This can\u2019t be undone.'

    def _delete_for_good(self, stamps: dict[str, str], everywhere: bool) -> None:
        """What the person was told is what is done."""
        try:
            self.store.clear_deleted(stamps, by_person=everywhere)
        except (OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, f'Not deleted. {error}', kind='error')
        self._say_deleted_elsewhere()           # a notice about one of them is answered
        self._deleted_pages_left()

    def _deleted_pages_left(self) -> None:
        """Pages were cleared here: the view goes on with the others, whose rows stay as they are."""
        if self.deleted is None:
            self._refresh_sidebar_in_place()
            return
        self._follow_deleted()
        if self.deleted is None:                # nothing left: it closed
            return
        pages = self.deleted.pages
        self._deleted_rows.drop(pages, _children(self.sidebar_list), 'deleted_id')
        self._deleted_cards.drop(pages, _children(self.deleted_cards), 'deleted_id')
        if self._deleted_cards_shown is not None:
            self._deleted_cards_shown = self._cards_signature()
        self._sidebar_seen = self._sidebar_signature()

    # ── after 30 days ─────────────────────────────────────────────────────

    _clear_source = 0
    _clear_failed = False
    _deleted_counted = 0                        # how many pages were deleted when the sidebar last said so
    _deleted_date = None                        # the day the view's lines were written

    def _watch_store(self) -> None:
        super()._watch_store()
        self.store.tidies_aside = True
        self._clear_soon()
        self.connect('notify::is-active', lambda *_: self._clear_soon()
                     if self.is_active() and self._deleted_date != datetime.now().date() else None)

    def _clear_soon(self) -> None:
        """Look once the window is idle: at its start, when the deleted pages changed, after a night."""
        if getattr(self, '_closed', False) or self.store_watch == '':
            return                              # a fixture, or not watching yet
        self._stop_clearing()
        self._clear_source = GLib.idle_add(self._clear_tick, priority=GLib.PRIORITY_LOW)

    def _deletion_notice_shown(self, ids) -> None:
        super()._deletion_notice_shown(ids)
        self._clear_soon()                      # their days are others now

    def _stop_clearing(self) -> None:
        if self._clear_source:
            GLib.source_remove(self._clear_source)
            self._clear_source = 0

    def _clear_tick(self) -> bool:
        """Clear what is due, then again in an hour, or when the day ends and the lines change."""
        if self._renaming or self._rename_open():       # never under a name being typed
            self._clear_source = GLib.timeout_add_seconds(5, self._clear_tick)
            return GLib.SOURCE_REMOVE
        now = datetime.now()
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        wait = min(notes_clearing.WRITE_EVERY, int((midnight - now).total_seconds()) + 1)
        self._clear_source = GLib.timeout_add_seconds(wait, self._clear_tick)
        self._clear_deleted_due()
        return GLib.SOURCE_REMOVE

    def _clear_deleted_due(self) -> None:
        try:
            if min(notes_clearing.days_left(self.store).values(), default=2) < 2:
                self._flush_save()              # a picture just pasted from a page that may go now is in use
            cleared = notes_clearing.clear_due(self.store)
        except (OSError, sqlite3.Error) as error:       # read only, full, or another process writes: the next hour
            cleared = []
            if not self._clear_failed:
                print(f'prairie-notes: Recently Deleted was not looked through: {error}', file=sys.stderr)
            self._clear_failed = True
        if cleared:
            self._deleted_pages_left()
        self._refresh_deleted_days()

    def _refresh_deleted_days(self) -> None:
        """The day changed, or a page's count began: the lines of the view say it."""
        today, before = datetime.now().date(), self._deleted_date
        self._deleted_date = today
        if self.deleted is None:
            return
        self.deleted.days = notes_clearing.days_left(self.store)
        page = self.deleted.page(self.deleted.open_id)
        line = next((label for label in _children(self.meta) if label.get_name() == 'nt-deleted-line'), None)
        if page is not None and line is not None:
            line.set_label(self._deleted_said(page))
        self._render_phone_island()
        if before not in (None, today):         # Today is Yesterday now
            self._reload_sidebar()
            if self.phone:
                self._render_phone_list()

    def _follow_deleted(self) -> None:
        """The library changed: the view shows what is deleted now; with nothing left it closes."""
        view = self.deleted
        changed = view.refresh()
        if not view.pages:
            self._close_deleted()
        elif changed and self.phone and view.page(self._deleted_shown) is None:
            self._phone_back()
        elif changed:
            self._open_deleted(view.open_id)

    def _take_change_from_elsewhere(self) -> None:
        if self.deleted is not None:
            self._follow_deleted()
        before = self.current
        writing = before is not None and (self._has_local_edits() or self._in_page())
        self._typed_in = before.id if writing and not self.phone else None
        try:
            super()._take_change_from_elsewhere()
        finally:
            self._typed_in = None
            self._clear_soon()
        if before is None or self.current is not None and self.current.id == before.id:
            return
        if self.phone and self.phone_page == 'note':    # its page went: the list, where the notice is
            self.phone_page = 'list'
            self._show_phone_page()

    def _close_notes(self, window):
        kept_open = super()._close_notes(window)
        if not kept_open:
            self._stop_clearing()
            self._deleted_rows.stop()
            self._deleted_cards.stop()
        return kept_open

    _typed_in: str | None = None

    def _keep_typed_in_sight(self) -> bool:
        """The page being written in went on another device: instead of an empty window it stays, read only,
        with what was typed. Before the notice, which takes its place above the bar."""
        return self._typed_in is not None and self.current is None and self._show_deleted(self._typed_in)

    def _sidebar_signature(self) -> tuple:
        return (*super()._sidebar_signature(),
                self.deleted.pages if self.deleted is not None else count_deleted(self.store))

    # ── the page ──────────────────────────────────────────────────────────

    _deleted_shown: str | None = None

    def _clear_page(self) -> None:
        self.loading = True
        try:
            self.title_entry.set_text('')
            self.page.clear()
        finally:
            self.loading = False

    def _open_deleted(self, note_id: str) -> None:
        """Show a deleted page on the note's surface, with nothing that could change it."""
        try:
            note = self.store.get_note(note_id)
        except KeyError:
            return
        self.deleted.open_id = self._deleted_shown = note.id
        self.page.ink.set_markup(False)
        self.page.caret = False
        self.page.choose_picture(None)
        self.editor.set_editable(False)
        self.title_entry.set_editable(False)
        self.empty_state.set_visible(False)
        self.canvas.set_visible(True)
        self.body_scroll.set_visible(True)
        self.format_toolbar.set_visible(True)
        self.format_toolbar.set_sensitive(True)
        self.loading = True
        try:
            self.title_entry.set_text(note.display_title)
            self.page.load(note.body, note.runs)
            self._sync_editor_tag_colors()
        finally:
            self.loading = False
        self._document_selection = False
        self.body_scroll.get_vadjustment().set_value(0)
        self._render_deleted_page(note)
        self._render_tools()
        row = self._deleted_row_of(note.id)
        if row is not None:
            self.sidebar_list.select_row(row)

    def _render_deleted_page(self, note) -> None:
        self.page.check_hue = self._folder_hue(note.folder_id)
        self._light_page(note)
        chosen = self.store.get_mark('note', note.id) is not None
        self.mark.mark.set_value(self._mark_value('note', note.id))
        if self._page_mark_kind:
            self.mark.set_empty(not chosen)
        self.mark.set_visible(chosen)
        self.mark.set_can_target(False)
        self.mark.set_focusable(False)
        self.mark_slot.set_visible(chosen or not self.phone)
        self.mark_slot.set_margin_bottom(8 if chosen else 6)
        while (child := self.meta.get_first_child()) is not None:
            self.meta.remove(child)
        line = apply_type(Gtk.Label(label=self._deleted_said(note), xalign=0), 'caption')
        line.set_name('nt-deleted-line')
        self.meta.append(line)
        self.meta.set_visible(not self.phone)   # a phone says it in the title island
        self.kids.set_visible(False)
        self._shared_comments.set_visible(False)
        if self.corner is not None:
            self.document_host.remove_overlay(self.corner)
            self.corner = None
        self.draw_toggle = self.layout_switch = None
        self._render_phone_island()

    def _deleted_tools(self) -> bool:
        """The bar while the view is open: Restore, Delete Now."""
        if self.deleted is None:
            return False
        if self.deleted.open_id is None:
            self.format_toolbar.hide_bar()
        else:
            actions = [BarAction('rotate-ccw', 'Restore', self._restore_deleted, primary=True, keep_label=True,
                                 fill=self.phone and notes_clearing.CLEARING)]
            if notes_clearing.CLEARING:
                actions.append(BarAction('trash-2', 'Delete Now', self._ask_delete_now, danger=True, keep_label=True,
                                         fill=self.phone))
            self.format_toolbar.show_bar(actions, fill=self.phone and notes_clearing.CLEARING)
            for child, name in zip(self.format_toolbar.bar_row, ('nt-restore', 'nt-delete-now')):
                child.set_name(name)
        return True

    # ── the sidebar ───────────────────────────────────────────────────────

    def _append_deleted_entry(self) -> None:
        count = count_deleted(self.store)
        if count != self._deleted_counted:
            self._deleted_counted = count
            self._clear_soon()                  # the 30 days of a page deleted just now begin
        if not count:
            return
        row = SidebarRow(TITLE, lead=icons.image(ICON), trail=count)
        row.set_name('nt-deleted')
        row.opens_deleted = True
        self.sidebar_list.append(row)

    def _deleted_tree(self) -> bool:
        """The sidebar's list while the view is open."""
        self._deleted_rows.stop()
        if self.deleted is None:
            return False
        pages, shown = self.deleted.pages, self.deleted.open_id
        at = next((index for index, page in enumerate(pages) if page.id == shown), 0)
        self._deleted_rows.fill(pages, max(at + 1, self._deleted_rows.done))
        row = self._deleted_row_of(shown)
        if row is not None:
            self.sidebar_list.select_row(row)
        return True

    def _deleted_row(self, page) -> Gtk.Widget:
        row = SidebarRow(page.display_title, meta=deleted_day(page.deleted_at), subtitle=page.text[:80] or 'No text')
        row.set_name('nt-deleted-' + page.id)
        row.add_css_class('nt-deleted-row')
        row.deleted_id = page.id
        return row

    def _deleted_row_of(self, note_id):
        row = self.sidebar_list.get_first_child()
        while row is not None and getattr(row, 'deleted_id', None) != note_id:
            row = row.get_next_sibling()
        return row if note_id is not None else None

    def _deleted_row_activated(self, row) -> bool:
        if getattr(row, 'opens_deleted', False):
            self._show_deleted()
        elif getattr(row, 'deleted_id', None) is not None and self.deleted is not None:
            self._open_deleted(row.deleted_id)
        else:
            return False
        return True

    def _sidebar_searched(self) -> None:
        if self.deleted is not None and self.search.get_text():
            self._close_deleted()               # a search is of the pages, never of deleted ones
        self._reload_sidebar()

    def _deleted_key(self, keyval) -> bool:
        if self.deleted is None or keyval != Gdk.KEY_Escape:
            return False
        self._phone_back() if self.phone else self._close_deleted()
        return True

    # ── the phone ─────────────────────────────────────────────────────────

    def _deleted_phone_rows(self) -> list:
        """What the folder dropdown ends with."""
        count = count_deleted(self.store)
        if not count:
            return []
        row = PanelRow(TITLE, icon=ICON, count=count, on_activate=self._show_deleted)
        row.set_name('nt-phone-deleted')
        return [None, row]

    def _render_phone_list(self) -> None:
        if self.deleted is None:
            super()._render_phone_list()
            return
        shown = self._cards_signature()
        if shown == self._deleted_cards_shown and self.deleted_cards.get_first_child() is not None:
            return
        while (child := self.deleted_cards.get_first_child()) is not None:
            self.deleted_cards.remove(child)
        self._deleted_cards_shown = shown
        self._deleted_cards.fill(self.deleted.pages, self._deleted_cards.done)

    def _cards_signature(self) -> tuple:
        return tuple((page, deleted_day(page.deleted_at)) for page in self.deleted.pages)

    def _deleted_card(self, page) -> Gtk.Widget:
        """A page's card (NotesPhone._phone_card) with the day it was deleted."""
        card = Gtk.Button()
        card.add_css_class('nt-phone-card')
        card.set_name('nt-deleted-card-' + page.id)
        card.deleted_id = page.id
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        top = Gtk.Box()
        top.add_css_class('nt-phone-card-head')
        top.append(Gtk.Label(label=page.display_title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        box.append(top)
        day = deleted_day(page.deleted_at)
        line = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=2,
                         ellipsize=Pango.EllipsizeMode.END)
        line.set_markup(f'<span weight="600">{GLib.markup_escape_text(day)}</span>  '
                        + GLib.markup_escape_text(page.text[:200] or 'No text'))
        line.add_css_class('nt-phone-card-text')
        box.append(line)
        card.set_child(box)
        card.update_property([Gtk.AccessibleProperty.LABEL], [f'{page.display_title}, {self._deleted_said(page)}'])
        card.connect('clicked', lambda _b: self._phone_open_deleted(page.id))
        return card

    def _phone_open_deleted(self, note_id) -> None:
        self.phone_page = 'note'
        self._open_deleted(note_id)
        self._show_phone_page()

    def _phone_back(self) -> None:
        if self.deleted is None:
            super()._phone_back()
        elif self.phone_page == 'note':
            self.deleted.open_id = None
            self.phone_page = 'list'
            self._show_phone_page()
        else:
            self._close_deleted()

    def _show_phone_page(self) -> None:
        if self.phone:
            self.phone_list_host.set_visible(True)      # a stack does not turn to a hidden child
            self.phone_lists.set_visible_child_name('notes' if self.deleted is None else 'deleted')
        super()._show_phone_page()

    def _set_phone(self, phone) -> None:
        changed = phone != self.phone
        super()._set_phone(phone)
        if not changed or self.deleted is None:
            return
        if phone:
            self.deleted.open_id = None         # a phone starts at the list
            self._show_phone_page()
        else:
            self._open_deleted(self.deleted.open_id or self.deleted.pages[0].id)
            self._reload_sidebar()
        self._render_tools()

    def _render_phone_island(self) -> None:
        if self.deleted is None:
            super()._render_phone_island()
            return
        page = self.deleted.page(self.deleted.open_id)
        self.phone_island.set_grow(None)
        self.phone_island.set_status(None)
        self.phone_island.set_title(TITLE, self._deleted_said(page) if page is not None else '')
        self.phone_island.set_lead('back', TITLE if page is not None else 'All notes')
        self._phone_island_shown()

    def _phone_island_shown(self) -> None:
        if self.deleted is None:
            super()._phone_island_shown()
        elif self.phone_island.get_visible() != self.phone:
            self.phone_island.set_visible(self.phone)
