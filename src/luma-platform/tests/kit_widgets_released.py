#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A kit widget that leaves the window leaves memory, with everything in it.

ScrollView's own scroll position held a handler that held the view, so every
page an app ever showed stayed in memory: Luma Connect, open for days and
rebuilding its page when sync reported something, held 14 GB. Here each kit
widget is built, shown, taken out and dropped; nothing of it may stay. Then a
page is replaced many times over, and the process may not grow.
"""
from __future__ import annotations

import collections
import gc
import importlib
import inspect
import pkgutil
import sys
import time
import warnings

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

warnings.simplefilter("ignore")
import luma_appkit as kit  # noqa: E402
from luma_appkit import _weakly, action_bubble, bar_panel, choice_list, commands, content_contact, content_message  # noqa: E402
from luma_appkit import menus, navigation, structure_details, structure_placement, structure_table, structure_tabs, structure_trail  # noqa: E402
from luma_appkit.context_menu import ContextMenu  # noqa: E402
from luma_appkit.content_weather import WeatherGlyph  # noqa: E402
from luma_appkit.media_adjust import AdjustmentGroup, AdjustmentPanel, ValueSlider  # noqa: E402
from luma_appkit.media_voice import VoiceClip  # noqa: E402
from luma_appkit.structure_sidebar import SidebarToggle  # noqa: E402
from luma_appkit.widgets import FieldRow  # noqa: E402


def nothing(*_args: object) -> None:
    pass


def label() -> Gtk.Label:
    return Gtk.Label(label="x")


def registry() -> commands.CommandRegistry:
    return commands.CommandRegistry((commands.CommandGroup("File", (commands.Command("a.open", "Open", nothing),)),))


# Widgets whose arguments have to mean something. The rest are built from GUESS.
TRAIL = navigation.NavigationTrail(navigation.Place("page", "Page"))
FIXTURES = {
    "AdjustmentGroup": lambda: AdjustmentGroup("Light", [ValueSlider("Exposure")]),
    "AdjustmentPanel": lambda: AdjustmentPanel([("Light", [ValueSlider("Exposure")])], on_reset=nothing, on_close=nothing),
    "ChoiceList": lambda: choice_list.ChoiceList([("a", "A", ""), ("b", "B", "")], on_choose=nothing),
    "FactRow": lambda: structure_details.FactRow("phone", "Phone", "555", editable=True),
    "FieldRow": lambda: FieldRow("Name", "Value"),
    "Menu": lambda: menus.Menu(registry()),
    "MessageBubble": lambda: content_message.MessageBubble("Words"),
    "MiniCard": lambda: content_contact.MiniCard("contact", label(), "Title", "Sub"),
    "ModeSwitch": lambda: structure_placement.ModeSwitch([("a", "A"), ("b", "B")], on_change=nothing),
    "NavigationTrailBar": lambda: structure_trail.NavigationTrailBar(TRAIL),
    "PageHeader": lambda: structure_trail.PageHeader(TRAIL),
    "PanelChoices": lambda: bar_panel.PanelChoices([("a", "A"), ("b", "B")], on_choose=nothing),
    "PanelConfirm": lambda: bar_panel.PanelConfirm(title="Title", body="Body", on_confirm=nothing, on_cancel=nothing),
    "SearchMenu": lambda: action_bubble.SearchMenu([action_bubble.MenuItem("Open")]),
    "SidebarToggle": lambda: SidebarToggle(kit.NavigationSidebar()),
    "StatusPill": lambda: content_contact.StatusPill("online"),
    "TabBar": lambda: structure_tabs.TabBar([("a", "A", "plus"), ("b", "B", "x")], on_change=nothing),
    "TableHeader": lambda: structure_table.TableHeader([("name", "Name"), ("size", "Size")], on_sort=nothing),
    "VoiceClip": lambda: VoiceClip(4.0, on_toggle=nothing),
    "WeatherGlyph": lambda: WeatherGlyph("rain"),
}
GUESS = {"text": "Text", "icon": "plus", "glyph": "plus", "icon_name": "plus", "items": (), "options": ("a", "b"),
         "value": 0.5, "fraction": 0.5, "size": 32, "on_click": nothing, "callback": nothing, "on_change": nothing}


def build(cls: type) -> Gtk.Widget:
    if cls.__name__ in FIXTURES:
        return FIXTURES[cls.__name__]()
    args, keywords = [], {}
    for name, parameter in list(inspect.signature(cls.__init__).parameters.items())[1:]:
        if parameter.default is not parameter.empty or parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        value = label() if name in ("child", "content", "widget", "body", "page") else GUESS.get(name, "x")
        if parameter.kind is parameter.KEYWORD_ONLY:
            keywords[name] = value
        else:
            args.append(value)
    return cls(*args, **keywords)


def settle(seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.002)


def collect() -> None:
    sys.last_exc = sys.last_value = sys.last_traceback = None   # a printed exception keeps its frames
    for _ in range(2):
        gc.collect()
        settle(0.01)


def tree(widget: Gtk.Widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from tree(child)
        child = child.get_next_sibling()


def left_of(make) -> dict[str, int]:
    """Build, show, remove and drop one; what of it still exists."""
    left: collections.Counter[str] = collections.Counter()
    owners.clear()
    widget = make()
    if not isinstance(widget, Gtk.Popover):
        holder.append(widget)
    settle(0.02)
    if widget.get_parent() is holder:
        # Held by the window alone, its handlers must still find it.
        widget = None
        collect()
        deaf.update(name for name, owner in owners if owner() is None)
        widget = holder.get_last_child()
    for part in tree(widget):
        name = type(part).__name__
        left[name] += 1
        part.weak_ref(lambda n=name: left.subtract([n]))
    part = None
    if widget.get_parent() is holder:
        holder.remove(widget)
    del widget
    collect()
    deadline = time.monotonic() + 2     # a running animation holds its widget until it ends
    while any(left.values()) and time.monotonic() < deadline:
        settle(0.1)
        collect()
    return {name: count for name, count in left.items() if count}


# Every owner a handler holds weakly, as the kit connects it.
plain_ref = _weakly.ref
owners: list[tuple[str, object]] = []
deaf: set[str] = set()


def owner_ref(owner: object):
    owners.append((getattr(owner, "__qualname__", type(owner).__name__), plain_ref(owner)))
    return owners[-1][1]


_weakly.ref = owner_ref


def classes() -> list[type]:
    found: dict[type, None] = {}
    for module in pkgutil.iter_modules(kit.__path__):
        if module.name in ("apphost", "prepare", "__main__"):
            continue
        try:
            members = vars(importlib.import_module(f"luma_appkit.{module.name}"))
        except (ImportError, ValueError):
            continue
        for value in members.values():
            if inspect.isclass(value) and issubclass(value, Gtk.Widget) and value.__module__.startswith("luma_appkit") \
                    and not issubclass(value, Gtk.Window) and not value.__name__.startswith("_"):
                found[value] = None
    return list(found)


app = Adw.Application(application_id="org.projectluma.KitReleaseTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
assert app.register(None)
kit.install_appkit()
window = Gtk.Window(default_width=900, default_height=700)
holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
window.set_child(holder)
window.present()
settle(0.3)

failures, released, unbuilt = [], 0, []
for cls in classes():
    try:
        left = left_of(lambda: build(cls))
    except Exception as error:  # noqa: BLE001 - needs arguments this test doesn't know
        if cls.__name__ in FIXTURES:
            raise
        unbuilt.append(f"{cls.__name__} ({type(error).__name__})")
        child = holder.get_first_child()
        while child is not None:
            holder.remove(child)
            child = holder.get_first_child()
        continue
    if left:
        failures.append(f"{cls.__name__} stays in memory: {left}")
    released += 1


# A page replaced over and over, shown and (a prepared or hidden window) not shown.
def page() -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for index in range(40):
        box.append(Gtk.Label(label=f"Row {index}"))
    row = kit.SidebarRow("Place")
    menus.attach_context_menu(row, registry())
    other = Gtk.Box()
    ContextMenu.attach(other, lambda _x, _y: other.get_first_child())     # closes over its widget, as apps do
    box.append(row)
    box.append(other)
    return kit.ScrollView(box)


def resident_kb() -> int:
    with open("/proc/self/statm", encoding="ascii") as statm:
        return int(statm.read().split()[1]) * 4


for shown in (True, False):
    window.set_visible(shown)
    slot = Adw.Bin(vexpand=True)
    holder.append(slot)
    for turn in range(400):
        slot.set_child(page())
        settle(0.004)
        if turn == 99:
            collect()
            before = resident_kb()
    collect()
    grown = resident_kb() - before
    holder.remove(slot)
    print(f"300 pages replaced, window {'shown' if shown else 'hidden'}: {grown} KB")
    if grown > 6_000:       # 20 KB a page; one that stays is 100 or more
        failures.append(f"replacing a page grows the process: {grown} KB over 300 pages")

# Plain GTK widgets too: the window holds the row, the row holds its menu's handlers.
plain = Gtk.Box()
owners.clear()
menus.attach_context_menu(plain, registry())
holder.append(plain)
plain = None
collect()
deaf.update(name for name, owner in owners if owner() is None)
failures += [f"a handler of {name} is gone while the widget shows" for name in sorted(deaf)]

# An app's own menu on a bar button, as Disks does, and the bar replaced under it: the menu comes
# off the button that goes, and letting go of it afterwards is safe. The same for a plain box.
for make in (lambda: menus.Menu(registry()), lambda: Gtk.Popover(child=label())):
    center = kit.ActionCenter()
    holder.append(center)
    for turn in range(3):
        center.show_bar([kit.BarAction("ellipsis", tooltip="More", on_activate=nothing)])
        popover = make()
        popover.set_parent(center.bar_row.get_last_child())
        popover.popup()
        settle(0.05)
        popover.popdown()
        settle(0.3)
        window.set_focus(None)      # GTK itself keeps a removed button that still has the focus
        center.show_bar([kit.BarAction("folder", "Open", nothing)])
        started = time.monotonic()      # the bar takes its old keys out once they have faded
        while popover.get_parent() is not None and time.monotonic() - started < 10:
            settle(0.1)
            collect()
        print(f"{type(popover).__name__} off its bar button after {time.monotonic() - started:.1f} s")
        if popover.get_parent() is not None:
            failures.append(f"a {type(popover).__name__} is still on a bar button that has left the bar")
            break
        popover.popdown()
        popover.unparent()
    box = Gtk.Box()
    holder.append(box)
    popover = make()
    popover.set_parent(box)
    holder.remove(box)
    box = None
    collect()
    if popover.get_parent() is not None:
        failures.append(f"a {type(popover).__name__} is still on a box that has gone")
    popover = None
    holder.remove(center)
    center = None
    collect()

print(f"{released} kit widgets released; not built here: {', '.join(unbuilt)}")
if failures:
    sys.exit("\n".join(failures))
