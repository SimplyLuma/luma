# SPDX-License-Identifier: Apache-2.0
"""Editor helpers shared by Notes library and file windows."""
from gi.repository import GLib, Gtk
from luma_appkit import ConnectedButtonGroup, IconButton, SaveStatus, Toolbar


def start_unicode_entry(editor, controller, preedit=""):
    """Let GTK compose a code point when the active IM passed Ctrl+Shift+U on.

    preedit is what that input method is still composing in the editor."""
    # This runs on the window, after the text view's normal input method.
    # Use GTK's built-in hex input for just this composition, so the on-screen
    # keyboard and other input methods keep working for ordinary typing.
    previous = editor.props.im_module
    if not editor.has_focus() or not editor.get_editable() or previous == "gtk-im-context-simple":
        return False

    composing = False

    def restore():
        if handlers and not composing:
            for handler in handlers:
                editor.disconnect(handler)
            handlers.clear()
            editor.props.im_module = previous
        return GLib.SOURCE_REMOVE

    def preedit_changed(_view, text):
        nonlocal composing
        composing = bool(text)
        if not composing:
            # The IM can still be delivering its commit inside this signal.
            GLib.idle_add(restore)

    def focus_changed(view, _property):
        nonlocal composing
        if not view.has_focus():
            composing = False
            GLib.idle_add(restore)

    # Some input methods hand over the word they were composing when they are
    # changed, others drop it: keep it either way.
    buffer = editor.get_buffer()
    length = buffer.get_char_count()
    editor.props.im_module = "gtk-im-context-simple"
    if preedit and buffer.get_char_count() == length:
        buffer.insert_interactive_at_cursor(preedit, -1, True)
    handlers = [editor.connect("preedit-changed", preedit_changed),
                editor.connect("notify::has-focus", focus_changed)]
    try:
        return controller.forward(editor)
    finally:
        if not composing:
            restore()


class NotesFormattingToolbar(Toolbar):
    def __init__(self, context, on_format, on_link):
        super().__init__()
        self.add_css_class("notes-format-toolbar")
        self.format_buttons: dict[str, Gtk.Button] = {}
        text_group = ConnectedButtonGroup(tint="violet")
        structure_group = ConnectedButtonGroup(tint="amber")
        for style, icon, label, group in (
            ("bold", "luma-format-bold-symbolic", "Bold", text_group),
            ("italic", "luma-format-italic-symbolic", "Italic", text_group),
            ("underline", "luma-format-underline-symbolic", "Underline", text_group),
            ("heading", "luma-format-heading-symbolic", "Heading", structure_group),
            ("quote", "luma-format-quote-symbolic", "Quote", structure_group),
            ("bulleted", "luma-format-list-symbolic", "Bulleted list", structure_group),
            ("numbered", "luma-format-list-ordered-symbolic", "Numbered list", structure_group),
        ):
            button = IconButton(icon, label, context=context, quiet=True)
            button.connect("clicked", lambda _button, value=style: on_format(value))
            group.append(button)
            self.format_buttons[style] = button
        self.append(text_group)
        self.append(structure_group)
        link_group = ConnectedButtonGroup(tint="blue")
        link = IconButton("luma-format-link-symbolic", "Insert link", context=context, quiet=True)
        link.connect("clicked", on_link)
        link_group.append(link)
        self.append(link_group)
        self.save_status = SaveStatus()
        self.save_status.add_css_class("notes-save-status")
        self.save_status.set_hexpand(True)
        self.save_status.set_halign(Gtk.Align.END)
        self.append(self.save_status)
