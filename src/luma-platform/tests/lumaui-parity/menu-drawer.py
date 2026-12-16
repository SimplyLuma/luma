# SPDX-License-Identifier: Apache-2.0
"""Parity: MenuDrawer (structure_drawer.py) and FloatingMenu (action_bubble.py).

A drawer only exists presented, so each side presents one over a throwaway
window and takes the card back out of its layer host to compare.
"""
from gi.repository import Gio, Gtk

from luma_appkit import action_bubble


def model():
    menu = Gio.Menu()
    sort = Gio.Menu()
    sort.append("By _Name", "win.sort::name")
    sort.append("By Date", "win.sort::date")
    menu.append_section("Sort", sort)
    more = Gio.Menu()
    more.append("Rename…", "win.rename")
    sub = Gio.Menu()
    sub.append("Everyone", "win.share::all")
    more.append_submenu("Share", sub)
    menu.append_section(None, more)
    return menu


def taken(card):
    card.get_parent().remove_overlay(card)
    return card


def anchor():
    window = Gtk.Window()
    button = Gtk.Button(label="More")
    window.set_child(button)
    return button


def c_menu(C):
    menu = C.FloatingMenu.new("Open in")
    menu.add_heading("Apps")
    menu.add_item("Text Editor", "file-text", None, "Default", "win.open::text", True)
    menu.add_item("Files", "folder", None, None, "win.open::files", False)
    menu.add_separator()
    menu.add_item("Other…", None, None, None, None, False)
    return menu


def py_menu():
    Item = action_bubble.MenuItem
    return action_bubble.FloatingMenu([
        "Apps",
        Item("Text Editor", icon="file-text", note="Default", selected=True),
        Item("Files", icon="folder"),
        None,
        Item("Other…"),
    ], label="Open in")


def grown(menu, host_anchor):
    host, button = host_anchor
    grid = menu.grow(button, host, 2)
    host.remove(grid)
    return grid


def grow_host():
    from gi.repository import Gtk as G
    host = G.Box(orientation=G.Orientation.VERTICAL)
    button = G.Button(label="Display")
    host.append(button)
    return host, button


def c_grow_menu(C):
    menu = C.FloatingMenu.new("Display")
    menu.add_heading("Show")
    menu.add_rich_item("Built-in display", "monitor", None, None, "2880 × 1920", "win.show::one", True)
    menu.add_item("External display", "monitor", None, None, "win.show::two", False)
    menu.add_separator()
    menu.add_item("Arrange…", None, None, None, None, False)
    menu.set_check_chosen(True)
    return menu


def py_grow_menu():
    Item = action_bubble.MenuItem
    menu = action_bubble.FloatingMenu([
        "Show",
        Item("Built-in display", icon="monitor", description="2880 × 1920", selected=True),
        Item("External display", icon="monitor"),
        None,
        Item("Arrange…"),
    ], label="Display")
    menu.check_chosen = True
    return menu


def c_search_menu(C):
    menu = c_menu(C)
    menu.set_search("Search apps")
    return menu


def py_search_menu():
    menu = py_menu()
    menu.set_search("Search apps")
    return menu


CASES = [
    ("model", lambda C, Gtk: taken(C.MenuDrawer.present_model(anchor(), model(), "View")),
     lambda K, Gtk: taken(K.MenuDrawer.present_model(anchor(), model(), title="View"))),
    ("model-untitled", lambda C, Gtk: taken(C.MenuDrawer.present_model(anchor(), model(), None)),
     lambda K, Gtk: taken(K.MenuDrawer.present_model(anchor(), model()))),
    ("floating-menu", lambda C, Gtk: c_menu(C), lambda K, Gtk: py_menu()),
    ("floating-menu-search", lambda C, Gtk: c_search_menu(C), lambda K, Gtk: py_search_menu()),
    ("grown-menu", lambda C, Gtk: grown(c_grow_menu(C), grow_host()), lambda K, Gtk: grown(py_grow_menu(), grow_host())),
]
