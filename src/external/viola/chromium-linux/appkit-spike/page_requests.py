# SPDX-License-Identifier: GPL-3.0-only
"""Nonblocking, generation-scoped CDP requests for page attachment and sizing."""
from gi.repository import GLib

LIMIT_MS = 3000
LONGEST_MS = 60000


class PageRequests:
    def __init__(self, engine, submit, error):
        self.engine, self.submit, self.error = engine, submit, error
        self.pending = {}

    def clear(self):
        for timer in self.pending.values():
            if timer:
                GLib.source_remove(timer)
        self.pending.clear()

    def call(self, method, params, session, done, *, needed=False):
        """Send one request; `done` gets its result, or None without one.

        A request the page can't be shown without is `needed`: a page that is
        busy for long, or a slow computer, still answers it, so it has no time
        limit. Giving up left the page blank for good: it had been captured at
        the wrong size, and a still page sends no second frame. The first
        answer counts. A page's own settings are sent again meanwhile, at
        growing intervals, in case the page they went to was replaced; an
        attachment is not, each would be a session of its own.
        """
        token = object()
        patience = [LIMIT_MS]
        def settle(value=None, error=None, expired=False):
            timer = self.pending.pop(token, None)
            if timer is None:
                return False
            if timer and not expired:
                GLib.source_remove(timer)
            if error is not None and not isinstance(error, TimeoutError) and not any(
                    text in str(error) for text in ('Session with given id not found',
                                                  'No target with given id', 'Target closed')):
                self.error(str(error))
            else:
                done(value)
            return False
        def overdue():
            if not needed:
                return settle(error=TimeoutError(method), expired=True)
            if token in self.pending and session is not None:
                patience[0] = min(patience[0] * 2, LONGEST_MS)
                self.pending[token] = GLib.timeout_add(patience[0], overdue)
                self.submit(write)
            elif token in self.pending:
                self.pending[token] = 0
            return False
        self.pending[token] = GLib.timeout_add(LIMIT_MS, overdue)
        def received(response):
            try:
                value = response.result()
            except Exception as error:
                GLib.idle_add(settle, None, error)
            else:
                GLib.idle_add(settle, value)
        def write():
            # Only the pipe write occupies the executor, never the renderer's
            # response. Catch here so a closed target cannot fail its executor.
            if token not in self.pending:
                return
            try:
                self.engine.request(method, params, session).add_done_callback(received)
            except Exception as error:
                GLib.idle_add(settle, None, error)
        self.submit(write)
