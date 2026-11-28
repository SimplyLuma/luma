# SPDX-License-Identifier: Apache-2.0
"""Depot's side of the app-data review (luma-depot://app-data/<app_id>).

The host broker (org.projectluma.AppData1) reads both copies and applies the
choice; Depot never touches either profile itself. A sample run reads the
review from LUMA_DEPOT_APP_DATA_REVIEW so the screen can be measured.
"""
from __future__ import annotations

import json
import os
from typing import Callable

from gi.repository import Gio, GLib

BUS = "org.projectluma.AppData1"
PATH = "/org/projectluma/AppData1"

CHOICE_WORDS = {
    "keep-sandbox": "Keep this version's data",
    "import-native": "Use the older data",
    "keep-both": "Keep both",
}


def _call(method: str, args: tuple, done: Callable[[object, str], None]) -> None:
    sample = os.environ.get("LUMA_DEPOT_APP_DATA_REVIEW", "")
    if sample:
        value = json.loads(open(sample, encoding="utf-8").read()) if method == "Review" else "ready"
        GLib.idle_add(lambda: (done(value, ""), GLib.SOURCE_REMOVE)[1])
        return
    signature = "(s)" if method == "Review" else "(ss)"

    def finished(bus, result):
        try:
            text = bus.call_finish(result).unpack()[0]
            done(json.loads(text) if method == "Review" else text, "")
        except GLib.Error as error:
            done(None, Gio.DBusError.strip_remote_error(error) or error.message)
            return
        except ValueError:
            done(None, "The review could not be read.")

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as error:
        done(None, error.message)
        return
    bus.call(BUS, PATH, BUS, method, GLib.Variant(signature, args), GLib.VariantType.new("(s)"),
             Gio.DBusCallFlags.NONE, 120000, None, finished)


def fetch(app_id: str, done: Callable[[dict | None, str], None]) -> None:
    _call("Review", (app_id,), done)


def resolve(app_id: str, choice: str, done: Callable[[str | None, str], None]) -> None:
    _call("Resolve", (app_id, choice), done)
