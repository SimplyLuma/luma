#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Sync Counter: the smallest Connect Sync app. One zone, one record, a button.

The count is the record "count" in the zone "counter". Pressing the button
writes the next number over the version this app last saw. Another device's
write arrives as a "changed" nudge; the app fetches from its saved token. When
two devices counted at once, both versions are kept and the person picks one.
When another Luma account signs in, the app asks for the status and starts over
with that account's count.
"""
import sys
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('LumaSync', '1')
from gi.repository import Adw, GLib, Gtk, LumaSync  # noqa: E402

APP_ID = 'com.example.SyncCounter'
ZONE = 'counter'
RECORD = 'count'

STATUS_TEXT = {
    LumaSync.SyncStatus.AVAILABLE: 'Synced with your devices.',
    LumaSync.SyncStatus.OFF: 'Sync is off. Saved on this device.',
    LumaSync.SyncStatus.NO_ACCOUNT: 'Saved on this device.',
    LumaSync.SyncStatus.NOT_ALLOWED: 'Sync is off for this app.',
    LumaSync.SyncStatus.OFFERED: 'Saved on this device.',
    LumaSync.SyncStatus.NOT_APPROVED: 'Saved on this device.',
    LumaSync.SyncStatus.SUSPENDED: 'Saved on this device.',
    LumaSync.SyncStatus.REVOKED: 'Saved on this device.',
    LumaSync.SyncStatus.UNVERIFIED: 'This build can\'t sync. Install a signed build.',
    LumaSync.SyncStatus.UNAVAILABLE: 'Saved on this device.',
}


def count_of(record):
    try:
        return int(record.get_value().get_data().decode())
    except (AttributeError, ValueError):
        return 0


def where_from(record):
    """'from Living room TV, 21:04', or '' when this device wrote it."""
    writer = record.get_writer()
    if writer is None or writer.get_mine():
        return ''
    when = GLib.DateTime.new_from_unix_local(record.get_time_ms() // 1000).format('%H:%M')
    return f'from {writer.get_name() or "another device"}, {when}'


class Counter(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.store = None
        self.record = None
        self.token_file = Path(GLib.get_user_data_dir()) / 'sync-counter.token'

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.store = LumaSync.SyncStore.new(ZONE)
        self.store.connect('changed', lambda _store: self.apply_changes())
        self.store.connect('siblings', lambda _store, _name: self.show_record())
        self.store.connect('notify::status', lambda *_: self.on_status_changed())
        self.build_window()
        self.show_record()
        self.store.refresh_status(None, self.on_status)
        self.store.subscribe(None, self.on_subscribed)

    def build_window(self):
        window = Adw.ApplicationWindow(application=self, title='Sync Counter',
                                       default_width=360, default_height=480)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=24, margin_bottom=24, margin_start=16, margin_end=16,
                      valign=Gtk.Align.CENTER)
        self.number = Gtk.Label(css_classes=['title-1'])
        self.writer = Gtk.Label(css_classes=['dim-label'])
        button = Gtk.Button(label='Count', css_classes=['suggested-action', 'pill'],
                            halign=Gtk.Align.CENTER)
        button.connect('clicked', lambda _button: self.increment())
        self.choices = Gtk.ListBox(css_classes=['boxed-list'], selection_mode=Gtk.SelectionMode.NONE)
        self.choices_title = Gtk.Label(label='Counted on two devices. Keep which?', wrap=True)
        self.status = Gtk.Label(css_classes=['dim-label', 'caption'], wrap=True)
        for child in (self.number, self.writer, button, self.choices_title, self.choices, self.status):
            box.append(child)
        view.set_content(box)
        window.set_content(view)
        window.present()

    # ---------------------------------------------------------------- reading
    def show_status(self):
        self.status.set_label(STATUS_TEXT.get(self.store.get_status(), ''))

    def on_status_changed(self):
        self.show_status()
        self.apply_changes()                # fails if it is another account's: start_over

    def on_status(self, store, result):
        try:
            store.refresh_status_finish(result)
        except GLib.Error as error:
            print(f'status: {error.message}', file=sys.stderr)
        self.show_status()

    def on_subscribed(self, store, result):
        try:
            store.subscribe_finish(result)
        except GLib.Error as error:
            print(f'subscribe: {error.message}', file=sys.stderr)

    def start_over(self):
        """Another account may be signed in: calls fail until the app asks for the status. Nothing kept of the last
        one, its token and the version on screen, counts for this one."""
        self.token_file.unlink(missing_ok=True)
        self.record = None

        def asked(store, result):
            self.on_status(store, result)
            self.apply_changes(asked_status=True)
        self.store.refresh_status(None, asked)

    def apply_changes(self, asked_status=False):
        """Fetch what changed since the saved token; save the next token only after applying it."""
        token = self.token_file.read_text() if self.token_file.exists() else None
        try:
            while True:
                changes = self.store.fetch_changes(token, None)
                # This app has one record and reads it fresh below; a real app applies each record here.
                token = changes.get_token()
                if not changes.get_more():
                    break
        except GLib.Error as error:
            print(f'fetch: {error.message}', file=sys.stderr)
            if not asked_status and error.matches(LumaSync.sync_error_quark(), LumaSync.SyncError.FAILED):
                self.start_over()
            return
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(token or '')
        self.show_record()

    def show_record(self):
        try:
            self.record = self.store.get(RECORD, None)
        except GLib.Error as error:
            self.status.set_label(error.message)
            return
        self.number.set_label(str(count_of(self.record)) if self.record else '0')
        self.writer.set_label(where_from(self.record) if self.record else '')
        self.show_choices()

    def show_choices(self):
        while (row := self.choices.get_first_child()) is not None:
            self.choices.remove(row)
        siblings = list(self.record.get_siblings()) if self.record else []
        self.choices.set_visible(bool(siblings))
        self.choices_title.set_visible(bool(siblings))
        if not siblings:
            return
        for version in [self.record, *siblings]:
            row = Adw.ActionRow(title=str(count_of(version)), subtitle=where_from(version) or 'from this device')
            keep = Gtk.Button(label='Keep', valign=Gtk.Align.CENTER)
            keep.connect('clicked', lambda _button, v=version.get_version(): self.keep(v))
            row.add_suffix(keep)
            self.choices.append(row)

    # ---------------------------------------------------------------- writing
    def increment(self):
        base = self.record.get_version() if self.record else None
        value = GLib.Bytes.new(str(count_of(self.record) + 1 if self.record else 1).encode())
        try:
            result = self.store.put_sync(RECORD, value, base, LumaSync.SyncConflictPolicy.KEEP_BOTH, None)
        except GLib.Error as error:
            self.status.set_label(error.message)
            return
        if result.get_outcome() == LumaSync.SyncOutcome.TOO_MANY_SIBLINGS:
            self.status.set_label('Pick one version first.')
        self.show_record()

    def keep(self, version):
        try:
            self.store.resolve_siblings(RECORD, version, None)
        except GLib.Error as error:
            self.status.set_label(error.message)
            return
        self.show_record()


if __name__ == '__main__':
    sys.exit(Counter().run(sys.argv))
