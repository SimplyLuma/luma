#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Notes pages as Yjs documents: conversion both ways, merging, versions.

Every page of the v70 fixture and every run style Notes saves goes in and
comes back out unchanged; two documents fed each other's batched updates
converge under interleaved typing, deletes, formatting and pictures; a page
turned into a document on two devices gives the same bytes; the state vector
reader needs no pycrdt.
"""
from __future__ import annotations

import json
from pathlib import Path
import random
import unittest

from prairie_apps import notes_crdt
from prairie_apps.notes_crdt import OBJECT, PageDoc, covers, parse_state_vector

FIXTURE = Path(__file__).resolve().parents[3] / "tests/fixtures/notes-v70.json"
PICTURE = "a" * 64 + ".png"
STYLES = ["bold", "italic", "underline", "strike", "highlight", "heading", "heading-1", "quote", "bulleted",
          "numbered", "checklist", "checked", "divider", "indent-1", "indent-2", "indent-3", "indent-4",
          "align-center", "align-right"]


def normal(runs, body) -> list:
    """Runs as sets of (style, value) ranges, the form both sides agree on."""
    ranges = notes_crdt.attribute_ranges(body, runs)
    embeds = sorted(json.dumps(r, sort_keys=True) for r in runs if r.get("style") in notes_crdt.EMBEDS)
    trailing = sorted(r["style"] for r in runs if r["start"] == r["end"] and r.get("style") not in notes_crdt.EMBEDS)
    return [sorted((k[0], str(k[1]), v) for k, v in ranges.items()), embeds, trailing]


def sample():
    body = f"Heading\nbold and italic {OBJECT} link here\nitem one\nitem two\n{OBJECT}\n"
    runs = [{"start": 0, "end": 7, "style": "heading"},
            {"start": 8, "end": 12, "style": "bold"}, {"start": 17, "end": 23, "style": "italic"},
            {"start": 24, "end": 25, "style": "image", "src": PICTURE, "width": 320},
            {"start": 26, "end": 30, "style": "link", "href": "https://simplyluma.com"},
            {"start": 36, "end": 44, "style": "checklist"}, {"start": 36, "end": 44, "style": "checked"},
            {"start": 45, "end": 53, "style": "bulleted"},
            {"start": 54, "end": 55, "style": "file", "name": "plan.pdf", "sha256": "b" * 64, "size": 1200, "mime": "application/pdf"},
            {"start": len(body), "end": len(body), "style": "quote"}]
    return "Plans", body, runs


def exchange(a: PageDoc, b: PageDoc) -> None:
    a_sv, b_sv = a.state_vector(), b.state_vector()
    a.apply_update(b.update_since(a_sv))
    b.apply_update(a.update_since(b_sv))


class PlacedBlocks(unittest.TestCase):
    def test_place_fields_travel_as_one_attribute(self):
        run = {"start": 0, "end": 5, "style": "place", "x": 48.0, "y": 312.5, "w": 360.0}
        key = ("place", notes_crdt._run_value(run))
        self.assertEqual(notes_crdt._run(key, 0, 5), run)
        self.assertIn(key, notes_crdt.attribute_ranges("hello world", [run]))

    @unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
    def test_place_round_trip(self):
        body = "first\nsecond block\nthird"
        runs = [{"start": 6, "end": 19, "style": "place", "x": 48.0, "y": 312.0, "w": 360.0},
                {"start": 19, "end": 24, "style": "place", "x": 400.0, "y": 600.0, "w": 240.0}]
        page = PageDoc.genesis("n9", "", body, runs)
        self.assertEqual(normal(page.materialize()[2], body), normal(runs, body))


@unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
class Conversion(unittest.TestCase):
    def test_sample_round_trip(self):
        title, body, runs = sample()
        page = PageDoc.genesis("n1", title, body, runs)
        got_title, got_body, got_runs = page.materialize()
        self.assertEqual((got_title, got_body), (title, body))
        self.assertEqual(normal(got_runs, body), normal(runs, body))

    def test_every_style(self):
        body = "\n".join(f"line {style}" for style in STYLES)
        runs, at = [], 0
        for style in STYLES:
            runs.append({"start": at, "end": at + len("line " + style), "style": style})
            at += len("line " + style) + 1
        page = PageDoc.genesis("n2", "", body, runs)
        self.assertEqual(normal(page.materialize()[2], body), normal(runs, body))

    def test_fixture_pages(self):
        if not FIXTURE.exists():
            self.skipTest("fixture missing")
        from prairie_apps.notes_fixture import FixtureStore
        store = FixtureStore(FIXTURE)
        notes = store.list_notes()
        self.assertGreater(len(notes), 3)
        for note in notes:
            page = PageDoc.genesis(note.id, note.title, note.body, note.runs)
            title, body, runs = page.materialize()
            self.assertEqual((title, body), (note.title, note.body), note.id)
            self.assertEqual(normal(runs, body), normal(note.runs, body), note.id)
            # Unchanged content is no change.
            self.assertFalse(page.set_content(note.title, note.body, note.runs))

    def test_genesis_is_the_same_everywhere(self):
        title, body, runs = sample()
        one = PageDoc.genesis("n3", title, body, runs)
        two = PageDoc.genesis("n3", title, body, list(reversed(runs)))
        self.assertEqual(one.state(), two.state())
        # Merging both changes nothing: no doubled text.
        one.apply_update(two.state())
        self.assertEqual(one.materialize()[1], body)

    def test_genesis_differs_per_page(self):
        title, body, runs = sample()
        self.assertNotEqual(PageDoc.genesis("a", title, body, runs).state(), PageDoc.genesis("b", title, body, runs).state())


@unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
class Editing(unittest.TestCase):
    def setUp(self):
        title, body, runs = sample()
        self.base = PageDoc.genesis("n", title, body, runs).state()

    def pair(self):
        return PageDoc(self.base), PageDoc(self.base)

    def test_concurrent_typing_merges(self):
        a, b = self.pair()
        title, body, runs = a.materialize()
        a.set_content(title, "AAA " + body, [dict(r, start=r["start"] + 4, end=r["end"] + 4) for r in runs])
        tb, bb, rb = b.materialize()
        b.set_content(tb, bb + "BBB", runs)
        exchange(a, b)
        self.assertEqual(a.materialize(), b.materialize())
        self.assertTrue(a.materialize()[1].startswith("AAA "))
        self.assertTrue(a.materialize()[1].endswith("BBB"))
        self.assertEqual(a.materialize()[1].count(OBJECT), 2)

    def test_formatting_and_typing(self):
        a, b = self.pair()
        title, body, runs = a.materialize()
        a.set_content(title, body, list(runs) + [{"start": 0, "end": 3, "style": "underline"}])
        b.set_content(title, body.replace("item one", "item one!"), [
            dict(r, end=r["end"] + (1 if r["end"] >= 44 else 0), start=r["start"] + (1 if r["start"] >= 44 else 0)) for r in runs])
        exchange(a, b)
        self.assertEqual(a.materialize(), b.materialize())
        merged = a.materialize()
        self.assertIn("item one!", merged[1])
        self.assertIn({"start": 0, "end": 3, "style": "underline"}, [dict(r) for r in merged[2] if r["style"] == "underline"])

    def test_remove_formatting(self):
        a, _ = self.pair()
        title, body, runs = a.materialize()
        kept = [r for r in runs if r["style"] != "bold"]
        self.assertTrue(a.set_content(title, body, kept))
        self.assertFalse(any(r["style"] == "bold" for r in a.materialize()[2]))

    def test_link_change(self):
        a, _ = self.pair()
        title, body, runs = a.materialize()
        changed = [dict(r, href="https://example.org") if r["style"] == "link" else r for r in runs]
        a.set_content(title, body, changed)
        links = [r for r in a.materialize()[2] if r["style"] == "link"]
        self.assertEqual([r["href"] for r in links], ["https://example.org"])

    def test_picture_delete_and_insert(self):
        a, b = self.pair()
        title, body, runs = a.materialize()
        cut = body.index(OBJECT)
        body2 = body[:cut] + body[cut + 1:]
        runs2 = [dict(r, start=r["start"] - (1 if r["start"] > cut else 0), end=r["end"] - (1 if r["end"] > cut else 0))
                 for r in runs if not (r["style"] == "image")]
        a.set_content(title, body2, runs2)
        other = "f" * 64 + ".jpg"
        b.set_content(title, OBJECT + body, [{"start": 0, "end": 1, "style": "image", "src": other}] +
                      [dict(r, start=r["start"] + 1, end=r["end"] + 1) for r in runs])
        exchange(a, b)
        self.assertEqual(a.materialize(), b.materialize())
        pictures = [r["src"] for r in a.materialize()[2] if r["style"] == "image"]
        self.assertEqual(pictures, [other])

    def test_random_interleaving_converges(self):
        rng = random.Random(7)
        docs = [PageDoc(self.base) for _ in range(3)]
        for step in range(150):
            page = rng.choice(docs)
            title, body, runs = page.materialize()
            at = rng.randint(0, len(body))
            if rng.random() < 0.6 or len(body) < 5:
                text = rng.choice(["x", "yz", "\n", "hello "])
                body = body[:at] + text + body[at:]
                runs = [dict(r, start=r["start"] + (len(text) if r["start"] >= at else 0),
                             end=r["end"] + (len(text) if r["end"] >= at and not r["start"] == r["end"] == len(body) - len(text) else 0))
                        for r in runs]
            else:
                end = min(len(body), at + rng.randint(1, 4))
                if OBJECT in body[at:end]:
                    continue
                n = end - at
                body = body[:at] + body[end:]
                new_runs = []
                for r in runs:
                    s, e = r["start"], r["end"]
                    s = s if s <= at else max(at, s - n)
                    e = e if e <= at else max(at, e - n)
                    if s < e or (s == e == len(body) and r["start"] == r["end"]):
                        new_runs.append(dict(r, start=s, end=e))
                runs = new_runs
            runs = [r for r in runs if 0 <= r["start"] <= r["end"] <= len(body)]
            page.set_content(title, body, runs)
            if step % 7 == 0:
                exchange(*rng.sample(docs, 2))
        for left in docs:
            for right in docs:
                exchange(left, right)
        self.assertEqual(docs[0].materialize(), docs[1].materialize())
        self.assertEqual(docs[1].materialize(), docs[2].materialize())

    def test_import_keeps_unrelated_remote_text(self):
        """A whole page from a device without documents is merged as edits, not a replacement."""
        a, b = self.pair()
        title, body, runs = a.materialize()
        a.set_content(title, body + "typed on A", runs)
        # B takes a page written elsewhere (an older device) and imports it.
        b.set_content(title, "Prefix from the web. " + body, [dict(r, start=r["start"] + 21, end=r["end"] + 21) for r in runs], origin=notes_crdt.IMPORT)
        exchange(a, b)
        merged = a.materialize()[1]
        self.assertTrue(merged.startswith("Prefix from the web. "))
        self.assertTrue(merged.endswith("typed on A"))

    def test_title(self):
        a, b = self.pair()
        a.set_title("Plans for Monday")
        b.set_title("Big Plans")
        exchange(a, b)
        self.assertEqual(str(a.title), str(b.title))
        self.assertIn("Monday", str(a.title))


@unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
class Versions(unittest.TestCase):
    def test_version_index_and_cover(self):
        title, body, runs = sample()
        a = PageDoc.genesis("n", title, body, runs)
        b = PageDoc(a.state())
        a.set_content(title, body + "more", runs)
        a.record_version("e1", "dev-a")
        index = a.version_index()
        self.assertEqual(index["e1"]["device"], "dev-a")
        sv = notes_crdt.unb64(index["e1"]["sv"])
        self.assertTrue(covers(a.state_vector(), sv))
        self.assertFalse(covers(b.state_vector(), sv))
        exchange(a, b)
        self.assertTrue(covers(b.state_vector(), sv))
        self.assertIn("e1", b.version_index())

    def test_versions_are_capped(self):
        a = PageDoc.genesis("n", "t", "b", [])
        for n in range(notes_crdt.MAX_VERSIONS + 5):
            a.versions[f"e{n}"] = f"{n}|d|AA=="
        a.record_version("last", "d")
        self.assertLessEqual(len(a.versions), notes_crdt.MAX_VERSIONS)
        self.assertIn("last", a.versions)


@unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
class WideCharacters(unittest.TestCase):
    """Yrs counts UTF-8 bytes; Notes counts characters. Nothing may land a byte off."""

    def test_edits_after_wide_characters(self):
        body = "café 😀 naïve — done"
        runs = [{"start": 7, "end": 12, "style": "bold"}]
        a = PageDoc.genesis("w", "Tèst", body, runs)
        self.assertEqual(a.materialize(), ("Tèst", body, tuple(runs)))
        b = PageDoc(a.state())
        a.set_content("Tèst ✓", body.replace("done", "dône!"), runs + [{"start": 0, "end": 4, "style": "italic"}])
        b.set_content("Tèst", "😀" + body, [dict(r, start=r["start"] + 1, end=r["end"] + 1) for r in runs])
        exchange(a, b)
        self.assertEqual(a.materialize(), b.materialize())
        title, merged, merged_runs = a.materialize()
        self.assertEqual(title, "Tèst ✓")
        self.assertEqual(merged, "😀café 😀 naïve — dône!")
        self.assertIn({"start": 8, "end": 13, "style": "bold"}, [dict(r) for r in merged_runs])
        # Concurrent text at a format's edge may join it (Yjs rich text); "café" keeps it either way.
        italic = [r for r in merged_runs if r["style"] == "italic"]
        self.assertTrue(italic and italic[0]["start"] <= 1 and italic[0]["end"] == 5)

    def test_sticky_positions(self):
        a = PageDoc.genesis("s", "", "😀 hello world", [])
        b = PageDoc(a.state())
        caret = a.sticky(8)          # before "world"... "😀 hello" is 8 characters
        b.set_content("", "é😀 hello world", [])
        a.apply_update(b.update_since(a.state_vector()))
        self.assertEqual(a.resolve(caret), 9)
        self.assertIsNone(a.resolve("bm90IGEgcG9zaXRpb24="))
        end = a.sticky(len("é😀 hello world"))            # the very end: Yrs has no relative position for it
        self.assertEqual(a.resolve(end), len("é😀 hello world"))
        self.assertEqual(PageDoc.genesis("empty", "", "", []).sticky(0), notes_crdt.END)

    def test_delta_edits_in_characters(self):
        body = "é😀x"
        a = PageDoc.genesis("d", "", body, [])
        b = PageDoc(a.state())
        before, _ = b.body_tokens()
        seen = []
        b.body.observe(lambda event: seen.append(event.delta))
        a.set_content("", "😀Zx", [{"start": 1, "end": 2, "style": "bold"}])
        b.apply_update(a.update_since(b.state_vector()))
        edits = [edit for delta in seen for edit in notes_crdt.delta_edits(delta, before)]
        replayed = list(before)
        for edit in edits:
            if edit[0] == "delete":
                del replayed[edit[1]:edit[1] + edit[2]]
            elif edit[0] == "insert":
                replayed[edit[1]:edit[1]] = edit[2]
        self.assertEqual("".join(replayed), "😀Zx")
        self.assertEqual(b.materialize()[1], "😀Zx")


class StateVectors(unittest.TestCase):
    def test_parse(self):
        # 2 entries: client 5 clock 3; client 300 clock 128
        data = bytes([2, 5, 3, 0xAC, 0x02, 0x80, 0x01])
        self.assertEqual(parse_state_vector(data), {5: 3, 300: 128})
        self.assertTrue(covers({5: 3, 300: 200}, data))
        self.assertFalse(covers({5: 2}, data))
        with self.assertRaises(ValueError):
            parse_state_vector(bytes([2, 5]))

    @unittest.skipUnless(notes_crdt.available(), "pycrdt is not installed")
    def test_matches_pycrdt(self):
        page = PageDoc.genesis("n", "t", "body", [])
        page.set_content("t", "body!", [])
        clocks = parse_state_vector(page.state_vector())
        self.assertEqual(sum(clocks.values()), sum(parse_state_vector(page.doc.get_state()).values()))
        self.assertEqual(len(clocks), 2)


if __name__ == "__main__":
    unittest.main()
