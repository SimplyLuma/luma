# SPDX-License-Identifier: Apache-2.0
"""What Beam is said to be right after it was told: its own word counts, also when that comes first."""
import threading

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from luma_nearby_hand import beam as beam_module  # noqa: E402


class Conn:
    def signal_subscribe(self, *_args):
        return 1


def told(monkeypatch, says):
    """Beam at contacts is told "nobody"; `says` are its own words before the command's end is heard."""
    monkeypatch.setattr(Gio, "bus_watch_name_on_connection", lambda *_a: 1)
    monkeypatch.setattr(threading, "Thread", lambda **_k: type("T", (), {"start": lambda self: None})())
    b = beam_module.Beam(Conn(), "", lambda _r: None, lambda: None, lambda _m: None)
    b.running, b.now = True, "contacts"
    b.want("nobody")
    for reach in says:
        b._props(None, None, None, None, None, GLib.Variant("(sa{sv}as)", ("", {"Reach": GLib.Variant("s", reach)}, [])))
    b._done("nobody", 0, "")
    return b.reach


def test_changed_elsewhere_before_the_command_ended(monkeypatch):
    assert told(monkeypatch, ["nobody", "everyone"]) == "everyone"


def test_told(monkeypatch):
    assert told(monkeypatch, ["nobody"]) == "nobody"
    assert told(monkeypatch, []) == "nobody"
