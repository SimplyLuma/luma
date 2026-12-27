# SPDX-License-Identifier: Apache-2.0
"""LumaFiles-1 as scripts see it: the numbers, the words' groups and a folder."""
import os
import tempfile

import gi

gi.require_version("LumaFiles", "1")
from gi.repository import Gio, GLib, LumaFiles  # noqa: E402

assert LumaFiles.TILE_WIDTH == 124 and LumaFiles.NAME_LINES == 2
assert LumaFiles.DARK_FOCUS.startswith("#")
menu = LumaFiles.menu(1, ["cut", "copy", "trash"]).unpack()
assert [[entry[0] for entry in group] for group in menu] == [["cut", "copy"], ["trash"]], menu
assert menu[1][0][1] == "Move to Trash", menu
assert LumaFiles.sort_label(LumaFiles.Sort.MODIFIED) == "Last Modified"
assert LumaFiles.sort_label(LumaFiles.Sort.NAME) == "A-Z"

with tempfile.TemporaryDirectory() as path:
    os.mkdir(os.path.join(path, "b"))
    open(os.path.join(path, "a.md"), "w").close()
    folder = LumaFiles.Folder.new(Gio.File.new_for_path(path))
    folder.set_sort(LumaFiles.Sort.NAME)
    folder.start()
    end = GLib.get_monotonic_time() + 10_000_000
    while not folder.get_loaded():
        assert GLib.get_monotonic_time() < end
        GLib.MainContext.default().iteration(True)
    names = [item.get_shown_name() for item in folder]
    assert names == ["b", "a.md"], names
    assert folder.dup_names(0, 99) == ["b", "a.md"]
    assert folder.dup_names(1, 1) == ["a.md"]
    assert folder.dup_uris(1, 9) == [folder[1].get_uri()]
    assert [item.get_shown_name() for item in folder.get_newest(3)] == ["a.md"]
    assert folder.get_size_of(folder.dup_uris(0, 9)) == 0
    assert folder[1].get_app_mark() == "org.projectluma.Notes"
    assert folder[1].get_picture_size() == (0, 0)
    assert folder[1].get_icon() is not None
    folder.stop()
print("LumaFiles-1: ok")
