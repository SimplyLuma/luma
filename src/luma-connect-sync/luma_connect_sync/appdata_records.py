# SPDX-License-Identifier: Apache-2.0
"""Every record app data sync reads from the account, checked whole before anything else looks at it.

The Hub, a broken device or another version of Luma can put anything into a record. What comes out of here has the
types, names and sizes the rest of the code relies on; everything else is a ``BadRecord``, which stops that one app and
nothing more. No other exception leaves this module, whatever it is given, and its work is bounded by LIMITS.

A ``BadRecord`` names the kind of record and the rule it breaks, never what is in it: its text can go to the log.

* ``read_state(body, ...)``   a state's manifest, from its bytes in the account (or as a dict, from a note on this disk)
* ``read_zone(records, ...)`` all records of an app's zone at once: what is fine, and what is bad, by name
* ``read_head``, ``read_version``, ``read_mark``, ``read_use``, ``read_sweep``  one record
* ``write_state(manifest)``   a state's bytes for the account, and for a note on this disk
* ``shown(path)``             a path for people, D-Bus and logs
* ``read_presence``, ``read_devices``, ``read_blobs``                          the lists: apps per device, devices, pieces

Results are plain dicts (the TypedDicts below say what is in them), so a head can be written back with what a newer Luma
put into it: fields this version doesn't know stay, checked for shape only. Nothing handed in is changed.

A file's name is bytes. In memory a path is the str Python has for them (os.fsdecode: a byte that isn't UTF-8 is one of
U+DC80..U+DCFF), everywhere the same, and the checks are made on its bytes. In a record there is no such character: a path
or link target with such bytes is "//" and then the path, each of those bytes as %XX and "%" as %25, nothing else; its
entry says ``"raw": true``. No ordinary path starts with "/", so the two forms can't meet, and a reader that doesn't know
the form refuses the state instead of writing another name. ``write_state`` makes it, ``read_state`` undoes it. States
before version 3 (the old place) have the characters themselves, as the released versions write them.

Times are checked to be times, not to be plausible: whether one lies ahead of now is the caller's to judge (it has the
Hub's time). A state's id is computed from its content and compared with the one it claims.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypedDict

MAX_ENTRIES = 200_000                   # files, links and folders of one state, every CPU's included
MAX_LEVELS = 64                         # folders deep; digests.py holds folders to the same two limits
MAX_BODY = 64 * 1024 * 1024             # a state's manifest: 64 pieces of 1 MiB
MAX_FILE = 1024 ** 3                    # a file that travels; a larger one is in the state by name, size and digest
MAX_PIECE = 4 * 1024 * 1024
MAX_PIECES = 4_000_000                  # named by one state
MAX_RECORDS = 10_000                    # in one app's zone
MAX_NAME, MAX_PATH = 255, 4096          # bytes
MAX_SETTINGS = 4 * 1024 * 1024          # one dconf path's dump
MAX_NUMBER, MAX_TIME = 2 ** 63 - 1, 2 ** 53
MAX_LINE = 1000
NEWEST = 3                              # the manifest version this code writes

_ID = re.compile(r"[0-9a-f]{64}\Z")
_STATE = re.compile(r"[0-9a-f]{32}\Z")
_PARENT = re.compile(r"(old:)?[0-9a-f]{32}\Z")
_WORD = re.compile(r"[A-Za-z0-9_.-]{1,32}\Z")
_ODD = re.compile("[%\udc80-\udcff]")                 # what the raw form writes as %XX
_ESCAPED = re.compile(rb"%([0-9A-F]{2})")
RAW = "//"


class BadRecord(Exception):
    """``what``: state | head | version | mark | use | sweep | presence | devices | pieces. ``reason``: the rule it breaks."""

    def __init__(self, what: str, reason: str) -> None:
        super().__init__(f"{what}: {reason}")
        self.what, self.reason = what, reason


class FileEntry(TypedDict, total=False):
    t: str                              # f | d | l
    s: int                              # f: size; ds: its size on the disk of the device that sent it, where that differs
    ds: int
    h: str                              # f: SHA-256 of its bytes
    m: int                              # f, d: mode, 0 to 0o7777
    mt: int                             # f: time of the last change (ns)
    p: list[list]                       # f: [[piece, generation, offset, length]]: together exactly s bytes
    pad: list[list]                     # f: [[piece, generation]]
    to: str                             # l: target, relative and without ".."
    arch: str                           # f: the CPU it is built for
    k: str                              # f: "db"
    c: str                              # f: digest of a database's content
    u: str                              # f: the unit it belongs to
    large: str                          # f: the device that has it; no pieces
    wanted: bool                        # f, large: the device was the last known to have it; nobody has shown that it still does


class StateRecord(TypedDict, total=False):
    v: int
    state: str                          # computed here for version 3 and compared; absent in older ones
    parent: str
    app: str
    owner: str
    device: str
    used: dict | None
    files: dict[str, FileEntry]
    arch_files: dict[str, dict[str, FileEntry]]
    left_out: dict[str, str]
    dconf: dict[str, str]               # only the app's own paths
    emptied: bool
    created: int
    version: str
    version_date: int
    kind: str
    merged: list[str]                   # the other versions an app merged into it, by state id
    tied: list[str]                     # folders ("" = the app's own) whose files may be parts of one database


class Head(TypedDict, total=False):
    snapshot: str
    manifest: list[list]                # [[piece, generation]]
    owner: str
    device: str
    device_name: str
    parent: str | None
    state: str
    line: list[str]
    created: int
    since: int
    version: str
    version_date: int
    bytes: int
    old: str | None
    sweep: dict                         # {"device": str, "at": int | None}


class VersionRecord(TypedDict, total=False):
    state: str
    snapshot: str
    manifest: list[list]
    device: str
    device_name: str
    time: int
    kept: int
    size: int
    winner: str
    seen: int | None
    picked: bool
    auto: bool                          # 45 a: kept because another state replaced it in the account, without a notice
    sure: bool                          # both clocks of the device that wrote ``kept`` and ``seen`` agreed then
    large: list[list]                   # [[digest, device, size]]: large files that are kept with it, each on its device
    part: str                           # "settings": it says nothing about the app's files; "emptied": the person had deleted them


class OldRecord(TypedDict, total=False):
    """What of the old place is settled in this one (oldplace.py)."""
    old: str | None
    snapshot: str | None                # with ``manifest``: the list of files of the newest settled state
    manifest: list[list] | None
    era: dict[str, str] | None
    apart: list[str]                    # the old states whose app began anew, and what followed: not taken
    # while the newest one is among them, ``manifest`` is the list of the last one before them
    ids: list[str]


@dataclass(frozen=True)
class Zone:
    """An app's zone. ``bad``: {record name: BadRecord}; a bad head is in there too, and ``head`` is None then. A caller
    that sends or takes stops for any bad head or version (a sweep would delete what a bad version names); a page that
    only lists shows the app as failed and lists the rest."""
    head: Head | None = None
    versions: dict[str, VersionRecord] = field(default_factory=dict)        # by state id, the head's own not left out
    marks: dict[str, dict] = field(default_factory=dict)                    # "unsent:<device>", "gone:<device>", "said:<notice>"
    bad: dict[str, BadRecord] = field(default_factory=dict)
    old: OldRecord | None = None

    def stop(self) -> None:
        """Raise the first bad head or version there is."""
        for name, error in sorted(self.bad.items()):
            if name == "head" or name.startswith("version:") or name == "*":
                raise error


# ---------------------------------------------------------------- the parts

def _text(value: object, most: int = 256) -> bool:
    """A string that can be stored, shown and used as a name: no lone surrogates, no NUL."""
    if type(value) is not str or len(value) > most or "\0" in value:
        return False
    if value.isascii():
        return True
    try:
        return len(value.encode()) <= most * 4
    except UnicodeEncodeError:
        return False


def _number(value: object, least: int = 0, most: int = MAX_NUMBER) -> bool:
    return type(value) is int and least <= value <= most


def _bytes(name: str) -> bytes | None:
    """The bytes a name is on the disk, or None where it is the name of none."""
    try:
        data = name.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return None
    return data if data.decode("utf-8", "surrogateescape") == name else None


def _is_raw(name: str) -> bool:
    """Whether it has bytes that aren't UTF-8 (or is no name at all)."""
    if name.isascii():
        return False
    try:
        name.encode()
        return False
    except UnicodeEncodeError:
        return True


def escaped(name: str) -> str:
    """A path or link target as a record has it: itself, or the raw form."""
    if not _is_raw(name):
        return name
    if _bytes(name) is None:
        raise BadRecord("state", "a name that is no name")
    return RAW + _ODD.sub(lambda found: f"%{ord(found[0]) & 0xff:02X}", name)


def unescaped(text: str) -> str:
    """The name behind the raw form. There is one way to write each name; any other is refused."""
    if text[:2] != RAW or len(text) > 3 * MAX_PATH + 2 or _is_raw(text):
        raise BadRecord("state", "a name in no known form")
    name = _ESCAPED.sub(lambda found: bytes([int(found[1], 16)]), text[2:].encode()).decode("utf-8", "surrogateescape")
    if not _is_raw(name) or escaped(name) != text:
        raise BadRecord("state", "a name in no known form")
    return name


def shown(name: str) -> str:
    """For people, D-Bus and logs: bytes that are no text as U+FFFD. Not a name any more."""
    return name.encode("utf-8", "surrogatepass").decode("utf-8", "replace") if _bytes(name) is None else \
        name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def path_ok(rel: object) -> bool:
    """A path in the app's folder, as it is in memory: relative, in its shortest form, at most MAX_LEVELS deep."""
    if type(rel) is not str or len(rel) > MAX_PATH:
        return False
    data = _bytes(rel)
    if not data or len(data) > MAX_PATH or data[0] == 0x2f or 0 in data:
        return False
    parts = data.split(b"/")
    return len(parts) <= MAX_LEVELS and not any(part in (b"", b".", b"..") or len(part) > MAX_NAME for part in parts)


def _target_ok(to: object) -> bool:
    if type(to) is not str or len(to) > MAX_PATH:
        return False
    data = _bytes(to)
    return bool(data) and len(data) <= MAX_PATH and 0 not in data           # type: ignore[arg-type,operator]


def _plain(value: object, what: str, depth: int = 8, most: int = 10_000) -> None:
    """A field this version doesn't know: JSON, small and flat enough to be passed on."""
    stack, count = [(value, 0)], 0
    while stack:
        one, level = stack.pop()
        count += 1
        if level > depth or count > most:
            raise BadRecord(what, "a field is nested or filled too far")
        kind = type(one)
        if kind is str:
            if not _text(one, 65536):
                raise BadRecord(what, "a text that is no text")
        elif kind is dict or kind is list:
            if len(one) > most:                                             # type: ignore[arg-type]
                raise BadRecord(what, "a field is nested or filled too far")
            if kind is dict:
                for key in one:                                             # type: ignore[union-attr]
                    if not _text(key, MAX_PATH):
                        raise BadRecord(what, "a name that is no name")
                stack.extend((item, level + 1) for item in one.values())    # type: ignore[union-attr]
            else:
                stack.extend((item, level + 1) for item in one)             # type: ignore[union-attr]
        elif kind is int:
            if not -MAX_NUMBER <= one <= MAX_NUMBER:                        # type: ignore[operator]
                raise BadRecord(what, "a number out of range")
        elif kind is float:
            if not math.isfinite(one):                                      # type: ignore[arg-type]
                raise BadRecord(what, "a number out of range")
        elif one is not None and kind is not bool:
            raise BadRecord(what, "a value of no known type")


def _fields(value: object, what: str, rules: Mapping[str, Callable[[Any], bool]], need: Collection[str]) -> dict:
    """A copy of the record, each field by its rule, unknown ones by shape."""
    if type(value) is not dict:
        raise BadRecord(what, "isn't a record")
    if len(value) > 200:
        raise BadRecord(what, "too many fields")
    for name in need:
        if name not in value:
            raise BadRecord(what, f"has no {name}")
    for name, one in value.items():
        rule = rules.get(name) if type(name) is str else None
        if rule is None:
            if not _text(name):
                raise BadRecord(what, "a name that is no name")
            _plain(one, what)
        elif not rule(one):
            raise BadRecord(what, f"{name} isn't what it has to be")
    return dict(value)


def _id(value: object) -> bool:
    return type(value) is str and _ID.match(value) is not None


def _state_id(value: object) -> bool:
    return type(value) is str and _STATE.match(value) is not None


def _pair(value: object) -> bool:
    return type(value) is list and len(value) == 2 and _id(value[0]) and _number(value[1], 1)


def _part(value: object) -> bool:
    return type(value) is list and len(value) == 4 and _id(value[0]) and _number(value[1], 1) and \
        _number(value[2], 0, MAX_PIECE) and _number(value[3], 0, MAX_PIECE)


def _own_pieces(value: object) -> bool:
    return type(value) is list and 1 <= len(value) <= 64 and all(_pair(one) for one in value)


def _time(value: object) -> bool:
    return _number(value, 0, MAX_TIME)


def _maybe(rule: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda value: value is None or rule(value)


def _device(value: object) -> bool:
    return bool(value) and _text(value, 128) and "/" not in value           # type: ignore[operator]


def _use(value: object) -> bool:
    return type(value) is dict and len(value) <= 20 and _device(value.get("device")) and \
        (value.get("at") is None or _time(value["at"])) and type(value.get("sure", False)) is bool and _time(value.get("near", 0)) and \
        all(_text(name) for name in value)


def _sweep(value: object) -> bool:
    return type(value) is dict and len(value) <= 20 and _device(value.get("device")) and (value.get("at") is None or _time(value["at"])) and \
        all(_text(name) for name in value)


# ---------------------------------------------------------------- one record

_HEAD = {"snapshot": _state_id, "manifest": _own_pieces, "owner": _text, "device": _device, "device_name": _text,
         "parent": lambda v: v is None or v == "" or type(v) is str and _PARENT.match(v) is not None,
         "state": lambda v: v == "" or _state_id(v), "line": lambda v: type(v) is list and len(v) <= MAX_LINE and all(_state_id(one) for one in v),
         "created": _time, "since": _maybe(_time), "version": _text, "version_date": _time, "bytes": _number,
         "old": lambda v: v is None or v == "" or type(v) is str and _PARENT.match(v) is not None, "sweep": _maybe(_sweep)}
_VERSION = {"state": _state_id, "snapshot": _state_id, "manifest": _own_pieces, "device": lambda v: v == "" or _device(v), "device_name": _text,
            "time": _time, "kept": _time, "size": _number, "winner": _text, "seen": _maybe(_time), "picked": lambda v: type(v) is bool, "part": lambda v: type(v) is str and v in ("", "settings", "emptied"), "sure": lambda v: type(v) is bool,
            "auto": lambda v: type(v) is bool, "large": lambda v: type(v) is list and len(v) <= 1000 and all(
                type(row) is list and len(row) == 3 and type(row[0]) is str and _ID.match(row[0]) is not None and _device(row[1]) and _number(row[2]) for row in v)}
_OLD = {"old": _maybe(_state_id), "snapshot": _maybe(_state_id), "manifest": _maybe(_own_pieces),
        "era": _maybe(lambda v: type(v) is dict and len(v) <= 16 and all(_text(key, 64) and _text(one, 64) for key, one in v.items())),
        "apart": lambda v: type(v) is list and len(v) <= MAX_LINE and all(_state_id(one) for one in v),
        "ids": lambda v: type(v) is list and len(v) <= MAX_LINE and all(_state_id(one) for one in v)}


def read_head(value: object, *, owner: str | None = None) -> Head:
    """``owner``: the publisher the app has here; another one's head is refused."""
    head = _fields(value, "head", _HEAD, ("snapshot", "manifest", "owner"))
    if owner is not None and head["owner"] != owner:
        raise BadRecord("head", "belongs to another publisher")
    return head                                                             # type: ignore[return-value]


def read_version(value: object, *, state: str | None = None) -> VersionRecord:
    """``state``: the id in the record's name. That the content has it too shows when its manifest is read (read_state)."""
    row = _fields(value, "version", _VERSION, ("state", "snapshot", "manifest", "device", "time", "kept", "winner"))
    if state is not None and row["state"] != state:
        raise BadRecord("version", "lies under another state's name")
    part = "" if row.get("size") or row.get("large") else "settings"        # written without the mark: no files, so none is held
    return {"device_name": "", "size": 0, "seen": None, "picked": False, "auto": False, "part": part, **row}     # type: ignore[typeddict-item,return-value]


def read_old(value: object) -> OldRecord:
    row = _fields(value, "old", _OLD, ("ids",))
    if row.get("manifest") and not row.get("snapshot"):
        raise BadRecord("old", "a list of files without its id")
    return row                                                              # type: ignore[return-value]


def read_mark(value: object) -> dict:
    """unsent:<device>, gone:<device>, said:<notice>: {"at": time}."""
    return _fields(value, "mark", {"at": _time}, ("at",))


def read_use(value: object) -> dict | None:
    """A use as appuse.Use.record() writes it. None is one: nobody used it."""
    if value is None:
        return None
    if not _use(value):
        raise BadRecord("use", "isn't a use")
    return dict(value)                                                      # type: ignore[call-overload]


def read_sweep(value: object) -> dict | None:
    if value is None:
        return None
    if not _sweep(value):
        raise BadRecord("sweep", "isn't a sweep")
    return dict(value)                                                      # type: ignore[call-overload]


def read_zone(records: object, *, owner: str | None = None) -> Zone:
    """All records of an app's zone, as Engine.all() gives them: {name: (version, value, writer)}. Never raises. Names this
    version doesn't know are passed over."""
    head, old, versions, marks, bad = None, None, {}, {}, {}
    if not isinstance(records, Mapping) or len(records) > MAX_RECORDS:
        return Zone(bad={"*": BadRecord("zone", "too many records, or none that can be read")})
    for name, row in records.items():
        if type(name) is not str or name not in ("head", "old") and not name.startswith(("version:", "unsent:", "gone:", "said:")):
            continue
        try:
            if not isinstance(row, (tuple, list)) or len(row) < 2:
                raise BadRecord("zone", "a row that is no row")
            if row[1] is None:
                continue                                                    # deleted
            if name == "head":
                head = read_head(row[1], owner=owner)
            elif name == "old":
                old = read_old(row[1])
            elif name.startswith("version:"):
                versions[name[8:]] = read_version(row[1], state=name[8:])
            else:
                if not _device(name.partition(":")[2]):
                    raise BadRecord("mark", "a name that is no name")
                marks[name] = read_mark(row[1])
        except BadRecord as error:
            bad[name] = error
    return Zone(head, versions, marks, bad, old)


def read_presence(value: object) -> dict:
    """A device's own list of the apps it has (``presence:<device>``): {"apps": [name], "app_data": int}."""
    row = _fields(value, "presence", {"apps": lambda v: type(v) is list and len(v) <= 20_000 and all(one and _text(one, 1024) for one in v),
                                      "app_data": lambda v: _number(v, 0, 1000)}, ())
    return {**row, "apps": list(row.get("apps") or []), "app_data": row.get("app_data", 0)}


def read_devices(value: object) -> list[dict]:
    """The account's devices as the Hub lists them."""
    if type(value) is not list or len(value) > 10_000:
        raise BadRecord("devices", "isn't a list")
    return [_fields(row, "devices", {"device": _device, "name": _maybe(_text), "class": _maybe(_text), "last_seen_at": _maybe(_time)}, ("device",))
            for row in value]


def read_room(value: object) -> int | None:
    """The bytes that are free in the account, from the Hub's answer about it. None: it doesn't say."""
    usage = value.get("usage") if type(value) is dict else None
    if type(usage) is not dict or not _number(usage.get("quota_bytes")) or not _number(usage.get("bytes")):
        return None
    return max(0, usage["quota_bytes"] - usage["bytes"])


def read_blobs(value: object) -> set[str]:
    """The ids of the pieces in a zone, from Engine.list_blobs()."""
    if type(value) is not list or len(value) > 4 * MAX_PIECES:
        raise BadRecord("pieces", "isn't a list")
    out = set()
    for row in value:
        if type(row) is not dict or not _id(row.get("id")):
            raise BadRecord("pieces", "one has no id")
        out.add(row["id"])
    return out


# ---------------------------------------------------------------- a state

def _number_of_json(_text_: str) -> None:
    raise ValueError("no JSON number")


def _once(pairs: list[tuple[str, object]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a name twice")
    return out


def _parsed(body: bytes) -> object:
    if len(body) > MAX_BODY:
        raise BadRecord("state", "its manifest is too large")
    # Every value costs memory, however short it is in the body. What Luma writes has 6 bytes and more to each.
    if sum(body.count(mark) for mark in (b",", b"[", b"{")) > len(body) // 4 + 1000:
        raise BadRecord("state", "its manifest is made of too many values")
    try:
        return json.loads(body, parse_constant=_number_of_json, object_pairs_hook=_once)
    except (ValueError, RecursionError, MemoryError):                       # UnicodeDecodeError is a ValueError
        raise BadRecord("state", "its manifest isn't JSON") from None


_FILE_RULES: dict[str, Callable[[Any], bool]] = {
    "s": _number, "ds": _number, "h": _id, "m": lambda v: _number(v, 0, 0o7777), "mt": lambda v: _number(v, -MAX_NUMBER),
    "arch": lambda v: type(v) is str and _WORD.match(v) is not None, "k": lambda v: type(v) is str and _WORD.match(v) is not None, "c": _id, "u": path_ok,
    "large": _device, "wanted": lambda v: type(v) is bool}


def _entry(entry: object, missing_ok: bool) -> tuple[FileEntry, int]:
    """The entry and how many pieces it names. ``missing_ok``: it may have no pieces, being this device's own file."""
    if type(entry) is not dict or len(entry) > 40:
        raise BadRecord("state", "an entry that is no entry")
    kind, pieces, known = entry.get("t"), 0, 1
    if kind == "f":
        for name in ("s", "h", "m", "mt"):
            if name not in entry:
                raise BadRecord("state", f"a file has no {name}")
        parts, pads = entry.get("p"), entry.get("pad")
        if parts is not None:
            if type(parts) is not list or len(parts) > MAX_PIECES or not all(_part(one) for one in parts):
                raise BadRecord("state", "a file's pieces are malformed")
            pieces += len(parts)
        if pads is not None:
            if type(pads) is not list or len(pads) > MAX_PIECES or not all(_pair(one) for one in pads):
                raise BadRecord("state", "a file's padding is malformed")
            pieces += len(pads)
        for name, value in entry.items():
            rule = _FILE_RULES.get(name) if type(name) is str else None
            if rule is not None:
                if not rule(value):
                    raise BadRecord("state", f"a file's {name} isn't what it has to be")
            elif name not in ("t", "p", "pad"):
                if not _text(name):
                    raise BadRecord("state", "a name that is no name")
                _plain(value, "state", 4, 200)
        if "large" not in entry:
            if entry["s"] > MAX_FILE:
                raise BadRecord("state", "a file is larger than one that travels")
            if parts is None:
                if not missing_ok:
                    raise BadRecord("state", "a file has no pieces")
            elif sum(one[3] for one in parts) != entry["s"]:
                raise BadRecord("state", "a file's pieces aren't its size")
        return entry, pieces                                                # type: ignore[return-value]
    if kind == "d":
        if not _number(entry.get("m"), 0, 0o7777):
            raise BadRecord("state", "a folder's mode isn't one")
        known = 2
    elif kind == "l":
        if not _target_ok(entry.get("to")):
            raise BadRecord("state", "a link's target isn't one")
        known = 2
    else:
        raise BadRecord("state", "an entry of no known type")
    if len(entry) != known:
        _plain(entry, "state", 4, 200)
    return entry, 0                                                         # type: ignore[return-value]


def _rows_read(rows: dict, strict: bool) -> dict:
    """The files of a state as memory has them. ``strict``: from a record, where no other form of a raw name may be."""
    out, other = {}, False
    for rel, entry in rows.items():
        if type(rel) is not str or type(entry) is not dict:
            raise BadRecord("state", "an entry that is no entry")
        names = {key: entry[key] for key in ("to", "u") if type(entry.get(key)) is str}
        if strict and (_is_raw(rel) or any(map(_is_raw, names.values()))):
            raise BadRecord("state", "a name that is no text, and isn't in the form for those")
        raw = rel[:2] == RAW or names.get("to", "")[:2] == RAW
        if raw != ("raw" in entry) or raw and entry["raw"] is not True:
            raise BadRecord("state", "a name in another form than its entry says")
        if raw:
            other = True
            entry = {key: value for key, value in entry.items() if key != "raw"}
            entry.update({key: unescaped(value) for key, value in names.items() if value[:2] == RAW})
            rel = unescaped(rel) if rel[:2] == RAW else rel
        if rel in out:
            raise BadRecord("state", "a name twice")
        out[rel] = entry
    return out if other else rows


def _rows_written(rows: dict) -> dict:
    out = {}
    for rel, entry in rows.items():
        new = {key: escaped(value) if key in ("to", "u") else value for key, value in entry.items() if key != "raw"}
        name = escaped(rel)
        if name != rel or new.get("to") != entry.get("to"):
            new["raw"] = True
        out[name] = new
    return out


def write_state(manifest: Mapping) -> bytes:
    """A state's bytes, keys that start with "_" left out; what its snapshot id is made from. ``read_state`` of them gives
    the manifest back. BadRecord for a name no file can have."""
    state = {key: value for key, value in manifest.items() if not key.startswith("_")}
    if state.get("v", 0) >= NEWEST:
        state["files"] = _rows_written(state.get("files") or {})
        if state.get("arch_files"):
            state["arch_files"] = {arch: _rows_written(rows) for arch, rows in state["arch_files"].items()}
        if state.get("left_out"):
            state["left_out"] = {escaped(rel): why for rel, why in state["left_out"].items()}
        if state.get("tied"):
            state["tied"] = [escaped(rel) for rel in state["tied"]]
    return json.dumps(state, sort_keys=True).encode()


def _leaves(target: str) -> bool:
    """A link that can lead out of the folder: every device drops those."""
    return target.startswith("/") or ".." in target.split("/")


def _below(rel: str, links: Collection[str]) -> bool:
    at = rel.find("/")
    while at > 0:
        if rel[:at] in links:
            return True
        at = rel.find("/", at + 1)
    return False


_STATE_FIELDS: dict[str, Callable[[Any], bool]] = {
    "v": lambda v: _number(v, 0, 1000), "state": lambda v: v == "" or _state_id(v),
    "parent": lambda v: v is None or v == "" or type(v) is str and _PARENT.match(v) is not None,
    "app": _text, "owner": _text, "kind": _text, "device": lambda v: v == "" or _device(v), "used": _maybe(_use), "emptied": lambda v: type(v) is bool,
    "created": _time, "version": _text, "version_date": _time, "files": lambda v: type(v) is dict,
    "arch_files": lambda v: v is None or type(v) is dict and len(v) <= 64, "left_out": lambda v: v is None or type(v) is dict and len(v) <= MAX_ENTRIES,
    "dconf": lambda v: v is None or type(v) is dict and len(v) <= 1000,
    "merged": lambda v: type(v) is list and len(v) <= 1000 and all(map(_state_id, v)),
    "tied": lambda v: type(v) is list and len(v) <= 2000 and all(type(one) is str and len(one) <= 3 * MAX_PATH + 2 for one in v)}


def read_state(body: bytes | dict, *, app: str, owner: str, dconf: Iterable[str] = (), here: Collection[str] = (), snapshot: str | None = None) -> StateRecord:
    """A state's manifest. ``body``: its bytes, as the pieces in the head or version record hold them, or the dict a
    device has made or noted itself (keys that start with "_" are the caller's own and are passed through). ``dconf``: the
    paths the app may set; others are dropped. ``here``: paths of this device's own folder, which may have no pieces yet.
    ``snapshot``: the id the record gives the bytes.

    A version 3 state has the id its content gives (appdata.state_of), or is refused. Links that lead out of the folder are
    dropped, as by every version; a path below a link is refused."""
    strict = not isinstance(body, dict)
    if isinstance(body, (bytes, bytearray, memoryview)):
        body = bytes(body)
        if snapshot is not None and hashlib.sha256(body).hexdigest()[:32] != snapshot:
            raise BadRecord("state", "its manifest isn't the one its record names")
        value, own = _parsed(body), {}
        if type(value) is dict:                 # names for what a device notes beside a state, never part of one
            value = {key: one for key, one in value.items() if not key.startswith("_") and key != "chosen"}
    elif type(body) is dict:
        own = {key: one for key, one in body.items() if type(key) is str and key.startswith("_")}
        value = {key: one for key, one in body.items() if key not in own} if own else body
    else:
        raise BadRecord("state", "isn't a record")
    state = _fields(value, "state", _STATE_FIELDS, ("app", "owner", "files"))
    if state["app"] != app or state["owner"] != owner:
        raise BadRecord("state", "belongs to another app or publisher")
    if state.get("v", 0) > NEWEST:
        raise BadRecord("state", "was made by a newer version of Luma")
    files, arch_files, left_out = state["files"], state.get("arch_files") or {}, state.get("left_out") or {}
    if len(files) + sum(len(rows) if type(rows) is dict else 0 for rows in arch_files.values()) > MAX_ENTRIES:
        raise BadRecord("state", "too many files")
    if state.get("v", 0) == NEWEST:
        state["files"] = files = _rows_read(files, strict)
        state["arch_files"] = arch_files = {arch: _rows_read(rows, strict) if type(rows) is dict else rows for arch, rows in arch_files.items()}
        if strict and any(type(rel) is not str or _is_raw(rel) for rel in left_out):
            raise BadRecord("state", "what it leaves out is malformed")
        plain = {unescaped(rel) if type(rel) is str and rel[:2] == RAW else rel: why for rel, why in left_out.items()}
        if len(plain) != len(left_out):
            raise BadRecord("state", "a name twice")
        state["left_out"] = left_out = plain
        if tied := state.get("tied"):
            if strict and any(map(_is_raw, tied)):
                raise BadRecord("state", "a name that is no text, and isn't in the form for those")
            state["tied"] = tied = [unescaped(rel) if rel[:2] == RAW else rel for rel in tied]
            if not all(rel == "" or path_ok(rel) for rel in tied):
                raise BadRecord("state", "tied isn't what it has to be")
    links, dropped, count = set(), set(), 0
    for rel, entry in files.items():
        if not path_ok(rel):
            raise BadRecord("state", "a path that leaves the folder, or is none")
        entry, pieces = _entry(entry, rel in here)
        count += pieces
        if entry["t"] == "l":
            (dropped if _leaves(entry["to"]) else links).add(rel)
    if links and any(_below(rel, links) for rel in files):
        raise BadRecord("state", "a file below a link")
    for arch, rows in arch_files.items():
        if type(arch) is not str or not _WORD.match(arch) or type(rows) is not dict:
            raise BadRecord("state", "the files of a CPU are malformed")
        for rel, entry in rows.items():
            if not path_ok(rel):
                raise BadRecord("state", "a path that leaves the folder, or is none")
            entry, pieces = _entry(entry, rel in here)
            count += pieces
            if entry["t"] != "f" or rel in links or links and _below(rel, links):
                raise BadRecord("state", "a CPU's file where no file can be")
    if count > MAX_PIECES:
        raise BadRecord("state", "too many pieces")
    for rel, why in left_out.items():
        if not path_ok(rel) or type(why) is not str or not _WORD.match(why):
            raise BadRecord("state", "what it leaves out is malformed")
    settings = state.get("dconf") or {}
    for path, dump in settings.items():
        if not _text(path) or not _text(dump, MAX_SETTINGS):
            raise BadRecord("state", "its settings are malformed")
    state.update(arch_files=dict(arch_files), left_out=dict(left_out), dconf=dict(settings), parent=state.get("parent") or "")
    if state.get("v", 0) == NEWEST:
        from .appdata import state_of                                       # appdata imports this module; its id is the one everybody computes
        named = state_of({**state, "state": ""}, None)
        if not _state_id(state.get("state")) and state.get("state") != "" or state["state"] != named.id:    # type: ignore[union-attr]
            raise BadRecord("state", "its content isn't what its id says")
    else:
        state.pop("state", None)                                            # older versions wrote none; computed where it's needed
    state["files"] = {rel: entry for rel, entry in files.items() if rel not in dropped} if dropped else dict(files)
    allowed = set(dconf)
    state["dconf"] = {path: dump for path, dump in settings.items() if path in allowed}
    return {**state, **own}                                                 # type: ignore[typeddict-item,return-value]
