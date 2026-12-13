# SPDX-License-Identifier: Apache-2.0
"""Which versions each of an app's connections has been given, so that resolving siblings or deleting a
record never removes one that the app couldn't have shown (ADR-057 §3.5).

Two things say a connection has a version: an answer carried it, or the connection called ``FetchChanges`` with a
token from after it (an app saves a token only once it has applied what came before it). Answers with a single
version aren't noted: the app proves it has that one by naming it.

Kept in memory, for a bounded number of records. What is forgotten (a restart of the service, a closed connection,
too many records) counts as never given: the call answers ``conflict`` with the record, and can be made again.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

MAX_RECORDS = 2048                 # records with siblings, per app
MAX_TOKENS = 256                   # (connection, zone) pairs, per app


class Given:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.records: OrderedDict[tuple[str, str, str], frozenset[str]] = OrderedDict()
        self.tokens: OrderedDict[tuple[str, str], int] = OrderedDict()

    @staticmethod
    def _keep(table: OrderedDict, key: tuple, value, most: int) -> None:
        table[key] = value
        table.move_to_end(key)
        while len(table) > most:
            table.popitem(last=False)

    def record(self, sender: str, label: str, name: str, versions: frozenset[str]) -> None:
        with self.lock:
            if len(versions) > 1:
                self._keep(self.records, (sender, label, name), versions, MAX_RECORDS)
            else:
                self.records.pop((sender, label, name), None)

    def token(self, sender: str, label: str, seq: int) -> None:
        with self.lock:
            self._keep(self.tokens, (sender, label), max(seq, self.tokens.get((sender, label), 0)), MAX_TOKENS)

    def has(self, sender: str, label: str, row: dict, versions: set[str]) -> bool:
        """Whether the connection has been given all of ``versions`` of the record in ``row``."""
        with self.lock:
            return row["seq"] <= self.tokens.get((sender, label), 0) \
                or versions <= self.records.get((sender, label, row["name"]), frozenset())

    def forget(self, sender: str) -> None:
        with self.lock:
            for table in (self.records, self.tokens):
                for key in [k for k in table if k[0] == sender]:
                    del table[key]
