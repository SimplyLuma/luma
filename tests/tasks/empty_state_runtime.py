# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat ANGIN
"""Check the Tasks empty prompt above the quick-entry bar on a short display."""
import os
from pathlib import Path
import sys
import time

assert os.environ.get("LUMA_TASKS_ISOLATED_TEST") == "1"
root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "src/prairie-core"), str(root / "src/luma-platform/appkit")]
os.environ["LUMA_TASKS_FIXTURE"] = str(root / "tests/fixtures/tasks-v70.json")
from prairie_apps.tasks import TasksApplication
from gi.repository import GLib


def wait(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError(predicate.__name__)


app = TasksApplication()
assert app.register(None)
app.activate()
window = app.props.active_window


def prompt_above_bar():
    label = window.empty_state.description
    if not label.get_mapped() or not window.center.get_mapped():
        return False
    ok, bounds = label.compute_bounds(window)
    top = window.center._row_top(window)
    return (ok and bounds.get_height() > 0 and top is not None
            and 0 <= bounds.get_y() < bounds.get_y() + bounds.get_height() <= top)


try:
    wait(lambda: window.data["tasks"] and not window.busy)
    window.set_default_size(432, 480)
    wait(lambda: window.phone and 0 < window.get_height() <= 480)
    window._select_view("upcoming")
    window._phone_close_task()
    window._search("absent-task-813")
    wait(lambda: window.empty_state.get_mapped() and not window.scroll.get_mapped())
    # Wait for the phone bar to settle before comparing its screen position.
    settle = time.monotonic() + .7
    wait(lambda: time.monotonic() >= settle)
    assert prompt_above_bar(), "Empty prompt overlaps quick entry"
    window._search("")
    wait(lambda: window.scroll.get_mapped() and not window.empty_state.get_mapped())
finally:
    window.close()
    app.quit()
