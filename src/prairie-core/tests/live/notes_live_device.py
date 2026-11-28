#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""One device in the live co-editing proof (notes_live_e2e.py): the real Notes
window on this device's library and session bus, driven by commands on stdin,
reporting JSON lines on stdout with CLOCK_MONOTONIC times (the same clock for
every process on the machine, so another process can measure latency).

Commands (one JSON object a line):
  {"do": "type", "text": "...", "every_ms": 120, "at": "end"|"start"}   type, one character at a time
  {"do": "undo"}                                                       Ctrl+Z on the page
  {"do": "caret", "at": N}                                             move the caret (presence)
  {"do": "report"}                                                     {"body", "carets", "stats"}
  {"do": "quit"}
Events: {"ready"}, {"typed": n, "t"}, {"seen": body length, "t", "tail"}, {"caret": names}.
"""
import json
import os
import sys
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk  # noqa: E402

from prairie_apps.notes import NotesApplication  # noqa: E402

NOTE = sys.argv[1]


def say(**value):
    print(json.dumps(value), flush=True)


def main():
    app = NotesApplication()
    assert app.register(None)
    app.activate()
    window = app.get_active_window() or app.get_windows()[0]
    note = window.store.get_note(NOTE)
    window._open_note(note)
    seen = {"length": -1, "carets": ()}

    def body() -> str:
        return window.page.serialize()[0]

    def watch(*_args):
        text = body()
        if len(text) != seen["length"]:
            seen["length"] = len(text)
            say(seen=len(text), t=time.monotonic(), tail=text[-12:])
    window.buffer.connect("changed", watch)

    def carets():
        names = tuple(sorted(name for _offset, name, _hue, _anchor in window.page.collaborators().values()))
        if names != seen["carets"]:
            seen["carets"] = names
            say(caret=list(names), t=time.monotonic(),
                at=[offset for offset, *_ in window.page.collaborators().values()])
        return GLib.SOURCE_CONTINUE
    GLib.timeout_add(20, carets)

    def ready():
        live = window.live.active() if window.live is not None else None
        if live is None:
            return GLib.SOURCE_CONTINUE
        say(ready=True, device=live.device, name=live.name, body=body())
        GLib.io_add_watch(GLib.IOChannel.unix_new(sys.stdin.fileno()), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN, command)
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(20, ready)

    def type_text(text: str, every: int, where: str):
        window.editor.grab_focus()
        chars = list(text)
        count = [0]

        def step():
            if not chars:
                say(done="type", t=time.monotonic())
                return GLib.SOURCE_REMOVE
            spot = window.buffer.get_end_iter() if where == "end" and count[0] == 0 else None
            if where == "start" and count[0] == 0:
                spot = window.buffer.get_start_iter()
            if spot is not None:
                window.buffer.place_cursor(spot)
            char = chars.pop(0)
            window.buffer.insert_interactive_at_cursor(char, -1, True)
            count[0] += 1
            say(typed=count[0], t=time.monotonic(), char=char)
            return GLib.SOURCE_CONTINUE
        GLib.timeout_add(every, step)

    def command(channel, _condition):
        line = sys.stdin.readline()
        if not line:
            app.quit()
            return GLib.SOURCE_REMOVE
        order = json.loads(line)
        if order["do"] == "type":
            type_text(order["text"], int(order.get("every_ms", 120)), order.get("at", "end"))
        elif order["do"] == "undo":
            live = window.live.active()
            say(undone=bool(live and live.undo_step()), body=body())
        elif order["do"] == "caret":
            window.editor.grab_focus()
            window.buffer.place_cursor(window.buffer.get_iter_at_offset(int(order["at"])))
            say(moved=int(order["at"]))
        elif order["do"] == "report":
            window._flush_save()
            live = window.live
            stats = {"sent": live.sent_batches, "unsent": live.unsent_batches, "received": live.received_batches,
                     "commits": live.commits} if live else {}
            stored = window.store.get_note(NOTE)
            say(report=True, body=body(), title=window.title_entry.get_text(), saved=stored.body,
                carets=[name for _o, name, _h, _a in window.page.collaborators().values()], stats=stats,
                copies=[n.title for n in window.store.list_notes() if n.title.endswith("(other copy)")])
        elif order["do"] == "shot":
            # The window as drawn, for a look at the other device's caret and selection.
            paintable = Gtk.WidgetPaintable.new(window)
            snapshot = Gtk.Snapshot()
            paintable.snapshot(snapshot, window.get_width(), window.get_height())
            node = snapshot.to_node()
            renderer = window.get_native().get_renderer()
            texture = renderer.render_texture(node, None)
            texture.save_to_png(order["path"])
            say(shot=order["path"])
        elif order["do"] == "select":
            window.editor.grab_focus()
            window.buffer.select_range(window.buffer.get_iter_at_offset(int(order["from"])),
                                       window.buffer.get_iter_at_offset(int(order["to"])))
            say(selected=[order["from"], order["to"]])
        elif order["do"] == "quit":
            window.close()            # saves, commits the account's copy, leaves the room
            say(quit=True)
            GLib.timeout_add(300, lambda: os._exit(0))
        return GLib.SOURCE_CONTINUE

    app.hold()
    GLib.MainLoop().run()


if __name__ == "__main__":
    os.environ.setdefault("GSK_RENDERER", "cairo")
    main()
