# SPDX-License-Identifier: Apache-2.0
"""lumaui-conform fixture: Clock (prairie_apps.clock) in TV posture over its in-memory sample.

Run by the conform harness as `bin/run --module clock_tv` (scenario tv-clock) with
LUMA_POSTURE=tv and Clock's own fixture switches (LUMA_CLOCK_FIXTURE, LUMA_CLOCK_NOW,
LUMA_CLOCK_CAPTURE_TIME): the desktop's sample with Oakland's own zone, so the cities'
times are the zones' real ones at 4:11:47 PM on Friday 25 September 2026.
LUMA_CONFORM_CLOCK_STATE picks what the Design Center's TV mockup (mockups/luma-tv-clock.html,
?s=) shows: world, add, remove, alarms, edit, new, empty, sw, timer, timer-run, idle.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("LUMA_POSTURE", "tv")
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from prairie_apps import clock as C  # noqa: E402
from prairie_apps.clock_backend import Countdown  # noqa: E402

STATE = os.environ.get("LUMA_CONFORM_CLOCK_STATE", "world")
WAKE_UP = "00000000000000000000000000000011"


def _window():
    return next((w for w in Gtk.Window.list_toplevels() if isinstance(w, C.ClockWindow)), None)


def drive() -> bool:
    window = _window()
    tv = getattr(window, "tv_view", None)
    if tv is None or not tv.get_mapped() or tv.get_width() < 100:
        return GLib.SOURCE_CONTINUE
    focus = tv.focus
    if STATE == "add":
        focus.focus(tv.add_card)
        tv._open_add()
    elif STATE == "remove":
        record = window.store.world_clocks()[0]
        focus.focus(tv._city_cards[0])
        tv._ask_remove(record, tv._city_cards[0])
    elif STATE in ("alarms", "edit", "new", "empty"):
        if STATE == "empty":
            for alarm in window.store.alarms():
                window.store.delete_alarm(alarm.uid)
            window._load_alarms()
            tv._load_alarms()
        focus.focus(tv.tabs[1])
        if STATE == "edit":
            alarm = next(a for a in window.store.alarms() if a.uid == WAKE_UP)
            focus.focus(next(row for a, row, _s in tv._alarm_rows if a.uid == WAKE_UP))
            tv._edit_alarm(alarm)
        elif STATE == "new":
            focus.focus(tv.new_button)
            tv._edit_alarm(None)
    elif STATE == "sw":
        stopwatch = window.stopwatch
        stopwatch.reset()
        # 1:24.56 with three laps; the half hundredth keeps int(value * 100) on the shown figure
        stopwatch._base = 84.565
        stopwatch.laps[:] = [(27.805, 27.805), (29.145, 56.945), (27.625, 84.565)]
        focus.focus(tv.tabs[2])
    elif STATE in ("timer", "timer-run"):
        if STATE == "timer-run":
            window.countdown = Countdown(300, clock=C.capture_clock())
            window.countdown.resume_with(222.5)   # 3:42 left at the capture: rings at 4:15 PM
        focus.focus(tv.tabs[3])
        if STATE == "timer-run":
            tv.refresh()
            focus.focus(tv.ab_primary)
    elif STATE == "idle":
        tv.idle.go_idle()
    return GLib.SOURCE_REMOVE


def main() -> int:
    GLib.timeout_add(400, drive)
    return C.main([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
