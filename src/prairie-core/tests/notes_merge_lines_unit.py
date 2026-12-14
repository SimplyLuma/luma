# SPDX-License-Identifier: Apache-2.0
"""notes_merge: a page changed on two devices, line by line. Made-up lists.

More random pages: LUMA_NOTES_HISTORIES, LUMA_NOTES_FIRST_SEED."""
import json
import os
import random
import time
import unittest

from prairie_apps import notes_merge
from prairie_apps.notes_backend import _validate_runs

PICTURE, OTHER = "a" * 64 + ".png", "b" * 64 + ".png"


def page(*lines, title="List", runs=(), **place):
    """Lines as ``"x milk"`` (ticked), ``"- eggs"`` (a box) or plain text; formatting as Notes writes it."""
    built = []
    for line in lines:
        block = {"x ": {"checklist", "checked"}, "- ": {"checklist"}, "# ": {"heading"}, "* ": {"bulleted"},
                 "_ ": {"divider"}}.get(line[:2], set())
        built.append(notes_merge._Line(line[2:] if block else line, frozenset(block), {}))
    body, found = notes_merge._page(built, None)
    return {"title": title, "body": body, "runs": [*found, *(dict(run) for run in runs)], "folder_id": None,
            "favorite": False, "mark": None, "order": 0, "parent": None, **place}


def shown(page):
    lines = notes_merge._lines(page)
    return [("x " if "checked" in line.block else "- " if "checklist" in line.block else "# " if "heading" in line.block
             else "* " if "bulleted" in line.block else "_ " if "divider" in line.block else "") + line.text for line in lines]


def styled(text, words, style, **fields):
    start = text["body"].index(words)
    return {**text, "runs": [*text["runs"], {"start": start, "end": start + len(words), "style": style, **fields}]}


class Merge(unittest.TestCase):
    def merged(self, base, one, other):
        result, again = notes_merge.merge(base, one, other), notes_merge.merge(base, other, one)
        self.assertEqual(result is None, again is None)
        if result is None:
            return None
        _validate_runs(result["body"], tuple(result["runs"]))
        self.assertTrue(notes_merge.same(result, again), "the same from both sides")
        for side in (one, other, result):
            self.assertTrue(notes_merge.same(result, notes_merge.merge(side, result, side)), "again changes nothing")
        self.assertTrue(notes_merge.same(result, notes_merge.merge(None, result, again)))
        return result

    def lists(self, base, one, other, expected):
        result = self.merged(page(*base), page(*one), page(*other))
        self.assertEqual(shown(result) if result else None, expected)

    def test_ticks(self):
        base = ["- milk", "- eggs", "x bread"]
        self.lists(base, ["x milk", "- eggs", "x bread"], ["- milk", "x eggs", "x bread"], ["x milk", "x eggs", "x bread"])
        self.lists(base, ["- milk", "- eggs", "- bread"], base, ["- milk", "- eggs", "- bread"])
        self.lists(base, ["- milk", "- eggs", "- bread"], ["x milk", "- eggs", "x bread"], ["x milk", "- eggs", "- bread"])

    def test_lines_added(self):
        base = ["- milk", "- eggs"]
        self.lists(base, ["x milk", "- eggs"], ["- milk", "- eggs", "- jam"], ["x milk", "- eggs", "- jam"])
        self.lists(base, [*base, "- tea", "- salt"], [*base, "- jam"], [*base, "- jam", "- tea", "- salt"])
        self.lists(base, ["- tea", *base], ["- milk", "- jam", "- eggs"], ["- tea", "- milk", "- jam", "- eggs"])
        self.lists(base, [*base, "- jam"], [*base, "x jam"], [*base, "x jam"])
        self.lists([*base, ""], [*base, "- tea"], [*base, "- jam"], [*base, "- jam", "- tea"])

    def test_lines_removed(self):
        base = ["- milk", "- eggs", "- bread"]
        self.lists(base, ["- milk", "- bread"], ["- milk", "- eggs", "- bread", "- tea"], ["- milk", "- bread", "- tea"])
        self.lists(base, ["- milk", "- bread"], ["- milk", "x eggs", "- bread"], ["- milk", "- bread"])
        self.lists(base, ["- milk", "- bread"], ["- milk", "- six eggs", "- bread"], ["- milk", "- six eggs", "- bread"])
        self.lists(["x milk", "- eggs"], ["- eggs", "- tea"], ["- eggs", "- jam"], ["- eggs", "- jam", "- tea"])

    def test_words(self):
        base = ["- milk", "- eggs"]
        self.lists(base, ["- oat milk", "- eggs"], ["x milk", "- eggs"], ["x oat milk", "- eggs"])
        self.lists(base, ["- oat milk", "- eggs"], ["- whole milk", "- eggs"], None)
        self.lists(base, ["- cheese", "- eggs"], ["- butter", "- eggs"], None)
        self.lists(base, ["- cheese", "- eggs"], ["- oat milk", "- eggs"], None)
        self.lists(base, ["- oat milk", "- eggs"], ["- oat milk", "x eggs"], ["- oat milk", "x eggs"])
        self.lists([""], ["one"], ["two"], None)

    def with_picture(self, *lines):
        new = page(*lines)
        at = new["body"].index("￼")
        return {**new, "runs": [*new["runs"], {"start": at, "end": at + 1, "style": "image", "src": PICTURE}]}

    def test_a_line_with_a_picture_changed_here_and_ticked_there(self):
        result = self.merged(self.with_picture("- tiles like ￼", "- paint"), self.with_picture(
            "- white tiles like ￼", "- paint"), self.with_picture("x tiles like ￼", "- paint"))
        self.assertEqual(shown(result), ["x white tiles like ￼", "- paint"])

    def test_a_line_that_may_be_another_keeps_both(self):
        """Ticked or changed there, and here gone from its place: it may be a line that came here."""
        base = ["- milk", "- eggs", "- bread"]
        self.lists(base, ["- eggs", "- bread", "- milk 2 l"], ["x milk", "- eggs", "- bread"], None)
        self.lists(base, ["- cream", "- eggs", "- bread"], ["x milk", "- eggs", "- bread"], None)
        self.lists(base, ["- eggs and some milk", "- bread"], ["x milk", "- eggs", "- bread"], None)
        self.lists(["- milk", "- milk"], ["- milk"], ["- milk", "x milk"], None)
        self.lists(base, ["- eggs", "- bread"], ["x milk", "- eggs", "- bread"], ["- eggs", "- bread"])

    def test_formatting_of_words_rewritten_here_keeps_both(self):
        base = page("- milk and eggs", "- tea")
        self.assertIsNone(self.merged(base, page("- milk and bread", "- tea"), styled(base, "eggs", "bold")))

    def test_a_line_written_on_both_sides_is_there_once(self):
        base = ["- milk", "- eggs", "- bread"]
        self.lists(base, ["x milk", "- eggs", "- bread", "- tea"], ["- milk", "- eggs", "- tea", "- rice"],
                   ["x milk", "- eggs", "- tea", "- rice"])
        self.lists(base, ["- jam", "- tea", *base], [*base, "x tea", "- jam"], ["- jam", "x tea", *base])
        self.lists(base, ["- tea", *base, "- tea"], ["- milk", "- tea", "- eggs", "- bread"], None)

    def test_long_pages_are_quick(self):
        """The open page is merged while its window waits. What would take long is not compared: both versions stay."""
        rng = random.Random(1)
        words = "the milk house garden and then we went over because tomorrow shopping a of letter page writes".split()
        took = {}

        def timed(name, call, *arguments):
            start = time.thread_time()
            result = call(*arguments)
            took[name] = time.thread_time() - start
            return result
        for size in (10_000, 30_000, 200_000):
            text = " ".join(rng.choice(words) for _ in range(size // 4))[:size]
            here = text[:size // 2] + " new " + text[size // 2:]
            self.assertEqual(timed(f"caret {size}", notes_merge.moved, text, here, size * 2 // 3), size * 2 // 3 + 5)
            other = " ".join(rng.choice(words) for _ in range(size // 4))[:size]
            timed(f"caret {size}, other words", notes_merge.moved, text, other, size // 2)
            base = page(text, "- tea")
            for name, there in (("ticked", page(text, "x tea")), ("other words", page(other, "x tea")),
                                ("bold", styled(base, text[:size // 2], "bold"))):
                result = timed(f"merge {size}, {name}", notes_merge.merge, base, page(here, "- tea"), there)
                if name == "ticked":
                    self.assertEqual(shown(result), [here, "x tea"])
        base = [f"- item {n} {rng.choice(words)}" for n in range(4_990)]
        ticked = ["x" + line[1:] if n % 3 else line for n, line in enumerate(base)]
        for name, here in (("a line", ["- new", *base]), ("sorted", sorted(base, key=lambda line: line[::-1])),
                           ("every other changed", [line + " more" if n % 2 else line for n, line in enumerate(base)]),
                           ("other lines", [f"- other {n}" for n in range(4_990)]), ("equal lines", ["- tea"] * 4_990)):
            pages = page(*base), page(*here), page(*ticked)
            result = timed(f"merge of 5,000 lines, {name}", notes_merge.merge, *pages)
            timed(f"caret in 5,000 lines, {name}", notes_merge.moved, pages[0]["body"], pages[1]["body"], 40_000)
            if name == "a line":
                self.assertEqual(shown(result), ["- new", *ticked])
        self.assertLess(max(took.values()), 1, took)     # Under 50 ms on a laptop; build machines are slower.
        self.lists(["one", "two"], ["one", "two more"], ["another text"], None)

    def test_lines_moved(self):
        self.lists(["- milk", "- eggs", "- tea"], ["- tea", "- milk", "- eggs"], ["- milk", "- eggs", "x tea"],
                   ["x tea", "- milk", "- eggs"])

    def test_the_same_line_twice(self):
        self.lists(["- milk", "- milk"], ["x milk", "- milk"], ["- milk", "x milk"], ["x milk", "x milk"])

    def test_formatting(self):
        base = page("- milk and eggs", "- tea")
        link = dict(href="https://example.org/a")
        one, other = styled(base, "milk", "link", **link), styled(base, "eggs", "highlight")
        result = self.merged(base, one, other)
        self.assertLessEqual({"link", "highlight"}, {run["style"] for run in result["runs"]})
        moved = self.merged(base, one, page("- three eggs, milk and eggs", "- tea"))
        run = next(run for run in moved["runs"] if run["style"] == "link")
        self.assertEqual(moved["body"][run["start"]:run["end"]], "milk")
        self.assertIsNone(self.merged(base, one, styled(base, "milk", "link", href="https://example.org/b")))
        self.assertIsNone(self.merged(base, page("# milk and eggs", "- tea"), page("* milk and eggs", "- tea")))
        kept = notes_merge.merge(base, page("# milk and eggs", "- tea"), page("* milk and eggs", "x tea"), settle=True)
        self.assertEqual(shown(kept), ["# milk and eggs", "x tea"])
        self.assertEqual(self.merged(one, base, page("x milk and eggs", "- tea", runs=one["runs"][-1:]))["runs"],
                         page("x milk and eggs", "- tea")["runs"], "a link taken off")

    def test_title_and_place(self):
        base = page("- milk")
        result = self.merged(base, {**base, "title": "Shop"}, page("x milk"))
        self.assertEqual((result["title"], shown(result)), ("Shop", ["x milk"]))
        self.assertIsNone(self.merged(base, {**base, "title": "Shop"}, {**base, "title": "Market"}))
        here = {**base, "folder_id": "f", "order": 3, "mark": {"kind": "emoji"}}
        result = notes_merge.merge(base, here, {**page("x milk"), "favorite": True, "order": 7, "mark": {"kind": "icon"}})
        self.assertEqual([result[k] for k in ("folder_id", "order", "favorite", "mark")], ["f", 3, True, {"kind": "emoji"}])

    def test_without_the_last_synced_version(self):
        one, other = page("x milk", "- eggs", "x tea"), page("- milk", "x eggs", "- tea")
        self.assertEqual(shown(self.merged(None, one, other)), ["x milk", "x eggs", "x tea"])
        self.assertIsNone(self.merged(None, one, page("- milk", "- eggs", "- tea", "- jam")))

    def test_parts_merged_whole(self):
        def with_picture(name, *lines):
            return page("￼", *lines, runs=[{"start": 0, "end": 1, "style": "image", "src": name}])
        base = with_picture(PICTURE, "- milk")
        self.assertIsNotNone(self.merged(base, with_picture(PICTURE, "x milk"), with_picture(OTHER, "- milk")))
        bigger = {**base, "runs": [{**run, **({"width": 9} if run["style"] == "image" else {})} for run in base["runs"]]}
        self.assertIsNone(self.merged(base, with_picture(OTHER, "x milk"), bigger))
        ink = [{"start": 0, "end": 0, "style": "ink", "src": "c" * 64 + ".ink", "id": "1"}]
        self.assertIn("ink", [run["style"] for run in self.merged(
            page("- milk"), page("- milk", runs=ink), page("x milk"))["runs"]])
        self.assertIsNone(self.merged(page("- milk"), page("- milk", runs=ink), page(
            "x milk", runs=[{**ink[0], "src": "d" * 64 + ".ink"}])))
        self.assertIsNone(self.merged(page("- milk", "_ ", "tea"), page("- milk", "tea"), page("x milk", "_ ", "_ ", "tea")))
        placed = [{"start": 0, "end": 4, "style": "place", "x": 1, "y": 1, "w": 9}]
        self.assertIsNone(self.merged(page("milk"), page("milk", runs=placed), page("milk", "tea")))

    def test_the_cursor_stays_on_its_line(self):
        old = "milk\neggs\nbread"
        for at, new, expected in ((7, "tea\nmilk\neggs\nbread", 11), (7, "milk\nsix eggs\nbread", 11), (9, "eggs\nbread", 4),
                                  (2, "eggs\nbread", 0), (12, "milk\neggs", 9), (14, old + "\ntea", 14), (0, "", 0)):
            self.assertEqual(notes_merge.moved(old, new, at), expected, (at, new))

    def test_random(self):
        first, count = int(os.environ.get("LUMA_NOTES_FIRST_SEED", 0)), int(os.environ.get("LUMA_NOTES_HISTORIES", 1500))
        for seed in range(first, first + count):
            with self.subTest(seed=seed):
                self.random(random.Random(seed))

    def random(self, rng):
        letters = iter(rng.sample(range(0x4e00, 0x9000), 400))

        def word():     # no two alike, as a line with like words counts as the same line
            return "".join(chr(next(letters)) for _ in range(5))
        base = [[rng.choice(["x ", "- ", "- ", "- ", ""]), word()] for _ in range(rng.randrange(1, 12))]
        sides, ticked, added, removed, reworded = [], [], [], [set(), set()], [set(), set()]
        for which in (0, 1):
            lines = [[mark, text, at] for at, (mark, text) in enumerate(base)]
            for _ in range(rng.randrange(1, 7)):
                act, at = rng.random(), rng.randrange(len(lines)) if lines else None
                if act < .45 and lines and lines[at][0] == "- ":
                    lines[at][0] = "x "
                    if lines[at][2] is not None:
                        ticked.append((which, lines[at][2]))
                elif act < .7:
                    lines.insert(rng.randrange(len(lines) + 1), [rng.choice(["x ", "- "]), word(), None])
                    added.append((which, lines))
                elif act < .8 and lines:
                    gone = lines.pop(at)
                    if gone[2] is not None:
                        removed[which].add(gone[2])
                elif act < .9 and lines and lines[at][2] is not None:
                    lines[at][1] += "+"
                    reworded[which].add(lines[at][2])
            sides.append(lines)
        pages = [page(*(mark + text for mark, text, *_ in lines)) for lines in (base, *sides)]
        result = self.merged(*pages)
        if result is None:
            self.assertTrue(reworded[0] & reworded[1] or any(removed) or any(not line[1] for line in base),
                            json.dumps(pages))
            return
        after = shown(result)
        words = [line[2:] if line[:2] in ("x ", "- ") else line for line in after]
        for which, lines in enumerate(sides):
            for mark, text, origin in lines:
                if origin is None:
                    self.assertIn(mark + text, after, "a line added")
                elif origin not in removed[1 - which] or origin in reworded[which]:
                    self.assertTrue(any(other.startswith(text) for other in words), f"{text}: gone")
        for which, at in ticked:
            if not any(at in gone for gone in removed):
                self.assertTrue(any(line.startswith("x " + base[at][1]) for line in after), f"{base[at][1]}: not ticked")
        there = {text for lines in sides for _mark, text, *_ in lines}
        self.assertLessEqual(set(words) - {""}, there, "nothing that is on neither side")


if __name__ == "__main__":
    unittest.main()
