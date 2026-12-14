# SPDX-License-Identifier: Apache-2.0
"""Which version of each page was last synced, kept in the library with the page.

The sync state lies beside the library and may be newer, older or lost: people
put backups back. What is in the library goes with it, so a page that is still
as its own record says was not written in, whatever the state says, and takes
the host's version.

- ``sync-version:<page>``: the acknowledgement (``etag``, ``sent``, ``meta``,
  ``lossy``) of the version this page and the host last had in common, ``at``,
  when that version was written, and ``past``, the ones before it. A version is
  its content and the time it was written, so writing an earlier text again is
  a new version. A host that lists a past version is behind: it went back to an
  earlier copy of its data, or was sent one.
- ``sync-library``: ``[count, random]``, renewed with every change to the
  records. The state keeps the same; where they differ, the library and the
  state are not of the same time, and the count says which is the older one.
- ``sync-apart``: {page: its modified_at}, the pages written here while another account was signed in
  (``withheld`` in the state), so that they stay here when the state is lost.

- the table ``note_synced``: that version itself, title, text and formatting, for
  merging a page changed on two devices against it (notes_merge.py). Only for
  pages with a checklist and for short ones (KEPT_LIST, KEPT_SHORT): a short page
  fits in the space its record takes anyway, all of them would be the library a
  second time. With it, when each of its lines came (notes_merge.came). It
  counts only while it is the version the record names, and the library itself
  (triggers, so any version of Notes) removes it with that record, and when the
  page goes to Recently Deleted or for good.

The standalone app keeps ``at`` and ``past`` in its acknowledgements
(``cloud-ack:``), which are in the library already.
"""
from __future__ import annotations

import hashlib
import json
import os

from . import notes_merge

ROW, LIBRARY, APART = "sync-version:", "sync-library", "sync-apart"
PAST = 64
FIELDS = ("etag", "sent", "meta", "lossy")
# The longest page kept whole, in bytes as written here: with a checklist, and without.
KEPT_LIST, KEPT_SHORT = 128 * 1024, 2 * 1024
PAGE = ("title", "body", "folder_id", "favorite", "meta")
SCHEMA = """
CREATE TABLE IF NOT EXISTS note_synced (
    note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
    version TEXT NOT NULL,
    page TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS note_synced_deleted AFTER UPDATE OF deleted_at ON notes WHEN NEW.deleted_at IS NOT NULL
    BEGIN DELETE FROM note_synced WHERE note_id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS note_synced_forgotten AFTER DELETE ON metadata
    WHEN OLD.key LIKE 'sync-version:%' OR OLD.key LIKE 'cloud-ack:%'
    BEGIN DELETE FROM note_synced WHERE note_id=substr(OLD.key, instr(OLD.key, ':') + 1); END;
"""


def acknowledgement(entry: dict) -> dict:
    return {key: entry[key] for key in FIELDS if entry.get(key)}


def _version(etag: str, at: str) -> str:
    return hashlib.sha256(f"{etag}|{at}".encode()).hexdigest()[:16]


def following(before: dict | None, etag: str, at: str) -> dict:
    """``at`` and ``past`` of a version that follows the one in ``before``."""
    past, now = list((before or {}).get("past", ())), _version(etag, at)
    if before and before.get("at"):
        past.append(_version(before["etag"], before["at"]))
    return {"at": at, "past": [version for version in dict.fromkeys(past) if version != now][-PAST:]}


def is_past(row: dict | None, item: dict) -> bool:
    """Whether the host's version is one this page already had, before the one it was last synced at. A version
    can be sent again on top of a later one (both were kept then), so two devices may have seen two versions in
    opposite orders: it must be the earlier one by its time too, or each would send its own for ever."""
    at = str(item.get("modified_at") or "~")
    return bool(row) and at < str(row.get("at")) and _version(str(item.get("etag")), at) in row.get("past", ())


def _read(value: str) -> object:
    try:
        return json.loads(value)
    except ValueError:
        return None


def rows(store) -> dict[str, dict]:
    """A record that cannot be read is as none."""
    found = {key.removeprefix(ROW): _read(value) for key, value in store.connection.execute(
        "SELECT key,value FROM metadata WHERE key LIKE ?", (ROW + "%",))}
    return {note_id: row for note_id, row in found.items()
            if isinstance(row, dict) and isinstance(row.get("etag"), str) and isinstance(row.get("past", []), list)}


def put_row(connection, note_id: str, row: dict, page: dict | None = None) -> None:
    """``page``: that version as it travels, to be kept with its record."""
    put_page(connection, note_id, page, row["etag"], row.get("meta"))
    connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                       (ROW + note_id, json.dumps(row, sort_keys=True, separators=(",", ":"))))


def put_page(connection, note_id: str, page: dict | None, etag: str, meta: str | None) -> None:
    """Keep the synced version itself, or what is kept of an earlier one goes."""
    text = None
    if page is not None and meta and isinstance(page.get("meta"), dict):
        _of, before = _kept(connection, note_id)
        text = json.dumps({**{key: page.get(key) for key in PAGE}, "came": notes_merge.came(*(
            {"body": each["body"], "runs": each["meta"].get("runs") or [], "came": each.get("came")} if each else None
            for each in (page, before)))}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        listed = any(run.get("style") == "checklist" for run in page["meta"].get("runs", ()))
        if len(text.encode()) > (KEPT_LIST if listed else KEPT_SHORT):
            text = None
    if text is None:
        connection.execute("DELETE FROM note_synced WHERE note_id=?", (note_id,))
    else:
        connection.execute("INSERT OR REPLACE INTO note_synced(note_id,version,page) SELECT id,?,? FROM notes "
                           "WHERE id=? AND deleted_at IS NULL", (f"{etag}|{meta}|{_checksum(text)}", text, note_id))


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def page(store, note_id: str, etag: str | None, meta: str | None) -> dict | None:
    """The version last synced, if it is kept here and is that one, whole."""
    version, found = _kept(store.connection, note_id)
    return found if version == f"{etag}|{meta}" else None


def _kept(connection, note_id: str) -> tuple[str | None, dict | None]:
    row = connection.execute("SELECT version,page FROM note_synced WHERE note_id=?", (note_id,)).fetchone()
    version, _bar, checksum = row[0].rpartition("|") if row else ("", "", "")
    found = _read(row[1]) if row and checksum == _checksum(row[1]) else None
    return (version, found) if isinstance(found, dict) and set(found) == {*PAGE, "came"} else (None, None)


def pages(store) -> set[str]:
    return {row[0] for row in store.connection.execute("SELECT note_id FROM note_synced")}


def drop_row(store, note_id: str) -> None:
    with store.connection:
        store.connection.execute("DELETE FROM metadata WHERE key=?", (ROW + note_id,))


def library(store) -> list | None:
    row = store.connection.execute("SELECT value FROM metadata WHERE key=?", (LIBRARY,)).fetchone()
    mark = _read(row[0]) if row else None
    return mark if isinstance(mark, list) and len(mark) == 2 and type(mark[0]) is int else None


def apart(store) -> dict[str, str]:
    row = store.connection.execute("SELECT value FROM metadata WHERE key=?", (APART,)).fetchone()
    pages = _read(row[0]) if row else None
    return pages if isinstance(pages, dict) else {}


def put_apart(store, pages: dict[str, str]) -> None:
    if pages != apart(store):
        with store.connection:
            store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                                     (APART, json.dumps(pages, sort_keys=True)))


def renew_library(connection, *seen) -> list:
    mark = [max([0, *(mark[0] for mark in seen if mark)]) + 1, os.urandom(6).hex()]
    connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", (LIBRARY, json.dumps(mark)))
    return mark
