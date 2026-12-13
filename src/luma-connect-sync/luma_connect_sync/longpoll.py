# SPDX-License-Identifier: Apache-2.0
"""When the next long-poll (``GET wait``) may go out, and what it asks for (service.Service.poller).

An answer with news is followed by the next wait at once. Nothing else is: the Hub answers a wait early only when
there is news, so an early answer without any is held back, longer each time, and however much news there is, waits
stay under a steady rate. A wait names the registry version the Hub last told of, not the one this device holds:
fetching a registry takes seconds, and the Hub answers at once for as long as the two differ.
"""
from __future__ import annotations

import random
import time

EARLY = 10.0                # seconds: an answer sooner than this is expected only with news
EMPTY_MAX = 60.0            # the longest pause after early answers without news
BURST = 60                  # waits in a row at full speed (a slider dragged on another device) ...
REFILL = 2.0                # ... then one every this many seconds: 1800 an hour, half of what the Hub allows
REGISTRY_RETRY = 10.0       # a registry the Hub told of and this device couldn't take yet: asked for again after this,
REGISTRY_RETRY_MAX = 900.0  # twice as long each time, up to this


class LongPoll:
    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.empty = 0                      # early answers without news in a row
        self.tokens, self.filled_at = float(BURST), clock()
        self.registry: int | None = None    # the version the Hub last told of
        self.tries, self.retry_at = 0, 0.0

    def hold(self, started: float, timeout: float, news: bool) -> float:
        """Seconds before the next wait, after an answer to the one sent at ``started``."""
        now = self.clock()
        self.tokens = min(float(BURST), self.tokens + (now - self.filled_at) / REFILL) - 1
        self.filled_at = now
        early = now - started < (min(EARLY, timeout / 2) if timeout else EARLY)
        self.empty = self.empty + 1 if early and not news else 0
        # The first one costs nothing: news can come and be read by a cycle before the wait says so.
        pause = min(EMPTY_MAX, 2.0 ** min(self.empty - 1, 10)) * random.uniform(0.8, 1.2) if self.empty > 1 else 0.0
        return max(pause, -self.tokens * REFILL)

    def ask(self, held: int, longest: int) -> tuple[int, int, bool]:
        """(the registry version to name, the timeout, whether to fetch the registry now); ``held`` is this device's."""
        known = held if self.registry is None else self.registry
        if known <= max(held, 0):           # nothing newer (0: none published; an older one is never taken)
            self.tries = 0
            return max(0, known), longest, False
        now = self.clock()
        fetch = now >= self.retry_at
        if fetch:
            self.retry_at = now + min(REGISTRY_RETRY_MAX, REGISTRY_RETRY * 2 ** min(self.tries, 10))
            self.tries += 1
        return known, max(1, min(longest, int(self.retry_at - now) + 1)), fetch

    def told(self, version: object) -> bool:
        """The answer's registry version; True when it is news."""
        if not isinstance(version, int) or isinstance(version, bool) or version == self.registry:
            return False
        news = self.registry is None or version > self.registry
        self.registry = version
        if news:
            self.tries, self.retry_at = 0, 0.0
        return news
