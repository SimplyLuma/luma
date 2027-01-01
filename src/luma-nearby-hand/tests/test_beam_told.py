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


class Waiting:
    """Beam at my-devices, and Contacts chosen for Nearby. `commands` are the reaches its command was started with."""

    def __init__(self, monkeypatch):
        monkeypatch.setattr(Gio, "bus_watch_name_on_connection", lambda *_a: 1)
        monkeypatch.setattr(GLib, "timeout_add_seconds", lambda *_a: 1)
        self.commands, self.kept = [], []

        def thread(args=(), **_k):
            return type("T", (), {"start": lambda _self: self.commands.append(args[0])})()
        monkeypatch.setattr(threading, "Thread", thread)
        self.beam = beam_module.Beam(Conn(), "", self.kept.append, lambda: None, lambda _m: None)
        self.beam.running, self.beam.now = True, "my-devices"
        self.beam.want("contacts")

    def says(self, reach):
        self.beam._props(None, None, None, None, None,
                         GLib.Variant("(sa{sv}as)", ("", {"Reach": GLib.Variant("s", reach)}, [])))


def test_stricter_choice_ends_a_looser_one_that_waits(monkeypatch):
    w = Waiting(monkeypatch)
    w.beam._done("contacts", 1, "failed")
    w.says("nobody")
    w.beam._tell()  # the retry
    assert (w.commands, w.beam.wanted, w.kept[-1], w.beam.reach) == (["contacts"], "", "", "nobody")


def test_stricter_choice_while_the_command_still_runs(monkeypatch):
    # The command fails after all.
    w = Waiting(monkeypatch)
    w.says("nobody")
    assert w.kept[-1] == "nobody"  # also over a restart
    w.beam._done("contacts", 1, "failed")
    w.beam._tell()
    assert (w.commands, w.beam.wanted, w.beam.reach) == (["contacts"], "", "nobody")
    # It gets through after all: Beam is told again.
    w = Waiting(monkeypatch)
    w.says("nobody")
    w.says("contacts")
    w.beam._done("contacts", 0, "")
    assert w.commands == ["contacts", "nobody"]


def test_what_is_no_stricter_choice_leaves_it_waiting(monkeypatch):
    w = Waiting(monkeypatch)
    w.beam._done("contacts", 1, "failed")
    for reach in ("my-devices", "everyone"):  # said again without a change; looser
        w.says(reach)
        w.beam._tell()
        assert w.beam.wanted == "contacts"
        w.beam._done("contacts", 1, "failed")
    assert w.commands == ["contacts"] * 3


def test_its_answer_to_the_choice_before_is_no_new_one(monkeypatch):
    # Nobody, then Contacts at once: Beam says Nobody while the first command runs, or only after its end.
    for late in (False, True):
        w = Waiting(monkeypatch)
        w.beam._done("contacts", 0, "")
        w.beam.want("nobody")
        w.beam.want("contacts")
        if not late:
            w.says("nobody")
        w.beam._done("nobody", 0, "")
        if late:
            w.says("nobody")
        assert w.beam.wanted == "contacts" and w.commands == ["contacts", "nobody", "contacts"]
