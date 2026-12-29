# SPDX-License-Identifier: Apache-2.0
"""Everyone ends after ten minutes by a timer that exists only then; otherwise nothing wakes the service."""
import time
from types import SimpleNamespace

import pytest

daemon = pytest.importorskip("luma_nearby_hand.daemon", reason="needs PyGObject")


class Timers:
    """GLib's timers, wound by hand."""

    def __init__(self):
        self.waiting = []

    def timeout_add_seconds(self, seconds, callback):
        self.waiting.append((seconds, callback))
        return len(self.waiting)


def host(monkeypatch, reverts_at, step=lambda h: None):
    timers = Timers()
    monkeypatch.setattr(daemon.GLib, "timeout_add_seconds", timers.timeout_add_seconds, raising=False)
    h = SimpleNamespace(state=SimpleNamespace(d={"reverts_at": reverts_at}), revert_timer=0, synced=0)
    h._arm_revert = lambda: daemon.Host._arm_revert(h)
    h._revert_due = lambda: daemon.Host._revert_due(h)

    def sync():
        h.synced += 1
        step(h)
        h._arm_revert()

    h.sync_props = sync
    return h, timers


def test_no_timer_while_nothing_reverts(monkeypatch):
    h, timers = host(monkeypatch, 0)
    h._arm_revert()
    assert timers.waiting == []


def test_everyone_is_looked_at_until_it_reverted(monkeypatch):
    h, timers = host(monkeypatch, int(time.time()) + 600, lambda h: h.synced == 2 and h.state.d.update(reverts_at=0))
    h._arm_revert()
    h._arm_revert()
    assert len(timers.waiting) == 1, "one timer at a time"
    seconds, due = timers.waiting.pop()
    assert 1 <= seconds <= 15
    assert due() is False and h.synced == 1
    assert len(timers.waiting) == 1
    timers.waiting.pop()[1]()
    assert h.synced == 2 and timers.waiting == [] and h.revert_timer == 0


def test_the_last_look_comes_right_after_the_end(monkeypatch):
    h, timers = host(monkeypatch, int(time.time()) + 3)
    h._arm_revert()
    assert timers.waiting[0][0] in (3, 4)
