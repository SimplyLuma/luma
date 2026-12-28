# SPDX-License-Identifier: Apache-2.0
"""A Notes page as a Yjs document, so two devices can type into it at once.

The document (pycrdt, the Python binding of Yrs, which reads and writes the
Yjs v1 update format) holds what a person wrote and nothing else:

- ``title``: a Y.Text of the page title.
- ``body``: a Y.Text of the page. Formatting is per character: one attribute
  per run style (``bold``, ``heading``, ``checklist``, ``indent-2``...) set to
  true, and ``link`` set to the address. A picture or attached file is one
  embed, ``{"image": "<json>"}`` or ``{"file": "<json>"}``, where Notes keeps
  U+FFFC in the body. The payload is a JSON string, not a map, so a page
  turned into a document on two devices gives the same bytes on both.
- ``meta``: ``trailing``, the paragraph styles of an empty last line, and
  ``trailing_fields``, the fields such a run carries besides its style (a block
  place's x, y and w: a run with no characters has nowhere else to keep them).
- ``versions``: the versions of the page saved from this document, by etag
  (the sync host's version recipe), each with the state vector it was saved
  at and the device that saved it. Sync uses it to tell a version that is
  already in this document from one written by a device without one.

The saved row (title, body, runs) stays the page's readable form: search,
export, the sync host and older devices keep reading it. Only the editor and
the live channel speak in document updates.

Nothing here needs GTK. ``available()`` is false when pycrdt is not
installed; Notes then saves whole pages as before.
"""
from __future__ import annotations

import base64
import difflib
from functools import lru_cache
import hashlib
from importlib.util import find_spec
import json
import time
from typing import Iterable


OBJECT = "￼"
SCHEMA = 1
EMBEDS = ("image", "file")
LOCAL, REMOTE, IMPORT = "local", "remote", "import"
MAX_VERSIONS = 32
END = "end"                 # a position at the end of the page
# A run attribute whose value is the run's own field rather than true.
VALUED = {"link": "href"}
PACKED = {"place": ("x", "y", "w")}   # several fields carried as one attribute value


@lru_cache(maxsize=1)
def available() -> bool:
    """Whether pycrdt is there; without it Notes keeps whole-page saving."""
    return find_spec("pycrdt") is not None


@lru_cache(maxsize=1)
def _yrs():
    """pycrdt, loaded with the first document: it costs 25 ms, and a window opens without one."""
    import pycrdt
    return pycrdt


# --------------------------------------------------------------- state vectors (no pycrdt needed)

def _varuint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data):
            raise ValueError("a state vector ends early")
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7
        if shift > 63:
            raise ValueError("a state vector number is too long")


def parse_state_vector(data: bytes) -> dict[int, int]:
    """client id -> clock, from a Yjs v1 encoded state vector."""
    count, at = _varuint(data, 0)
    clocks: dict[int, int] = {}
    for _ in range(count):
        client, at = _varuint(data, at)
        clock, at = _varuint(data, at)
        clocks[client] = clock
    return clocks


def covers(larger: bytes | dict, smaller: bytes | dict) -> bool:
    """True when a document at ``larger`` holds everything one at ``smaller`` held."""
    big = parse_state_vector(larger) if isinstance(larger, (bytes, bytearray)) else larger
    small = parse_state_vector(smaller) if isinstance(smaller, (bytes, bytearray)) else smaller
    return all(big.get(client, 0) >= clock for client, clock in small.items())


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


# --------------------------------------------------------------- runs <-> per-character attributes

def _embed_payload(run: dict) -> tuple[str, str]:
    style = str(run["style"])
    fields = {k: v for k, v in run.items() if k not in ("start", "end", "style")}
    return style, json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _run_value(run: dict):
    style = str(run["style"])
    if style in PACKED:
        return json.dumps([run.get(k) for k in PACKED[style]], separators=(",", ":"))
    field = VALUED.get(style)
    return str(run.get(field, "")) if field else True


def tokens(body: str, runs: Iterable[dict]) -> list:
    """The body as a list: a character, or (kind, payload) for a picture or file."""
    out: list = list(body)
    for run in runs:
        if run.get("style") in EMBEDS:
            start = int(run["start"])
            if 0 <= start < len(body) and body[start] == OBJECT:
                out[start] = _embed_payload(run)
    return out


def attribute_ranges(body: str, runs: Iterable[dict]) -> dict[tuple[str, object], list[tuple[int, int]]]:
    """(attribute, value) -> sorted, merged [start, end) ranges. Embeds and empty runs are left out."""
    found: dict[tuple[str, object], list[tuple[int, int]]] = {}
    for run in runs:
        style = run.get("style")
        if style in EMBEDS:
            continue
        start, end = int(run.get("start", 0)), int(run.get("end", 0))
        if not 0 <= start < end <= len(body):
            continue
        found.setdefault((str(style), _run_value(run)), []).append((start, end))
    return {key: _merge(ranges) for key, ranges in found.items()}


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def _subtract(ranges: list[tuple[int, int]], minus: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, end in ranges:
        pieces = [(start, end)]
        for a, b in minus:
            next_pieces = []
            for s, e in pieces:
                if b <= s or a >= e:
                    next_pieces.append((s, e))
                    continue
                if s < a:
                    next_pieces.append((s, a))
                if b < e:
                    next_pieces.append((b, e))
            pieces = next_pieces
        out.extend(pieces)
    return out


def trailing_styles(body: str, runs: Iterable[dict]) -> list[str]:
    return sorted({str(run["style"]) for run in runs
                   if int(run.get("start", -1)) == int(run.get("end", -2)) == len(body) and run.get("style") not in (*EMBEDS, "ink")})


def trailing_fields(body: str, runs: Iterable[dict]) -> dict[str, dict]:
    """style -> the fields of the empty run at the end of the page that has any besides its place and style."""
    out: dict[str, dict] = {}
    for run in runs:
        if (int(run.get("start", -1)) == int(run.get("end", -2)) == len(body)
                and run.get("style") not in (*EMBEDS, "ink")):
            fields = {k: v for k, v in run.items() if k not in ("start", "end", "style")}
            if fields:
                out[str(run["style"])] = fields
    return out


MEDIA = ("image", "file", "recording")


def media_of(runs: Iterable[dict]) -> "Counter[tuple[str, str]]":
    """The pictures, files and recordings a page holds, as (style, src) counts."""
    from collections import Counter
    return Counter((str(run.get("style")), str(run.get("src", ""))) for run in runs if run.get("style") in MEDIA)


def lost_content(old: tuple, new: tuple, *, removed=None, title_cleared: bool = False,
                 whole_page: bool = False) -> list[str]:
    """What going from page ``old`` to page ``new`` (title, body, runs) takes away that a person made: pictures,
    files and recordings, and a title made blank. ``removed``: (style, src) counts the person removed here (the
    editor's record); ``title_cleared``: the person cleared the title here. ``whole_page``: also a page that goes
    empty. [] when nothing goes."""
    old_title, old_body, old_runs = old
    new_title, new_body, new_runs = new
    lost = []
    gone = media_of(old_runs) - media_of(new_runs)
    if removed:
        gone -= removed
    for (style, src), count in sorted(gone.items()):
        lost.append(f"{count} {style} run{'s' if count != 1 else ''} ({src[:8]})")
    if " ".join(str(old_title).split()) and not " ".join(str(new_title).split()) and not title_cleared:
        lost.append("the title")
    if (whole_page and not lost and not str(new_title).strip() and not str(new_body).replace(OBJECT, "").strip()
            and not media_of(new_runs) and (str(old_title).strip() or str(old_body).replace(OBJECT, "").strip())):
        lost.append("all of the text")
    return lost


def chars_attributes(body: str, runs: Iterable[dict]) -> list[dict]:
    """The attributes of each character (for text being inserted)."""
    attributes: list[dict] = [{} for _ in body]
    for (style, value), ranges in attribute_ranges(body, runs).items():
        for start, end in ranges:
            for index in range(start, end):
                attributes[index][style] = value
    return attributes


# --------------------------------------------------------------- the document

class PageDoc:
    """One page's Yjs document."""

    def __init__(self, state: bytes | None = None, *, client_id: int | None = None) -> None:
        if not available():
            raise RuntimeError("pycrdt is not installed")
        self.doc = _yrs().Doc(client_id=client_id) if client_id is not None else _yrs().Doc()
        self._bind()
        if state:
            self.apply_update(state)

    # -- making one
    @staticmethod
    def genesis_client(note_id: str, title: str, body: str) -> int:
        digest = hashlib.sha256(f"luma-notes-genesis-v1\0{note_id}\0{title}\0{body}".encode()).digest()
        return int.from_bytes(digest[:4], "big") or 1

    @classmethod
    def genesis(cls, note_id: str, title: str, body: str, runs: Iterable[dict]) -> "PageDoc":
        """A page turned into a document. The same page gives the same bytes on every device."""
        runs = tuple(runs)
        page = cls(client_id=cls.genesis_client(note_id, title, body))
        with page.doc.transaction(origin=IMPORT):
            if title:
                page.title.insert(0, title)
            body_tokens = tokens(body, runs)
            at = 0
            text = ""
            for token in body_tokens:
                if isinstance(token, tuple):
                    if text:
                        page.body.insert(at, text)
                        at += len(text.encode("utf-8"))
                        text = ""
                    page.body.insert_embed(at, {token[0]: token[1]})
                    at += 1
                else:
                    text += token
            if text:
                page.body.insert(at, text)
            offsets = unit_offsets(body_tokens)
            for (style, value), ranges in sorted(attribute_ranges(body, runs).items(), key=lambda item: (item[0][0], str(item[0][1]))):
                for start, end in ranges:
                    page.body.format(offsets[start], offsets[end], {style: value})
            trailing = trailing_styles(body, runs)
            if trailing:
                page.meta["trailing"] = json.dumps(trailing)
            fields = trailing_fields(body, runs)
            if fields:
                page.meta["trailing_fields"] = json.dumps(fields, sort_keys=True)
            page._set_ink(runs)
            page.meta["schema"] = SCHEMA
        # The genesis client never writes again: later edits here take a fresh id.
        page.doc = _reopen(page.doc)
        page._bind()
        return page

    def _bind(self) -> None:
        self.title = self.doc.get("title", type=_yrs().Text)
        self.body = self.doc.get("body", type=_yrs().Text)
        self.meta = self.doc.get("meta", type=_yrs().Map)
        self.versions = self.doc.get("versions", type=_yrs().Map)

    # -- reading
    def state(self) -> bytes:
        return self.doc.get_update()

    def state_vector(self) -> bytes:
        return self.doc.get_state()

    def update_since(self, state_vector: bytes | None) -> bytes:
        return self.doc.get_update(state_vector) if state_vector else self.doc.get_update()

    def body_tokens(self) -> tuple[list, list[dict]]:
        """(tokens, attributes per token) of the body."""
        out: list = []
        attributes: list[dict] = []
        for insert, attrs in self.body.diff():
            attrs = dict(attrs or {})
            if isinstance(insert, str):
                out.extend(insert)
                attributes.extend(dict(attrs) for _ in insert)
            else:
                out.append(_embed_token(insert))
                attributes.append(attrs)
        return out, attributes

    def materialize(self) -> tuple[str, str, tuple[dict, ...]]:
        """(title, body, runs) as Notes saves a page."""
        body_tokens, attributes = self.body_tokens()
        body = "".join(OBJECT if isinstance(token, tuple) else token for token in body_tokens)
        runs: list[dict] = []
        open_runs: dict[tuple[str, object], int] = {}
        for index in range(len(body_tokens) + 1):
            current = attributes[index] if index < len(body_tokens) else {}
            keys = {(k, _hashable(v)) for k, v in current.items() if v is not None and v is not False}
            for key in list(open_runs):
                if key not in keys:
                    runs.append(_run(key, open_runs.pop(key), index))
            for key in keys:
                open_runs.setdefault(key, index)
            if index < len(body_tokens) and isinstance(body_tokens[index], tuple):
                kind, payload = body_tokens[index]
                try:
                    fields = json.loads(payload)
                except ValueError:
                    fields = {}
                if isinstance(fields, dict):
                    if kind == "image" and isinstance(fields.get("width"), float):
                        fields["width"] = int(fields["width"])
                    runs.append({**fields, "start": index, "end": index + 1, "style": kind})
        fields = self.trailing_fields()
        for style in self.trailing():
            runs.append({**fields.get(style, {}), "start": len(body), "end": len(body), "style": style})
        ink = self.ink()
        if ink is not None:
            runs.append(ink)
        runs.sort(key=lambda run: (int(run["start"]), int(run["end"]), str(run["style"])))
        return str(self.title), body, tuple(runs)

    def ink(self) -> dict | None:
        """The page's handwriting run (notes_ink): kept beside the text, not on a character."""
        try:
            value = json.loads(self.meta.get("ink") or "null")
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) and value.get("style") == "ink" else None

    def _set_ink(self, runs) -> bool:
        ink = next((dict(run) for run in runs if run.get("style") == "ink"), None)
        if ink == self.ink():
            return False
        if ink is not None:
            self.meta["ink"] = json.dumps(ink, sort_keys=True)
        elif "ink" in self.meta:
            del self.meta["ink"]
        return True

    def trailing(self) -> list[str]:
        try:
            value = json.loads(self.meta.get("trailing") or "[]")
        except (TypeError, ValueError):
            return []
        return [str(style) for style in value] if isinstance(value, list) else []

    def trailing_fields(self) -> dict[str, dict]:
        try:
            value = json.loads(self.meta.get("trailing_fields") or "{}")
        except (TypeError, ValueError):
            return {}
        return ({str(k): v for k, v in value.items() if isinstance(v, dict)} if isinstance(value, dict) else {})

    # -- writing
    def apply_update(self, update: bytes, origin: str = REMOTE) -> None:
        """Merge another device's update. A malformed one raises ValueError and changes nothing."""
        try:
            with self.doc.transaction(origin=origin):
                self.doc.apply_update(update)
        except BaseException as error:      # pycrdt panics derive from BaseException
            if isinstance(error, (KeyboardInterrupt, SystemExit, GeneratorExit)):
                raise
            raise ValueError("an update could not be read") from None

    def set_title(self, title: str, origin: str = LOCAL) -> bool:
        old = str(self.title)
        if old == title:
            return False
        with self.doc.transaction(origin=origin):
            _apply_text_diff(self.title, list(old), list(title), None)
        return True

    def set_content(self, title: str, body: str, runs: Iterable[dict], origin: str = LOCAL,
                    apart: int = 64) -> bool:
        """Make the document say what the editor says, in as few operations as it takes.

        Text changes become inserts and deletes where they happened (so another
        device's typing elsewhere on the page is kept); formatting becomes
        format operations over just the ranges that changed. A changed stretch
        longer than ``apart`` is looked through for text that stayed. Returns
        whether anything changed.
        """
        runs = tuple(runs)
        changed = False
        with self.doc.transaction(origin=origin):
            changed |= self.set_title(title, origin)
            old_tokens, _ = self.body_tokens()
            new_tokens = tokens(body, runs)
            wanted = chars_attributes(body, runs)
            if old_tokens != new_tokens:
                _apply_text_diff(self.body, old_tokens, new_tokens, wanted, apart)
                changed = True
            # Formatting: compare ranges per attribute and value.
            current_tokens, current_attrs = self.body_tokens()
            have: dict[tuple[str, object], list[tuple[int, int]]] = {}
            for index, attrs in enumerate(current_attrs):
                for style, value in attrs.items():
                    if value is None or value is False:
                        continue
                    have.setdefault((style, _hashable(value)), []).append((index, index + 1))
            have = {key: _merge(ranges) for key, ranges in have.items()}
            want = attribute_ranges(body, runs)
            offsets = unit_offsets(current_tokens)
            for key in sorted(set(have) | set(want), key=lambda item: (item[0], str(item[1]))):
                style, value = key
                for start, end in _subtract(want.get(key, []), have.get(key, [])):
                    self.body.format(offsets[start], offsets[end], {style: value})
                    changed = True
                for start, end in _subtract(have.get(key, []), want.get(key, [])):
                    # Only clear where no other value of the same attribute is wanted.
                    others = [r for (s, v), ranges in want.items() if s == style and v != value for r in ranges]
                    for a, b in _subtract([(start, end)], others):
                        self.body.format(offsets[a], offsets[b], {style: None})
                        changed = True
            changed |= self._set_ink(runs)
            trailing = trailing_styles(body, runs)
            if trailing != self.trailing():
                if trailing:
                    self.meta["trailing"] = json.dumps(trailing)
                elif "trailing" in self.meta:
                    del self.meta["trailing"]
                changed = True
            fields = trailing_fields(body, runs)
            if fields != self.trailing_fields():
                if fields:
                    self.meta["trailing_fields"] = json.dumps(fields, sort_keys=True)
                elif "trailing_fields" in self.meta:
                    del self.meta["trailing_fields"]
                changed = True
        return changed

    # -- positions that survive other devices' edits (for carets)
    def sticky(self, index: int) -> str:
        """A body position, in characters, as a b64 Yjs relative position."""
        body_tokens, _ = self.body_tokens()
        index = max(0, min(index, len(body_tokens)))
        if index == len(body_tokens):
            return END          # Yrs can't make a relative position at the very end; the end stays the end
        offset = unit_offsets(body_tokens)[index]
        return b64(self.body.sticky_index(offset, _yrs().Assoc.AFTER).encode())

    def resolve(self, sticky: str, body_tokens: list | None = None) -> int | None:
        """The character position a relative position names now, or None if it can't be read."""
        if sticky == END:
            return len(body_tokens if body_tokens is not None else self.body_tokens()[0])
        try:
            offset = _yrs().StickyIndex.decode(unb64(sticky), self.body).get_index()
        except BaseException as error:      # pycrdt panics derive from BaseException
            if isinstance(error, (KeyboardInterrupt, SystemExit, GeneratorExit)):
                raise
            return None             # a malformed or foreign position is dropped, never raised into the editor
        if body_tokens is None:
            body_tokens, _ = self.body_tokens()
        return char_index(body_tokens, offset)

    def record_version(self, etag: str, device: str, origin: str = LOCAL) -> None:
        """Remember that the page as saved with this etag came from this document."""
        if not etag or etag in self.versions:
            return
        with self.doc.transaction(origin=origin):
            self.versions[etag] = f"{int(time.time())}|{device}|{b64(self.state_vector())}"
            if len(self.versions) > MAX_VERSIONS:
                oldest = sorted(self.versions.items(), key=lambda item: _version_time(item[1]))
                for key, _value in oldest[:len(self.versions) - MAX_VERSIONS]:
                    del self.versions[key]

    def version_index(self) -> dict[str, dict]:
        """etag -> {"sv": b64 state vector, "device": id, "at": seconds}."""
        out = {}
        for etag, value in self.versions.items():
            parts = str(value).split("|", 2)
            if len(parts) == 3:
                out[str(etag)] = {"at": _int(parts[0]), "device": parts[1], "sv": parts[2]}
        return out


def _reopen(doc):
    fresh = _yrs().Doc()
    fresh.apply_update(doc.get_update())
    return fresh


def _int(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        return 0


def _version_time(value) -> int:
    return _int(str(value).split("|", 1)[0])


def _hashable(value):
    return json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value


def _run(key: tuple[str, object], start: int, end: int) -> dict:
    style, value = key
    run: dict = {"start": start, "end": end, "style": style}
    field = VALUED.get(style)
    if field:
        run[field] = value
    elif style in PACKED and isinstance(value, str):
        try:
            run.update(zip(PACKED[style], json.loads(value)))
        except (ValueError, TypeError):
            pass
    return run


def _embed_token(insert) -> tuple[str, str]:
    if isinstance(insert, dict) and len(insert) == 1:
        kind, payload = next(iter(insert.items()))
        if kind in EMBEDS:
            return str(kind), payload if isinstance(payload, str) else json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return ("unknown", json.dumps(insert, sort_keys=True, default=str))


def units(token) -> int:
    """How long a character or embed is in the Y.Text's own offsets: Yrs (as pycrdt builds it) counts UTF-8 bytes."""
    return 1 if isinstance(token, tuple) else len(token.encode("utf-8"))


def unit_offsets(token_list: list) -> list[int]:
    """offsets[i] = the Y.Text offset of token i (and offsets[len] = the end)."""
    out = [0]
    for token in token_list:
        out.append(out[-1] + units(token))
    return out


def char_index(token_list: list, offset: int) -> int:
    """The token index at a Y.Text offset (rounded down into a character)."""
    total = 0
    for index, token in enumerate(token_list):
        if total >= offset:
            return index
        total += units(token)
    return len(token_list)


class _Mirror:
    """A Y.Text and the tokens it holds, edited together so offsets can be worked out in characters."""

    def __init__(self, text, current: list) -> None:
        self.text, self.tokens = text, list(current)

    def offset(self, index: int) -> int:
        return sum(units(token) for token in self.tokens[:index])

    def delete(self, start: int, end: int) -> None:
        if end > start:
            a = self.offset(start)
            del self.text[a:a + sum(units(token) for token in self.tokens[start:end])]
            del self.tokens[start:end]

    def insert(self, at: int, items: list, attributes: list[dict] | None) -> None:
        """Characters and embeds, each group of characters with exactly its own attributes."""
        offset = self.offset(at)
        index = 0
        while index < len(items):
            item = items[index]
            attrs = dict(attributes[index]) if attributes else {}
            if isinstance(item, tuple):
                self.text.insert_embed(offset, {item[0]: item[1]}, attrs)
                offset += 1
                index += 1
                continue
            end = index
            while end < len(items) and not isinstance(items[end], tuple) and (attributes[end] if attributes else {}) == attrs:
                end += 1
            chunk = "".join(items[index:end])
            self.text.insert(offset, chunk, attrs)
            offset += len(chunk.encode("utf-8"))
            index = end
        self.tokens[at:at] = items


def _apply_text_diff(text, old: list, new: list, attributes: list[dict] | None, apart: int = 64) -> None:
    """Turn ``old`` into ``new`` on a Y.Text with inserts and deletes where they differ."""
    mirror = _Mirror(text, old)
    start = 0
    limit = min(len(old), len(new))
    while start < limit and old[start] == new[start]:
        start += 1
    old_end, new_end = len(old), len(new)
    while old_end > start and new_end > start and old[old_end - 1] == new[new_end - 1]:
        old_end -= 1
        new_end -= 1
    if old_end - start > apart and new_end - start > apart:
        # Several separate changes (a replace-all, an import): keep the text in between.
        matcher = difflib.SequenceMatcher(None, old[start:old_end], new[start:new_end], autojunk=False)
        shift = start
        for tag, a1, a2, b1, b2 in matcher.get_opcodes():
            if tag == "equal":
                shift += a2 - a1
                continue
            mirror.delete(shift, shift + (a2 - a1))
            if b2 > b1:
                mirror.insert(shift, new[start + b1:start + b2], attributes[start + b1:start + b2] if attributes else None)
                shift += b2 - b1
        return
    mirror.delete(start, old_end)
    if new_end > start:
        mirror.insert(start, new[start:new_end], attributes[start:new_end] if attributes else None)


# --------------------------------------------------------------- applying remote changes to an editor

def delta_edits(delta: list[dict], before: list) -> list[tuple]:
    """A Y.Text event delta as edits in characters, each at its position after the edits before it.

    ``before`` is the text's tokens before the event (Yrs counts retains and
    deletes in UTF-8 bytes; Notes counts characters). Edits are
    ("insert", at, token list, attributes), ("delete", at, count),
    ("format", at, count, attributes).
    """
    edits: list[tuple] = []
    at = 0          # position in the text as edited so far, in tokens
    old = 0         # position in ``before``
    for part in delta:
        if "retain" in part or "delete" in part:
            want = int(part.get("retain", part.get("delete", 0)))
            count = 0
            while want > 0 and old + count < len(before):
                want -= units(before[old + count])
                count += 1
            if "retain" in part:
                if part.get("attributes"):
                    edits.append(("format", at, count, dict(part["attributes"])))
                at += count
            else:
                edits.append(("delete", at, count))
            old += count
        elif "insert" in part:
            insert = part["insert"]
            attrs = dict(part.get("attributes") or {})
            items = list(insert) if isinstance(insert, str) else [_embed_token(insert)]
            edits.append(("insert", at, items, attrs))
            at += len(items)
    return edits


def device_hue(device: str) -> int:
    """A stable hue for a device's caret."""
    return int.from_bytes(hashlib.sha256(device.encode()).digest()[:2], "big") % 360
