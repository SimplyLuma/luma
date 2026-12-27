# SPDX-License-Identifier: Apache-2.0
"""What the bar grows into (8.8, 8.9): Install on…, the Uninstall confirmation, and an update that asks
for more (approved where it is, on the Updates page or the app's page).

No sheets, no dialogs: the bar grows upward into these, its buttons stay under them, and Escape, ×
or the same button folds them back.
"""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from luma_appkit import Button, Checkbox, IconOnlyButton, PermissionList, Switch, from_keys, icons, lumaui

from ..model.world import Item, World
from ..pages.base import label

__all__ = ["app_data_panel", "install_on_panel", "install_word", "uninstall_panel", "update_approval_panel"]


def install_word(count: int) -> str:
    """"Install on 1 device", "Install on 3 devices", or "Pick a device" when nothing is ticked."""
    return f"Install on {count} device{'s' if count != 1 else ''}" if count else "Pick a device"


def install_on_panel(world: World, item: Item, *, on_close: Callable[[], None],
                     on_confirm: Callable[[list[str], bool], None]) -> Gtk.Widget:
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    panel.add_css_class("dq-gwhere")
    head = Gtk.Box()
    head.add_css_class("dq-gh")
    head.append(label("Install on", "dq-gh-title"))
    head.get_first_child().set_hexpand(True)
    head.append(IconOnlyButton("x", "Close", size="small", on_click=on_close))
    panel.append(head)
    on = world.on_devices(item)
    picks: list[str] = []
    rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    rows.add_css_class("dq-gdevs")
    confirm = Button(install_word(0), variant=Button.KEY, size=Button.LG, sensitive=False)
    confirm.add_css_class("dq-gok")

    def refresh() -> None:
        confirm.set_label_text(install_word(len(picks)))
        confirm.set_sensitive(bool(picks))

    for device in world.devices:
        has, can = device.id in on, device.form in item.runs
        row = Gtk.Button(sensitive=can and not has, accessible_role=Gtk.AccessibleRole.CHECKBOX)
        row.add_css_class("dq-gdev")
        lumaui.set_css_class(row, "has", has)
        line = Gtk.Box()
        box = Checkbox(checked=has)
        line.append(box)
        glyph = icons.image(device.icon)
        glyph.add_css_class("dq-gdev-glyph")
        line.append(glyph)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        words.append(label(device.name, "dq-gdev-name"))
        note = (("Already on" if item.kind == "tweak" else "Installed") if has
                else (device.note or device.form_name) if can else f"No {device.form_name.lower()} version")
        words.append(label(note, "dq-gdev-note"))
        line.append(words)
        row.set_child(line)
        row.update_property([Gtk.AccessibleProperty.LABEL], [f"{device.name}, {note}"])

        def toggled(_button, d=device.id, b=box) -> None:
            if d in picks:
                picks.remove(d)
            else:
                picks.append(d)
            b.set_checked(d in picks)
            refresh()

        row.connect("clicked", toggled)
        rows.append(row)
    panel.append(rows)
    keep_state = {"on": item.id in world.matched}
    if item.kind == "app":
        keep = Gtk.Box()
        keep.add_css_class("dq-keep")
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        words.append(label("Keep matched", "dq-gdev-name"))
        words.append(label("Add it to every device that can run it, now and later", "dq-gdev-note", wrap=True))
        keep.append(words)
        keep.append(Switch(active=keep_state["on"], label="Keep matched",
                           on_toggle=lambda active: keep_state.update(on=active)))
        panel.append(keep)
    confirm.connect("clicked", lambda _b: on_confirm(list(picks), keep_state["on"]))
    panel.append(confirm)
    return panel


def uninstall_panel(item: Item, device_name: str, *, on_cancel: Callable[[], None],
                    on_confirm: Callable[[], None]) -> Gtk.Widget:
    """"Uninstall Steam from XPS 14?" — the same words for Tweaks and Looks, never "Turn off"."""
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.ALERT_DIALOG)
    panel.add_css_class("dq-gunin")
    title = f"Uninstall {item.name} from {device_name}?"
    body = "You can install it again from Depot any time."
    panel.append(label(title, "dq-gunin-title", wrap=True))
    words = label(body, "dq-gunin-body", wrap=True)
    panel.append(words)
    panel.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, body])
    buttons = Gtk.Box(homogeneous=True)
    buttons.add_css_class("dq-gunin-buttons")
    cancel = Button("Cancel", variant=Button.FILL, size=Button.LG, on_click=on_cancel)
    buttons.append(cancel)
    buttons.append(Button("Uninstall", variant=Button.DANGER, size=Button.LG, icon="trash-2", on_click=on_confirm))
    panel.append(buttons)

    def say(line: str) -> None:
        """It is open, or busy with something (the host's words, the same as Valet's question)."""
        words.set_label(f"{line} {body}")
        panel.update_property([Gtk.AccessibleProperty.DESCRIPTION], [f"{line} {body}"])
    panel.say = say
    return panel


def update_approval_panel(item: Item, changes: tuple, *, on_cancel: Callable[[], None],
                          on_confirm: Callable[[], None]) -> Gtk.Widget:
    """An update that asks for more, approved in place: what it adds or widens, then Allow & update."""
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.ALERT_DIALOG)
    panel.add_css_class("dq-gunin")
    panel.add_css_class("dq-gask")
    more = [c for c in changes if c.change in ("added", "widened")]
    title = f"Update {item.name}?"
    body = "This update asks for more:" if more else "This update changes what it can reach."
    panel.append(label(title, "dq-gunin-title", wrap=True))
    panel.append(label(body, "dq-gunin-body", wrap=True))
    grants = from_keys(more)
    if grants:
        panel.append(PermissionList(grants))
    else:  # words the vocabulary has no glyph for: the installer's own titles
        for change in more:
            panel.append(label(change.title, "dq-gask-line", wrap=True))
    panel.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                          [title, body + " " + ", ".join(c.title for c in more)])
    buttons = Gtk.Box(homogeneous=True)
    buttons.add_css_class("dq-gunin-buttons")
    buttons.append(Button("Not now", variant=Button.FILL, size=Button.LG, on_click=on_cancel))
    buttons.append(Button("Allow & update", variant=Button.KEY, size=Button.LG, icon="refresh-cw",
                          on_click=on_confirm))
    panel.append(buttons)
    return panel


def _data_side(title: str, side: dict) -> Gtk.Widget:
    """One copy, in the owning app's words: "3 world clocks", their names, when it last changed."""
    import time
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
    box.add_css_class("dq-gdata-side")
    box.append(label(title, "dq-gdata-side-title"))
    entries, noun = side.get("entries") or [], side.get("noun")
    if noun:
        count = len(entries)
        box.append(label(f"{count} {noun}{'' if count == 1 else 's'}", "dq-gdata-count"))
        if entries:
            box.append(label(", ".join(entries[:6]) + (" \u2026" if len(entries) > 6 else ""),
                             "dq-gdata-entries", wrap=True))
    else:
        files = side.get("files", 0)
        box.append(label(f"{files} file{'' if files == 1 else 's'}", "dq-gdata-count"))
    if side.get("modified_unix"):
        stamp = time.localtime(side["modified_unix"])
        box.append(label(f"Changed {stamp.tm_mday} {time.strftime('%b', stamp)}", "dq-gdata-entries"))
    return box


def app_data_panel(name: str, review: dict, *, on_cancel: Callable[[], None],
                   on_choose: Callable[[str], None]) -> Gtk.Widget:
    """Both copies of an app's data side by side, and the choice; nothing is deleted either way."""
    from ..app_data_review import CHOICE_WORDS, left_behind
    earlier = left_behind(name, review)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, accessible_role=Gtk.AccessibleRole.ALERT_DIALOG)
    panel.add_css_class("dq-gunin")
    panel.add_css_class("dq-gdata")
    title, body, answers = earlier or (f"Which {name} data do you want?",
                                       "The copy you don't use is kept on this device.", CHOICE_WORDS)
    panel.append(label(title, "dq-gunin-title", wrap=True))
    panel.append(label(body, "dq-gunin-body", wrap=True))
    panel.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, body])
    for item in [] if earlier else review.get("items", []):
        sides = Gtk.Box(homogeneous=True)
        sides.add_css_class("dq-gdata-sides")
        sides.append(_data_side(f"This version of {name}", item.get("sandbox", {})))
        sides.append(_data_side(f"Older {name}", item.get("native", {})))
        panel.append(sides)
    buttons = Gtk.Box(homogeneous=True)
    buttons.add_css_class("dq-gunin-buttons")
    buttons.append(Button("Cancel", variant=Button.FILL, size=Button.LG, on_click=on_cancel))
    choices = review.get("choices", [])
    for choice in ("keep-sandbox", "keep-both") if earlier else ("import-native", "keep-both", "keep-sandbox"):
        if choice in choices:
            primary = choice == ("keep-both" if earlier else "keep-sandbox")
            buttons.append(Button(answers[choice], variant=Button.KEY if primary else Button.FILL,
                                  size=Button.LG, on_click=lambda *_a, c=choice: on_choose(c)))
    panel.append(buttons)
    return panel
