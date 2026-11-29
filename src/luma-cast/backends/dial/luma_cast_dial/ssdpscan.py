# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Periodic SSDP M-SEARCH on a worker thread, answers delivered on the GLib main loop."""

from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional, Tuple

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_cast_backend import netprobe

log = logging.getLogger(__name__)

ACTIVE_INTERVAL_S = 15
IDLE_INTERVAL_S = 60
# A receiver missing from this many searches in a row is gone.
MISSED_ROUNDS = 3

Search = Callable[[List[str]], List[Tuple[str, Dict[str, str]]]]


class Scanner:
    """found(sender, headers) per answer, then round_done(round) after each search."""

    def __init__(self, target: str, found: Callable[[str, Dict[str, str]], None],
                 round_done: Callable[[int], None], search: Optional[Search] = None):
        self.target = target
        self.found = found
        self.round_done = round_done
        self.search = search or (lambda targets: netprobe.ssdp_search(targets, wait=2.0))
        self.round = 0
        self._timer = 0
        self._busy = False

    def start(self, active: bool) -> None:
        self.stop()
        self.scan()
        self._timer = GLib.timeout_add_seconds(ACTIVE_INTERVAL_S if active else IDLE_INTERVAL_S,
                                               lambda: (self.scan(), True)[1])

    def stop(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def scan(self) -> None:
        if self._busy:
            return
        self._busy = True
        netprobe.run_in_thread(lambda: self.search([self.target]), self._done)

    def _done(self, answers, error) -> None:
        self._busy = False
        if error is not None:
            log.debug("SSDP search for %s failed: %s", self.target, error)
            return
        self.round += 1
        for sender, headers in answers or []:
            self.found(sender, headers)
        self.round_done(self.round)
