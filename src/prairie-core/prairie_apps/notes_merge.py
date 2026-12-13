# SPDX-License-Identifier: Apache-2.0
"""One page out of two that were changed apart, against the version both last had.

A page is a dict: ``title``, ``body``, ``runs``, and where it is and how it is marked (``folder_id``, ``favorite``,
``mark``, ``order``, ``parent``). ``merge`` goes line by line and takes each line from the side that changed it; a box
is one line. It returns None unless the result is certain, and the caller then keeps both versions. Title, text and
formatting come out the same whichever side asks. Nothing here reads or writes a library, and every line of the
result is on one of the two sides: the version both had only decides.

Without that version (``base`` None) only two pages with the same words are merged: ticked wins, the formatting is
combined.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from difflib import SequenceMatcher
import json

OBJECTS = ("image", "file")
KINDS = frozenset({"heading", "heading-1", "quote", "bulleted", "numbered", "checklist", "divider"})
LEVELS = frozenset(f"indent-{level}" for level in range(1, 5))
ALIGNS = frozenset({"align-center", "align-right"})
CHECKED = "checked"
BLOCKS = KINDS | LEVELS | ALIGNS | {CHECKED}
SIMILAR = 0.5               # from here on, a line with other words is the same line changed
MAX_LINES = 5000
MAX_PAIRS = 2500            # lines compared for their likeness in one changed part
MAX_BODY = 256 * 1024       # UTF-16 units, what the host and Notes take


class _Unclear(Exception):
    """Both sides changed the same thing differently."""


class _Line:
    """A line: its text, its paragraph styles, and its other formatting as ``{run without its place: positions}``."""
    __slots__ = ("text", "block", "inline", "token")

    def __init__(self, text: str, block: frozenset, inline: dict) -> None:
        self.text, self.block, self.inline = text, block, inline
        objects = sorted((min(at), json.loads(key).get("src", "")) for key, at in inline.items() if _is_object(key))
        self.token = text if not objects else text + "\0" + json.dumps(objects)

    def __eq__(self, other) -> bool:
        return (self.text, self.block, self.inline) == (other.text, other.block, other.inline)

    def filled(self) -> bool:
        return bool(self.text.strip())


def _is_object(key: str) -> bool:
    return json.loads(key)["style"] in OBJECTS


def _key(run: dict) -> str:
    return json.dumps({k: v for k, v in run.items() if k not in ("start", "end")}, sort_keys=True)


def _lines(page: dict) -> list[_Line]:
    body, texts = page["body"], page["body"].split("\n")
    if len(texts) > MAX_LINES:
        raise _Unclear
    starts, at = [], 0
    for text in texts:
        starts.append(at)
        at += len(text) + 1
    blocks, inlines = [set() for _ in texts], [{} for _ in texts]
    line = 0
    for run in sorted(page["runs"], key=lambda run: run["start"]):
        start, end, style = run["start"], run["end"], run["style"]
        if style == "ink":
            continue
        if style == "place":
            raise _Unclear          # Blocks on a sheet have no order to merge.
        while line + 1 < len(texts) and starts[line + 1] <= start:
            line += 1
        if style in BLOCKS:
            if start > starts[line] and end > start:
                raise _Unclear      # Not a paragraph's style as Notes writes it.
            if start == end and (start != len(body) or texts[-1]):
                continue
            blocks[line].add(style)
        each = line
        while each < len(texts) and starts[each] < end:
            if style in BLOCKS:
                blocks[each].add(style)
            else:
                span = range(max(start, starts[each]) - starts[each], min(end - starts[each], len(texts[each])))
                if span:
                    inlines[each].setdefault(_key(run), set()).update(span)
            each += 1
    return [_Line(text, frozenset(block), inline) for text, block, inline in zip(texts, blocks, inlines)]


def _page(lines: list[_Line], ink: dict | None) -> tuple[str, tuple[dict, ...]]:
    body, runs, opened = "\n".join(line.text for line in lines), [], {}
    start = 0
    for line in lines:
        size = len(line.text)
        end = min(start + size + 1, len(body))
        for style in line.block:
            run = opened.get(style)
            if run is not None and run["end"] == start and run["end"] > run["start"]:
                run["end"] = end
            else:
                runs.append(run := {"start": start, "end": end, "style": style})
            opened[style] = run
        for key, at in line.inline.items():
            spans: list[list[int]] = []
            for position in sorted(at):
                if spans and spans[-1][1] == position and not _is_object(key):
                    spans[-1][1] += 1
                else:
                    spans.append([position, position + 1])
            for first, last in spans:
                run = opened.get(key)
                if first == 0 and start and run is not None and run["end"] == start - 1 and not _is_object(key):
                    run["end"] = start + last       # It goes on over the end of the line before.
                else:
                    runs.append(run := {**json.loads(key), "start": start + first, "end": start + last})
                opened[key] = run
        start += size + 1
    if ink is not None:
        runs.append(ink)
    return body, tuple(sorted(runs, key=lambda run: (run["start"], run["end"], str(run["style"]), _key(run))))


def _ink(page: dict) -> dict | None:
    return next((run for run in page["runs"] if run["style"] == "ink"), None)


def _parts(page: dict, lines: list[_Line]) -> tuple:
    """What is merged only as a whole: pictures, files and recordings, dividers, handwriting."""
    return (sorted(_key(run) for run in page["runs"] if run["style"] in OBJECTS),
            [line.text for line in lines if "divider" in line.block], _ink(page))


def _three(base, one, other):
    """The side that changed it; a set is empty and a flag false where there is none."""
    if one == other or other == base:
        return one
    if one == base:
        return other
    raise _Unclear


# ------------------------------------------------------------------- one line

def _positions(old: str, new: str) -> dict[int, int]:
    if old == new:
        return {at: at for at in range(len(old))}
    return {a + step: b + step for a, b, size in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
            for step in range(size)}


def _line(base: _Line | None, one: _Line, other: _Line, settle: _Line | None = None) -> _Line:
    """``settle``: where both changed the same formatting differently, this side's."""
    if base is None:
        if one.token != other.token:
            raise _Unclear
        line = one
    else:
        token = _three(base.token, one.token, other.token)
        line = one if one.token == token else other
    block = set()
    for aspect in (KINDS, LEVELS, ALIGNS):
        a, b, was = one.block & aspect, other.block & aspect, base.block & aspect if base else frozenset()
        try:
            block |= _three(was, a, b)
        except _Unclear:
            if settle is None:
                raise
            block |= settle.block & aspect
    ticks = [CHECKED in side.block for side in (one, other)]
    if any(ticks) if base is None else _three(CHECKED in base.block, *ticks):
        if "checklist" in block or not any("checklist" in side.block for side in (one, other)):
            block.add(CHECKED)

    # Formatting letter by letter, at the places of the text that stays. A side without a letter has no say on it.
    sides = []
    for side in (base, one, other):
        places = _positions(side.text, line.text) if side is not None else {}
        sides.append((set(places.values()),
                      {key: {places[at] for at in found if at in places} for key, found in side.inline.items()}
                      if side is not None else {}))
    inline, styles = {}, {}
    for key in sorted(set(sides[1][1]) | set(sides[2][1])):
        was, a, b = (found.get(key, set()) for _known, found in sides)
        for at in a | b:
            if at in a and at in b or (at not in sides[0][0] or (at not in was)) or (
                    at in was and at not in (sides[2][0] if at in a else sides[1][0])):
                inline.setdefault(key, set()).add(at)
        style = json.loads(key)["style"]
        for at in inline.get(key, ()):
            before = styles.setdefault((style, at), key)
            if before != key:
                if settle is None:
                    raise _Unclear      # Two addresses for the same letter.
                chosen = settle.inline.get(key, set())
                loser = before if at in chosen else key
                styles[style, at] = key if loser == before else before
                inline[loser] = inline[loser] - {at}
    return _Line(line.text, frozenset(block), {key: at for key, at in inline.items() if at})


# -------------------------------------------------------------- which line is which

def _like(one: _Line, other: _Line) -> float:
    if not (one.filled() and other.filled()):
        return 0.0
    if "\0" in one.token + other.token and one.token.partition("\0")[2] != other.token.partition("\0")[2]:
        return 0.0
    a, b = one.text.casefold(), other.text.casefold()
    return SequenceMatcher(None, *sorted((a, b)), autojunk=False).ratio()


def _matched(base: list[_Line], side: list[_Line]) -> tuple[dict[int, int], dict[int, int]]:
    """``{line of base: line of side}``: those in their order, and those moved elsewhere."""
    pairs: dict[int, int] = {}
    matcher = SequenceMatcher(None, [line.token for line in base], [line.token for line in side], autojunk=False)
    for kind, i1, i2, j1, j2 in matcher.get_opcodes():
        if kind == "equal":
            pairs.update(zip(range(i1, i2), range(j1, j2)))
        elif kind == "replace" and (i2 - i1) * (j2 - j1) <= MAX_PAIRS:
            # The best pairs of like lines that keep their order.
            rows, columns = i2 - i1, j2 - j1
            likes = [[_like(base[i1 + i], side[j1 + j]) for j in range(columns)] for i in range(rows)]
            best = [[0.0] * (columns + 1) for _ in range(rows + 1)]
            for i in range(rows - 1, -1, -1):
                for j in range(columns - 1, -1, -1):
                    both = likes[i][j] + best[i + 1][j + 1] if likes[i][j] >= SIMILAR else 0.0
                    best[i][j] = max(best[i + 1][j], best[i][j + 1], both)
            i = j = 0
            while i < rows and j < columns:
                if likes[i][j] >= SIMILAR and best[i][j] == likes[i][j] + best[i + 1][j + 1]:
                    pairs[i1 + i] = j1 + j
                    i, j = i + 1, j + 1
                elif best[i][j] == best[i + 1][j]:
                    i += 1
                else:
                    j += 1
    left, free = {}, {}
    for found, lines, used in ((left, base, set(pairs)), (free, side, set(pairs.values()))):
        for at, line in enumerate(lines):
            if at not in used and line.filled():
                found.setdefault(line.token, []).append(at)
    return pairs, {found[0]: free[token][0] for token, found in left.items()
                   if len(found) == 1 and len(free.get(token, ())) == 1}


def _rewritten(base: list[_Line], side: list[_Line], pairs: dict, moved: dict) -> set[int]:
    """Lines of base with other words in their very place: as many lines went as came, and none was ticked (a done
    entry that goes was cleared, and what came is new)."""
    found, after = set(), -1
    for i, j in sorted(pairs.items()) + [(len(base), len(side))]:
        gone = [at for at in range(after + 1, i) if at not in moved and base[at].filled()]
        came = [at for at in range((pairs[after] if after >= 0 else -1) + 1, j)
                if at not in moved.values() and side[at].filled()]
        if len(gone) == len(came) and not any(CHECKED in base[at].block for at in gone):
            found.update(gone)
        after = i
    return found | {i for i, j in pairs.items() if base[i].token != side[j].token}


def _body(base: list[_Line], one: list[_Line], other: list[_Line], settle: list[_Line] | None) -> list[_Line]:
    sides = (one, other)
    found = [_matched(base, side) for side in sides]
    changed = [_rewritten(base, side, *match) for side, match in zip(sides, found)]
    for i in changed[0] & changed[1]:
        ends = [side[pairs[i]].token if i in pairs else None for side, (pairs, _moved) in zip(sides, found)]
        if None in ends or ends[0] != ends[1]:
            raise _Unclear          # The same line, with other words on both sides.
    for side, (pairs, moved) in zip(sides, found):
        if not any(base[i].filled() for i in (*pairs, *moved)) and not all(
                "checklist" in line.block for line in side if line.filled()):
            raise _Unclear          # Another text altogether.
    came: list[list[list[tuple[_Line, str]]]] = [[[] for _ in range(len(base) + 1)] for _ in sides]
    where: dict[int, tuple[int, int]] = {}      # Of a moved line: (the side, its gap).
    for which, (side, (pairs, moved)) in enumerate(zip(sides, found)):
        back, origin, gap = {j: i for i, j in pairs.items()}, {j: i for i, j in moved.items()}, 0
        for j, line in enumerate(side):
            if j in back:
                gap = back[j] + 1
            elif j in origin:
                i = origin[j]
                if i not in where or gap < where[i][1]:
                    where[i] = (which, gap)
                came[which][gap].append((line, i))
            else:
                came[which][gap].append((line, None))

    def kept(i: int) -> _Line | None:
        partners = []
        for side, (pairs, moved) in zip(sides, found):
            j = pairs.get(i, moved.get(i))
            partners.append(None if j is None else side[j])
        if all(partner is not None for partner in partners):
            return _line(base[i], *partners, settle=next(
                (partner for partner, side in zip(partners, sides) if side is settle), None))
        stays = partners[0] if partners[0] is not None else partners[1]
        return stays if stays is not None and stays.token != base[i].token else None

    result: list[_Line] = []
    for gap in range(len(base) + 1):
        lists = []
        for which in (0, 1):
            lines = []
            for line, origin in came[which][gap]:
                if origin is None:
                    lines.append(line)
                elif where[origin] == (which, gap) and (merged := kept(origin)) is not None:
                    lines.append(merged)
            lists.append(lines)
        a, b = lists
        for kind, i1, i2, j1, j2 in SequenceMatcher(None, [line.token for line in a], [line.token for line in b],
                                                    autojunk=False).get_opcodes():
            if kind == "equal":     # Written on both sides: once.
                result.extend(_line(None, *pair) for pair in zip(a[i1:i2], b[j1:j2]))
            else:
                result += a[i1:i2] + b[j1:j2]
        if gap < len(base) and gap not in where and (line := kept(gap)) is not None:
            result.append(line)
    return result


# ----------------------------------------------------------------------- pages

def same(one: dict, other: dict) -> bool:
    """Whether two pages have the same title, text and formatting, however the runs are written."""
    try:
        return one["title"] == other["title"] and _page(_lines(one), _ink(one)) == _page(_lines(other), _ink(other))
    except _Unclear:
        return False


def merge(base: dict | None, mine: dict, theirs: dict, *, settle: bool = False, place: str = "mine") -> dict | None:
    """The page with what both sides changed since ``base``, or None where that is not certain.

    ``settle``: formatting both sides changed differently is this device's, instead of None.
    ``place``: without a base, whose folder, order and icon count.
    """
    try:
        ours, yours = _lines(mine), _lines(theirs)
        parts = _parts(mine, ours), _parts(theirs, yours)
        written = [_page(lines, _ink(page)) for lines, page in ((ours, mine), (yours, theirs))]
        if base is None:
            if (mine["title"], mine["body"]) != (theirs["title"], theirs["body"]) or parts[0] != parts[1]:
                return None
            title = mine["title"]
            lines = [_line(None, *pair, settle=pair[0] if settle else None) for pair in zip(ours, yours)]
            ink = parts[0][2]
        else:
            title = _three(base["title"], mine["title"], theirs["title"])
            old = _lines(base)
            before = _parts(base, old)
            _three(before, *parts)
            ink = _three(before[2], parts[0][2], parts[1][2])
            if ours == old or ours == yours:
                lines = yours
            elif yours == old:
                lines = ours
            elif mine["body"] == theirs["body"] == base["body"]:
                lines = [_line(*each, settle=each[1] if settle else None) for each in zip(old, ours, yours)]
            else:
                # In one order, whichever side asks: the order of lines added in the same place depends on it.
                sides = sorted((ours, yours), key=lambda lines: json.dumps(_page(lines, None), sort_keys=True))
                lines = _body(old, *sides, ours if settle else None)
        body, runs = _page(lines, ink)
    except _Unclear:
        return None
    if len(body.encode("utf-16-le")) // 2 > MAX_BODY:
        return None
    if (body, runs) == written[1]:
        runs = tuple(theirs["runs"])        # As it is there: nothing to send.
    elif (body, runs) == written[0]:
        runs = tuple(mine["runs"])
    return {"title": title, "body": body, "runs": [dict(run) for run in runs], **_place(base, mine, theirs, place)}


def moved(old: str, new: str, at: int) -> int:
    """Where a cursor at ``at`` in ``old`` belongs in ``new``: on the same line, after the same letters."""
    if old == new:
        return at
    lines = [[_Line(text, frozenset(), {}) for text in body.split("\n")] for body in (old, new)]
    line, column = old.count("\n", 0, at), at - old.rfind("\n", 0, at) - 1
    if max(map(len, lines)) > MAX_LINES:
        return min(at, len(new))
    pairs, elsewhere = _matched(*lines)
    target = {**elsewhere, **pairs}.get(line)
    if target is None:
        # The line went: the next one that is still there, or the end.
        later = min((i for i in pairs if i > line), default=None)
        if later is None:
            return len(new)
        target, column = pairs[later], 0
    else:
        places = _positions(lines[0][line].text, lines[1][target].text)
        column = next((places[i] + 1 for i in range(column - 1, -1, -1) if i in places), 0)
    return sum(len(text.text) + 1 for text in lines[1][:target]) + column


def items(base: dict | None, mine: dict, theirs: dict, **how) -> dict | None:
    """``merge`` for pages as they travel, with their details in ``meta``. The host's item itself where this device
    adds nothing to it; its version and attachments are the caller's to fill in otherwise."""
    sides = []
    for item in (base, mine, theirs):
        meta = item.get("meta") if item is not None else None
        if item is not None and not isinstance(meta, dict):
            return None
        sides.append(item and {"title": item["title"], "body": item["body"], "folder_id": item.get("folder_id"),
                               "favorite": bool(item.get("favorite")),
                               **{key: meta.get(key) for key in ("mark", "order", "parent")},
                               "runs": list(meta.get("runs") or ())})
    merged = merge(*sides, **how)
    if merged is None:
        return None
    if merged == sides[2]:
        return theirs
    side = mine if merged["folder_id"] == mine.get("folder_id") else theirs
    return {**theirs, "title": merged["title"], "body": merged["body"], "folder_id": merged["folder_id"],
            "folder_name": side.get("folder_name") or "", "favorite": merged["favorite"],
            "modified_at": _after(str(mine.get("modified_at") or ""), str(theirs.get("modified_at") or "")),
            "meta": {"version": 1, **{key: merged[key] for key in ("runs", "mark", "order", "parent")}}}


def _after(*times: str) -> str:
    """Just later than both, and the same on every device that merges them."""
    try:
        return (max(map(datetime.fromisoformat, times)) + timedelta(microseconds=1)).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        return max(times)


def _place(base: dict | None, mine: dict, theirs: dict, place: str) -> dict:
    """Folder, place in it, favourite and icon: of the side that changed them; of this device where both did."""
    names = ("folder_id", "parent", "order", "favorite", "mark")
    if base is None:
        first, second = (mine, theirs) if place == "mine" else (theirs, mine)
        return {**{name: first[name] for name in names}, "mark": first["mark"] or second["mark"]}
    chosen = {name: theirs[name] if mine[name] == base[name] else mine[name] for name in names}
    if chosen["folder_id"] != base["folder_id"]:
        side = mine if mine["folder_id"] != base["folder_id"] else theirs
        chosen.update({name: side[name] for name in ("folder_id", "parent", "order")})
    return chosen
