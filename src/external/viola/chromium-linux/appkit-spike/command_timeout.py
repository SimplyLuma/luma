# SPDX-License-Identifier: GPL-3.0-only
"""Contain operational command timeouts without replaying browser actions."""
from collections import deque
import time


class EngineCommandTimeout(TimeoutError):
    def __init__(self, method, timeout, callers):
        super().__init__(f'{method} did not answer within {timeout} seconds')
        self.method = method
        # Only source filenames/function names/line numbers, never expressions,
        # parameters, clipboard text or page URLs.
        self.callers = callers


class CommandTimeoutPolicy:
    def __init__(self, engine_alive, notify, record, clock=time.monotonic):
        self.engine_alive, self.notify, self.record = engine_alive, notify, record
        self.clock = clock
        self.ready = False
        self.count = 0
        self.recent = deque(maxlen=32)
        self.last_notice = float('-inf')

    def handle(self, exception):
        if not isinstance(exception, TimeoutError) or not self.ready or not self.engine_alive():
            return False
        self.count += 1
        item = {'method': getattr(exception, 'method', 'service-state-wait'),
                'callers': getattr(exception, 'callers', [])}
        self.recent.append(item)
        self.record(item)
        now = self.clock()
        if now - self.last_notice >= 60:
            self.last_notice = now
            self.notify()
        # Do not call success continuations or replay an action: the engine may
        # already have committed it despite not answering before the deadline.
        return True

    def snapshot(self):
        return {'count': self.count, 'recent': list(self.recent)}


class FailureContainment:
    """One failed command is one feature that did nothing, not the end of every window.

    A qualification run, a browser that is still starting and a dead engine
    stop as before: there the failure is the result, or nothing is left to keep.
    The person is told when it was a command of theirs (an exception), at most
    once a minute; housekeeping (`quiet`, or only a message) goes to the journal.
    """
    def __init__(self, policy, interactive, stop, report, notify=lambda: None):
        self.policy, self.interactive, self.stop, self.report = policy, interactive, stop, report
        self.notify, self.last_notice = notify, float('-inf')

    def __call__(self, message):
        if self.interactive and self.policy.ready and self.policy.engine_alive():
            self.report('VIOLA_COMMAND_FAILED ' + str(message)[:500])
            now = self.policy.clock()
            if isinstance(message, Exception) and not getattr(message, 'quiet', False) and now - self.last_notice >= 60:
                self.last_notice = now
                self.notify()
            return False
        self.report('VIOLA_STOPPED ' + str(message)[:500])
        return self.stop(message)
