# SPDX-License-Identifier: Apache-2.0
"""Notes composition: a navigation tree and an editable document island.

Existing save, sync, rename and drag handlers live in notes.py. Shared visual
parts come from LumaUI; the app keeps its document and hierarchy semantics.
"""
from __future__ import annotations

import os
import json
import re
import uuid
import random
import sqlite3
import time
from dataclasses import replace
from threading import Thread
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango
from luma_appkit import (
    ActionCenter, AddRow, AvatarStack, BarAction, BarMenu, Command, CommandGroup, CommandRegistry, ContentLitHeader,
    Collaborator, CornerPill, CountBadge, DetailsItem, EmptyState, FileCard, HeroTitleField, Island, Person,
    InlineRenameField, Mark, MarkButton, MarkValue, Menu, NoteCard, RowLead, SidebarRow, NavigationSidebar, PersonAvatar, SaveStatus, ScrollView,
    SEPARATOR, SPACER, SelectionBubble, ShareSheet, ShareSubject, ShareResult, SidebarFoot, Toast, ToastHost, apply_type, icons,
    lumaui_tokens, type_font, type_metrics,
)
from luma_appkit.action_bubble import FloatingMenu, SearchMenu, MenuItem
from luma_appkit.context_menu import EDGE_MARGIN, ContextItem, ContextMenu, on_context_press
from .notes import NotesWindow, NoteRow, FolderRow, UNTITLED, _double_click_ms, _last_saved_label
from luma_appkit.rows_navigation import append_section
from .notes_backend import Note, Folder
from .notes_richtext import RichTextPage, INLINE_STYLES
from .scroll_fill import ScrollFill
from .notes_phone import NotesPhone
from .notes_deleted_view import NotesDeleted


# v71 phone: the note's title starts 20 under the title island (top 52, 48 tall).
PHONE_TITLE_TOP = 74
# The caret comes back this long after the note stops scrolling (_caret_holds_still).
CARET_BACK_MS = 250
# A note scrolled this recently is still scrolling: its autosave waits (NotesWindow._autosave).
SCROLL_QUIET_MS = 150


class _ToastBridge:
    """Keep existing event handlers while the kit owns every toast pixel."""
    def __init__(self, region, home=None):
        self.region = region
        self.home = home or (lambda: region)    # Where a toast that stays is seen: a phone starts on its list.

    def add_toast(self, toast):
        undo = (lambda: toast.emit("button-clicked")) if toast.get_button_label() else None
        Toast.show(self.region, toast.get_title(), kind="deleted" if undo else "warning", undo=undo)

    def keep(self, title, word, answer):
        return _KeptToast(self, title, word, answer)


class _KeptToast:
    """A toast that stays until the person answers it: answer(True) from its button, answer(False) from its ✕.
    A region shows one toast at a time; after another one took its place, this one comes back."""
    def __init__(self, bridge, title, word, answer):
        self.bridge, self.title, self.word, self.answer = bridge, title, word, answer
        self.toast, self.done, self._later = None, False, 0
        self._show()

    def _show(self):
        self._later = 0
        region = self.bridge.home()
        if self.done or self.toast is not None and self.toast.get_parent() is region:
            return GLib.SOURCE_REMOVE
        hidden = next((part for part in (region.get_root(), region) if not part.get_mapped()), None)
        if hidden is not None:      # The bar the toast sits above has no place yet.
            def mapped(part):
                part.disconnect(waiting)
                self._look_again()
            waiting = hidden.connect("map", mapped)
            return GLib.SOURCE_REMOVE
        child = region.get_first_child()
        while child is not None:
            if isinstance(child, Toast):
                self._look_again()      # One the person is reading.
                return GLib.SOURCE_REMOVE
            child = child.get_next_sibling()
        if self.toast is not None:
            self.toast.dismiss()
        self.toast = Toast.show(region, self.title, kind="deleted", action=(self.word, lambda: self._answered(True)))
        self.toast.hold()
        text = self.toast.get_first_child().get_next_sibling()
        text.set_ellipsize(Pango.EllipsizeMode.NONE)    # It must be readable on a phone too.
        text.set_wrap(True)
        text.add_css_class("nt-notice-text")
        close = Gtk.Button(child=icons.image("x"), valign=Gtk.Align.CENTER, tooltip_text="Dismiss")
        close.update_property([Gtk.AccessibleProperty.LABEL], ["Dismiss"])
        close.add_css_class("lumaui-toast-undo")
        close.connect("clicked", lambda *_: self._answered(False))
        self.toast.append(close)
        self.toast.connect("notify::parent", self._look_again)
        self.toast.connect("unmap", self._look_again)
        return GLib.SOURCE_REMOVE

    def _look_again(self, *_):
        if not self.done and not self._later:
            self._later = GLib.timeout_add(1000, self._show)

    def _answered(self, yes):
        self.dismiss()
        self.answer(yes)

    def dismiss(self):
        self.done = True
        if self._later:
            GLib.source_remove(self._later)
            self._later = 0
        if self.toast is not None:
            self.toast.dismiss()


class _SaveStatusBridge:
    """The existing save controller reports through Notes' visible kit parts."""
    def __init__(self, window):
        self.window, self.error, self.held = window, None, ''

    def pending(self):
        if self.window.fixture and self.window.current:
            raw = self.window.store.raw_notes.get(self.window.current.id)
            if raw is not None:
                raw['at'] = 'Just now'
        if hasattr(self.window, 'edited_label'):
            self.window.edited_label.set_label('Edited just now')

    def saved(self, *_args):
        self.error = None
        if self.window.fixture:
            return
        from .connect_library import ask_held
        ask_held('notes', self._held)

    def _held(self, held):
        """Saved here but not synced: said once, when a page opens or is saved. May come later than the save."""
        from .connect_library import passing
        if getattr(self.window, '_closed', False):
            return
        if held and held != self.held and not passing('notes', held):
            Toast.show(self.window.document_host, held, kind='error')
        self.held = held
        if held and getattr(self.window, 'live', None) is not None:
            # A page open in live editing when another account signed in: it goes on as a saved page only.
            GLib.idle_add(lambda: self.window.live.close_page() and GLib.SOURCE_REMOVE)

    def failed(self, message):
        if message != self.error:
            Toast.show(self.window.document_host, 'Could not save: ' + message, kind='error')
            self.error = message


class _NotesGrain(Gtk.Widget):
    """A fine, stable dither over the page light so its long fade stays smooth.

    One texture pixel per device pixel (nearest, never scaled up), about one colour step strong, and it fades
    out with the light, so it never shows as grain or ends at an edge.
    """

    __gtype_name__ = "LumaNotesGrain"

    _grain = None
    ALPHA = 3            # of 255: a white grain pixel lifts a dark page by about one 8-bit step

    def __init__(self):
        super().__init__(can_target=False, hexpand=True, valign=Gtk.Align.START,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)

    def do_measure(self, orientation, _for_size):
        return (380, 380, -1, -1) if orientation == Gtk.Orientation.VERTICAL else (0, 0, -1, -1)

    @classmethod
    def _grain_texture(cls):
        if cls._grain is None:
            rng = random.Random(0x6E6F7465)
            pixels = bytearray()
            for _ in range(64 * 64):
                light = rng.getrandbits(1)
                pixels.extend((255 if light else 0, 255 if light else 0,
                               255 if light else 0, cls.ALPHA))
            cls._grain = Gdk.MemoryTexture.new(64, 64, Gdk.MemoryFormat.R8G8B8A8,
                                               GLib.Bytes.new(bytes(pixels)), 64 * 4)
        return cls._grain

    def _device_scale(self):
        native = self.get_native()
        surface = native.get_surface() if native is not None else None
        if surface is not None and hasattr(surface, "get_scale"):
            return max(1.0, surface.get_scale())
        return float(max(1, self.get_scale_factor()))

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        if width <= 0 or height <= 0:
            return
        bounds = Graphene.Rect().init(0, 0, width, height)
        round_corner = Graphene.Size().init(12, 12)
        square_corner = Graphene.Size().init(0, 0)
        # GskRoundedRect is a plain struct: init() on a temporary hands back freed memory (a garbage clip).
        clip = Gsk.RoundedRect()
        clip.init(bounds, round_corner, round_corner, square_corner, square_corner)
        snapshot.push_rounded_clip(clip)
        side = 64 / self._device_scale()
        tile = Graphene.Rect().init(0, 0, side, side)
        fade = hasattr(snapshot, "push_mask")
        if fade:
            # Mask first (GtkSnapshot records the mask, then the source): full at the top, gone at the bottom,
            # as the light's wash fades.
            snapshot.push_mask(Gsk.MaskMode.ALPHA)
            stops = []
            for offset, alpha in ((0.0, 1.0), (0.45, 0.6), (1.0, 0.0)):
                colour = Gdk.RGBA()
                colour.parse(f"rgba(0,0,0,{alpha})")   # a bare Gdk.RGBA() with .alpha set came out clear
                stop = Gsk.ColorStop()
                stop.offset, stop.color = offset, colour
                stops.append(stop)
            snapshot.append_linear_gradient(bounds, Graphene.Point().init(0, 0),
                                            Graphene.Point().init(0, height), stops)
            snapshot.pop()
        snapshot.push_repeat(bounds, tile)
        if hasattr(snapshot, "append_scaled_texture"):
            snapshot.append_scaled_texture(self._grain_texture(), Gsk.ScalingFilter.NEAREST, tile)
        else:
            snapshot.append_texture(self._grain_texture(), tile)
        snapshot.pop()
        if fade:
            snapshot.pop()
        snapshot.pop()


def _clear(box):
    while child := box.get_first_child():
        box.remove(child)


# The store retains numeric hues used by v70. The kit currently names its palette.
_HUES = {'blue': 220, 'teal': 175, 'green': 150, 'yellow': 60,
         'orange': 45, 'red': 20, 'pink': 330, 'purple': 285, 'violet': 260, 'grey': 0}


class _TreeRow(SidebarRow):
    """Kit pixels with the existing Notes rename, context and model handlers."""
    def __init__(self, item, window, *, draggable=True, **parts):
        self.window = window
        self.is_folder = isinstance(item, Folder)
        if self.is_folder:
            self.folder = item
        else:
            self.note = item
        super().__init__(item.name if self.is_folder else (item.title.strip() or "New note"),
                         drag=(('folder:' if self.is_folder else 'note:') + item.id) if draggable else None,
                         on_drop=(lambda value, where: window._tree_drop(self, value, where)) if draggable else None,
                         can_contain=True,
                         can_drop=lambda value, where: window._tree_can_drop(self, value, where), **parts)
        if self.depth == 0 and parts.get('expanded') is None and hasattr(self, 'twisty'):
            self.twisty.set_visible(False)
        # A nonvisual stack preserves inline editing without replacing the kit row.
        label_parent = self.title_label.get_parent()
        label_parent.remove(self.title_label)
        self.title_stack = Gtk.Stack(hexpand=True)
        self.title_stack.add_named(self.title_label, 'label')
        label_parent.prepend(self.title_stack)
        self.label_stack = self.title_stack
        self.title = self.title_label
        self.label = self.title_label
        # Right-click, the pen's barrel button, a long-press or the Menu key: the row's menu at the press.
        on_context_press(self, lambda gesture, x, y: self._context(gesture, 1, x, y))
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        click.connect('pressed', lambda _g, count, _x, _y: self.begin_rename() if count == 2 else None)
        self.add_controller(click)

    def update(self, note):
        self.note = note
        self.set_title(note.title.strip() or "New note")

    def begin_rename(self):
        if self.is_folder:
            self.window.cancel_folder_toggle()
            FolderRow.begin_rename(self)
        else:
            if self.window._can_edit_note_content(self.note.id):
                NoteRow.begin_rename(self)

    def is_renaming(self):
        return self.title_stack.get_visible_child_name() == 'rename'

    def _context(self, gesture, _count, x, y):
        if gesture is not None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        commands = (self.window.folder_commands(self.folder) if self.is_folder
                    else self.window.note_commands(self.note))
        self.window.show_menu(commands, self, x, y)
        return True


class NotesLumaWindow(NotesDeleted, NotesPhone, NotesWindow):
    def _application_commands(self):
        groups = []
        for group in super()._application_commands().groups:
            commands = []
            for command in group.commands:
                if command.id == 'notes.new':
                    command = replace(command, label='New note')
                elif command.id == 'folders.new':
                    command = replace(command, execute=self._new_folder_form, icon='folder-plus')
                commands.append(command)
            groups.append(replace(group, commands=tuple(commands)))
        groups.append(CommandGroup(None, (
            Command('notes.sidebar', 'Show or hide sidebar', lambda: self.sidebar_toggle.toggle(), 'panel-left'),
        )))
        return CommandRegistry(groups)

    def __init__(self, application):
        self.independent_account = bool(getattr(application,'notes_independent_account',False))
        self.open_nodes = set()
        self.fixture_sharing = {}
        self._page_mark_subject_id = None
        self._document_selection = False
        self._ui_loading = True
        # In a sandbox the Connect account that shared notes are kept under is
        # the host's, asked off the main thread (_collaboration_client).
        self._sandboxed = bool(os.environ.get('FLATPAK_ID'))
        self._connect_client = None
        self._connect_client_at = None
        self._connect_fetching = False
        self._connect_generation = 0
        self._connect_listed = None
        self._connect_listener = None
        super().__init__(application)
        self._ui_loading = False
        if not self.fixture and not self.independent_account and self._sandboxed:
            from . import collaboration_transport
            self._connect_listener = lambda: GLib.idle_add(self._connect_account_changed)
            collaboration_transport.add_invalidation_listener(self._connect_listener)
        if not self.fixture and not self.independent_account:
            try:
                path = self._collaboration_path()
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._collaboration_monitor = Gio.File.new_for_path(str(path.parent)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                self._collaboration_monitor.set_rate_limit(100)
                def changed(_monitor, file, _other, _event):
                    if (file.get_basename() in (path.name, path.name + '-wal') and _event in (Gio.FileMonitorEvent.CHANGED, Gio.FileMonitorEvent.CHANGES_DONE_HINT) and not getattr(self, '_closed', False)):
                        self._reload_sidebar()
                        self._apply_collaboration_role()
                self._collaboration_monitor.connect('changed', changed)
            except (OSError, GLib.Error):
                pass
        if self.fixture:
            self.connect("map", lambda *_: GLib.idle_add(self._fixture_focus))

    def _close_notes(self, window):
        monitor = getattr(self, '_collaboration_monitor', None)
        if monitor is not None:
            monitor.cancel()
            self._collaboration_monitor = None
        if self._connect_listener is not None:
            from . import collaboration_transport
            collaboration_transport.remove_invalidation_listener(self._connect_listener)
            self._connect_listener = None
        return super()._close_notes(window)

    # The Connect account is display context for the local collaboration
    # state (which notes are shared, their role and comments); every
    # operation still goes through Connect's own checks.
    CONNECT_ACCOUNT_SECONDS = 30.0

    @staticmethod
    def _collaboration_path():
        from .connect_sync import connect_data_directory
        return connect_data_directory() / 'collaboration.sqlite3'

    def _collaboration_client(self):
        """The client the local collaboration state is keyed on, or None.

        Outside a sandbox it is read from this device's Connect registration.
        In a sandbox only the host's Connect service knows it: it is asked off
        the main thread, None until it answers or after a sign-in change, and
        asked again in the background once it is CONNECT_ACCOUNT_SECONDS old.
        """
        if not self._sandboxed:
            from .collaboration import CollaborationClient
            return CollaborationClient()
        at = self._connect_client_at
        if at is None or time.monotonic() - at > self.CONNECT_ACCOUNT_SECONDS:
            self._fetch_connect_account()
        return self._connect_client

    def _fetch_connect_account(self):
        if self._connect_fetching or getattr(self, '_closed', False):
            return
        self._connect_fetching = True
        generation = self._connect_generation

        def fetch():
            try:
                from .collaboration import CollaborationClient
                client = CollaborationClient()
            except Exception:
                client = None  # signed out, or Connect unavailable: shared notes stay read-only
            GLib.idle_add(self._connect_account_loaded, generation, client)
        Thread(target=fetch, daemon=True, name='notes-connect-account').start()

    @staticmethod
    def _connect_key(client):
        return None if client is None else (client.address, client.identity.device_id)

    def _connect_account_loaded(self, generation, client):
        self._connect_fetching = False
        if getattr(self, '_closed', False):
            return GLib.SOURCE_REMOVE
        if generation != self._connect_generation:
            self._fetch_connect_account()  # signed in or out meanwhile
            return GLib.SOURCE_REMOVE
        key, before = self._connect_key(client), self._connect_key(self._connect_client)
        self._connect_client, self._connect_client_at = client, time.monotonic()
        if key != self._connect_listed:  # the shared pages and invitations the list shows
            self._connect_listed = key
            self._reload_sidebar()
        if key != before:
            self._apply_collaboration_role()
        return GLib.SOURCE_REMOVE

    def _connect_account_changed(self):
        """Connect's state or owner changed: forget the account until it answers again."""
        if getattr(self, '_closed', False) or self._connect_client_at is None and not self._connect_fetching:
            return GLib.SOURCE_REMOVE
        self._connect_generation += 1
        self._connect_client, self._connect_client_at = None, None
        self._apply_collaboration_role()  # a shared note is read-only until then
        self._fetch_connect_account()
        return GLib.SOURCE_REMOVE

    def _fixture_focus(self):
        if os.environ.get('LUMA_NOTES_QUERY'):
            self.toggle_search()
        elif os.environ.get('LUMA_NOTES_SELECTION'):
            start, end = (int(value) for value in os.environ['LUMA_NOTES_SELECTION'].split(':'))
            self.editor.grab_focus()
            self.buffer.select_range(self.buffer.get_iter_at_offset(start), self.buffer.get_iter_at_offset(end))
            self._document_selection = True
            self._refresh_format_buttons()
        else:
            self.set_focus(None)
            self._document_selection = False
            self._refresh_format_buttons()
        if self.phone:
            self._phone_fixture_state()
        if folder_id := os.environ.get('LUMA_NOTES_CONTEXT_FOLDER'):
            folder = self.store.get_folder(folder_id)
            self._menu(self.folder_commands(folder), self.folder_rows[folder_id])
        return False

    def _build_layout(self, sidebar, editor):
        # WindowIdentity already owns the application menu.
        self.set_show_menubar(False)
        # The lists: the folder tree on a computer, the cards on a phone (NotesPhone). ListFirst puts
        # them beside the note on a computer and pushes the note over them on a phone (v71).
        from luma_appkit import ListFirst
        self.lists = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.lists.append(self.sidebar)
        self.document_host.set_hexpand(True)
        self.layout = ListFirst(self.lists, self.document_host, push_on_activate=False)
        self.set_body(self.layout)
        self.toast_overlay = _ToastBridge(self.document_host, lambda: (
            self.phone_list_host if getattr(self, 'phone', False) else self.document_host))
        self.sidebar.set_size_request(284, -1)
        self.sidebar.set_margin_end(0)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 899px"))
        narrow.add_setter(self.sidebar, "width-request", 240)
        narrow.add_setter(self.canvas, "margin-start", 24)
        narrow.add_setter(self.canvas, "margin-end", 24)
        self.add_breakpoint(narrow)
        # F9 shows and hides the sidebar; v71 draws no toggle in a desktop title row (Filer, Notes).
        from luma_appkit import SidebarToggle
        self._sidebar_shown = True
        self.sidebar_toggle = SidebarToggle(self.sidebar, closed=self._sidebar_closed)
        self.sidebar_toggle.set_name('nt-sidebar-toggle')
        self.sidebar_toggle.set_control_visible(False)
        self.set_leading(self.sidebar_toggle)
        from luma_appkit.content_type import type_class
        page_title = GObject.Value(GObject.TYPE_STRV,
                                   [c for c in self.title_entry.get_css_classes() if c != type_class('document-title')]
                                   + [type_class('document-title-compact')])
        # v71 compact (720 and under): the sidebar folds away (NotesPhone._fold_compact); F9 brings it back.
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720px"))
        compact.add_setter(self.sidebar, "width-request", 240)
        for side in ("start", "end"):
            compact.add_setter(self.canvas, "margin-" + side, 18)
        compact.add_setter(self.canvas, "margin-top", 32)
        compact.add_setter(self.canvas, "margin-bottom", 130)
        compact.add_setter(self.title_entry, 'css-classes', page_title)
        self.add_breakpoint(compact)
        # v71 phone (under 560): the 16 gutter, the title 20 under the title island, and the
        # bottom room is the bar's safe area (LumaUI), not a guessed padding.
        # (The phone shape hides the sidebar itself: the toggle's active state at phone width is
        # its drawer, which v71 Notes does not have.)
        phone = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 559px"))
        for side in ("start", "end"):
            phone.add_setter(self.canvas, "margin-" + side, 16)
        phone.add_setter(self.canvas, "margin-top", PHONE_TITLE_TOP)
        phone.add_setter(self.canvas, "margin-bottom", 0)
        phone.add_setter(self.title_entry, 'css-classes', page_title)
        self.add_breakpoint(phone)
        self._install_phone()

    def _sidebar_closed(self, shown):
        self._sidebar_shown = shown
        self._sidebar_room()

    def _build_sidebar(self):
        self.sidebar = NavigationSidebar(variant="tree")
        self.sidebar.set_name("nt-sidebar")
        self.sidebar_list = self.sidebar.list
        self.sidebar_list.connect("row-activated", self._row_activated)
        on_context_press(self.sidebar_list, lambda gesture, x, y: self._sidebar_context(gesture, 1, x, y))
        root_drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        root_drop.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        root_drop.connect('drop', self._blank_root_drop)
        self.sidebar_list.add_controller(root_drop)
        self.sidebar_scroll = self.sidebar_list.get_ancestor(Gtk.ScrolledWindow)
        self._tree_fill = ScrollFill(self.sidebar_scroll)
        self.foot = SidebarFoot(search="Search notes", on_search=lambda _text: self._sidebar_searched(),
                                add=("New note", "square-pen", self.create_note))
        self.foot.set_name("nt-foot")
        self.search = self.foot.entry
        self.search.connect('notify::has-focus', self._format_focus)
        search_keys = Gtk.EventControllerKey()
        search_keys.connect('key-pressed', self._search_key)
        self.search.add_controller(search_keys)
        self.search.set_name("nt-search")
        self.foot.add_button.set_name("nt-new")
        self.sidebar.append_footer(self.foot)
        self._build_deleted_heading()
        if self.fixture:
            self.open_nodes = set(self.store.document["open"])
            selected = self.store.get_note(os.environ.get('LUMA_NOTES_SELECTED', self.store.selected))
            folder_id = selected.folder_id
            while folder_id:
                self.store.set_folder_expanded(folder_id, True)
                folder_id = self.store.folder_parents().get(folder_id)
            parent_id = self.store.parent_of(selected.id)
            while parent_id:
                self.open_nodes.add('n' + parent_id)
                parent_id = self.store.parent_of(parent_id)
        if self.fixture and os.environ.get('LUMA_NOTES_QUERY'):
            self.search.set_text(os.environ['LUMA_NOTES_QUERY'])
        return self.sidebar

    def _build_editor(self):
        island = Island()
        island.set_name("nt-island")
        self.document_host = ToastHost(island)
        self.light = ContentLitHeader(tone="create")
        self.light.set_name("nt-light")
        self.document_layers = Gtk.Overlay(hexpand=True, vexpand=True)
        island.append(self.document_layers)
        # An overlay's layers are drawn in the order they are added: the page's light and grain first, so the text,
        # the pictures and the ink over them keep their own colours. Only the document says how big it must be.
        self.document_layers.set_child(Gtk.Box())
        self.grain = _NotesGrain()
        document = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for layer in (self.light, self.grain, document):
            self.document_layers.add_overlay(layer)
            self.document_layers.set_measure_overlay(layer, layer is document)
        self.canvas = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True,
                              margin_top=32, margin_bottom=140, margin_start=40, margin_end=40)
        self.canvas.set_name("nt-page")
        self.canvas.add_css_class("lumaui-document-surface")
        # A 700 px pad includes its 40 px margins; text is at most 620 px.
        clamp = Adw.Clamp(maximum_size=700, tightening_threshold=700)
        clamp.set_child(self.canvas)
        self.page_clamp = clamp
        self.meta = Gtk.Box(spacing=10, margin_bottom=14)
        self.meta.set_name("nt-meta")
        self.meta.set_size_request(-1, 26)
        self.canvas.append(self.meta)
        from inspect import signature
        self._page_mark_kind = 'kind' in signature(MarkButton.__init__).parameters
        self.mark = MarkButton(on_change=lambda value: self._save_mark("note", self._page_mark_subject_id, value),
                               label="Add icon", **({'kind': 'page'} if self._page_mark_kind else {}))
        self.mark.connect('clicked', self._page_mark_picker_opened)
        self.mark.set_halign(Gtk.Align.START)
        self.mark.set_name("nt-mark")
        self.mark.add_css_class("nt-mark")
        self.mark_slot = Gtk.Box(height_request=28, margin_bottom=6)
        self.mark_slot.append(self.mark)
        # The icon and title travel together: above the text in Scroll, on the first page or the canvas
        # in Pages and Canvas (NoteInk moves `note_head` between `head_slot` and its sheet).
        self.head_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.note_head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.note_head.set_name("nt-head")
        self.head_slot.append(self.note_head)
        self.canvas.append(self.head_slot)
        self.note_head.append(self.mark_slot)
        # The title is the document's first editable block. HeroTitleField's
        # editable mode is the framed Contacts rename field, not this surface.
        self.title_entry = Gtk.Entry(placeholder_text="Title")
        self.title_entry.add_css_class("nt-document-title")
        apply_type(self.title_entry, "document-title")
        self.title_entry.set_halign(Gtk.Align.FILL)
        self.title_entry.set_hexpand(True)
        self.title_entry.set_alignment(0)
        self.title_entry.set_width_chars(1)
        self.title_entry.set_name("nt-title")
        self.title_entry.set_margin_bottom(14)
        self.title_entry.connect("changed", self._content_changed)
        self.title_entry.connect("activate", lambda *_: self.focus_body_start())
        self.title_entry.connect('notify::has-focus', self._format_focus)
        title_keys = Gtk.EventControllerKey()
        title_keys.connect('key-pressed', self._title_key)
        self.title_entry.add_controller(title_keys)
        self.note_head.append(self.title_entry)
        self.page = RichTextPage(on_changed=self._content_changed, on_caret=self._refresh_format_buttons,
                                 picture_commands=self._show_picture_bar,
                                 on_problem=lambda text: Toast.show(self.document_host, text, kind="error"))
        self.page.file_widget_factory = self._file_widget
        if self.fixture:
            self.page.picture_paths = self.store.picture_paths
        else:
            self.page.watch_sync_status()
        self.buffer, self.editor = self.page.buffer, self.page.view
        self.editor.connect('notify::has-focus', self._format_focus)
        self.editor.connect_after('move-cursor', lambda *_: self._queue_caret_view())
        self.buffer.connect('end-user-action', lambda *_: self._queue_caret_view())
        self.editor.set_name("nt-doc")
        apply_type(self.editor, "body")
        self.editor.set_vexpand(False)
        self.editor.set_bottom_margin(0)
        self.editor.set_hexpand(True)
        self.page.on_picture_menu = self._picture_menu
        self.page.on_chosen = lambda: self._render_tools() if hasattr(self, "tool_items") else None
        self._apply_document_roles()
        slash_keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        slash_keys.connect("key-pressed", self._slash_key)
        self.editor.add_controller(slash_keys)
        self.slash_menu = None
        self.selection_style_picker = BarMenu("Text", self._style_menu, name="Paragraph style")
        self.selection_bubble = SelectionBubble(self.editor, [self.selection_style_picker, SEPARATOR] + [
            BarAction(icon, tooltip=label, on_activate=lambda s=style: self._tool(s))
            for style, icon, label in (("bold", "bold", "Bold"), ("italic", "italic", "Italic"),
                                       ("highlight", "highlighter", "Highlight"), ("link", "link", "Link"))
        ] + [SEPARATOR, BarAction("ellipsis", tooltip="More formatting", on_activate=self._more_formatting)])
        self.selection_bubble.set_name("nt-selection")
        self.selection_bubble.get_last_child().set_name('nt-selection-more')
        for button in _children(self.selection_bubble):
            if isinstance(button, Gtk.Button) and button.get_tooltip_text() in ('Bold', 'Italic', 'Highlight', 'Link'):
                button.set_name('nt-selection-' + button.get_tooltip_text().lower())
        self.picture_bar = None
        self._build_ink()
        self.page.ink.set_head(self.note_head, self.head_slot)
        self.canvas.append(self.page.ink.widget)
        self.kids = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=28)
        self.kids.set_name("nt-kids")
        self.canvas.append(self.kids)
        self._shared_comments = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self._shared_comments.set_name('nt-collaboration-comments')
        self.canvas.append(self._shared_comments)
        self._shared_comment_drafts = {}
        self.body_scroll = ScrollView(clamp, vexpand=True)
        self.body_scroll.set_name("nt-scroll")
        # The note keeps what shows itself (zoom, the Canvas room, a chosen picture in sight). The viewport's
        # own scroll to a newly focused child glided the note to the text view's top left whenever the text
        # took focus (a picture dropped in empty space, a block started by a tap): never wanted here.
        viewport = self.body_scroll.get_child()
        if isinstance(viewport, Gtk.Viewport):
            viewport.set_scroll_to_focus(False)
        self.page.ink.watch_pen(self.body_scroll)
        self.page.ink.own_touch(self.body_scroll)
        self._caret_held = self._scrolled_at = 0
        for adjustment in (self.body_scroll.get_hadjustment(), self.body_scroll.get_vadjustment()):
            adjustment.connect("value-changed", self._caret_holds_still)
        self._page_shown = 0.0
        self.body_scroll.get_vadjustment().connect("notify::page-size", self._room_changed)
        document.append(self.body_scroll)
        self.empty_state = EmptyState("No notes yet", "", "lumaui-file-text-symbolic",
                                      primary=("New note", self.create_note))
        self.empty_state.set_visible(False)
        document.append(self.empty_state)
        self.corner = None
        self.format_toolbar = ActionCenter().attach(self.document_host)
        self.format_toolbar.set_name("nt-bar")
        self.format_toolbar.connect("panel-changed", self._queue_picture_view)
        self.format_buttons = {}
        self.save_status = _SaveStatusBridge(self)
        self.markup = self._build_markup_tools()
        self._show_tools()
        GLib.idle_add(self._sync_editor_tag_colors)
        return self.document_host

    def _caret_holds_still(self, _adjustment) -> None:
        """While the note scrolls with the caret out of sight, the caret is put away; it comes back when the
        scroll stops. Each step of a caret's blink redraws the text view (wherever the caret is), and with it
        the whole note (its frame snapshots its children again): a scroll with a caret in the text drew the
        note again on every other frame instead of moving the drawing it has. A caret in sight (the note
        following the typing) stays. (Holding the blink with reset_cursor_blink is worse in GTK 4.22: its
        delayed blink start underflows, gtktextview.c:6480, and redraws the view on every frame.)"""
        self._scrolled_at = GLib.get_monotonic_time()
        view = self.page.view
        if self._caret_held:
            GLib.source_remove(self._caret_held)
            self._caret_held = 0
            if self._caret_in_sight():
                self._caret_back()
                return
        elif not (view.has_focus() and view.get_cursor_visible()) or self._caret_in_sight():
            return
        else:
            view.set_cursor_visible(False)
        self._caret_held = GLib.timeout_add(CARET_BACK_MS, self._caret_back)

    def _caret_in_sight(self) -> bool:
        view, scroller = self.page.view, self.body_scroll
        buffer = view.get_buffer()
        rect = view.get_iter_location(buffer.get_iter_at_mark(buffer.get_insert()))
        x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
        ok, at = view.compute_point(scroller, Graphene.Point().init(x, y))
        return bool(ok) and -rect.height < at.y < scroller.get_height() and -8 < at.x < scroller.get_width()

    # ── the note follows the typing ──
    CARET_CLEARANCE = 16            # pixels between the caret and the bar or the window's sides

    def _room_changed(self, adjustment, _pspec):
        """The on-screen keyboard came up (or the window shrank): a caret that was in sight stays in sight."""
        before, self._page_shown = self._page_shown, adjustment.get_page_size()
        if self._page_shown < before and self.editor.has_focus():
            at = self._caret_at()
            if at is not None and at[1] < before:
                self._queue_caret_view()

    def _caret_at(self):
        """The caret over the note's scroller: (x, top, bottom) in its pixels."""
        view, buffer = self.page.view, self.buffer
        rect = view.get_iter_location(buffer.get_iter_at_mark(buffer.get_insert()))
        x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
        ok, top = view.compute_point(self.body_scroll, Graphene.Point().init(x, y))
        ok2, low = view.compute_point(self.body_scroll, Graphene.Point().init(x, y + rect.height))
        return (top.x, top.y, low.y) if ok and ok2 else None

    def _queue_caret_view(self):
        """After typing or a move of the caret by key: once the note is laid out (two frames on), _caret_view."""
        scroller = getattr(self, 'body_scroll', None)
        if scroller is None or not scroller.get_mapped() or not self.editor.has_focus():
            return
        waiting, self._caret_wait = getattr(self, '_caret_wait', None), 0
        if waiting is not None:
            return

        def tick(_widget, _clock):
            self._caret_wait += 1
            if self._caret_wait < 2:
                return GLib.SOURCE_CONTINUE
            self._caret_wait = None
            self._caret_view()
            return GLib.SOURCE_REMOVE
        scroller.add_tick_callback(tick)

    def _caret_view(self):
        """Scroll the least way that shows the caret's line between the pane's top and the bar. The view in
        the scroller never scrolls itself (it is as tall as its text), so GTK leaves this to the window. Only
        typing and the keys ask for it: not a zoom, a pan, another device's edit or a tap."""
        ink, scroller = self.page.ink, self.body_scroll
        touch = ink.touch
        if (not self.editor.has_focus() or ink.frame.pinch_from is not None or ink.frame.focus is not None
                or (touch is not None and touch.fingers)):
            return
        at = self._caret_at()
        if at is None:
            return
        x, top, low = at
        gap, width, height = self.CARET_CLEARANCE, scroller.get_width(), scroller.get_height()
        bar = self.format_toolbar
        if bar.get_visible():
            ok, box = bar.bar.compute_bounds(scroller)
            if ok and box.get_height() > 0:
                height = min(height, box.get_y())
        dy = max(0.0, low - (height - gap))
        dy = dy or min(0.0, top - gap)
        dx = max(0.0, x - (width - gap)) or min(0.0, x - gap)
        for adjustment, d in ((scroller.get_hadjustment(), dx), (scroller.get_vadjustment(), dy)):
            if abs(d) > 0.5:
                adjustment.set_value(round(adjustment.get_value() + d))

    def _scrolling(self) -> bool:
        return GLib.get_monotonic_time() - getattr(self, "_scrolled_at", 0) < SCROLL_QUIET_MS * 1000

    def _caret_back(self) -> bool:
        self._caret_held = 0
        page = self.page
        # A chosen picture keeps it away, and a deleted page has none.
        page.view.set_cursor_visible(getattr(page, "chosen", None) is None and page.caret)
        return GLib.SOURCE_REMOVE

    # ── handwriting (notes_ink) ──
    INK_TOOLS = ('pen', 'pencil', 'highlighter', 'eraser', 'lasso', 'shapes')
    INK_BLACK = '#111111'  # the "Ink" swatch: black on light paper, white on dark

    def _ink_directory(self):
        from pathlib import Path
        if self.fixture:
            return Path(os.environ.get('LUMA_NOTES_INK_DIR') or Path(GLib.get_user_cache_dir()) / 'luma-notes-fixture-ink')
        from .notes_attachments import attachments_directory
        return attachments_directory()

    def _build_ink(self):
        from .notes_ink import NoteInk
        self.page.ink = NoteInk(self.page, self._ink_directory, on_tools=self._ink_tools_shown,
                                on_changed=self._content_changed)
        self.page.ink.over.connect('selection-changed', lambda *_: self._render_tools())
        self.page.ink.fold_details = self._fold_pen_details
        from .notes_picture_edit import install_keys
        self.picture_keys = install_keys(self, self.page, self._picture_undo)
        style = Adw.StyleManager.get_default()
        style.connect('notify::dark', lambda manager, _p: (self.page.ink.set_dark(manager.get_dark()),
                                                           self._sync_pen_ink()))
        self.page.ink.set_dark(style.get_dark())
        self.page.ink.set_style(ink='ink', width=3)
        self.page.ink.on_tone = self._paper_tone
        self.page.ink.on_layout = self._ink_layout_shown
        self.page.ink.block_layout = getattr(self, 'document_layout', None)
        self.page.ink.on_zoom = self._ink_zoomed
        self.ink_zoom = None

    LAYOUT_MODES = (('scroll', 'Scroll', 'scroll-text'), ('pages', 'Pages', 'file-stack'),
                    ('canvas', 'Canvas', 'infinity'))

    PAPERS = (('plain', 'Plain'), ('lines', 'Lined'), ('grid', 'Grid'), ('dots', 'Dots'))
    PAPER_COLOURS = (('', 'Automatic'), ('white', 'White'), ('cream', 'Cream'), ('grey', 'Grey'), ('dark', 'Dark'))
    PAGE_SIZES = (('a4', 'A4'), ('letter', 'Letter'))

    def _set_ink_layout(self, layout):
        if self.current is None or self.page.ink.layout == layout:
            return
        leaving_canvas = self.page.ink.layout == 'canvas'
        self.page.ink.set_layout(layout)
        self._render_tools()
        if leaving_canvas and self.page.ink.layer.items:
            label = dict((key, name) for key, name, _icon in self.LAYOUT_MODES)[layout]
            Toast.show(self.document_host, 'Shown as ' + label, kind='done', undo=self.page.ink.undo_layout)

    def _paper_menu(self, anchor=None):
        """Pages and Canvas: plain, lined, grid or dotted paper (the baseline grid made visible), its colour and
        the page size."""
        ink = self.page.ink
        rows = ['Paper'] + [MenuItem(label, selected=ink.layer.paper == key,
                                     on_activate=lambda k=key: ink.set_paper(paper=k)) for key, label in self.PAPERS]
        rows += [None, 'Colour', self._paper_colours(ink)]
        if ink.layout == 'pages':
            rows += [None, 'Page size'] + [MenuItem(label, selected=ink.layer.size == key,
                                                    on_activate=lambda k=key: ink.set_paper(size=k))
                                           for key, label in self.PAGE_SIZES]
        menu = FloatingMenu(rows, label='Paper')
        menu.set_name('nt-paper-menu')
        widget = anchor or (self.paper_picker.widget if getattr(self, 'paper_picker', None) else None)
        menu.popup(widget or self.page.ink.widget, align='start')
        return menu

    def _paper_tone(self, tone):
        """A coloured paper is the surface: the page light and its grain step aside, the tags follow it."""
        for layer in (getattr(self, 'light', None), getattr(self, 'grain', None)):
            if layer is not None:
                layer.set_visible(tone is None)
        self._sync_editor_tag_colors()
        self._sync_pen_ink()

    def _sync_pen_ink(self):
        """The pen tools show "Ink" as the page draws it (light on dark paper, dark on light)."""
        markup, ink = getattr(self, 'markup', None), getattr(self.page, 'ink', None)
        if markup is not None and ink is not None and hasattr(markup, 'set_paper_ink'):
            markup.set_paper_ink('#f2f2f4' if ink.dark else '#1d1d22')

    def _sync_editor_tag_colors(self):
        """Quotes and ticked items follow a coloured paper's tone, not the appearance."""
        result = super()._sync_editor_tag_colors()
        ink = getattr(self.page, 'ink', None)
        tone = getattr(ink, 'paper_tone', None)
        if tone is not None:
            base = '242,242,244' if tone == 'dark' else '29,29,34'
            for tag, alpha in (('quote', 0.72), ('checked', 0.45)):
                colour = Gdk.RGBA()
                colour.parse(f'rgba({base},{alpha})')
                self.page.tags[tag].set_property('foreground-rgba', colour)
        return result

    # The custom paper's fallback grid (no LumaUI ColorPicker): soft light papers, then deep dark ones.
    PAPER_CUSTOM_GRID = ('#fdf6e3', '#fff4c2', '#e7f4e9', '#e5effa', '#f9e6ee', '#eee7f7',
                         '#1f2a38', '#21302a', '#2b2233', '#382a21', '#14161a', '#000000')

    def _paper_colours(self, ink):
        """The paper's colour, as swatches at the top of the Paper menu (chosen live, the menu stays): the
        presets, the last custom colour, and Custom... (the pen tools' colour picker, in place)."""
        from luma_appkit.action_center import BarAction, make_control
        from luma_appkit.bar_markup import InkSwatch
        from luma_appkit.context import AppContext
        from luma_appkit.rows_menu import MenuSection
        from luma_appkit.widgets import ConnectedButtonGroup
        from .notes_ink import PAPER_TINTS
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        row = ConnectedButtonGroup(compact=True)
        row.set_name('nt-paper-colours')
        row.set_halign(Gtk.Align.START)
        box.append(row)
        swatches = {}
        context = AppContext.from_environment()
        current = ink.layer.paper_colour
        self.paper_recent = current if current.startswith('#') else self._paper_recent_saved()
        quiet = []

        def chosen(swatch):
            if quiet:
                return
            key = swatch.paper_key
            if not swatch.get_active():
                if ink.layer.paper_colour == key:
                    quiet.append(1)
                    swatch.set_active(True)     # the colour in use stays chosen
                    quiet.pop()
                return
            ink.set_paper(colour=key)
            show_chosen()

        def show_chosen():
            quiet.append(1)
            for other in list(swatches.values()) + [recent]:
                active = other.get_visible() and other.paper_key == ink.layer.paper_colour
                if other.get_active() != active:
                    other.set_active(active)
            quiet.pop()

        for key, label in self.PAPER_COLOURS:
            swatch = InkSwatch('auto' if not key else PAPER_TINTS[key][0], label, context=context)
            swatch.paper_key = key
            swatch.set_active(current == key)
            swatch.connect('toggled', chosen)
            swatch.set_name('nt-paper-' + (key or 'auto'))
            row.append(swatch)
            swatches[key] = swatch
        recent = InkSwatch(self.paper_recent or '#ffffff', 'Recent colour', context=context)
        recent.paper_key = self.paper_recent
        recent.set_name('nt-paper-recent')
        recent.set_visible(bool(self.paper_recent))
        recent.set_active(bool(self.paper_recent) and current == self.paper_recent)
        recent.connect('toggled', chosen)
        row.append(recent)
        slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER, visible=False)
        slot.set_name('nt-paper-custom')

        def custom(value):
            """A custom colour: the paper takes it live and it becomes the recent swatch."""
            value = value.lower()
            self.paper_recent = value
            recent.paper_key = value
            recent.set_value(value, 'Recent colour')
            recent.set_visible(True)
            ink.set_paper(colour=value)
            show_chosen()
            self._paper_recent_save()

        def toggle_custom():
            shown = not slot.get_visible()
            if shown and slot.get_first_child() is None:
                self._paper_custom_picker(slot, ink.layer.paper_colour or self.paper_recent, custom)
            slot.set_visible(shown)
            (more.add_css_class if shown else more.remove_css_class)('on')
        more = make_control(BarAction('plus', tooltip='Custom\u2026', on_activate=toggle_custom))
        more.set_name('nt-paper-custom-button')
        more.update_property([Gtk.AccessibleProperty.LABEL], ['Custom\u2026'])
        row.append(more)
        box.append(slot)
        self.paper_swatches, self.paper_recent_swatch = swatches, recent
        self.paper_custom_slot, self.paper_custom_button, self.paper_custom = slot, more, custom
        return MenuSection(box)

    def _paper_custom_picker(self, slot, colour, on_colour):
        """The pen tools' custom colour picker (LumaUI ColorPicker); without it, a swatch grid and a hex field."""
        from luma_appkit.bar_markup import InkSwatch
        from luma_appkit.context import AppContext
        from luma_appkit.widgets import ConnectedButtonGroup
        from .notes_ink import PAPER_TINTS
        start = colour if colour and colour.startswith('#') else None
        try:
            from luma_appkit.creative_parts import ColorPicker, lumaui_module
            available = hasattr(lumaui_module(), 'ColorPicker')
        except (ImportError, ValueError):
            available = False
        if available:
            def picked(*args):
                rgba = next((a for a in args if hasattr(a, 'red')), None)
                if rgba is not None:
                    on_colour('#{:02x}{:02x}{:02x}'.format(*(round(max(0.0, min(1.0, c)) * 255)
                                                            for c in (rgba.red, rgba.green, rgba.blue))))
            picker = ColorPicker(start.lstrip('#').upper() if start else None, with_alpha=False,
                                 palette=[t[0].lstrip('#').upper() for t in PAPER_TINTS.values()],
                                 on_change=picked)
            slot.append(picker)
            self.paper_picker_widget = picker
            return
        context = AppContext.from_environment()
        grid = self.PAPER_CUSTOM_GRID
        for k in range(0, len(grid), 6):
            row = ConnectedButtonGroup(compact=True)
            for value in grid[k:k + 6]:
                swatch = InkSwatch(value, value, context=context)
                swatch.connect('toggled', lambda s, v=value: s.get_active() and (s.set_active(False), on_colour(v)))
                row.append(swatch)
            slot.append(row)
        entry = Gtk.Entry(placeholder_text='#rrggbb', max_length=7, width_chars=9, text=start or '')
        entry.set_name('nt-paper-hex')
        entry.update_property([Gtk.AccessibleProperty.LABEL], ['Hex colour'])

        def typed(field):
            text = field.get_text().strip()
            text = text if text.startswith('#') else '#' + text
            ok = re.fullmatch(r'#[0-9a-fA-F]{6}', text) is not None
            (field.remove_css_class if ok else field.add_css_class)('error')
            if ok:
                on_colour(text)
        entry.connect('activate', typed)
        slot.append(entry)
        self.paper_picker_widget = entry

    def _paper_recent_path(self):
        return self._pen_tools_path().with_name('paper-colour.json')

    def _paper_recent_saved(self):
        import json
        try:
            value = json.loads(self._paper_recent_path().read_text(encoding='utf-8')).get('recent', '')
        except (OSError, ValueError, AttributeError):
            return ''
        return value if isinstance(value, str) and re.fullmatch(r'#[0-9a-f]{6}', value) else ''

    _paper_save_id = 0

    def _paper_recent_save(self):
        """The last custom colour outlives the app; a picker drag writes once, when it rests."""
        if self._paper_save_id:
            GLib.source_remove(self._paper_save_id)
        self._paper_save_id = GLib.timeout_add(400, self._paper_recent_write)

    def _paper_recent_write(self):
        import json
        self._paper_save_id = 0
        path = self._paper_recent_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix('.part')
            part.write_text(json.dumps({'recent': self.paper_recent}), encoding='utf-8')
            part.replace(path)
        except OSError:
            pass
        return False

    def _ink_zoomed(self, zoom):
        if self.ink_zoom:
            self.ink_zoom.set_value(zoom)
        self._ink_layout_shown(self.page.ink.layout)

    def _ink_layout_shown(self, layout):
        """Canvas pans sideways too and takes the whole pane; Scroll and Pages keep the reading column
        (zoomed in, they pan sideways too, wider than the column)."""
        frame = self.page.ink.frame
        canvas = layout == 'canvas' or frame.zoom != 1.0
        if getattr(self, 'page_clamp', None) is not None:
            # Zoomed in, Scroll and Pages get their zoomed column's width, never the whole pane: a clamp
            # wider than the column gave the frame the pane with the column at its left edge, so what was
            # under the fingers jumped sideways when they lifted (64 px at 120 %).
            wide = 700
            if layout == 'canvas':
                wide = 100000
            elif frame.zoom != 1.0:
                wide = max(700, frame.measure(Gtk.Orientation.HORIZONTAL, -1)[1])
            self.page_clamp.set_maximum_size(wide)
            self.page_clamp.set_tightening_threshold(wide)
        if getattr(self, 'body_scroll', None) is not None:
            self.body_scroll.set_policy(Gtk.PolicyType.AUTOMATIC if canvas else Gtk.PolicyType.NEVER,
                                        Gtk.PolicyType.AUTOMATIC)
        switch = getattr(self, 'layout_switch', None)
        if switch is not None and switch.current != layout:
            switch.set_current(layout)

    def _build_markup_tools(self):
        """The pen tools in the bar: tools, each tool's three widths and three colours, its details in place."""
        from luma_appkit.bar_markup import ERASER_MODES, PenTools
        from luma_appkit.context import AppContext
        tools = PenTools(self.INK_TOOLS, context=AppContext.from_environment(), on_tool=self._ink_tool,
                         on_style=lambda ink, width: self.page.ink.set_style(ink=ink, width=width),
                         on_state=self._pen_tools_changed, options={'eraser': ERASER_MODES},
                         on_option=lambda _tool, mode: self.page.ink.set_eraser(mode))
        tools.set_name('nt-ink-tools')
        saved = self._pen_tools_saved()
        tools.restore(saved)
        self.page.ink.set_eraser(tools.option.get('eraser', 'stroke'))
        tool = tools.saved_tool(saved) or 'pen'
        tools.set_tool(tool)
        self.page.ink.set_tool(tool)
        tools.set_shown(False)
        self.markup = tools
        self._sync_pen_ink()
        return tools

    def _fold_pen_details(self) -> bool:
        """A press on the note while the pen tools' details are grown: fold them (True), as a tap outside a
        popover does on iPad. The bar's light dismiss may have folded them for this press already."""
        tools = getattr(self, 'markup', None)
        return tools is not None and tools.fold_details()

    def _pen_tools_path(self):
        from pathlib import Path
        if os.environ.get('LUMA_NOTES_PEN_TOOLS'):
            return Path(os.environ['LUMA_NOTES_PEN_TOOLS'])
        if self.fixture:
            return Path(GLib.get_user_cache_dir()) / 'luma-notes-fixture-pen-tools.json'
        return Path(GLib.get_user_config_dir()) / 'luma' / 'notes' / 'pen-tools.json'

    def _pen_tools_saved(self):
        import json
        try:
            return json.loads(self._pen_tools_path().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    _pen_save_id = 0

    def _pen_tools_changed(self, _state):
        """Each tool's widths and colours outlive the app; a slider's drag writes once, when it rests."""
        if self._pen_save_id:
            GLib.source_remove(self._pen_save_id)
        self._pen_save_id = GLib.timeout_add(400, self._pen_tools_write)

    def _pen_tools_write(self):
        import json
        self._pen_save_id = 0
        path = self._pen_tools_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix('.part')
            part.write_text(json.dumps(self.markup.state(), sort_keys=True), encoding='utf-8')
            part.replace(path)
        except OSError:
            pass
        return False

    def _ink_tool(self, key):
        self.markup.set_tool(key)
        self.page.ink.set_tool(key)

    def _ink_colour(self, colour):
        """The lit tool's colour in use becomes `colour` (INK_BLACK or 'ink': the ink that follows the paper)."""
        self.markup._set_slot_ink('ink' if colour in (self.INK_BLACK, 'ink') else colour)

    def _ink_tools_shown(self, shown):
        self.markup.set_shown(shown and self.current is not None)
        self._sync_draw_toggle()
        self._render_tools()

    def _toggle_draw(self):
        if self.current is None or not self.editor.get_editable():
            return
        self.page.ink.set_markup(not self.page.ink.tools_shown())

    def _draw_toggled(self, active):
        # The corner's Draw: lit = markup (any pointer draws), off = typing.
        if active != self.page.ink.tools_shown():
            self._toggle_draw()
        self._sync_draw_toggle()

    def _sync_draw_toggle(self):
        toggle = getattr(self, 'draw_toggle', None)
        if toggle is None:
            return
        shown = self.page.ink.tools_shown()
        if toggle.get_active() != shown:
            toggle.set_active(shown)
        toggle.set_tooltip_text('Type' if shown else 'Draw')
        toggle.set_sensitive(self.current is not None and self.editor.get_editable())

    def _ink_undo(self, redo=False):
        (self.page.ink.redo if redo else self.page.ink.undo)()

    def _draw_items(self):
        """Draw mode's row around the pen tools: Draw (on) before them; Undo, Redo and the insert group
        (Camera, Scan, Insert) after them; Done at the end where fingers draw. Recording is in Insert."""
        ink = self.page.ink
        before = [BarAction('pen-line', tooltip='Draw', active=ink.tools_shown(), on_activate=self._toggle_draw),
                  SEPARATOR]
        after = [SEPARATOR,
                 BarAction('undo', tooltip='Undo', on_activate=self._ink_undo),
                 BarAction('redo', tooltip='Redo', on_activate=lambda: self._ink_undo(True)),
                 SEPARATOR,
                 BarAction("camera", tooltip="Take Photo", on_activate=self._take_photo),
                 BarAction("scan-text", tooltip="Scan Documents", on_activate=self._scan_documents),
                 self.insert_item]
        # Done is the way back to typing for a finger (a tap on the text is too; a note may have none).
        after += [SPACER, BarAction('', 'Done', tooltip='Done', primary=True,
                                    on_activate=lambda: ink.set_markup(False))]
        return before, after

    def _sync_lasso_actions(self):
        """The lasso's details: Select all, Delete and Deselect, shown even when they can't act."""
        over = self.page.ink.over
        has = over.has_selection
        actions = [BarAction('square-dashed', tooltip='Select all', on_activate=self._ink_select_all),
                   BarAction('trash-2', tooltip='Delete selection', sensitive=has, danger=has,
                             on_activate=over.delete_selection),
                   BarAction('x', tooltip='Deselect', sensitive=has, on_activate=over.clear_selection)]
        self.markup.set_actions('lasso', actions)
        for item, widget in zip(actions, self.markup.actions['lasso']):
            widget.set_name("nt-tool-" + item.tooltip.lower().replace(" ", "-"))

    def _ink_select_all(self):
        over = self.page.ink.over
        if over.tool != 'lasso':
            self._ink_tool('lasso')
        over.select(over.layer.ids(), list(over._pick_boxes()))

    def _slash_key(self, _controller, keyval, _code, state):
        if keyval != Gdk.KEY_slash or state & (Gdk.ModifierType.CONTROL_MASK |
                Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        if self.current is None or not self.editor.get_editable() or self.buffer.get_has_selection():
            return False
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        start = cursor.copy()
        start.set_line_offset(0)
        if self.buffer.get_text(start, cursor, True).replace('\u200b', '').strip():
            return False  # URLs and ordinary prose keep their literal slash.
        offset = cursor.get_offset()
        self.buffer.insert(cursor, '/')
        mark = self.buffer.create_mark(None, self.buffer.get_iter_at_offset(offset), True)
        subject = self.current.id
        def apply(action):
            try:
                if self.current is None or not self.editor.get_editable() or self.current.id != subject or mark.get_deleted():
                    return
                first = self.buffer.get_iter_at_mark(mark)
                last = first.copy()
                last.forward_char()
                if self.buffer.get_text(first, last, True) != '/':
                    return
                self.buffer.begin_user_action()
                try:
                    self.buffer.delete(first, last)
                    self.buffer.place_cursor(self.buffer.get_iter_at_mark(mark))
                    action()
                finally:
                    self.buffer.end_user_action()
                self.editor.grab_focus()
            finally:
                if not mark.get_deleted():
                    self.buffer.delete_mark(mark)
        self.slash_menu = SearchMenu([
            MenuItem(label, icon=icon, on_activate=lambda cb=callback: apply(cb))
            for label, icon, callback in (
                ('Image', 'image', self._choose_picture_file),
                ('H1 · Heading', 'heading', lambda: self._set_block_style('heading-1')),
                ('Bold', 'bold', lambda: self._tool('bold')),
                ('Numbered list', 'list-ordered', lambda: self._tool('numbered')),
                ('Bulleted list', 'list', lambda: self._tool('bulleted')),
                ('Checklist', 'list-checks', lambda: self._tool('checklist')),
                ('Link', 'link', lambda: self._tool('link')),
            )], label='Insert into note',
            on_cancel=lambda: self.buffer.delete_mark(mark) if not mark.get_deleted() else None)
        self.slash_menu.set_name('nt-slash-menu')
        self.slash_menu.popup(self.editor, align='start')
        return True

    def _apply_document_roles(self):
        """Only kit typography tokens determine document block fonts."""
        apply_type(self.editor, 'reading')
        apply_type(self.title_entry, 'document-title')
        self.page.tags['bold'].set_property('weight', type_metrics('assistant-title')['weight'])
        for style, role in (('heading-1', 'title-1'), ('heading', 'assistant-title'), ('quote', 'reading')):
            font = type_font(role)
            if style == 'quote':
                font.set_style(Pango.Style.ITALIC)
            tag = self.page.tags[style]
            tag.set_property('scale-set', False)
            tag.set_property('font-desc', font)
            tag.set_property('weight', type_metrics(role)['weight'])
            tracking = round(type_metrics(role)['tracking'] * Pango.SCALE)
            # GtkTextTag rejects negative spacing. Keep the requested negative
            # tracking open in notes-01; an invalid setter cannot render it.
            if tracking >= 0:
                tag.set_property('letter-spacing', tracking)
        # apply_type already supplies reading's line height to GtkTextView.
        # Extra wrap pixels would apply that spacing a second time.
        self.editor.set_pixels_inside_wrap(0)
        from luma_appkit import DocumentBlockLayout
        from .notes_richtext import level_of
        def block_layout(line):
            block = self.page.block_of_line(line)
            kind = 'heading' if 'heading-1' in block else next((kind for kind in ("heading", "quote", "checklist", "bulleted", "numbered") if kind in block), "paragraph")
            return kind, level_of(block)
        self.document_layout = DocumentBlockLayout(self.editor, block_layout)
        if getattr(self.page, 'ink', None) is not None:
            self.page.ink.block_layout = self.document_layout

    def _show_tools(self):
        self.style_picker = BarMenu("Text", panel=lambda: self._style_choices('nt-style-', closes=True),
                                    name="Paragraph style")
        items = [self.style_picker, SEPARATOR]
        for style, icon, label in (("bold", "bold", "Bold"), ("italic", "italic", "Italic"),
                                   ("strike", "strikethrough", "Strikethrough"),
                                   ("highlight", "highlighter", "Highlight"), ("link", "link", "Link")):
            items.append(BarAction(icon, tooltip=label, on_activate=lambda s=style: self._tool(s)))
        items.append(SEPARATOR)
        for style, icon, label in (("checklist", "list-checks", "Checklist"),
                                   ("bulleted", "list", "Bulleted list"),
                                   ("numbered", "list-ordered", "Numbered list")):
            items.append(BarAction(icon, tooltip=label, on_activate=lambda s=style: self._tool(s)))
        self.insert_item = BarAction("plus", tooltip="Insert", on_activate=self._insert_menu)
        items.extend([SEPARATOR, BarAction("pen-line", tooltip="Draw", on_activate=self._toggle_draw),
                      BarAction("camera", tooltip="Take Photo", on_activate=self._take_photo),
                      BarAction("scan-text", tooltip="Scan Documents", on_activate=self._scan_documents),
                      self.insert_item])
        self.tool_items = items
        self._render_tools()

    def _render_tools(self):
        self._queue_picture_view()
        if self._deleted_tools():
            return
        if self.current is None or not self.editor.get_editable():
            self.format_toolbar.hide_bar()
            return
        if getattr(self, '_recorder', None) is not None:
            # Recording: the bar is the recorder (v70 Memos): live chip with the time, Cancel, Done.
            from luma_appkit import BarChip, BarWidget
            from luma_appkit.action_center import make_control
            self._record_chip = make_control(BarChip('Recording', meta=self._record_time(), live=True,
                                                     well=getattr(self, 'phone', False)))
            self._record_chip.set_name('nt-recording-chip')
            self.format_toolbar.show_bar([
                BarWidget(self._record_chip),
                BarAction('x', 'Cancel', self._cancel_recording),
                BarAction('square', 'Done', self._finish_recording, primary=True, record=True),
            ], toolbar=getattr(self, 'phone', False))
            return
        ink = getattr(self.page, 'ink', None)
        if ink is not None and ink.tools_shown():
            # Draw mode: the bar goes double height (LumaUI tool mode): Draw (on), the pen tools, Undo,
            # Redo and the insert group in its row, the lit tool's details over it, in the same glass.
            phone = getattr(self, 'phone', False)
            self._sync_lasso_actions()
            before, after = self._draw_items()
            self.format_toolbar.show_tools(self.markup, before=before, after=after, toolbar=phone)
            for child in _children(self.format_toolbar.bar_row):
                item = getattr(child, "bar_item", None)
                if isinstance(item, BarAction):
                    child.set_name("nt-tool-" + (item.tooltip or item.label).lower().replace(" ", "-"))
            return
        chosen = getattr(self.page, 'chosen', None)
        if chosen is not None and chosen in self.page.pictures:
            # A chosen picture: the bar becomes the picture's (Apple Notes / GoodNotes / Freeform).
            self.format_toolbar.show_bar(self._picture_items(chosen), toolbar=getattr(self, 'phone', False))
            for child in _children(self.format_toolbar.bar_row):
                item = getattr(child, "bar_item", None)
                if item:
                    child.set_name("nt-picture-" + (item.tooltip or item.label).lower().replace(" ", "-"))
            return
        if getattr(self, 'phone', False):
            block = self.page.block_of_line(self.page.cursor_line()) if self._document_selection else set()
            self.phone_tool_items = self._phone_tool_items(block)
            self.format_toolbar.show_bar(self.phone_tool_items, toolbar=True)
            for child in _children(self.format_toolbar.bar_row):
                item = getattr(child, "bar_item", None)
                if item:
                    child.set_name("nt-tool-" + (item.tooltip or item.label).lower().replace(" ", "-"))
            return
        items = self.tool_items
        if self.page.ink.layout != 'scroll':
            self.paper_picker = BarMenu('Paper', self._paper_menu, icon='notebook', name='Paper')
            items = items + [SEPARATOR, self.paper_picker]
        if self.page.ink.layout == 'canvas':
            from luma_appkit.bar_items import ZoomControl
            low, high = self.page.ink.zoom_range()
            self.ink_zoom = ZoomControl(self.page.ink.frame.zoom, self.page.ink.set_zoom,
                                        on_fit=lambda: self.page.ink.set_zoom(1.0), minimum=low, maximum=high)
            items = items + [SEPARATOR, self.ink_zoom]
        else:
            self.ink_zoom = None
        self.format_toolbar.show_bar(items)
        self.style_picker.widget.set_name("nt-tool-text")
        for child in _children(self.format_toolbar.bar_row):
            item = getattr(child, "bar_item", None)
            if item:
                child.set_name("nt-tool-" + (getattr(item, "tooltip", None) or item.label).lower().replace(" ", "-"))

    def _tool(self, style):
        if self.current is None or not self.editor.get_editable():
            return
        if style == "link":
            self._show_link_popover(self.editor)
        elif style in INLINE_STYLES or style in ("bulleted", "numbered", "checklist"):
            self._toggle_format(style)
        else:
            self._pending_part("notes-01-document-surface.md")

    def _show_link_popover(self, anchor):
        if self.current is None or not self.editor.get_editable():
            return
        if self.fixture:
            # The v70 demo link action uses this URL, on the actual selection.
            bounds = self.buffer.get_selection_bounds()
            if bounds:
                self.buffer.apply_tag(self.page.link_tag('https://simplyluma.com'), *bounds)
                self.page.changed()
            return
        from luma_appkit import TextField
        from luma_appkit.action_center import make_control
        from luma_appkit.rows_menu import MenuSection
        subject_id = self.current.id
        bounds = self.buffer.get_selection_bounds()
        offsets = tuple(it.get_offset() for it in bounds) if bounds else None
        revision = self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), True)
        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        display = None
        if offsets is None:
            display = TextField('Text to display',
                                placeholder='Text to display')
            form.append(display)
        href = TextField('Link address',
                         placeholder='https://example.com')
        href.entry.set_name('nt-link-address')
        form.append(href)
        def apply():
            if self.current is None or not self.editor.get_editable() or self.current.id != subject_id:
                menu.close()
                return
            if self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), True) != revision:
                Toast.show(self.document_host, 'The note changed. Select the text again.', kind='warning')
                menu.close()
                return
            from .notes import _normalize_href
            value = _normalize_href(href.text)
            if not value:
                Toast.show(self.document_host, 'Enter a valid web or email address', kind='warning')
                return
            self.buffer.begin_user_action()
            try:
                if offsets is None:
                    text = display.text.strip() or value
                    start = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_offset()
                    self.buffer.insert(self.buffer.get_iter_at_offset(start), text)
                    selected = (start, start + len(text))
                else:
                    selected = offsets
                self.buffer.apply_tag(self.page.link_tag(value),
                                      *(self.buffer.get_iter_at_offset(i) for i in selected))
            finally:
                self.buffer.end_user_action()
            self.page.changed()
            menu.close()
            self.editor.grab_focus()
        button = make_control(BarAction('', 'Add link', primary=True, on_activate=apply))
        button.set_name('nt-link-apply')
        form.append(button)
        menu = FloatingMenu([MenuSection(form, label='Add link')], label='Add link')
        href.entry.connect('activate', lambda _field: apply())
        menu.popup(anchor)
        href.grab_focus()

    BLOCK_STYLES = (("heading", "Heading"), ("text", "Text"), ("quote", "Quote"))

    def _block_style(self):
        """The style of the paragraph the caret is in."""
        block = self.page.block_of_line(self.page.cursor_line())
        return 'heading' if block & {'heading', 'heading-1'} else 'quote' if 'quote' in block else 'text'

    def _style_choices(self, prefix, **options):
        """The paragraph styles as chips, the caret's one raised: in the bar, and in the phone's Aa."""
        from luma_appkit import PanelChoices
        styles = PanelChoices(self.BLOCK_STYLES, selected=self._block_style(), on_choose=self._set_block_style,
                              document_style=True, **options)
        styles.set_name(prefix + 'styles')
        for style, chip in styles.buttons.items():
            chip.set_name(prefix + style)
        return styles

    def _style_menu(self, anchor=None):
        """The same over a selection, where no bar can grow."""
        now = self._block_style()
        menu = FloatingMenu(["Style"] + [
            MenuItem(label, selected=style == now, on_activate=lambda s=style: self._set_block_style(s))
            for style, label in self.BLOCK_STYLES
        ], label="Paragraph style")
        menu.set_name("nt-style-menu")
        menu.popup(anchor or self.selection_style_picker.widget, align="start")
        self._label_menu_controls({"Heading": "nt-style-heading", "Text": "nt-style-text", "Quote": "nt-style-quote"})

    def _set_block_style(self, style):
        if self.current is None or not self.editor.get_editable():
            return
        if self.current is None:
            return
        self.buffer.begin_user_action()
        try:
            for line in self.page.selected_lines():
                block = self.page.block_of_line(line) - {"heading", "heading-1", "quote"}
                self.page.set_line_block(line, block | ({style} if style != "text" else set()))
        finally:
            self.buffer.end_user_action()
        self.page.changed()
        self._refresh_format_buttons()
        self.editor.grab_focus()

    def _insert_menu(self):
        if self.current is None or not self.editor.get_editable():
            return
        registry = CommandRegistry((CommandGroup(None, (
            Command("insert.photo", "Take Photo", self._take_photo, "camera"),
            Command("insert.scan", "Scan Documents", self._scan_documents, "scan-text"),
            Command("insert.image", "Image…", self._choose_picture_file, "image"),
            Command("insert.pdf", "PDF pages…", self._choose_pdf_file, "file-stack"),
            Command("insert.file", "File…", self._choose_note_file, "paperclip"),
            Command("insert.recording", "Recording", self._start_recording, "mic"),
            Command("insert.divider", "Divider", self._insert_divider, "minus"),
        )), CommandGroup(None, (
            Command("insert.note", "Note inside this one", self._new_inside, "file-text"),
        ))))
        menu = self._menu(registry, self.format_toolbar.bar_row.get_last_child())
        menu.set_name('nt-insert-menu')
        names = {'Take Photo': 'nt-insert-photo', 'Scan Documents': 'nt-insert-scan', 'Image…': 'nt-insert-image', 'PDF pages…': 'nt-insert-pdf', 'File…': 'nt-insert-file', 'Recording': 'nt-insert-recording',
                 'Divider': 'nt-insert-divider', 'Note inside this one': 'nt-insert-note-inside'}
        self._label_menu_controls(names)
        return menu

    # Camera and Scan: the capture view over the note (notes_capture); results go in at the caret.
    def _take_photo(self):
        from .notes_capture import open_capture
        return open_capture(self, 'photo')

    def _scan_documents(self):
        from .notes_capture import open_capture
        return open_capture(self, 'scan')

    def _choose_picture_file(self):
        if self.current is None or not self.editor.get_editable():
            return
        if not self.fixture:
            return super()._choose_picture_file()
        # v70's Image command inserts this sample. Refer to the fixture's
        # read-only asset; never import it into the user's attachments store.
        from .notes_fixture import DocumentParser
        parser = DocumentParser(self.store.path.parent)
        parser.feed('<img src="notes-v70/life-sync-terrace.webp">')
        self.store.picture_paths.update(parser.pictures)
        name = next(iter(parser.pictures))
        self.editor.grab_focus()
        self.page.insert_picture(name, width=620)

    def _choose_pdf_file(self):
        """A PDF's pages as pictures to write on (Pages and Canvas notes: paper you annotate)."""
        if self.current is None or not self.editor.get_editable():
            return
        dialog = Gtk.FileDialog(title="Add PDF Pages")
        pdfs = Gtk.FileFilter(name="PDF documents")
        pdfs.add_mime_type("application/pdf")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(pdfs)
        dialog.set_filters(filters)
        dialog.set_default_filter(pdfs)
        dialog.open(self, None, self._pdf_chosen)

    def _pdf_chosen(self, dialog, result):
        if self.current is None or not self.editor.get_editable():
            return
        try:
            data = dialog.open_finish(result).load_bytes(None)[0].get_data()
        except GLib.Error:
            return
        self.page.import_pdf(data)

    def _file_widget(self, metadata):
        from .notes_files import file_path
        from .notes_recording import recording_clip, recording_fields
        path = (self.store.path.parent / 'notes-v70' / metadata['src']) if self.fixture else file_path(metadata['src'])
        available = not self.fixture and path.is_file()
        if recording_fields(metadata) is not None:
            clip = recording_clip(metadata, path if path.is_file() else None,
                                  lambda text: Toast.show(self.document_host, text, kind='warning'))
            clip.set_name('nt-recording-' + metadata['src'][:12])
            return clip
        def open_file():
            if self.fixture or not available:
                Toast.show(self.document_host, 'File not available on this device', kind='warning')
            else:
                Gtk.UriLauncher.new(path.as_uri()).launch(self, None, self._file_opened)
        card = FileCard(str(path), name=metadata['name'], size=metadata['size'],
                        subtitle='Local attachment' if available else 'File not available on this device',
                        tone=None if available else 'warning', on_open=open_file)
        card.set_name('nt-file-' + metadata['src'][:12])
        return card

    # Recording: Insert > Recording (the mic in draw mode and on the phone bar) records from the microphone (the Voice Memos route) into this note.
    def _start_recording(self):
        if self.current is None or not self.editor.get_editable() or getattr(self, '_recorder', None):
            return
        from .notes_recording import NoteRecorder
        recorder = NoteRecorder(on_error=self._recording_failed)
        try:
            recorder.start()
        except (OSError, RuntimeError) as error:
            Toast.show(self.document_host, str(error), kind='error')
            return
        self._recorder, self._record_note = recorder, self.current.id
        self._record_started = GLib.get_monotonic_time()
        self._record_timer = GLib.timeout_add(250, self._recording_tick)
        self._render_tools()

    def _record_time(self):
        from .audio_backend import format_duration
        started = getattr(self, '_record_started', 0)
        return format_duration(max(0, GLib.get_monotonic_time() - started) / 1e6 if started else 0)

    def _recording_tick(self):
        if getattr(self, '_recorder', None) is None:
            self._record_timer = 0
            return GLib.SOURCE_REMOVE
        chip = getattr(self, '_record_chip', None)
        if chip is not None and getattr(chip, 'time_label', None) is not None:
            text = self._record_time()
            if chip.time_label.get_label() != text:
                chip.time_label.set_label(text)
                chip.update_property([Gtk.AccessibleProperty.LABEL], [f'Recording {text}'])
        return GLib.SOURCE_CONTINUE

    def _end_recording(self):
        recorder, self._recorder = getattr(self, '_recorder', None), None
        if getattr(self, '_record_timer', 0):
            GLib.source_remove(self._record_timer)
        self._record_timer, self._record_chip = 0, None
        self._render_tools()
        return recorder

    def _cancel_recording(self):
        recorder = self._end_recording()
        if recorder is not None:
            recorder.cancel()

    def _recording_failed(self, message):
        recorder = self._end_recording()
        if recorder is not None:
            recorder.cancel()
        Toast.show(self.document_host, message, kind='error')

    def _finish_recording(self):
        recorder, note_id = self._end_recording(), getattr(self, '_record_note', None)
        if recorder is not None and note_id is not None:
            recorder.finish(lambda metadata, error: self._note_file_ready(note_id, metadata, error))

    def _file_opened(self, launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as error:
            Toast.show(self.document_host, str(error), kind='error')

    def _choose_note_file(self):
        if self.current is None or not self.editor.get_editable():
            return
        if self.fixture:
            Toast.show(self.document_host, 'Choose a file to attach')
            return
        if self.current is not None:
            note_id = self.current.id
            dialog = Gtk.FileDialog(title='Attach file')
            dialog.open(self, None, lambda chooser, result: self._note_file_chosen(chooser, result, note_id))

    def _note_file_chosen(self, dialog, result, note_id):
        try:
            chosen = dialog.open_finish(result)
        except GLib.Error:
            return
        path = chosen.get_path()
        if path is None:
            Toast.show(self.document_host, 'Choose a local file', kind='warning')
            return
        # Read/copy off the GTK thread. A completed chooser belongs to the
        # original document even if another note was opened meanwhile.
        def copy_file():
            from .notes_files import store_file
            try:
                metadata, error = store_file(path), None
            except (OSError, ValueError) as failure:
                metadata, error = None, str(failure)
            GLib.idle_add(self._note_file_ready, note_id, metadata, error)
        Thread(target=copy_file, daemon=True).start()

    def _note_file_ready(self, note_id, metadata, error):
        if not self.get_mapped():
            return False
        if error:
            Toast.show(self.document_host, error, kind='error')
            return False
        try:
            stored = self.store.get_note(note_id)
            if stored.deleted_at is not None or self._collaboration_role(note_id) not in ('owner', 'edit', 'revoked'):
                return False
            if self.current and self.current.id == note_id:
                self.page.insert_file(metadata)
                self._flush_save()
            else:
                prefix = stored.body + ('\n' if stored.body and not stored.body.endswith('\n') else '')
                run = dict(metadata, start=len(prefix), end=len(prefix) + 1, style='file')
                self.store.update_note(note_id, title=stored.title, body=prefix + '\ufffc\n',
                                       runs=stored.runs + (run,))
                self._reload_sidebar()
        except (KeyError, OSError, ValueError, sqlite3.Error) as failure:
            Toast.show(self.document_host, str(failure), kind='error')
        return False

    def _insert_divider(self):
        if self.current is None or not self.editor.get_editable():
            return
        if self.current is None:
            return
        self.buffer.begin_user_action()
        try:
            if self.buffer.get_has_selection():
                self.buffer.delete_selection(True, True)
            line = self.page.cursor_line()
            block = self.page.block_of_line(line)
            self.buffer.insert_at_cursor('\n\n', -1)
            if self.buffer.get_iter_at_mark(self.buffer.get_insert()).ends_line():
                block = frozenset()
            self.page.set_line_block(line + 1, frozenset({'divider'}))
            self.page.set_line_block(line + 2, block)
        finally:
            self.buffer.end_user_action()
        self.page.changed()
        self.editor.grab_focus()

    def _more_formatting(self):
        menu = FloatingMenu(['Format'] + [
            MenuItem(label, icon=icon, on_activate=lambda s=style: self._tool(s))
            for style, label, icon in (("underline", "Underline", "underline"),
                                       ("strike", "Strikethrough", "strikethrough"),
                                       ("bulleted", "Bulleted list", "list"),
                                       ("numbered", "Numbered list", "list-ordered"))
        ] + [MenuItem("Plain text", icon='type', on_activate=self._plain_text)], label="Format")
        menu.set_name('nt-format-menu')
        menu.popup(self.selection_bubble.get_last_child())
        self._label_menu_controls({label: 'nt-format-' + key for key, label in
                                   (('underline', 'Underline'), ('strike', 'Strikethrough'),
                                    ('bulleted', 'Bulleted list'), ('numbered', 'Numbered list'),
                                    ('plain', 'Plain text'))})
        return menu

    def _plain_text(self):
        if self.current is None or not self.editor.get_editable():
            return
        if self.current is None:
            return
        bounds = self.buffer.get_selection_bounds()
        if not bounds:
            # A collapsed selection changes the next typed characters, never
            # strips formatting from the rest of the saved document.
            self.page.pending.update({style: False for style in INLINE_STYLES})
            self.editor.grab_focus()
            self._refresh_format_buttons()
            return
        start, end = bounds
        self.buffer.begin_user_action()
        try:
            for style in INLINE_STYLES:
                self.buffer.remove_tag(self.page.tags[style], start, end)
        finally:
            self.buffer.end_user_action()
        self.page.changed()
        self.editor.grab_focus()

    def _menu(self, registry, anchor, x=None, y=None):
        """A command menu: LumaUI's standard context menu, at the press point when there is one."""
        def name(command):
            return 'nt-command-' + command.id.replace('.', '-')
        commands = [command for group in registry.visible_groups() for command in group.commands]
        menu = ContextMenu.from_registry(registry, names=name)
        if x is None or y is None:
            menu.popup(anchor, edge=EDGE_MARGIN)
        else:
            menu.popup_at(anchor, x, y)
        self._label_menu_controls({command.label: name(command) for command in commands})
        return menu

    def show_menu(self, registry, parent, x=None, y=None):
        # Tree, blank-sidebar and picture menus all open at the press point (not under the whole
        # list, which put a pen's menu in the screen's bottom gesture band).
        return self._menu(registry, parent, x, y)

    def _picture_registry(self, picture):
        registry = super()._picture_registry(picture)
        subject_id = self.current.id if self.current else None

        def active_subject():
            return bool(self.get_mapped() and self.current
                        and self.current.id == subject_id and picture in self.page.pictures)

        return CommandRegistry(replace(group, commands=tuple(
            replace(command, enabled=lambda enabled=command.enabled, cid=command.id:
                    active_subject() and (cid == 'picture.copy' or self.editor.get_editable()) and enabled())
            for command in group.commands)) for group in registry.groups)

    def _show_picture_bar(self, picture, x=None, y=None):
        if self.picture_bar is not None:
            self.picture_bar.popdown()
        menu = self._menu(self._picture_registry(picture), picture, x, y)
        menu.set_name('nt-picture-menu')
        # RichTextPage's existing controller expects a popdown method. This
        # nonvisual adapter preserves it while FloatingMenu owns presentation.
        menu.popdown = menu.close
        self.picture_bar = self.page.picture_bar = menu

    def _picture_menu(self, picture, x, y):
        if self.current is None:
            return
        self._show_picture_bar(picture, x, y)

    def _turn_picture(self, picture):
        """A quarter turn clockwise (a free turn is the handle at the picture's top)."""
        self.page.ink.pictures.rotate_quarter(picture)

    # ── the picture bar ──
    PICTURE_BORDERS = ((0, 'Off'), (2, 'Thin'), (5, 'Medium'), (10, 'Thick'))
    PICTURE_LEVELS = {'shadow': ('Shadow', ('Off', 'Soft', 'Strong')),
                      'rounding': ('Corners', ('Square', 'Small', 'Large'))}

    def _picture_items(self, picture):
        """The bar while a picture is chosen; while cropping: Cancel, Reset, Done."""
        edit = self.page.ink.pictures
        if edit.crop is not None:
            items = [BarAction('x', tooltip='Cancel crop', on_activate=self._picture_crop_cancel)]
            if edit.crop['box'] != (0.0, 0.0, 1.0, 1.0):
                items.append(BarAction('', 'Reset', tooltip='Reset crop', on_activate=self._picture_crop_reset))
            items += [SPACER, BarAction('check', 'Crop', tooltip='Apply crop', on_activate=self._picture_crop_apply,
                                        primary=True)]
            return items
        items = [BarAction('trash-2', tooltip='Delete picture', danger=True,
                           on_activate=lambda: edit.delete(picture)),
                 BarAction('replace', tooltip='Replace picture', on_activate=lambda: self._replace_picture(picture)),
                 SEPARATOR,
                 BarAction('crop', tooltip='Crop', on_activate=lambda: self._picture_crop(picture)),
                 BarAction('rotate-cw', tooltip='Rotate', on_activate=lambda: edit.rotate_quarter(picture)),
                 BarAction('flip-horizontal-2', tooltip='Flip', on_activate=lambda: edit.flip(picture)),
                 BarAction('paintbrush', tooltip='Style', panel=lambda: self._picture_style(picture)),
                 SEPARATOR,
                 BarAction('copy-plus', tooltip='Duplicate', on_activate=lambda: edit.duplicate(picture)),
                 BarAction('copy', tooltip='Copy picture', on_activate=lambda: self._copy_picture(picture))]
        if self.page.ink.layout == 'canvas':
            items += [SEPARATOR,
                      BarAction('bring-to-front', tooltip='Bring forward', on_activate=lambda: self._restack(picture, 1)),
                      BarAction('send-to-back', tooltip='Send backward', on_activate=lambda: self._restack(picture, -1))]
        items += [SPACER, BarAction('', 'Done', tooltip='Done', primary=True,
                                    on_activate=lambda: self.page.choose_picture(None))]
        return items

    def _picture_undo(self, redo=False):
        """Ctrl+Z / Ctrl+Shift+Z right after a picture change (until text is typed): the note's ink history,
        where picture steps live with strokes."""
        ink = getattr(self.page, 'ink', None)
        edit = getattr(ink, 'pictures', None)
        if edit is None or not edit.active or ink.tools_shown() or not self.editor.get_editable():
            return False
        history = ink.over.history
        if history is None or not (history.redo_steps if redo else history.undo_steps):
            return False
        edit.cancel()
        (ink.redo if redo else ink.undo)()
        self._render_tools()
        return True

    def _restack(self, picture, step):
        edit = self.page.ink.pictures
        before = edit.state(picture)
        if self.page.restack(picture, step):
            edit.record_from(picture, before)

    def _picture_crop(self, picture):
        self.page.ink.pictures.crop_begin(picture)
        self._render_tools()

    def _picture_crop_apply(self):
        self.page.ink.pictures.crop_apply()
        self._render_tools()

    def _picture_crop_cancel(self):
        self.page.ink.pictures.crop_cancel()
        self._render_tools()

    def _picture_crop_reset(self):
        edit = self.page.ink.pictures
        if edit.crop is not None:
            edit.crop['box'] = (0.0, 0.0, 1.0, 1.0)
            self.page.ink.frame.queue_draw()
            self._render_tools()

    # ── the chosen picture stays in sight over a grown bar ──
    PICTURE_CLEARANCE = 24          # pixels between the picture and the grown bar or the pane's sides
    PICTURE_PAN_MS = 220

    def _queue_picture_view(self, *_args):
        """After the bar is laid out (two frames on), keep the chosen picture in sight (_picture_view)."""
        scroller = getattr(self, 'body_scroll', None)
        if scroller is None or not scroller.get_mapped():
            return
        if getattr(self, '_picture_view_wait', None) is not None:
            self._picture_view_wait[0] = 0
            return
        wait = self._picture_view_wait = [0]

        def tick(_widget, _clock):
            wait[0] += 1
            if wait[0] < 2:
                return GLib.SOURCE_CONTINUE
            self._picture_view_wait = None
            self._picture_view()
            return GLib.SOURCE_REMOVE
        scroller.add_tick_callback(tick)

    def _picture_view(self):
        """While the bar is grown (Style) or cropping, the chosen picture shows above the bar: the note pans,
        never the picture, so its bottom sits above the bar (a picture taller than the room shows its bottom
        part) and its sides on screen; when the bar folds the note pans back (Apple Notes' keyboard,
        Freeform's inspector)."""
        page, scroller = self.page, self.body_scroll
        ink = getattr(page, 'ink', None)
        edit = getattr(ink, 'pictures', None)
        chosen = getattr(page, 'chosen', None)
        bar = self.format_toolbar
        hadj, vadj = scroller.get_hadjustment(), scroller.get_vadjustment()
        lifted = getattr(self, '_picture_lifted', (0.0, 0.0))
        now = (hadj.get_value(), vadj.get_value())
        base = self._pan_goal if getattr(self, '_pan_animation', None) is not None else now
        wanted = (edit is not None and chosen is not None and chosen in page.pictures and bar.get_visible()
                  and (bar.grown is not None or edit.crop is not None))
        if not wanted:
            self._picture_room_asked = False
            if lifted != (0.0, 0.0):
                self._picture_lifted = (0.0, 0.0)
                self._pan_note((base[0] - lifted[0], base[1] - lifted[1]), lambda: self._picture_room(0.0))
            return
        box = edit.crop_full() if edit.crop is not None else edit.box(chosen)   # cropping: the whole image
        ok, bar_box = bar.bar.compute_bounds(scroller)
        if box is None or not ok:
            return
        from .notes_picture_edit import extents
        cx, cy, w, h, rot = box
        ex, ey = extents(w, h, rot)
        ok, low = page.view.compute_point(scroller, Graphene.Point().init(cx + ex, cy + ey))
        ok2, high = page.view.compute_point(scroller, Graphene.Point().init(cx - ex, cy - ey))
        if not (ok and ok2):
            return
        pending = (base[0] - now[0], base[1] - now[1])            # where a glide under way is headed
        left, right, bottom = high.x - pending[0], low.x - pending[0], low.y - pending[1]
        margin, room = self.PICTURE_CLEARANCE, scroller.get_width() - self.PICTURE_CLEARANCE
        dx = 0.0
        if left < margin and right - left <= room - margin:
            dx = left - margin
        elif right > room:
            dx = min(right - room, left - margin)                  # too wide: its left part
        dy = max(0.0, bottom - (bar_box.get_y() - self.PICTURE_CLEARANCE))
        if abs(dx) <= 0.5 and dy <= 0.5:
            return
        tx, ty = base[0] + dx, base[1] + dy
        top = vadj.get_upper() - vadj.get_page_size()
        if ty > top + 0.5 and not getattr(self, '_picture_room_asked', False):
            # The note ends too soon to pan that far: room below its end while the bar is grown.
            self._picture_room_asked = True
            scale = max(0.05, float(ink.frame.scale))
            self._picture_room(ink.frame.lift + (ty - top) / scale + 1)
            self._queue_picture_view()
            return
        self._picture_room_asked = False
        tx = min(max(tx, hadj.get_lower()), max(hadj.get_lower(), hadj.get_upper() - hadj.get_page_size()))
        ty = min(ty, max(top, base[1]))
        self._picture_lifted = (lifted[0] + tx - base[0], lifted[1] + ty - base[1])
        self._pan_note((tx, ty))

    def _picture_room(self, lift):
        frame = getattr(getattr(self.page, 'ink', None), 'frame', None)
        if frame is not None and frame.lift != lift:
            frame.lift = lift
            frame.queue_resize()

    def _pan_note(self, goal, done=None):
        """Scroll the note to `goal` (x, y) in a short eased glide."""
        hadj, vadj = self.body_scroll.get_hadjustment(), self.body_scroll.get_vadjustment()
        old = getattr(self, '_pan_animation', None)
        if old is not None:
            self._pan_animation = None
            old.pause()
        start = (hadj.get_value(), vadj.get_value())

        def step(t):
            hadj.set_value(start[0] + (goal[0] - start[0]) * t)
            vadj.set_value(start[1] + (goal[1] - start[1]) * t)
        animation = Adw.TimedAnimation.new(self.body_scroll, 0.0, 1.0, self.PICTURE_PAN_MS,
                                           Adw.CallbackAnimationTarget.new(step))
        animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)

        def finished(_animation):
            if self._pan_animation is animation:
                self._pan_animation = None
                if done is not None:
                    done()
        animation.connect('done', finished)
        self._pan_animation, self._pan_goal = animation, goal
        animation.play()

    def _picture_style(self, picture):
        """The Style panel the bar grows into: border (width and colour, the pen tools' swatches),
        shadow and corners. Each choice is one undo step and shows at once."""
        from luma_appkit.bar_markup import PEN_COLOURS, InkSwatch
        from luma_appkit.context import AppContext
        from luma_appkit.widgets import ConnectedButtonGroup
        edit = self.page.ink.pictures
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.set_name('nt-picture-style')
        panel.add_css_class('notes-picture-style')

        def heading(text):
            label = Gtk.Label(label=text, xalign=0)
            label.add_css_class('notes-picture-style-heading')
            panel.append(label)

        def choices(name, options, current, pick):
            group = Gtk.Box(spacing=2)                  # the LumaUI segment (one quiet fill on the choice)
            group.add_css_class('luma-segment')
            group.set_name(name)
            group.set_halign(Gtk.Align.START)
            buttons = []

            def toggled(button, value):
                if not button.get_active():
                    if all(not b.get_active() for b in buttons):
                        button.set_active(True)         # the one in use stays chosen
                    return
                for other in buttons:
                    if other is not button and other.get_active():
                        other.set_active(False)
                pick(value)
            for value, label in options:
                button = Gtk.ToggleButton(label=label, active=value == current)
                button.add_css_class('notes-picture-style-choice')
                button.set_name(f'{name}-{label.lower()}')
                button.connect('toggled', toggled, value)
                buttons.append(button)
                group.append(button)
            panel.append(group)
            return buttons

        heading('Border')
        colours = ConnectedButtonGroup(compact=True)
        colours.set_name('nt-picture-border-colours')
        colours.set_halign(Gtk.Align.START)
        swatches = {}

        def set_width(width):
            edit.change(picture, border=(width, picture.border[1]))
            colours.set_sensitive(width > 0)
        choices('nt-picture-border', self.PICTURE_BORDERS, picture.border[0], set_width)

        def set_colour(swatch, key):
            if not swatch.get_active():
                if picture.border[1] == key:
                    swatch.set_active(True)
                return
            edit.change(picture, border=(picture.border[0] or 5, key))
            for other_key, other in swatches.items():
                if other_key != key and other.get_active():
                    other.set_active(False)
        context = AppContext.from_environment()
        for key, label in PEN_COLOURS:
            swatch = InkSwatch(key, label, context=context)
            swatch.set_active(picture.border[1] == key)
            swatch.connect('toggled', set_colour, key)
            swatch.set_name('nt-picture-border-' + label.lower())
            colours.append(swatch)
            swatches[key] = swatch
        colours.set_sensitive(picture.border[0] > 0)
        panel.append(colours)
        for field, (title, words) in self.PICTURE_LEVELS.items():
            heading(title)
            choices(f'nt-picture-{field}', list(enumerate(words)), getattr(picture, field),
                    lambda value, f=field: edit.change(picture, **{f: value}))
        return panel

    def _label_menu_controls(self, names):
        for widget in _descendants(self):
            # Shared phone drawers create fresh menu rows. Name those actual
            # rows without renaming the anchor or other same-label controls.
            if isinstance(widget, Gtk.Button) and widget.get_accessible_role() in (
                    Gtk.AccessibleRole.MENU_ITEM, Gtk.AccessibleRole.MENU_ITEM_CHECKBOX):
                labels = [child.get_text() for child in _descendants(widget) if isinstance(child, Gtk.Label)]
                for label in labels:
                    if label in names:
                        widget.set_name(names[label])
                        break

    def _label_mark_controls(self):
        from luma_appkit import MarkPicker
        for widget in _descendants(self):
            if isinstance(widget, MarkPicker):
                widget.set_name('nt-mark-picker')
                for child in tuple(_children(widget.body)):
                    if isinstance(child, Gtk.ScrolledWindow) and not isinstance(child, ScrollView):
                        content = child.get_child()
                        before = child.get_prev_sibling()
                        if isinstance(content, Gtk.Viewport):
                            content = content.get_child()
                            child.get_child().set_child(None)
                        child.set_child(None)
                        widget.body.remove(child)
                        scroll = ScrollView(content, fade_top=True, fade_bottom=True,
                                            propagate_natural_height=True, max_content_height=220)
                        scroll.add_css_class('notes-mark-scroll')
                        widget.body.insert_child_after(scroll, before)
                for kind, button in widget.tabs.items():
                    button.set_name('nt-mark-tab-' + kind)
                    if not getattr(button, '_notes_mark_named', False):
                        button._notes_mark_named = True
                        button.connect('toggled', lambda _b: self._label_mark_controls())
                for button in widget.grid_buttons:
                    key = button.get_label() if widget.tab == 'emoji' else button.get_tooltip_text().replace(' ', '-')
                    button.set_name('nt-mark-choice-' + key)
                for button in _descendants(widget):
                    if (isinstance(button, Gtk.Button)
                            and button.get_accessible_role() == Gtk.AccessibleRole.RADIO
                            and button.get_tooltip_text()):
                        button.set_name('nt-mark-hue-' + button.get_tooltip_text().lower())
        return False

    def _page_mark_picker_opened(self, _button):
        self._page_mark_subject_id = self.current.id if self.current else None
        self._label_mark_controls()

    def _label_share_controls(self):
        sheet = self.share_sheet
        if sheet.mode_switch is not None:
            for key, button in sheet.mode_switch.buttons.items():
                button.set_name('nt-share-' + key)
        if sheet.invite is not None:
            sheet.invite.set_name('nt-share-query')
        role = 0
        for widget in _descendants(sheet):
            if isinstance(widget, Gtk.Button):
                if widget.has_css_class('lumaui-share-role'):
                    widget.set_name('nt-share-role-' + str(role))
                    role += 1
                    if not getattr(widget, '_notes_menu_named', False):
                        widget._notes_menu_named = True
                        widget.connect('clicked', lambda _b: self._label_menu_controls(
                            {'Can edit': 'nt-share-permission-edit', 'Can comment': 'nt-share-permission-comment',
                             'Can view': 'nt-share-permission-view', 'Remove': 'nt-share-permission-remove'}))
                elif widget.has_css_class('lumaui-share-link-picker'):
                    widget.set_name('nt-share-link-picker')
                    if not getattr(widget, '_notes_menu_named', False):
                        widget._notes_menu_named = True
                        widget.connect('clicked', lambda _b: self._label_menu_controls(
                            {'Only people with access': 'nt-share-access-off',
                             'Anyone with the link can view': 'nt-share-access-view',
                             'Anyone with the link can edit': 'nt-share-access-edit'}))
                elif widget.has_css_class('lumaui-share-chip'):
                    widget.set_name('nt-share-copy-link')
                elif widget.has_css_class('lumaui-share-suggestion'):
                    widget.set_name('nt-share-suggestion')
                elif widget.has_css_class('lumaui-share-tile'):
                    for child in _descendants(widget):
                        if isinstance(child, Gtk.Label) and child.has_css_class('lumaui-share-tile-label'):
                            widget.set_name('nt-share-target-' + child.get_text().lower().replace(' ', '-'))
        for key, button in getattr(sheet, 'action_buttons', {}).items():
            button.set_name('nt-share-action-' + key)
        return False

    def _pending_part(self, request):
        # TODO(kit-request): replace with the coordinator's semantic API.
        Toast.show(self.document_host, "This control is not available yet", kind="warning")

    def _reload_sidebar(self, select_id=None):
        self._reload_tree(select_id)
        if getattr(self, 'phone', False) and self.phone_page == 'list':
            self._render_phone_list()

    # The rows by note and folder. Reading them makes the whole list; what
    # only cares for rows on screen reads _rows_shown().
    @property
    def note_rows(self):
        self._finish_tree()
        return self._note_rows

    @note_rows.setter
    def note_rows(self, rows):
        self._note_rows = rows

    @property
    def folder_rows(self):
        self._finish_tree()
        return self._folder_rows

    @folder_rows.setter
    def folder_rows(self, rows):
        self._folder_rows = rows

    def _rows_shown(self):
        return self._note_rows, self._folder_rows

    def _finish_tree(self):
        if getattr(self, '_tree_fill', None) is not None:
            self._tree_fill.finish()

    def _update_row(self, note):
        if note.id not in self._tree_notes:
            return False
        self._tree_notes[note.id] = note  # for a row that is made later
        if note.id in self._note_rows:
            self._note_rows[note.id].update(note)
        return True

    def _select_row_for(self, note_id):
        self._tree_selected = note_id
        if note_id in self._tree_notes and note_id not in self._note_rows:
            self.sidebar_list.unselect_all()  # its row is selected when it is made
        else:
            super()._select_row_for(note_id)

    def _reload_tree(self, select_id=None):
        """The sidebar's list: rows are made as they come on screen (ScrollFill)."""
        self._tree_fill.clear()
        self.sidebar.clear()
        self.note_rows, self.folder_rows, self.folder_children = {}, {}, {}
        self._tree_notes, self._tree_places = {}, {}
        if self._deleted_tree():
            return
        makers = self._tree_makers(select_id)
        self._tree_fill.start(makers, first=self._tree_places.get(select_id, 0) + 1)

    def _tree_makers(self, select_id):
        """One call for each row, in order, that makes and appends it."""
        makers = []
        notes = self.store.list_notes(search=self.search.get_text())
        # Newly created notes lead their scope, as v70 nNew/NOTES.unshift.
        # Existing favorite/manual ordering is otherwise retained unchanged.
        notes = tuple(sorted(notes, key=lambda n: (0, n.sort_order) if n.sort_order < 0 else (1, 0)))
        parents = self.store.note_parents()
        self._tree_selected = select_id or (self.current.id if self.current else None)
        def note_row(note, **parts):
            self._tree_notes[note.id], self._tree_places[note.id] = note, len(makers)
            makers.append(lambda: self._append_note_row(
                self._tree_notes[note.id], nested=False,
                children=note.id in owners, **parts))
        owners = set(parents.values())
        if self.search.get_text():
            for note in notes:
                note_row(note)
            if not notes:
                hint = apply_type(Gtk.Label(label='No notes match.', xalign=0), 'body', muted=True)
                row = Gtk.ListBoxRow(selectable=False, activatable=False)
                row.set_child(hint)
                makers.append(lambda: self.sidebar_list.append(row))
            return makers
        pinned = [n for n in notes if n.favorite]
        if pinned:
            makers.append(lambda: append_section(self.sidebar, "Pinned"))
            for note in pinned:
                note_row(note, pinned=True)
        def heading():
            section = append_section(self.sidebar, "Notes", action=("plus", "New note", self.create_note))
            section.action_button.set_name('nt-new-note')
        makers.append(heading)
        children = {}
        for note in notes:
            if note.id in parents:
                children.setdefault(parents[note.id], []).append(note)
        folder_parents = self.store.folder_parents()
        def tree(folder_id, depth):
            items = self.store.root_items() if folder_id is None else (
                tuple(f for f in self.store.root_items() if isinstance(f, Folder) and folder_parents.get(f.id) == folder_id)
                + tuple(n for n in notes if n.folder_id == folder_id and n.id not in parents))
            for item in items:
                if isinstance(item, Folder):
                    if folder_parents.get(item.id) != folder_id:
                        continue
                    count = self._folder_count(item.id, notes)
                    makers.append(lambda item=item, count=count: folder_row(item, depth, count))
                    if item.expanded:
                        tree(item.id, depth + 1)
                        if not count and item.id not in folder_parents.values():
                            makers.append(lambda item=item: no_notes(item, depth))
                elif item.id not in shared_ids and not (self.fixture and self.store.raw_notes.get(item.id, {}).get("from")):
                    leaf(item, depth)
        def folder_row(item, depth, count):
            row = _TreeRow(item, self, depth=depth, folder=True, expanded=item.expanded,
                           mark=self._mark_value("folder", item.id), trail=count,
                           on_expand=lambda expanded: self._set_folder_expanded(item.id, expanded),
                           on_mark=lambda value: self._save_mark("folder", item.id, value))
            row.set_name("nt-folder-" + item.id)
            row.mark_button.set_name('nt-folder-mark-' + item.id)
            row.mark_button.connect('clicked', lambda _b: self._label_mark_controls())
            self._folder_rows[item.id] = row
            self.sidebar_list.append(row)
        def no_notes(item, depth):
            # An open folder with nothing in it says so, rather than looking unopened.
            from luma_appkit import rows_tokens
            hint = Gtk.ListBoxRow(selectable=False, activatable=False)
            hint.set_name('nt-folder-empty-' + item.id)
            label = apply_type(Gtk.Label(label='No notes', xalign=0), 'caption', muted=True)
            label.set_margin_start((depth + 1) * int(rows_tokens.value('nav_tree', 'indent')) + 12)
            hint.set_child(label)
            self.sidebar_list.append(hint)
        def leaf(note, depth):
            note_row(note, depth=depth)
            if "n" + note.id in self.open_nodes or not self.fixture:
                for child in children.get(note.id, ()):
                    leaf(child, depth + 1)
        shared_ids, invitations = set(), []
        if not self.fixture and not self.independent_account and self._collaboration_path().is_file():
            try:
                from .collaboration import CollaborationCache
                client = self._collaboration_client()
                if client is None:
                    raise LookupError('the Connect account is not known yet')
                cache = CollaborationCache(read_only=True)
                try:
                    shared_ids = {r['local_id'] for r in cache.mappings(client, 'note') if r['role'] not in ('owner', 'revoked')}
                    invitations = cache.db.execute('SELECT * FROM invitations WHERE hub=? AND device=? AND kind=?', (client.address, client.identity.device_id, 'note')).fetchall()
                finally:
                    cache.close()
            except Exception:
                pass
        tree(None, 0)
        if not notes:
            hint = Gtk.ListBoxRow(selectable=False, activatable=False)
            hint.set_name('nt-sidebar-empty')
            hint.set_child(apply_type(Gtk.Label(label='No notes yet', xalign=0), 'caption', muted=True))
            makers.append(lambda: self.sidebar_list.append(hint))
        shared = [n for n in notes if n.id in shared_ids or self.fixture and self.store.raw_notes.get(n.id, {}).get("from")]
        if shared:
            makers.append(lambda: append_section(self.sidebar, "Shared with me"))
            for note in shared:
                leaf(note, 0)
        if invitations:
            makers.append(lambda: append_section(self.sidebar, "Invitations"))
            def invited(invitation):
                row = SidebarRow("Shared " + invitation['kind'])
                row.connect('activate', lambda _row, invitation=dict(invitation), anchor=row: self._menu(CommandRegistry((CommandGroup(None, (
                        Command('collaboration.accept', 'Accept invitation', lambda: self._accept_collaboration(invitation, True), 'check'),
                        Command('collaboration.decline', 'Decline invitation', lambda: self._accept_collaboration(invitation, False), 'x'),
                    )),)), anchor))
                row.set_name('nt-collaboration-invitation')
                self.sidebar_list.append(row)
            makers.extend(lambda invitation=invitation: invited(invitation) for invitation in invitations)
        makers.append(self._append_deleted_entry)
        return makers

    def _accept_collaboration(self, invitation, accept):
        def worker():
            from .collaboration import CollaborationClient, sync_notes_collaboration
            try:
                CollaborationClient().operation(invitation['id'], 'accept', {'accept': accept})
                sync_notes_collaboration(store_path=self.store.path)
                error = None
            except Exception as failure:
                error = str(failure)
            GLib.idle_add(done, error)
        def done(error):
            if error:
                Toast.show(self.document_host, error, kind='error')
            else:
                self._reload_sidebar()
                self._take_change_from_elsewhere()
            return False
        Thread(target=worker, daemon=True, name='notes-accept-collaboration').start()

    def _collaboration_role(self, note_id):
        if self.fixture or self.independent_account:
            return 'owner'
        from .connect_sync import load_identity
        try:
            from .collaboration import CollaborationCache
            # Personal and revoked recoverable copies remain editable offline.
            # Only a current shared mapping needs current account metadata.
            path = self._collaboration_path()
            if not path.exists():
                return 'owner'
            local = CollaborationCache(read_only=True)
            try:
                shared = local.db.execute("SELECT 1 FROM documents WHERE kind='note' AND local_id=? AND role!='revoked' LIMIT 1", (note_id,)).fetchone()
            finally:
                local.close()
            if shared is None:
                return 'owner'
            if not self._sandboxed and load_identity() is None:
                return 'unknown'
            client = self._collaboration_client()
            if client is None:
                return 'unknown'  # asked off the main thread; applied again once known
            cache = CollaborationCache(read_only=True)
            try:
                return next((row['role'] for row in cache.mappings(client, 'note') if row['local_id'] == note_id), 'owner')
            finally:
                cache.close()
        except Exception:
            return 'unknown'

    def _can_edit_note_content(self, note_id):
        return (super()._can_edit_note_content(note_id)
                and self._collaboration_role(note_id) in ('owner', 'edit', 'revoked'))

    def _apply_collaboration_role(self):
        if self.deleted is not None:
            return
        role = self._collaboration_role(self.current.id) if self.current else 'owner'
        editable = role in ('owner', 'edit', 'revoked')
        self.editor.set_editable(editable)
        self.title_entry.set_editable(editable)
        self.format_toolbar.set_sensitive(editable)
        self._sync_draw_toggle()
        self._render_tools()
        self._refresh_collaboration_comments()

    def _refresh_collaboration_comments(self):
        if self.fixture or self.independent_account or not self.current or not hasattr(self, '_shared_comments'):
            return
        from .collaboration import CollaborationCache
        snapshot = None
        try:
            if not self._collaboration_path().is_file():
                raise LookupError('nothing has been shared')
            client = self._collaboration_client()
            if client is None:
                raise LookupError('the Connect account is not known yet')
            cache = CollaborationCache(read_only=True)
            try:
                mapping = next((r for r in cache.mappings(client, 'note') if r['local_id'] == self.current.id and r['role'] != 'revoked'), None)
                row = cache.db.execute('SELECT snapshot FROM snapshots WHERE id=?', (mapping['id'],)).fetchone() if mapping else None
                snapshot = json.loads(row[0]) if row else None
            finally:
                cache.close()
        except Exception:
            pass
        self._shared_comments.set_visible(snapshot is not None)
        if snapshot is None:
            return
        signature = (self.current.id, snapshot['role'], json.dumps(snapshot['comments'], sort_keys=True))
        if signature == getattr(self, '_shared_comments_signature', None):
            return
        self._shared_comments_signature = signature
        while child := self._shared_comments.get_first_child():
            self._shared_comments.remove(child)
        from luma_appkit import TextField, TextButton
        from .collaboration import public_name
        heading = Gtk.Label(label='Comments', xalign=0)
        apply_type(heading, 'label')
        self._shared_comments.append(heading)
        members = {m['account']: public_name(m) for m in snapshot['members']}
        for comment in snapshot['comments']:
            author = members.get(comment['account'], 'Luma user')
            words = Gtk.Label(label=author + '\n' + comment['body'], xalign=0, wrap=True, selectable=True)
            self._shared_comments.append(words)
        note_id, document_id = self.current.id, snapshot['id']
        composer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        field = TextField('Comment', placeholder='Add a comment', value=self._shared_comment_drafts.get(note_id, ''),
                          on_changed=lambda value: self._shared_comment_drafts.__setitem__(note_id, value))
        field.set_hexpand(True)
        field.set_name('nt-shared-comment')
        def submit(*_):
            body = field.text.strip()
            if not body or getattr(self, '_shared_comment_sending', False):
                return
            self._shared_comment_sending = True
            def worker():
                try:
                    from .collaboration import CollaborationClient
                    client = CollaborationClient()
                    client.operation(document_id, 'comments', {'id': str(uuid.uuid4()), 'body': body})
                    latest = client.read(document_id)
                    cache = CollaborationCache()
                    try: cache.remember_snapshot(client, latest)
                    finally: cache.close()
                    error = None
                except Exception as failure:
                    error = str(failure)
                GLib.idle_add(done, error)
            def done(error):
                self._shared_comment_sending = False
                if getattr(self, '_closed', False):
                    return False
                if error:
                    Toast.show(self.document_host, error, kind='error')
                else:
                    if self._shared_comment_drafts.get(note_id, '').strip() == body:
                        self._shared_comment_drafts.pop(note_id, None)
                    self._shared_comments_signature = None
                    self._refresh_collaboration_comments()
                return False
            Thread(target=worker, daemon=True, name='notes-shared-comment').start()
        field.entry.connect('activate', submit)
        composer.append(field)
        composer.append(TextButton('Send', on_click=submit))
        composer.set_sensitive(snapshot['role'] in ('owner', 'edit', 'comment'))
        self._shared_comments.append(composer)

    def _append_note_row(self, note, *, nested, children, depth=0, pinned=False):
        children = children and not pinned
        search = bool(self.search.get_text())
        raw = self.store.raw_notes.get(note.id, {}) if self.fixture else {}
        people = self._fixture_people() if self.fixture else {}
        shares = raw.get('share', [])
        row = _TreeRow(note, self, depth=depth, draggable=not search,
                       lead=RowLead.mark(MarkValue('dot', self.store.folder_meta.get(note.folder_id, {}).get('hue', 20))) if search and self.fixture else None,
                       mark=None if search else self._mark_value('note', note.id),
                       expanded=('n' + note.id in self.open_nodes) if children and not search else None,
                       on_expand=lambda expanded: self._set_note_expanded(note.id, expanded),
                       on_mark=lambda value: self._save_mark('note', note.id, value),
                       meta=raw.get('at', '').replace('Today, ', '') if search else '',
                       subtitle=(' '.join(note.body.replace('\ufffc', '').split())[:80] or 'No text yet') if search else '',
                       trail=AvatarStack([people[k] for k in shares], size='row') if shares else None)
        row.set_name("nt-note-" + note.id)
        if row.mark_button is not None:
            row.mark_button.set_name('nt-note-mark-' + note.id)
            row.mark_button.connect('clicked', lambda _b: self._label_mark_controls())
        self._note_rows[note.id] = row
        self.sidebar_list.append(row)
        if note.id == self._tree_selected:
            self.sidebar_list.select_row(row)
        return row

    def _create_folder_from_values(self, name, hue, parent_id=None):
        # Called only by the new-folder form's Create action.
        if parent_id is not None:
            self.store.get_folder(parent_id)
        folder = self.store.create_folder(name.strip() or 'New folder', parent_id=parent_id,
                                          mark={'kind': 'dot', 'hue': hue})
        if parent_id is not None:
            self.store.set_folder_expanded(parent_id, True)
        self.store.set_folder_expanded(folder.id, True)
        self._reload_sidebar()
        Toast.show(self.document_host, f'Created “{folder.name}”')
        return folder

    def _folder_count(self, folder_id, notes):
        parents = self.store.folder_parents()
        def inside(fid):
            while fid:
                if fid == folder_id:
                    return True
                fid = parents.get(fid)
            return False
        return sum(inside(note.folder_id) for note in notes)

    def _set_note_expanded(self, note_id, expanded):
        (self.open_nodes.add if expanded else self.open_nodes.discard)('n' + note_id)
        self._reload_sidebar()

    def _mark_value(self, kind, item_id):
        saved = self.store.get_mark(kind, item_id)
        if not saved:
            hue = self.store.folder_meta.get(item_id, {}).get('hue', 220) if self.fixture and kind == 'folder' else ('grey' if kind == 'note' else 220)
            saved = {'kind': 'dot' if kind == 'folder' else 'icon', 'hue': hue, 'value': 'file-text'}
        hue = saved['hue']
        return MarkValue(saved['kind'], hue, icon=saved.get('value') if saved['kind'] == 'icon' else None,
                         emoji=saved.get('value') if saved['kind'] == 'emoji' else None)

    def _save_mark(self, kind, item_id, value):
        if item_id is None:
            return
        saved = dict(self.store.get_mark(kind, item_id) or {})
        hue = 'grey' if value.hue == 'grey' else _HUES.get(value.hue, value.hue)
        if kind == 'folder':
            # v70 keeps FOLD's last colour when the mark becomes Grey or emoji.
            # Retain it in the same backed-up mark metadata, across restarts.
            saved['folder_hue'] = hue if value.kind != 'emoji' and hue != 'grey' else self._folder_hue(item_id)
        saved.update(kind=value.kind, hue=hue, value=value.icon or value.emoji or '')
        try:
            self.store.set_mark(kind, item_id, saved)
        except (KeyError, ValueError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not save mark: ' + str(error), kind='error')
            self._reload_sidebar()
            self._render_subject()
            return
        self._reload_sidebar()
        self._render_subject()

    def _folder_hue(self, folder_id):
        saved = self.store.get_mark('folder', folder_id) if folder_id else None
        if saved:
            if 'folder_hue' in saved:
                return saved['folder_hue']
            if saved['hue'] != 'grey':
                return saved['hue']
        return self.store.folder_meta.get(folder_id, {}).get('hue', 220) if self.fixture else 220

    def _root_owner(self, row):
        owner = super()._root_owner(row)
        if owner.startswith('folder:'):
            folder_id = owner.split(':', 1)[1]
            parents = self.store.folder_parents()
            while parents.get(folder_id):
                folder_id = parents[folder_id]
            return 'folder:' + folder_id
        return owner

    def _tree_can_drop(self, row, value, where):
        if not isinstance(value, str) or ':' not in value:
            return False
        kind, moving_id = value.split(':', 1)
        target = row.folder if row.is_folder else row.note
        if kind == 'folder':
            if not row.is_folder or moving_id == target.id:
                return False
            try:
                self.store.get_folder(moving_id)
            except KeyError:
                return False
            parents = self.store.folder_parents()
            ancestor = target.id if where == 'inside' else parents.get(target.id)
            while ancestor:
                if ancestor == moving_id:
                    return False
                ancestor = parents.get(ancestor)
            return True
        fraction = {'before': .1, 'inside': .5, 'after': .9}[where]
        return self._sidebar_drop_plan(row, value, max(1, row.get_height()) * fraction, 30) is not None

    def _tree_drop(self, row, value, where):
        if not isinstance(value, str) or ":" not in value:
            return False
        if not self._can_leave_document():
            return False
        if value.startswith('folder:') and hasattr(row, 'folder'):
            folder_id = value.split(':', 1)[1]
            try:
                if where == 'inside':
                    self.store.move_folder(folder_id, row.folder.id, expand_parent=True)
                else:
                    parents = self.store.folder_parents()
                    parent = parents.get(row.folder.id)
                    siblings = [item for item in self.store.root_items()
                                if isinstance(item, Folder) and parents.get(item.id) == parent
                                and item.id != folder_id]
                    index = next(i for i, item in enumerate(siblings) if item.id == row.folder.id)
                    index += int(where == 'after')
                    before = self.store.root_key(siblings[index]) if index < len(siblings) else None
                    self.store.move_folder(folder_id, parent, root_before=before)
            except (KeyError, ValueError, OSError, sqlite3.Error) as error:
                Toast.show(self.document_host, 'Could not move folder: ' + str(error), kind='error')
                return False
            self._reload_sidebar()
            if self.current:
                self._render_subject()
            return True
        fraction = {'before': .1, 'inside': .5, 'after': .9}[where]
        return self._sidebar_drop(row, value, 30, max(1, row.get_height()) * fraction)

    def _sidebar_drop(self, row, value, x, y):
        try:
            return super()._sidebar_drop(row, value, x, y)
        except (KeyError, OSError) as error:
            Toast.show(self.document_host, 'Could not move: ' + str(error), kind='error')
            return False

    def _blank_root_drop(self, _target, value, _x, y):
        # Row drops belong to SidebarRow. Empty space retains the existing
        # top-level move behavior without adding a visual boundary row.
        row = self.sidebar_list.get_row_at_y(int(y))
        if isinstance(row, _TreeRow) or not isinstance(value, str):
            return False
        kind, separator, item_id = value.partition(':')
        if not separator or kind not in ('note', 'folder'):
            return False
        if not self._can_leave_document():
            return False
        try:
            if kind == 'folder':
                self.store.get_folder(item_id)
            else:
                self.store.get_note(item_id)
            self._place_at_root(kind, item_id, None)
        except (KeyError, ValueError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not move: ' + str(error), kind='error')
            return False
        return True

    def _place_at_root(self, kind, item_id, before):
        if not self._can_leave_document():
            return
        if kind == 'folder':
            self.store.move_folder(item_id, None, root_before=before)
            self._reload_sidebar()
        else:
            super()._place_at_root(kind, item_id, before)
        if self.current:
            self._render_subject()

    def move_note(self, note_id, folder_id, before_id, *, parent_id=None):
        moving_ids = self.store.descendants(note_id) | {note_id}
        if self.current and self.current.id in moving_ids and not self._can_leave_document():
            return
        super().move_note(note_id, folder_id, before_id, parent_id=parent_id)
        if self.current:
            self._render_subject()

    def _set_folder_expanded(self, folder_id, expanded):
        self.store.set_folder_expanded(folder_id, expanded)
        self._reload_sidebar()
        # The folder just opened or closed stays the chosen row; the open page's row is not chosen back.
        if (row := self.folder_rows.get(folder_id)) is not None:
            self.sidebar_list.select_row(row)

    def _row_activated(self, list_box, row):
        if self._deleted_row_activated(row):
            return
        if not getattr(row, 'is_folder', False):
            return super()._row_activated(list_box, row)
        # A folder opens or closes once per activation. The kit row already toggles itself on the
        # keyboard's activate; a click or tap reaches only here, after the double-click time (a double
        # click renames instead).
        self.current_folder = row.folder.id
        self.cancel_folder_toggle()
        try:
            expanded = self.store.get_folder(row.folder.id).expanded
        except KeyError:
            return
        self._folder_toggle_source = GLib.timeout_add(_double_click_ms(), self._toggle_folder_once,
                                                      row.folder.id, expanded)

    def _toggle_folder_once(self, folder_id, expanded):
        self._folder_toggle_source = 0
        row = self.folder_rows.get(folder_id)
        try:
            now = self.store.get_folder(folder_id).expanded
        except KeyError:
            return GLib.SOURCE_REMOVE
        if row is not None and not row.is_renaming() and now == expanded:
            self._set_folder_expanded(folder_id, not expanded)
        return GLib.SOURCE_REMOVE

    def sidebar_commands(self):
        """Blank sidebar space (secondary click, pen button)."""
        return CommandRegistry((CommandGroup(None, (
            Command('notes.new', 'New note', self.create_note, 'square-pen'),
            Command('folders.new', 'New folder', self._new_folder_form, 'folder-plus'),
        )),))

    def _sidebar_context(self, gesture, _press, x, y):
        if y is None or self.deleted is not None:
            return False   # the Menu key goes to the focused row's own menu
        row = self.sidebar_list.get_row_at_y(int(y))
        if row is not None and row.get_visible() and isinstance(row, _TreeRow):
            return False   # a page or folder row has its own menu
        if gesture is not None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.show_menu(self.sidebar_commands(), self.sidebar_list, x, y)
        return True

    def _can_leave_document(self):
        self._flush_save()
        # A vanished row can fail without scheduling the ordinary disk retry.
        # Retry an unscheduled draft, then require actual saved-state equality.
        if self._has_local_edits() and not self.save_source:
            self._save()
        if self._has_local_edits():
            if self.save_status.error is None:
                self.save_status.failed('The note could not be saved. Your edits remain here.')
            return False
        return self.save_status.error is None

    def _open_note(self, note):
        if not self._can_leave_document():
            return False
        self._leave_deleted()
        self._document_selection = False
        super()._open_note(note)
        self.body_scroll.set_visible(True)
        self._render_tools()
        self._render_subject()
        self._apply_collaboration_role()
        return True

    def _key_pressed(self, controller, keyval, keycode, state):
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            if self.current is not None and self._can_leave_document():
                Toast.show(self.document_host, 'Saved “' + self.current.display_title + '”', kind='saved')
            return True
        return super()._key_pressed(controller, keyval, keycode, state)

    def _delete_specific(self, note):
        if self.current and self.current.id == note.id and not self._can_leave_document():
            return
        super()._delete_specific(note)

    def _undo_delete(self, note_id):
        if not self._can_leave_document():
            return
        try:
            note = self.store.restore_note(note_id)
            folder_id = note.folder_id
            folder_parents = self.store.folder_parents()
            while folder_id:
                self.store.set_folder_expanded(folder_id, True)
                folder_id = folder_parents.get(folder_id)
            parent_id = self.store.parent_of(note_id)
            while parent_id:
                self.open_nodes.add('n' + parent_id)
                parent_id = self.store.parent_of(parent_id)
        except (KeyError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not restore note: ' + str(error), kind='error')
            return
        self.search.set_text('')
        self._reload_sidebar(select_id=note_id)
        self._open_note(note)
        self._refresh_semantics()
        Toast.show(self.document_host, 'Restored “' + note.display_title + '”', kind='undone')

    def _show_empty(self):
        if self._keep_typed_in_sight():
            return
        super()._show_empty()
        # A hidden canvas does not hide its expanding scroller. Leaving the
        # scroller here steals the empty state's space and pushes it down.
        self.body_scroll.set_visible(False)
        self.format_toolbar.hide_bar()
        if self.corner is not None:
            self.document_host.remove_overlay(self.corner)
            self.corner = None
        self.draw_toggle = None
        self.light.set_visible(False)
        self.grain.set_visible(False)

    def note_commands(self, note):
        def current_action(callback):
            if self._open_note(self.store.get_note(note.id)):
                callback()
        return CommandRegistry((CommandGroup(None, (
            Command('note.pin', 'Unpin' if note.favorite else 'Pin',
                    lambda: self._favorite_note(note), 'pin'),
            Command('note.new-inside', 'New note inside',
                    lambda: current_action(self._new_inside), 'plus'),
            Command('note.share', 'Share…',
                    lambda: current_action(lambda: self._share(self.corner.controls['share'])), 'users'),
            Command('note.move', 'Move to folder', lambda: current_action(self._move_menu), 'file-text'),
            Command('note.duplicate', 'Duplicate', lambda: self._duplicate_specific(note), 'copy'),
        )), CommandGroup(None, (
            Command('note.delete', 'Delete', lambda: self._delete_specific(note), 'trash-2', destructive=True),
        ))))

    def folder_commands(self, folder):
        return CommandRegistry((CommandGroup(folder.name, (
            Command('folder.new-note', 'New note here', lambda: self._new_in_folder(folder), 'plus'),
        )), CommandGroup(None, (
            Command('folder.delete', 'Delete folder', lambda: self._delete_folder(folder), 'trash-2', destructive=True),
        ))))

    def create_folder(self):
        # Legacy callers still reach this command; the current UI creates
        # pages, which can contain other pages when someone wants a group.
        self.create_note()

    def create_note(self):
        self._create_note_in_folder(None)

    def _new_in_folder(self, folder):
        self._create_note_in_folder(folder.id)

    def _create_note_in_folder(self, folder_id):
        if not self._can_leave_document():
            return
        try:
            note = self.store.create_note(folder_id=folder_id, first=True)
        except (KeyError, ValueError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not create page: ' + str(error), kind='error')
            return
        self.search.set_text('')
        self._reload_sidebar(select_id=note.id)
        self._open_note(note)
        if self.phone:
            self.phone_page = 'note'
            self._show_phone_page()
        self._refresh_semantics()
        self.title_entry.grab_focus()

    def _duplicate_specific(self, source, *, notify=True):
        if not self._can_leave_document():
            return
        source = self.store.get_note(source.id)
        parent_id = self.store.parent_of(source.id)
        title = f'{source.title} copy' if source.title else ''
        try:
            from .notes_ink import runs_with_own_layer
            duplicate = self.store.create_note(folder_id=source.folder_id, title=title,
                                               parent_id=parent_id, first=True, body=source.body,
                                               runs=runs_with_own_layer(source.runs, self._ink_directory()))
        except (KeyError, ValueError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not duplicate: ' + str(error), kind='error')
            return None
        if self.fixture:
            raw = dict(self.store.raw_notes.get(source.id, {}))
            raw.update(t=title, pinned=False, live=None, at='Just now')
            self.store.raw_notes[duplicate.id] = raw
        if parent_id is not None:
            self.open_nodes.add('n' + parent_id)
        self._reload_sidebar(select_id=duplicate.id)
        self._open_note(duplicate)
        if notify:
            Toast.show(self.document_host, 'Duplicated')
        return duplicate

    def _new_folder_form(self, parent_id=None):
        from luma_appkit import TextField
        from luma_appkit.action_center import make_control
        from luma_appkit.rows_menu import MenuSection
        field = TextField('Folder name', placeholder='Folder name',
                          value=os.environ.get('LUMA_NOTES_FOLDER_NAME', '') if self.fixture else '')
        hue = [150]
        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        form.append(field)
        def create():
            try:
                self._create_folder_from_values(field.text, hue[0], parent_id)
            except (KeyError, ValueError, OSError, sqlite3.Error) as error:
                Toast.show(self.document_host, str(error), kind='error')
                return
            menu.close()
        actions = Gtk.Box(halign=Gtk.Align.END)
        create_button = make_control(BarAction('', 'Create', primary=True, on_activate=create))
        create_button.set_name('nt-folder-create')
        actions.append(create_button)
        form.append(actions)
        title = 'New folder' + (' in ' + self.store.get_folder(parent_id).name if parent_id else '')
        # Custom content, deliberately: the standard menu's card and placement around a form.
        menu = ContextMenu([MenuSection(form, label=title)], label=title)
        menu.set_name('nt-new-folder-menu')
        field.entry.set_name('nt-folder-name')
        field.entry.connect('activate', lambda _entry: create())
        menu.popup(self.foot, edge=EDGE_MARGIN)
        field.grab_focus()
        self.folder_form = menu

    def _reload_open_note(self, stored):
        super()._reload_open_note(stored)
        self._render_subject()

    def _light_page(self, note):
        """The note's light and grain, in its folder's colour."""
        plain = getattr(getattr(self.page, 'ink', None), 'paper_tone', None) is None   # a coloured paper: no light
        self.light.set_visible(plain)
        self.grain.set_visible(plain)
        tone = {"launch": "create", "press": "create", "personal": "work", "recipes": "play", "ideas": "media"}.get(note.folder_id, "tools")
        if self.fixture:
            self.light.set_source(hue=self._folder_hue(note.folder_id) if note.folder_id else 20)
        else:
            mark = self.store.get_mark('folder', note.folder_id) if note.folder_id else None
            self.light.set_source(hue=self._folder_hue(note.folder_id)) if mark else self.light.set_source(tone=tone)

    def _render_subject(self):
        if self.current is not None:
            self.page.check_hue = self._folder_hue(self.current.folder_id)
        note = self.current
        if note is None:
            return
        self._light_page(note)
        raw = self.store.raw_notes.get(note.id, {}) if self.fixture else {}
        if self.fixture:
            self.page.clear_collaborators()
            if peer := self.store.people.get(raw.get("live")):
                body = self.buffer.get_text(*self.buffer.get_bounds(), True).rstrip("\n")
                self.page.set_collaborator(raw["live"], name=peer["n"].split()[0],
                                           hue=peer["h"], offset=len(body))
        self.mark.mark.set_value(self._mark_value("note", note.id))
        chosen = self.store.get_mark("note", note.id) is not None
        if self._page_mark_kind:
            self.mark.set_empty(not chosen)
        # v71 phone: no empty "Add icon" slot; a chosen icon still shows above the title.
        self.mark.set_visible(chosen if self.phone else self._page_mark_kind or chosen)
        self.mark_slot.set_visible(chosen or not self.phone)
        self.mark_slot.set_margin_bottom(8 if chosen else 6)
        # v71 phone: the title island says the folder and the edited time, so the meta row goes.
        self.meta.set_visible(not self.phone)
        _clear(self.meta)
        path = []
        folder_id = note.folder_id
        while folder_id:
            folder = self.store.get_folder(folder_id)
            path.insert(0, folder.name)
            folder_id = self.store.folder_parents().get(folder_id)
        from luma_appkit import FolderPath, TrailCrumb
        if path:
            chip = FolderPath(path, mark=self._mark_value('folder', note.folder_id),
                              on_activate=lambda: self._move_menu(chip))
            chip.set_name('nt-folder-path')
            self.meta.append(chip)
        elif raw.get("from"):
            self.meta.append(apply_type(Gtk.Label(label="From " + self.store.people[raw["from"]]["n"].split()[0]), "caption"))
        ancestors = []
        parent_id = self.store.parent_of(note.id)
        while parent_id:
            parent = self.store.get_note(parent_id)
            ancestors.insert(0, parent)
            parent_id = self.store.parent_of(parent_id)
        for parent in ancestors:
            crumb = TrailCrumb(parent.display_title, on_activate=lambda n=parent: self._open_note(n))
            crumb.button.set_name('nt-ancestor-' + parent.id)
            self.meta.append(crumb)
        stamp = raw.get("at", note.modified_at)
        if not raw:
            from datetime import datetime
            try:
                edited = datetime.fromisoformat(stamp).astimezone()
                now = datetime.now().astimezone()
                stamp = ('just now' if (now - edited).total_seconds() < 60 else
                         'today at ' + edited.strftime('%-I:%M %p') if edited.date() == now.date() else
                         edited.strftime('%b %-d'))
            except ValueError:
                pass
        elif raw.get('live') and os.environ.get('LUMA_NOTES_LIVE_SETTLED') == '1':
            stamp = 'just now'
        label = "Edited " + stamp.replace("Today, ", "today at ").replace("Yesterday", "yesterday")
        self.edited_label = apply_type(Gtk.Label(label=label, xalign=0), "caption")
        self.meta.append(self.edited_label)
        _clear(self.kids)
        children = [n for n in self.store.list_notes() if self.store.parent_of(n.id) == note.id]
        if children:
            self.kids.append(apply_type(Gtk.Label(label="Inside this note", xalign=0, margin_bottom=8), "label"))
            for child in children:
                snippet = ' '.join(child.plain_text.replace('\ufffc', '').split())[:90]
                preview = NoteCard(child.title, snippet,
                                      on_activate=lambda n=child: self._open_note(n))
                preview.set_name("nt-child-" + child.id)
                self.kids.append(preview)
        add = AddRow("New note inside", icon="plus", appearance="document", on_activate=self._new_inside)
        add.set_name("nt-new-inside")
        self.kids.append(add)
        if self.corner is not None:
            self.document_host.remove_overlay(self.corner)
        more = CommandRegistry((CommandGroup(None, (
            Command("note.move", "Move to folder", self._move_menu, "folder"),
            Command("note.duplicate", "Duplicate", self.duplicate_note, "copy"),
            Command("note.export", "Export as Markdown", lambda: self._export_note(self.current), "download"),
            Command("note.write", "Open in Write", self._open_in_write, "file-text"),
        )), CommandGroup(None, (Command("note.delete", "Delete note", self.delete_current, "trash-2", destructive=True),))))
        presence = None
        if self.fixture:
            people = self._fixture_people()
            keys = [raw['from']] if raw.get('from') else raw.get('share', [])
            if keys:
                from luma_appkit import PresenceChip
                label = ('Shared by ' + people[raw['from']].name if raw.get('from') else
                         'Shared with ' + ' and '.join(people[k].name.split()[0] for k in keys))
                status = people[raw['live']].name.split()[0] + ' is here' if raw.get('live') else None
                presence = PresenceChip([people[k] for k in keys], label=label, status=status,
                                        on_activate=self._share)
                presence.set_name('nt-presence')
        elif (live := self.live.active() if getattr(self, 'live', None) is not None else None) is not None and live.carets:
            # This page open live on the person's other devices: their names, as their carets say them.
            from luma_appkit import PresenceChip
            here = [Person(c['name'], hue=c['hue'], online=True) for c in live.carets.values()]
            names = ' and '.join(c['name'] for c in live.carets.values())
            presence = PresenceChip(here, label='Open on ' + names,
                                    status=(names + ' is here') if len(here) == 1 else 'Here now',
                                    on_activate=self._share)
            presence.set_name('nt-presence')
        from luma_appkit import ModeSwitch
        self.layout_switch = ModeSwitch(self.LAYOUT_MODES, current=self.page.ink.layout,
                                        on_change=self._set_ink_layout, label='Layout')
        self.layout_switch.set_name('nt-layout')
        self.corner = CornerPill(modes=self.layout_switch, people=presence, share=self._share,
                                 states=[("pen-line", "Draw", self.page.ink.tools_shown(), self._draw_toggled),
                                         ("pin", "Unpin" if note.favorite else "Pin", note.favorite,
                                          lambda _active: self._favorite_note(self.current))], more=more, labelled=True)
        self.corner.set_name("nt-corner")
        # Draw or type, whatever the pointer: always here while a note is open (the pen only wakes it sooner).
        self.draw_toggle = self.corner.controls["states.0"]
        self.draw_toggle.set_name("nt-draw")
        self._sync_draw_toggle()
        # v71 phone: the title island replaces the corner (faces, Share, Pin and ⋯ live in it).
        self.corner.set_visible(not self.phone)
        self.corner.controls["more"].set_name("nt-more")
        self.corner.controls["more"].connect("clicked", lambda _b: self._label_menu_controls(
            {command.label: "nt-command-" + command.id.replace(".", "-")
             for group in more.visible_groups() for command in group.commands}))
        self.corner.controls["share"].set_name("nt-share")
        self.document_host.add_overlay(self.corner)
        self.document_host.set_measure_overlay(self.corner, False)
        self._render_phone_island()

    def _favorite_note(self, note):
        super()._favorite_note(note)
        if self.current:
            self._render_subject()

    def live_peers(self, live):
        if self.current is not None and self.current.id == live.note_id:
            self._render_subject()

    def _delete_folder(self, folder):
        """Delete folder: its pages, and those of the folders in it, go to Recently Deleted and the
        folders go; Undo puts both back."""
        if not self._can_leave_document():
            return
        parents = self.store.folder_parents()

        def inside(folder_id):
            while folder_id:
                if folder_id == folder.id:
                    return True
                folder_id = parents.get(folder_id)
            return False
        leaving = self.current is not None and inside(self.current.folder_id)
        if leaving:
            self._leave_live_page()
        try:
            trashed = self.store.trash_folder(folder.id)
        except (KeyError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not delete folder: ' + str(error), kind='error')
            return
        if self.current_folder in trashed['folder_ids']:
            self.current_folder = None
        if leaving:
            self._page_note_id = None
            self.current = None
            self._reload_sidebar()
            replacement = next(iter(self.store.list_notes()), None)
            if replacement is not None:
                self._open_note(replacement)
            else:
                self.loading = True
                self.title_entry.set_text('')
                self.page.clear()
                self.loading = False
                self._show_empty()
        else:
            self._reload_sidebar()
            if self.current:
                self.current = self.store.get_note(self.current.id)
                self._render_subject()
        self._refresh_semantics()
        Toast.show(self.document_host, 'Deleted “' + folder.name + '”', kind='deleted',
                   undo=lambda: self._undo_delete_folder(trashed))

    def _undo_delete_folder(self, trashed):
        if not self._can_leave_document():
            return
        try:
            self.store.restore_trashed_folder(trashed)
        except (KeyError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not restore folder: ' + str(error), kind='error')
            return
        self._reload_sidebar()
        if self.current is None and (first := next(iter(self.store.list_notes()), None)) is not None:
            self._open_note(first)
        self._refresh_semantics()

    def _key_pressed(self, controller, keyval, keycode, state):
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            if self.current is not None and self._can_leave_document():
                Toast.show(self.document_host, 'Saved “' + self.current.display_title + '”', kind='saved')
            return True
        if self._deleted_key(keyval):
            return True
        return super()._key_pressed(controller, keyval, keycode, state)

    def _delete_specific(self, note):
        if self.current and self.current.id == note.id and not self._can_leave_document():
            return
        leaving = self.phone and self.current is not None and self.current.id == note.id
        super()._delete_specific(note)
        if leaving:
            self.phone_page = 'list'
            self._show_phone_page()

    def _move_menu(self, anchor=None):
        """Move to folder (v71 `data-nmove`): the folders, indented, the current one checked."""
        if self.current is None:
            return None
        subject_id, current = self.current.id, self.current.folder_id
        parents = self.store.folder_parents()
        folders = []

        def tree(parent, depth):
            for folder in self.store.list_folders():
                if parents.get(folder.id) == parent:
                    folders.append((folder, depth))
                    tree(folder.id, depth + 1)
        tree(None, 0)
        move = lambda fid: self.move_note(subject_id, fid, None)
        if self.phone:
            # v71 phone: Move grows the writing bar into the folders.
            from luma_appkit import PanelRow, panel_list
            rows = []
            for folder, depth in folders:
                row = PanelRow(folder.name, lead=Mark(value=MarkValue('dot', self._folder_hue(folder.id))),
                               selected=folder.id == current, on_activate=lambda f=folder.id: move(f))
                row.set_name("nt-move-" + folder.id)
                row.set_margin_start(20 * depth)
                rows.append(row)
            back = PanelRow('Move to', icon='chevron-left', on_activate=self._phone_more, closes=False)
            panel = panel_list([back] + rows, label='Move to folder')
            panel.set_name('nt-move-menu')
            self.format_toolbar.grow('move', panel)
            return panel
        rows = ['Move to'] + [ContextItem(('\u2003' * depth) + folder.name, icon='folder', checked=folder.id == current,
                                          name='nt-move-' + folder.id, on_activate=lambda f=folder.id: move(f))
                              for folder, depth in folders]
        menu = ContextMenu(rows, label='Move to folder')
        menu.popup(anchor or self.corner.controls['more'], edge=EDGE_MARGIN)
        menu.set_name('nt-move-menu')
        return menu

    def _move_inside_page(self, note_id, parent):
        self.open_nodes.add('n' + parent.id)
        self.move_note(note_id, parent.folder_id, None, parent_id=parent.id)

    def _fixture_people(self):
        if hasattr(self, '_people'):
            return self._people
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf
        self._people = {}
        for key, raw in self.store.people.items():
            picture = None
            if face := raw.get('face'):
                asset, fx, fy, zoom = face
                path = self.store.path.parent / 'notes-v70' / (asset + '.webp')
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
                size = max(1, round(pixbuf.get_width() / zoom))
                x = max(0, min(pixbuf.get_width() - size, round(fx * pixbuf.get_width() - size / 2)))
                y = max(0, min(pixbuf.get_height() - size, round(fy * pixbuf.get_height() - size / 2)))
                picture = Gdk.Texture.new_for_pixbuf(pixbuf.new_subpixbuf(x, y, size, size))
            # v70's account is Nick (initial N); ShareSheet labels its owner
            # row "You" independently from the person's identity.
            name = 'Nick' if key == 'me' else raw['n']
            self._people[key] = Person(name, phone=raw.get('phone', ''), username=raw.get('u') or '',
                                       online=raw.get('on', False), hue=raw.get('h'), picture=picture)
        return self._people

    def _share(self, anchor):
        if self.current is None:
            return
        if not self._can_leave_document():
            return
        title = self.current.display_title
        subject = self.current
        if self.fixture:
            people = self._fixture_people()
            state = self.fixture_sharing.setdefault(self.current.id, {
                'collaborators': [Collaborator(people['PR'], 'edit'), Collaborator(people['NF'], 'comment')],
                'link_access': 'off', 'link_for': 'people',
            })
            count = len(state['collaborators'])
            recent = [people[k] for k in ('PR', 'NF', 'TH', 'SK', 'AR', 'AC', 'JK', 'ZM')]
            self.share_sheet = ShareSheet.present(
                anchor, document=ShareSubject(title, f'Notes · you and {count} others' if count else 'Notes · only you',
                                               kind='doc', icon='org.projectluma.Notes', share_link_available=True),
                targets=self._fixture_share_targets(title), people=recent, owner=people['me'], choices=('work-together', 'send-copy'),
                collaborators=state['collaborators'], link_access=state['link_access'], link_for=state['link_for'],
                suggest=lambda query: [p for p in recent if query.lower().lstrip('@') in (p.name + ' ' + p.username).lower()],
                on_choice=lambda choice, value: self._fixture_share_choice(state, choice, value, title=title))
        else:
            from .connect_sync import ConnectError, load_identity
            try:
                connected = not self.independent_account and load_identity() is not None
            except ConnectError:
                connected = False
                Toast.show(anchor, 'Live sharing is unavailable. Send a copy or retry when Connect is available.', kind='warning')
            if connected:
                from .collaboration import note_content
                from .collaboration_ui import NativeCollaborationShare
                try:
                    content = note_content(subject)
                except Exception as error:
                    Toast.show(anchor, str(error), kind='warning')
                else:
                    self._collaboration_share = NativeCollaborationShare(self, anchor, title=title, kind='note',
                        local_id=subject.id, content=content,
                        copy_choice=lambda choice, value: self._share_copy_choice(subject, choice, value))
                    return
            from luma_appkit import ShareTarget, installed_targets
            document = ShareSubject(title, 'Notes', kind='doc', icon='org.projectluma.Notes',
                                    mime_type='text/markdown', share_link_available=False)
            targets = [ShareTarget('notes', 'Notes', 'org.projectluma.Notes')]
            targets.extend(target for target in installed_targets(document) if target.key != 'notes')
            self.share_sheet = ShareSheet.present(
                anchor, document=document,
                choices=('send-copy',), targets=targets,
                on_choice=lambda choice, value: self._share_copy_choice(subject, choice, value))
        self.share_sheet.set_name('nt-share-sheet')
        self._label_share_controls()
        if self.share_sheet.mode_switch is not None:
            for button in self.share_sheet.mode_switch.buttons.values():
                button.connect('toggled', lambda _b: self._label_share_controls())
        if self.fixture and (query := os.environ.get('LUMA_NOTES_SHARE_QUERY')):
            self.share_sheet.invite.set_text(query)
            self._label_share_controls()

    @staticmethod
    def _fixture_share_targets(title):
        from luma_appkit.bar_share import default_targets
        return default_targets(ShareSubject(title, 'Notes', kind='doc', icon='org.projectluma.Notes'))

    def _fixture_share_choice(self, state, choice, value, *, title=None):
        title = title or self.current.display_title
        GLib.idle_add(self._label_share_controls)
        if choice == 'invite':
            # ShareSheet copies the input list. Persist its new collaborator
            # in fixture state once, so reopening the sheet retains the invite.
            if not any(c.person.name == value.person.name for c in state['collaborators']):
                state['collaborators'].append(value)
            return f'Invitation sent to @{value.person.username}'
        if choice == 'role':
            collaborator, role = value
            collaborator.role = role
        elif choice == 'remove':
            state['collaborators'] = [c for c in state['collaborators'] if c is not value]
        elif choice in ('link-access', 'link-for'):
            state[choice.replace('-', '_')] = value
        elif choice in ('copy', 'copy-link'):
            return 'Copied'
        elif choice == 'send-to':
            return f'Sent to {value.name.split()[0]} in Messages'
        elif choice == 'target':
            return {'messages': f'A new message with {title} attached',
                    'mail': f'A new email with {title} attached',
                    'notes': 'Added to a new note', 'write': 'Opened in Write',
                    'ari': 'Ari has it. Ask what you like.'}.get(value)
        elif choice == 'save':
            Toast.show(self.document_host, 'Choose where to save the copy')
        elif choice == 'print':
            Toast.show(self.document_host, f'Printing {title} on Brother HL-L2350DW')
        return None

    def _share_copy_choice(self, subject, choice, _value):
        if not self._can_leave_document():
            return None
        try:
            subject = self.store.get_note(subject.id)
        except KeyError:
            Toast.show(self.document_host, 'This note is no longer available', kind='warning')
            return None
        if choice == 'target':
            if _value == 'notes':
                if self._duplicate_specific(subject, notify=False) is not None:
                    Toast.show(self.document_host, 'Added to a new note')
                return None
            if _value == 'write':
                self._open_in_write(subject)
                return ShareResult(False)
            target = next((target for target in self.share_sheet.targets if target.key == _value), None)
            if target is None or not target.app_id:
                return ShareResult(False, 'This application is no longer available')
            self._send_copy_to_app(subject, target)
            return ShareResult(False)  # Completion is reported after actual export and launch.
        if choice == 'copy':
            if not self._can_leave_document():
                return None
            from .notes_export import to_markdown
            self.get_display().get_clipboard().set(to_markdown(subject)[0])
            return ShareResult(True, 'Copied')
        if choice == 'save':
            self._export_note(subject)
        elif choice == 'print':
            self._print_note(subject)
        elif choice in ('copy-link', 'send-to'):
            return ShareResult(False, 'This note does not have a shared link')
        return ShareResult(False)

    def _send_copy_to_app(self, note, target):
        from pathlib import Path
        from .notes_export import export_open_in_write
        from luma_appkit.application_directory import lookup, launch as launch_application
        receiver = lookup(target.app_id + '.desktop')
        if receiver is None or not (receiver.supports_files() or receiver.supports_uris()):
            Toast.show(self.document_host, 'This application cannot receive a note file', kind='warning')
            return
        directory = Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share')) / 'luma/notes/shared-copies'
        def export():
            destination, error = None, None
            try:
                destination = export_open_in_write(note, data_directory=directory)
            except (OSError, ValueError, TypeError) as failure:
                error = str(failure)
            GLib.idle_add(launch, destination, error)
        def launch(destination, error):
            if getattr(self, '_closed', False):
                return GLib.SOURCE_REMOVE
            if error:
                Toast.show(self.document_host, 'Could not share: ' + error, kind='error')
                return GLib.SOURCE_REMOVE
            def accepted(ok, failure):
                if getattr(self, '_closed', False): return
                if ok:
                    Toast.show(self.document_host, 'Opened in ' + target.label, kind='sent')
                else:
                    Toast.show(self.document_host, f'{failure}. Copy kept at {destination}', kind='error')
            launch_application(receiver.get_id(), [Gio.File.new_for_path(str(destination))],
                               context=self.get_display().get_app_launch_context(), callback=accepted)
            return GLib.SOURCE_REMOVE
        Thread(target=export, daemon=True).start()

    EXPORT_FORMATS = (('pdf', 'PDF', 'application/pdf', ('pdf',)),
                      ('md', 'Markdown', 'text/markdown', ('md', 'markdown')),
                      ('txt', 'Plain text', 'text/plain', ('txt', 'text')))

    def _export_layout(self, note):
        if self.current is not None and self.current.id == note.id and getattr(self, 'page', None) is not None:
            return self.page.ink.layout
        from .notes_ink import ink_run, read_layer
        try:
            layer = read_layer(ink_run(note.runs), self._ink_directory())
        except (OSError, ValueError):
            layer = None
        return getattr(layer, 'layout', 'scroll') if layer is not None else 'scroll'

    def _export_note(self, note):
        """Save a copy: PDF (the note as it looks), Markdown or plain text, as the chosen filter or name says."""
        from .notes_print import is_rich
        if self.current and self.current.id == note.id:
            if not self._can_leave_document():
                return
        note = self.store.get_note(note.id)
        default = 'pdf' if is_rich(note, self._export_layout(note)) else 'md'
        if self.fixture:
            Toast.show(self.document_host, 'Exported as ' + ('PDF' if default == 'pdf' else 'Markdown'))
            return
        name = ''.join(char for char in note.display_title if char not in '/\\:*?"<>|').strip() or 'Note'
        filters, chosen_filter = Gio.ListStore.new(Gtk.FileFilter), None
        for key, label, mime, suffixes in self.EXPORT_FORMATS:
            file_filter = Gtk.FileFilter(name=label)
            file_filter.add_mime_type(mime)
            for suffix in suffixes:
                file_filter.add_suffix(suffix)
            filters.append(file_filter)
            if key == default:
                chosen_filter = file_filter
        dialog = Gtk.FileDialog(title='Save a copy', initial_name=f'{name}.{default}',
                                filters=filters, default_filter=chosen_filter)

        def format_of(source, target):
            suffix = os.path.splitext(target)[1].lower().lstrip('.')
            for key, _label, _mime, suffixes in self.EXPORT_FORMATS:
                if suffix in suffixes:
                    return key, target
            picked = source.get_default_filter() if hasattr(source, 'get_default_filter') else None
            label = picked.get_name() if picked is not None else None
            key = next((k for k, l, _m, _s in self.EXPORT_FORMATS if l == label), default)
            return key, f'{target}.{key}'

        def chosen(source, result):
            try:
                target = source.save_finish(result).get_path()
            except GLib.Error:
                return
            if not target:
                Toast.show(self.document_host, 'Choose a local destination', kind='error')
                return
            key, target = format_of(source, target)
            plan = None
            if key == 'pdf':
                if getattr(self, '_closed', False) or self.current is None or self.current.id != note.id:
                    Toast.show(self.document_host, 'Open the note to save it as PDF', kind='error')
                    return
                from .notes_print import capture
                try:
                    plan = capture(self)   # the snapshot is taken here; drawing the pages runs off the main thread
                except Exception as failure:   # a widget that cannot be drawn must not take the window down
                    Toast.show(self.document_host, f'Could not export: {failure}', kind='error')
                    return

            def export():
                from pathlib import Path
                error = None
                try:
                    if key == 'pdf':
                        from .notes_print import write_pdf
                        write_pdf(plan, Path(target), note.display_title)
                    elif key == 'txt':
                        from .notes_print import write_text
                        write_text(note, Path(target))
                    else:
                        from .notes_export import export_markdown
                        export_markdown(note, Path(target))
                except (OSError, ValueError, TypeError, MemoryError) as failure:
                    error = str(failure)
                except Exception as failure:   # cairo.Error and friends
                    error = str(failure) or type(failure).__name__
                GLib.idle_add(finished, error)
            Thread(target=export, daemon=True).start()

        def finished(error):
            if not getattr(self, '_closed', False):
                Toast.show(self.document_host, f'Could not export: {error}' if error else
                           f'Exported “{note.display_title}”', kind='error' if error else 'saved')
            return GLib.SOURCE_REMOVE
        dialog.save(self, None, chosen)

    def _open_in_write(self, note=None):
        note = note or self.current
        if note is None:
            return
        if self.fixture:
            Toast.show(self.document_host, 'Opened in Write')
            return
        try:
            app = Gio.DesktopAppInfo.new('org.projectluma.Write.desktop')
        except TypeError:
            # PyGObject raises when this nullable constructor returns NULL.
            app = None
        if app is None:
            try:
                context = self.get_display().get_app_launch_context()
                uri = 'luma-depot://install/org.projectluma.Write'
                try:
                    depot = Gio.DesktopAppInfo.new('org.projectluma.Depot.desktop')
                except TypeError:
                    depot = None
                opened = (depot.launch_uris([uri], context) if depot is not None else
                          Gio.AppInfo.launch_default_for_uri(uri, context))
            except GLib.Error:
                opened = False
            if opened:
                Toast.show(self.document_host, 'Write isn’t installed. Check its availability in Depot.')
            else:
                Toast.show(self.document_host, 'Write isn’t installed. Open Depot to check its availability.', kind='warning')
            return
        if not self._can_leave_document():
            return
        note = self.store.get_note(note.id)
        def export_copy():
            from .notes_export import export_open_in_write
            target, error = None, None
            try:
                target = export_open_in_write(note)
            except (OSError, ValueError, TypeError) as failure:
                error = str(failure)
            GLib.idle_add(launch_copy, target, error)
        def launch_copy(target, error):
            if getattr(self, '_closed', False):
                return GLib.SOURCE_REMOVE
            if error:
                Toast.show(self.document_host, error, kind='error')
                return GLib.SOURCE_REMOVE
            try:
                app.launch([Gio.File.new_for_path(str(target))], self.get_display().get_app_launch_context())
            except GLib.Error as failure:
                Toast.show(self.document_host, f'{failure}. Copy kept at {target}', kind='error')
            return GLib.SOURCE_REMOVE
        Thread(target=export_copy, daemon=True).start()

    def _close_notes(self, window):
        if not self._can_leave_document():
            return True
        return super()._close_notes(window)

    def _print_note(self, note=None):
        """Print the note as it looks: the same pages Save a copy writes as PDF."""
        note = note or self.current
        if note is None or self.fixture:
            return
        if not self._can_leave_document():
            return
        note = self.store.get_note(note.id)
        if self.current is None or self.current.id != note.id:
            return
        from .notes_print import capture, draw_page
        try:
            plan = capture(self)
        except Exception as failure:
            Toast.show(self.document_host, f'Could not print: {failure}', kind='error')
            return
        operation = Gtk.PrintOperation()
        operation.set_job_name(note.display_title)
        operation.set_n_pages(len(plan.pages))
        operation.set_use_full_page(False)

        def draw(_op, context, index):
            draw_page(plan, index, context.get_cairo_context(), fit=(context.get_width(), context.get_height()))
        operation.connect('draw-page', draw)
        try:
            operation.run(Gtk.PrintOperationAction.PRINT_DIALOG, self)
        except GLib.Error as error:
            Toast.show(self.document_host, str(error), kind='error')

    def _new_inside(self):
        if self.current is None:
            return
        parent = self.current
        if not self._can_leave_document():
            return
        try:
            note = self.store.create_note(folder_id=parent.folder_id, parent_id=parent.id, first=True)
        except (KeyError, ValueError, OSError, sqlite3.Error) as error:
            Toast.show(self.document_host, 'Could not create note: ' + str(error), kind='error')
            return
        self.search.set_text('')
        self.open_nodes.add("n" + parent.id)
        self._reload_sidebar(select_id=note.id)
        self._open_note(note)
        self.title_entry.grab_focus()

    def _refresh_format_buttons(self):
        if hasattr(self, "format_toolbar") and hasattr(self, "page"):
            inline = self.page.inline_state()
            if hasattr(self, 'selection_bubble'):
                for style, icon in (('bold', 'bold'), ('italic', 'italic'), ('highlight', 'highlighter')):
                    self.selection_bubble.set_active(icon, bool(inline.get(style)))
            block = self.page.block_of_line(self.page.cursor_line()) if self._document_selection else set()
            if hasattr(self, 'style_picker'):
                label = next((name for style, name in (('heading-1', 'Heading 1'), ('heading', 'Heading'), ('quote', 'Quote'),
                               ('checklist', 'Checklist'), ('bulleted', 'List'), ('numbered', 'Numbers'))
                              if style in block), 'Text')
                self.style_picker.set_label(label)
                if hasattr(self, 'selection_style_picker'):
                    self.selection_style_picker.set_label(label)
            changed = False
            selected = self.buffer.get_has_selection()
            for item in getattr(self, 'tool_items', ()):
                if not isinstance(item, BarAction):
                    continue
                style = {'Bold': 'bold', 'Italic': 'italic', 'Strikethrough': 'strike',
                         'Checklist': 'checklist', 'Bulleted list': 'bulleted',
                         'Numbered list': 'numbered'}.get(item.tooltip)
                active = bool(style in block if style in ('checklist', 'bulleted', 'numbered')
                              else selected and inline.get(style)) if style else False
                if item.active != active:
                    item.active = active
                    changed = True
            if getattr(self, 'phone', False):
                if self.format_toolbar.grown:
                    return  # v71: the bar keeps the selection (and its Aa panel) while you tap
                check = next((i for i in getattr(self, 'phone_tool_items', ()) if isinstance(i, BarAction)
                              and i.tooltip == 'Checklist'), None)
                changed = check is not None and check.active != ('checklist' in block)
            if changed:
                self._render_tools()

    def _format_focus(self, widget, _property):
        if widget.has_focus():
            self._document_selection = widget is getattr(self, 'editor', None)
            self._refresh_format_buttons()

    def toggle_search(self):
        if getattr(self, 'phone', False):
            return  # the phone shape has no sidebar to search in
        if not self.sidebar_toggle.shown or not self.sidebar.get_visible():
            self.sidebar_toggle.toggle()
        self.search.grab_focus()

    def _search_key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape and self.search.get_text():
            self.search.set_text('')
            return True
        return False


def _children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def _descendants(widget):
    for child in _children(widget):
        yield child
        yield from _descendants(child)
