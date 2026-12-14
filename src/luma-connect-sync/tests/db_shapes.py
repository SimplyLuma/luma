# SPDX-License-Identifier: Apache-2.0
"""Databases as apps of many kinds keep them, with made-up contents: what is in a new one, what a person has after a while,
what one use changes, and what is there after the app made it anew. For the limits of appfiles.judge_library."""
from __future__ import annotations

import contextlib
import os
import random
import sqlite3
from pathlib import Path


def word(rng: random.Random, n: int = 8) -> str:
    return "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(n))


def many(db, table: str, rows) -> None:
    rows = list(rows)
    if rows:
        db.executemany(f"INSERT INTO {table} VALUES({','.join('?' * len(rows[0]))})", rows)


class App:
    """``start``: what the app writes into a new library. ``fill``: a person's. ``add``: n things more. ``uses``: what a use does."""
    size = 100

    def __init__(self, size: int = 0) -> None:
        self.size = size or self.size

    def add(self, db, rng, n: int) -> None:
        many(db, self.table, (self.row(rng) for _ in range(n)))

    def edit(self, db, rng) -> None:
        db.execute(f"UPDATE {self.table} SET {self.text}=? WHERE rowid IN (SELECT rowid FROM {self.table} ORDER BY random() LIMIT 3)", (word(rng),))

    def drop(self, db, rng, part: float) -> None:
        db.execute(f"DELETE FROM {self.table} WHERE rowid IN (SELECT rowid FROM {self.table} ORDER BY random() LIMIT ?)", (round(part * self.count(db)),))

    def count(self, db) -> int:
        return db.execute(f"SELECT count(*) FROM {self.table}").fetchone()[0]

    def all_of_them(self, db, rng) -> None:
        """What some apps write into every row: seen, scanned at, sorted anew."""
        db.execute(f"UPDATE {self.table} SET {self.stamp}=?", (rng.getrandbits(30),))


class Notes(App):
    size, table, text, stamp = 40, "notes(title,body,at)", "body", "at"

    def start(self, db) -> None:
        db.execute("CREATE TABLE version(n)"); db.execute("CREATE TABLE books(id INTEGER PRIMARY KEY, name)")
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, title, body, at)"); db.execute("CREATE TABLE prefs(key,value)")
        many(db, "version", [(7,)]); many(db, "books(name)", [("Inbox",), ("Work",), ("Trash",)]); many(db, "prefs", [(f"key{n}", "default") for n in range(5)])

    def row(self, rng):
        return word(rng), word(rng, 200), rng.getrandbits(30)
    table = "notes"

    def add(self, db, rng, n):
        many(db, "notes(title,body,at)", (self.row(rng) for _ in range(n)))


class Tasks(Notes):
    size = 12


class Feeds(App):
    size, table, text, stamp = 1500, "articles", "title", "seen"

    def start(self, db):
        db.execute("CREATE TABLE feeds(url,title)"); db.execute("CREATE TABLE articles(url,title,body,seen)"); db.execute("CREATE TABLE meta(key,value)")
        many(db, "meta", [("schema", 12), ("sort", "new")])

    def row(self, rng):
        return f"https://example.org/{word(rng)}", word(rng, 30), word(rng, 120), rng.getrandbits(1)

    def fill(self, db, rng):
        many(db, "feeds", ((f"https://example.org/{word(rng)}.xml", word(rng)) for _ in range(30)))


class History(App):
    size, table, text, stamp = 3000, "visits", "title", "rank"

    def start(self, db):
        db.execute("CREATE TABLE visits(id INTEGER PRIMARY KEY,url,title,rank)"); db.execute("CREATE INDEX of_url ON visits(url)")

    def add(self, db, rng, n):
        many(db, "visits(url,title,rank)", ((f"https://example.org/{word(rng)}", word(rng, 20), rng.random()) for _ in range(n)))


class Queue(App):
    size, table, text, stamp = 200, "queue", "track", "place"

    def start(self, db):
        db.execute("CREATE TABLE queue(track,place)")

    def row(self, rng):
        return word(rng, 20), rng.getrandbits(20)


class Keys(App):
    """What a web app keeps: a few keys, large values."""
    size, table, text, stamp = 25, "items", "value", "value"

    def start(self, db):
        db.execute("CREATE TABLE items(key TEXT UNIQUE, value BLOB NOT NULL)"); many(db, "items", [("version", b"3"), ("theme", b"light")])

    def row(self, rng):
        return word(rng), word(rng, 300).encode()


class Counter(App):
    size, table, text, stamp = 1, "state", "value", "value"

    def start(self, db):
        db.execute("CREATE TABLE state(key,value)")

    def row(self, rng):
        return "count", rng.getrandbits(30)


class Prefs(Counter):
    size = 8

    def row(self, rng):
        return word(rng), rng.getrandbits(30)


class Chat(App):
    size, table, text, stamp = 2000, "messages", "body", "read"

    def start(self, db):
        db.execute("CREATE TABLE messages(sender,body,at,read)"); db.execute("CREATE VIRTUAL TABLE found USING fts4(body)")

    def add(self, db, rng, n):
        rows = [(word(rng), word(rng, 40), rng.getrandbits(30), 0) for _ in range(n)]
        many(db, "messages", rows); many(db, "found", [(row[1],) for row in rows])


class Cards(App):
    """Most of what is in it came with the app: 300 cards, and the person's 60."""
    size, table, text, stamp = 60, "cards", "answer", "due"

    def start(self, db):
        db.execute("CREATE TABLE cards(question,answer,due)"); many(db, "cards", [(f"question {n}", f"answer {n}", 0) for n in range(300)])

    def row(self, rng):
        return word(rng, 20), word(rng, 20), rng.getrandbits(20)


APPS = {cls.__name__: cls for cls in (Notes, Tasks, Feeds, History, Queue, Keys, Counter, Prefs, Chat, Cards)}


def make(path: Path, app: App, rng, filled: bool, wal: bool = False, more: int = 0, commits: int = 1) -> None:
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as db:
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN"); app.start(db)
        if filled:
            getattr(app, "fill", lambda *_a: None)(db, rng)
            for _ in range(commits):
                app.add(db, rng, -(-app.size // commits)); db.execute("COMMIT"); db.execute("BEGIN")
        app.add(db, rng, more); db.execute("COMMIT")


def change(path: Path, app: App, rng, what, how: str) -> None:
    """``how``: in place, as a new file written row by row ("anew"), or as a changed copy ("copy")."""
    if how != "in place":
        with contextlib.closing(sqlite3.connect(path)) as db, contextlib.closing(sqlite3.connect(f"{path}.new")) as new:
            if how == "anew":
                new.executescript("\n".join(db.iterdump())) if not isinstance(app, Chat) else db.backup(new)
            else:
                db.backup(new)
    at = path if how == "in place" else Path(f"{path}.new")
    with contextlib.closing(sqlite3.connect(at, isolation_level=None)) as db:
        db.execute("BEGIN"); what(db); db.execute("COMMIT")
    os.replace(at, path)
