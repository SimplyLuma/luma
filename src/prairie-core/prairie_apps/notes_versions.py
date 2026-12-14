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
- ``sync-owner``: {account, sign_ins}, hashes: the account this library syncs with, and the sign-ins on this device
  it was used under since it was last checked (connect_library). A backup that is put back may say others.

The standalone app keeps ``at`` and ``past`` in its acknowledgements
(``cloud-ack:``), which are in the library already.
"""
from __future__ import annotations

import hashlib
import json
import os

ROW, LIBRARY, APART, OWNER = "sync-version:", "sync-library", "sync-apart", "sync-owner"
PAST = 64
FIELDS = ("etag", "sent", "meta", "lossy")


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


def put_row(connection, note_id: str, row: dict) -> None:
    connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                       (ROW + note_id, json.dumps(row, sort_keys=True, separators=(",", ":"))))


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


def owner(store) -> dict | None:
    row = store.connection.execute("SELECT value FROM metadata WHERE key=?", (OWNER,)).fetchone()
    said = _read(row[0]) if row else None
    return said if isinstance(said, dict) and isinstance(said.get("account"), str) and isinstance(said.get("sign_ins"), list) else None


def put_owner(store, account: str, sign_ins: list[str], mark: str = "") -> None:
    said = {"account": account, "sign_ins": sign_ins, **({"mark": mark} if mark else {})}
    if said != owner(store):
        with store.connection:
            store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                                     (OWNER, json.dumps(said, sort_keys=True)))


def used(store, sign_in: str) -> dict:
    """The library, also when nobody knows whose, is used under this sign-in from now on."""
    said = owner(store) or {"account": "", "sign_ins": []}
    if sign_in not in said["sign_ins"]:
        said["sign_ins"].append(sign_in)
        put_owner(store, said["account"], said["sign_ins"], said.get("mark", ""))
    return said


def renew_library(connection, *seen) -> list:
    mark = [max([0, *(mark[0] for mark in seen if mark)]) + 1, os.urandom(6).hex()]
    connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", (LIBRARY, json.dumps(mark)))
    return mark
