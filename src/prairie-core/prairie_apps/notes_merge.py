# SPDX-License-Identifier: Apache-2.0
"""One page out of two that were changed apart, against the version both last had.

A page is a dict: ``title``, ``body``, ``runs``, and where it is and how it is marked (``folder_id``, ``favorite``,
``mark``, ``order``, ``parent``). ``merge`` goes line by line and takes each line from the side that changed it; a box
is one line. It returns None unless the result is certain, and the caller then keeps both versions: where a line may
be the same one or another, where it was changed on both sides, and where comparing would take long (WORK), as the
open page is merged while its window waits. Title, text and formatting come out the same whichever side asks. Nothing here reads or writes a library, and every line of the
result is on one of the two sides: the version both had only decides.

Without that version (``base`` None) only two pages with the same words are merged: ticked wins, the formatting is
combined.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta
import json
import re

OBJECTS = ("image", "file")
KINDS = frozenset({"heading", "heading-1", "quote", "bulleted", "numbered", "checklist", "divider"})
LEVELS = frozenset(f"indent-{level}" for level in range(1, 5))
ALIGNS = frozenset({"align-center", "align-right"})
CHECKED = "checked"
BLOCKS = KINDS | LEVELS | ALIGNS | {CHECKED}
SIMILAR = 0.6               # from here on, a line with other words in the same place is the same line changed
MAX_LINES = 5000
LONG = 40_000               # letters; a longer line that was changed is another line
FORMATTED = 20_000          # letters with formatting of their own, in the pages of one merge
WORK = 10_000               # words compared with words in one merge
MAX_BODY = 256 * 1024       # UTF-16 units, what the host and Notes take


class _Unclear(Exception):
    """Both sides changed the same thing differently, or perhaps did."""


class _Work:
    """What is left of WORK."""
    def __init__(self) -> None:
        self.left = WORK

    def take(self, count: int) -> None:
        self.left -= count
        if self.left < 0:
            raise _Unclear


_WORDS = re.compile(r"\w+")


class _Line:
    """A line: its text, its paragraph styles, and its other formatting as ``{run without its place: positions}``."""
    __slots__ = ("text", "block", "inline", "token", "objects", "_words")

    def __init__(self, text: str, block: frozenset, inline: dict) -> None:
        self.text, self.block, self.inline = text, block, inline
        objects = inline and sorted((min(at), json.loads(key).get("src", ""))
                                    for key, at in inline.items() if _is_object(key))
        self.token = text if not objects else text + "\0" + json.dumps(objects)
        self.objects = [src for _at, src in objects]
        self._words = None

    def __eq__(self, other) -> bool:
        return (self.text, self.block, self.inline) == (other.text, other.block, other.inline)

    def filled(self) -> bool:
        return bool(self.text.strip())

    def words(self, work: _Work) -> Counter:
        if self._words is None:
            work.take(len(self.text) // 8)
            self._words = Counter(_WORDS.findall(self.text.casefold()))
        return self._words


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
    return body, tuple(sorted(runs, key=lambda run: (run["start"], run["end"], str(run["style"]),
                                                  _key(run) if len(run) > 3 else "")))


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


# ---------------------------------------------------------- what is where in two texts

def _ends(old, new) -> tuple[int, int]:
    """How much of two texts (or lists) is the same at the start, and then at the end."""
    size = min(len(old), len(new))
    first = bisect_left(range(1, size + 1), True, key=lambda n: old[:n] != new[:n])
    last = bisect_left(range(1, size - first + 1), True, key=lambda n: old[-n:] != new[-n:])
    return first, last


def _aligned(old: list[str], new: list[str], work: _Work, like) -> dict[int, int]:
    """``{place in old: place in new}`` of what is the same, in order: what is there once in both, what is the same
    next to that, and between those the best by ``like(place in old, place in new)``."""
    pairs: dict[int, int] = {}

    def between(i1: int, i2: int, j1: int, j2: int, once: bool) -> None:
        first, last = _ends(old[i1:i2], new[j1:j2])
        pairs.update((i1 + n, j1 + n) for n in range(first))
        pairs.update((i2 - n, j2 - n) for n in range(1, last + 1))
        i1, i2, j1, j2 = i1 + first, i2 - last, j1 + first, j2 - last
        if i1 == i2 or j1 == j2:
            return
        if once:
            counts = Counter(old[i1:i2]), Counter(new[j1:j2])
            where = {value: j for j, value in enumerate(new[j1:j2], j1) if counts[1][value] == 1}
            found = _rising([(i, where[value]) for i, value in enumerate(old[i1:i2], i1)
                             if value in where and counts[0][value] == 1 and value.strip()])
            pairs.update(found)
            for (i, j), (later, then) in zip([(i1 - 1, j1 - 1), *found], [*found, (i2, j2)]):
                between(i + 1, later, j + 1, then, False)
            return
        rows, columns = i2 - i1, j2 - j1
        work.take(rows * columns)
        likes = [[like(i, j) for j in range(j1, j2)] for i in range(i1, i2)]
        best = [[0.0] * (columns + 1) for _ in range(rows + 1)]
        for i in range(rows - 1, -1, -1):
            for j in range(columns - 1, -1, -1):
                best[i][j] = max(best[i + 1][j], best[i][j + 1], likes[i][j] and likes[i][j] + best[i + 1][j + 1])
        i = j = 0
        while i < rows and j < columns:
            if likes[i][j] and best[i][j] == likes[i][j] + best[i + 1][j + 1]:
                pairs[i1 + i] = j1 + j
                i, j = i + 1, j + 1
            elif best[i][j] == best[i + 1][j]:
                i += 1
            else:
                j += 1

    between(0, len(old), 0, len(new), True)
    return pairs


def _rising(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The most of them that are in the same order on both sides."""
    ends: list[int] = []        # The lowest end of a row of each length, and its last pair.
    last: list[int] = []
    before: list[int | None] = []
    for at, (_i, j) in enumerate(pairs):
        size = bisect_left(ends, j)
        before.append(last[size - 1] if size else None)
        ends[size:size + 1], last[size:size + 1] = [j], [at]
    found, at = [], last[-1] if last else None
    while at is not None:
        found.append(pairs[at])
        at = before[at]
    return found[::-1]


def _stays(old: str, new: str, work: _Work) -> list[tuple[int, int, int]]:
    """The parts of ``old`` that are in ``new``, word by word: ``(place in old, place in new, letters)``."""
    first, last = _ends(old, new)
    found = [(0, 0, first)]
    a, b = old[first:len(old) - last], new[first:len(new) - last]
    if a and b:
        work.take((len(a) + len(b)) // 8)
        words = [re.findall(r"\w+|\W", text) for text in (a, b)]
        pairs = _aligned(*words, work, lambda i, j: len(words[0][i]) if words[0][i] == words[1][j] else 0)
        places = []
        for each in words:
            places.append([first])
            for word in each:
                places[-1].append(places[-1][-1] + len(word))
        before = (-1, -1)
        for i, j in [*sorted(pairs.items()), (len(words[0]), len(words[1]))]:
            # Of a word that was changed, its start and its end.
            (i1, j1), (i2, j2) = (places[0][before[0] + 1], places[1][before[1] + 1]), (places[0][i], places[1][j])
            start, end = _ends(old[i1:i2], new[j1:j2])
            found += [(i1, j1, start), (i2 - end, j2 - end, end)]
            if i < len(words[0]):
                found.append((i2, j2, len(words[0][i])))
            before = (i, j)
    return [part for part in (*found, (len(old) - last, len(new) - last, last)) if part[2]]


def _moved(at: set[int], parts: list[tuple[int, int, int]]) -> set[int]:
    """Where those letters are now; those that went are left out."""
    found = set()
    for place in at:
        old, new, size = parts[bisect_left(parts, place + 1, key=lambda part: part[0]) - 1] if parts else (0, 0, 0)
        if old <= place < old + size:
            found.add(new + place - old)
    return found


# ------------------------------------------------------------------- one line

def _line(base: _Line | None, one: _Line, other: _Line, work: _Work, settle: _Line | None = None) -> _Line:
    """``settle``: where both changed the same formatting differently, this side's."""
    if one == other or base is not None and other == base:
        return one
    if base is not None and one == base:
        return other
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

    # Formatting letter by letter, at the places of the text that stays.
    second = other if line is one else one
    was = base.inline if base is not None else {}
    if base is not None and second.text == base.text and second.inline == was:
        return _Line(line.text, frozenset(block), line.inline)
    then = second.inline
    if base is not None and base.text != line.text and (was or then):
        parts = _stays(base.text, line.text, work)
        places = {key: _moved(at, parts) for key, at in was.items()}
        if second.text == base.text:
            for key in {*was, *then}:
                changed = was.get(key, set()) ^ then.get(key, set())
                if changed and not _moved(changed, parts):
                    raise _Unclear      # Formatted there, and other words here.
            then = {key: _moved(at, parts) for key, at in then.items()}
        was = places
    inline, styles = {}, {}
    for key in sorted({*line.inline, *then}):
        a, b, c = line.inline.get(key, set()), then.get(key, set()), was.get(key, set())
        inline[key] = (a & b) | (a - c) | (b - c)
        style = json.loads(key)["style"]
        for at in sorted(inline[key]):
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

def _like(one: _Line, other: _Line, work: _Work) -> float:
    """How much of two lines is the same: words, and letters at the start and the end. Of those that cannot be
    the same line, 0."""
    if one.token == other.token:
        return 100.0 if one.filled() else 0.01
    if not (one.filled() and other.filled()) or one.objects != other.objects or max(
            len(one.text), len(other.text)) > LONG:
        return 0.0
    if one.objects:
        return 1.0
    a, b = one.words(work), other.words(work)
    work.take(2 + min(len(a), len(b)))
    both = max(sum(_ends(one.text.casefold(), other.text.casefold())), sum(map(len, (a & b).elements())))
    like = 2 * both / (len(one.text) + len(other.text))
    return like if like >= SIMILAR else 0.0


def _matched(base: list[_Line], side: list[_Line], work: _Work) -> tuple[dict[int, int], dict[int, int]]:
    """``{line of base: line of side}``: those in their order, and those moved elsewhere."""
    pairs = _aligned([line.token for line in base], [line.token for line in side], work,
                     lambda i, j: _like(base[i], side[j], work))
    left, free = {}, {}
    for found, lines, used in ((left, base, set(pairs)), (free, side, set(pairs.values()))):
        for at, line in enumerate(lines):
            if at not in used and line.filled():
                found.setdefault(line.token, []).append(at)
    return pairs, {found[0]: free[token][0] for token, found in left.items()
                   if len(found) == 1 and len(free.get(token, ())) == 1}


def _body(base: list[_Line], one: list[_Line], other: list[_Line], settle: list[_Line] | None,
          work: _Work) -> list[_Line]:
    sides = (one, other)
    found = [_matched(base, side, work) for side in sides]
    for side, (pairs, moved) in zip(sides, found):
        if not any(base[i].filled() for i in (*pairs, *moved)) and not all(
                "checklist" in line.block for line in side if line.filled()):
            raise _Unclear          # Another text altogether.

    # The lines that came to each gap of base: ``(line, its line of base or, where both sides wrote it, its words)``.
    came: list[list[list[tuple[_Line, int | str | None]]]] = [[[] for _ in range(len(base) + 1)] for _ in sides]
    new: list[dict[str, list[tuple[int, _Line]]]] = [{}, {}]
    for which, (side, (pairs, moved)) in enumerate(zip(sides, found)):
        back, origin, gap = {j: i for i, j in pairs.items()}, {j: i for i, j in moved.items()}, 0
        for j, line in enumerate(side):
            if j in back:
                gap = back[j] + 1
                continue
            came[which][gap].append((line, origin.get(j)))
            if j not in origin and line.filled():
                new[which].setdefault(line.token, []).append((gap, line))
    _certain(base, sides, found, new)
    twice = {token: (new[0][token][0][1], new[1][token][0][1]) for token in new[0].keys() & new[1].keys()
             if len(new[0][token]) == len(new[1][token]) == 1 and new[0][token][0][0] != new[1][token][0][0]}
    where: dict[int | str, tuple[int, int]] = {}    # Of a line in two places: the first, as (gap, side).
    for which in (0, 1):
        for gap, lines in enumerate(came[which]):
            for at, (line, origin) in enumerate(lines):
                if origin is None and line.token in twice:
                    lines[at] = line, (origin := line.token)
                if origin is not None:
                    where[origin] = min(where.get(origin, (gap, which)), (gap, which))

    def own(*pair: _Line) -> _Line | None:
        return next((line for line, side in zip(pair, sides) if side is settle), None)

    def kept(i: int | str) -> _Line | None:
        if isinstance(i, str):
            return _line(None, *twice[i], work, own(*twice[i]))
        places = [pairs.get(i, moved.get(i)) for pairs, moved in found]
        if None not in places:
            partners = [side[j] for side, j in zip(sides, places)]
            return _line(base[i], *partners, work, own(*partners))
        stays = next((side[j] for side, j in zip(sides, places) if j is not None), None)
        return stays if stays is not None and stays.token != base[i].token else None

    result: list[_Line] = []
    left: tuple[set[str], set[str]] = (set(), set())
    for gap in range(len(base) + 1):
        a, b = [[merged for line, origin in came[which][gap]
                 if (merged := line if origin is None else kept(origin) if where[origin] == (gap, which) else None)
                 is not None] for which in (0, 1)]
        pairs = _aligned([line.token for line in a], [line.token for line in b], work,
                         lambda i, j: a[i].token == b[j].token) if a and b else {}
        i = j = 0
        for until in [*sorted(pairs.items()), (len(a), len(b))]:
            for lines, seen in ((a[i:until[0]], left[0]), (b[j:until[1]], left[1])):
                result += lines
                seen.update(line.token for line in lines if line.filled())
            i, j = until
            if i < len(a):          # Written on both sides: once.
                result.append(_line(None, a[i], b[j], work, own(a[i], b[j])))
            i, j = i + 1, j + 1
        if gap < len(base) and gap not in where and (line := kept(gap)) is not None:
            result.append(line)
    if left[0] & left[1] & new[0].keys() & new[1].keys():
        raise _Unclear              # Both wrote it, one of them more than once or in another order.
    return result


def _certain(base: list[_Line], sides: tuple, found: list, new: list) -> None:
    """A line that went from one side and was changed on the other was deleted only if that side has no line, new or
    with new words, it could be in. One that went from both: each may have written it anew in its place."""
    tokens = Counter(line.token for line in base)
    written = [bool(side) or any(base[i].token != lines[j].token for i, j in pairs.items())
               for side, lines, (pairs, _moved) in zip(new, sides, found)]
    gaps = [{gap for lines in side.values() for gap, _line in lines} for side in new]
    holes = [0, 0]
    for i, line in enumerate(base):
        places = [pairs.get(i, moved.get(i)) for pairs, moved in found]
        if line.filled() and None in places:
            stays = next((side[j] for side, j in zip(sides, places) if j is not None), None)
            if stays is None:
                unclear = all(hole in each for hole, each in zip(holes, gaps))
            else:
                unclear = stays != line and (written[places.index(None)] or tokens[line.token] > 1)
            if unclear:
                raise _Unclear
        holes = [i + 1 if i in pairs else hole for hole, (pairs, _moved) in zip(holes, found)]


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
        if sum(run["end"] - run["start"] for page in (base, mine, theirs) if page for run in page["runs"]
               if run["style"] not in BLOCKS) > FORMATTED:
            return None
        work = _Work()
        ours, yours = _lines(mine), _lines(theirs)
        parts = _parts(mine, ours), _parts(theirs, yours)
        written = [_page(lines, _ink(page)) for lines, page in ((ours, mine), (yours, theirs))]
        if base is None:
            if (mine["title"], mine["body"]) != (theirs["title"], theirs["body"]) or parts[0] != parts[1]:
                return None
            title = mine["title"]
            lines = [_line(None, *pair, work, pair[0] if settle else None) for pair in zip(ours, yours)]
            ink = parts[0][2]
        else:
            title = _three(base["title"], mine["title"], theirs["title"])
            old = _lines(base)
            if yours != old and not _follows(old, yours, base.get("came") or []):
                return None
            before = _parts(base, old)
            _three(before, *parts)
            ink = _three(before[2], parts[0][2], parts[1][2])
            if ours == old or ours == yours:
                lines = yours
            elif yours == old:
                lines = ours
            elif mine["body"] == theirs["body"] == base["body"]:
                lines = [_line(*each, work, each[1] if settle else None) for each in zip(old, ours, yours)]
            else:
                # In one order, whichever side asks: the order of lines added in the same place depends on it.
                first = [mine["body"], theirs["body"]]
                if first[0] == first[1]:
                    first = [json.dumps(page, sort_keys=True) for page in written]
                sides = (ours, yours) if first[0] <= first[1] else (yours, ours)
                lines = _body(old, *sides, ours if settle else None, work)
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


def came(page: dict, before: dict | None) -> list[int]:
    """With which version the words of each line of a synced version came, counted in versions that brought any.
    ``before``: the version synced before it, with its ``came``."""
    try:
        lines, old = _lines(page), _lines(before) if before else []
    except _Unclear:
        return []
    counts = (before or {}).get("came") or [0] * len(old)
    known, now = {line.token: count for line, count in zip(old, counts)}, max(counts, default=-1) + 1
    return [known.get(line.token, now) if line.filled() else 0 for line in lines]


def _follows(base: list[_Line], theirs: list[_Line], counts: list[int]) -> bool:
    """Whether their version was surely written after ``base``: it has one of the last lines that came to it. One
    that has none may have been written on an earlier version, on a host that went back to a copy of its data; what
    it lacks was then never deleted."""
    last, there = max(counts, default=0), {line.token for line in theirs}
    return not last or any(count == last and line.token in there for line, count in zip(base, counts))


def moved(old: str, new: str, at: int) -> int:
    """Where a cursor at ``at`` in ``old`` belongs in ``new``: on the same line, after the same letters."""
    work, (first, last) = _Work(), _ends(old, new)
    if at <= first:
        return at
    if at >= len(old) - last:
        return at + len(new) - len(old)
    lines = [[_Line(text, frozenset(), {}) for text in body.split("\n")] for body in (old, new)]
    line, column = old.count("\n", 0, at), at - old.rfind("\n", 0, at) - 1
    try:
        if max(map(len, lines)) > MAX_LINES:
            return first
        pairs, elsewhere = _matched(*lines, work)
        target = {**elsewhere, **pairs}.get(line)
        if target is None:
            # The line went: the next one that is still there, or the end.
            later = min((i for i in pairs if i > line), default=None)
            if later is None:
                return len(new)
            target, column = pairs[later], 0
        elif column:
            parts = _stays(lines[0][line].text, lines[1][target].text, work)
            column = max((b + min(size, column - a) for a, b, size in parts if a < column), default=0)
    except _Unclear:
        return first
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
                               "runs": list(meta.get("runs") or ()), **({"came": item["came"]} if item is base else {})})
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
