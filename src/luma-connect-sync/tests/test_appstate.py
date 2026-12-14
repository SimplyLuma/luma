# SPDX-License-Identifier: Apache-2.0
"""The rule for an app's state (appstate.py), as a table: what changed on which device, who used it, what happens."""
from __future__ import annotations

import itertools
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from luma_connect_sync import appstate
from luma_connect_sync.appstate import Act, Entry, State, Use, changes, content_id, decide


def entry(text: str) -> Entry:
    """"db:1" a database with that content, "set:1" settings, "link:x" a link, anything else a file."""
    kind, _, digest = text.rpartition(":")
    return Entry(digest, len(digest), 0o600, {"set": "settings", "": "file"}.get(kind, kind))


def state(files: str = "", used=None, left: dict | None = None, device: str = "", parent: str = "") -> State:
    """"a=1 lib=db:1" """
    entries = {rel: entry(text) for rel, _, text in (item.partition("=") for item in files.split())}
    return State(content_id(entries, left), parent, device, used, entries, left or {})


def use(device: str, at: int | None, sure: bool = True) -> Use:
    return Use(device, at, sure)


HERE, THERE = use("here", 20), use("there", 10)
BASE = "doc=1 lib=db:1"
BIG = {"lib": "large"}
BIG_DOC = {"film": "large"}

# name, base, local, remote, app open, act, keep, reason
TABLE = [
    # nothing or one side
    ("nothing at all", None, state(), state(), False, Act.NOTHING, "", "unchanged"),
    ("the first device", None, state("a=1"), state(), False, Act.SEND, "", "first-sync"),
    ("a new device with an empty folder", None, state(), state("a=1"), False, Act.TAKE, "", "first-sync"),
    ("a new device with an empty folder, app open", None, state(), state("a=1"), True, Act.HOLD, "", "app-open"),
    ("a new device whose own is already the same", None, state("a=1"), state("a=1"), False, Act.NOTHING, "", "same-result"),
    ("a new device with a fresh database of its own", None, state("lib=db:9", HERE), state("lib=db:1", THERE), False, Act.TAKE, "local", "first-sync"),
    ("unchanged", state(BASE), state(BASE), state(BASE), False, Act.NOTHING, "", "unchanged"),
    ("changed here", state(BASE), state("doc=2 lib=db:1"), state(BASE), False, Act.SEND, "", "one-side"),
    ("changed there", state(BASE), state(BASE), state("doc=1 lib=db:2"), False, Act.TAKE, "", "one-side"),
    ("changed there, app open", state(BASE), state(BASE), state("doc=1 lib=db:2"), True, Act.HOLD, "", "app-open"),
    ("deleted here", state(BASE), state("lib=db:1"), state(BASE), False, Act.SEND, "", "one-side"),
    ("deleted there", state(BASE), state(BASE), state("lib=db:1"), False, Act.TAKE, "", "one-side"),
    # missing or suddenly empty is no change
    ("folder missing", state(BASE), state(), state(BASE), False, Act.NOTHING, "", "missing-folder"),
    ("folder missing, changed there", state(BASE), state(), state("doc=2 lib=db:1"), False, Act.HOLD, "", "missing-folder"),
    ("account suddenly empty", state(BASE), state(BASE), state(), False, Act.NOTHING, "", "unchanged"),
    ("account suddenly empty, changed here", state(BASE), state("doc=2 lib=db:1"), state(), False, Act.SEND, "", "one-side"),
    ("both gone", state(BASE), state(), state(), False, Act.NOTHING, "", "missing-folder"),
    # both changed: the same result
    ("same result", state(BASE), state("doc=2 lib=db:2", HERE), state("doc=2 lib=db:2", THERE), False, Act.NOTHING, "", "same-result"),
    ("same deletion", state(BASE), state("lib=db:1"), state("lib=db:1"), False, Act.NOTHING, "", "same-result"),
    # both changed: separate files
    ("two new documents", state(BASE), state(BASE + " a=1"), state(BASE + " b=1"), False, Act.COMBINE, "", "separate-files"),
    ("two new documents, app open", state(BASE), state(BASE + " a=1"), state(BASE + " b=1"), True, Act.HOLD, "", "app-open"),
    ("two new documents, never one state before", None, state("a=1"), state("b=1"), False, Act.TAKE, "local", "first-sync"),
    ("a document and a deletion of another", state("a=1 b=1"), state("a=2 b=1"), state("a=1"), False, Act.COMBINE, "", "separate-files"),
    ("settings on both, used here last", state("s=set:1"), state("s=set:2 a=1", HERE), state("s=set:3 b=1", THERE), False, Act.COMBINE, "remote", "separate-files"),
    ("settings on both, used there last", state("s=set:1"), state("s=set:2 a=1", use("here", 5)), state("s=set:3 b=1", THERE), False, Act.COMBINE, "local", "separate-files"),
    ("settings on both, no use", state("s=set:1"), state("s=set:2 a=1"), state("s=set:3 b=1"), False, Act.COMBINE, "local", "separate-files"),
    ("settings deleted there", state("s=set:1"), state("s=set:2", HERE), state("b=1", THERE), False, Act.SEND, "remote", "used-last"),
    # both changed: never combined
    ("one changed what the other deleted", state("a=1 b=1"), state("a=2 b=1", HERE), state("b=1", THERE), False, Act.SEND, "remote", "used-last"),
    ("the same document", state("a=1"), state("a=2", HERE), state("a=3", THERE), False, Act.SEND, "remote", "used-last"),
    ("a file where the other has a folder", state("x=1"), state("x=1 a=1", HERE), state("x=1 a/b=1", THERE), False, Act.SEND, "remote", "used-last"),
    ("a database changed here, a document there", state(BASE), state("doc=1 lib=db:2", HERE), state(BASE + " new=1", THERE), False, Act.SEND, "remote", "used-last"),
    ("a document here, a database there", state(BASE), state(BASE + " new=1", use("here", 5)), state("doc=1 lib=db:2", THERE), False, Act.TAKE, "local", "used-last"),
    ("a new database there", state("a=1"), state("a=2", HERE), state("a=1 lib=db:1", THERE), False, Act.SEND, "remote", "used-last"),
    ("a database deleted there", state(BASE), state("doc=2 lib=db:1", HERE), state("doc=1", THERE), False, Act.SEND, "remote", "used-last"),
    # both changed: who used it
    ("used only here", state(BASE), state("lib=db:2", HERE), state("lib=db:3"), False, Act.SEND, "remote", "used-here"),
    ("used only there", state(BASE), state("lib=db:2"), state("lib=db:3", THERE), False, Act.TAKE, "local", "used-there"),
    ("used only there, app open", state(BASE), state("lib=db:2"), state("lib=db:3", THERE), True, Act.HOLD, "", "app-open"),
    ("used on neither", state(BASE), state("lib=db:2"), state("lib=db:3"), False, Act.TAKE, "local", "nobody-used"),
    ("the use there is the common state's", state(BASE, THERE), state("lib=db:2", HERE), state("lib=db:3", THERE), False, Act.SEND, "remote", "used-here"),
    ("the use here is the common state's", state(BASE, HERE), state("lib=db:2", HERE), state("lib=db:3", THERE), False, Act.TAKE, "local", "used-there"),
    ("both uses are the common state's", state(BASE, HERE), state("lib=db:2", HERE), state("lib=db:3", HERE), False, Act.TAKE, "local", "nobody-used"),
    ("no time here", state(BASE), state("lib=db:2", use("here", None)), state("lib=db:3", THERE), False, Act.TAKE, "local", "unknown-order"),
    ("no time there", state(BASE), state("lib=db:2", HERE), state("lib=db:3", use("there", None)), False, Act.TAKE, "local", "unknown-order"),
    ("a time nobody vouches for", state(BASE), state("lib=db:2", use("here", 50, False)), state("lib=db:3", THERE), False, Act.TAKE, "local", "unknown-order"),
    ("this device sent both", state(BASE), state("lib=db:2", use("here", 5)), state("lib=db:3", use("here", 9)), False, Act.TAKE, "local", "used-last"),
    ("a backup put back, the newer one here", state(BASE), state("lib=db:2", use("here", 9)), state("lib=db:3", use("here", 5)), False, Act.SEND, "remote", "used-last"),
    ("no order, but this one comes from the account's", state(BASE), state("lib=db:2", use("here", None), parent=state("lib=db:3").id), state("lib=db:3", THERE), False, Act.SEND, "remote", "unknown-order"),
    # what a state leaves out was never deleted
    ("left out here", state("a=1 b=1"), state("a=1", left={"b": "excluded"}), state("a=1 b=1"), False, Act.NOTHING, "", "unchanged"),
    ("a folder left out here", state("a=1 d/e/b=1"), state("a=1", left={"d": "device"}), state("a=1 d/e/b=1"), False, Act.NOTHING, "", "unchanged"),
    ("left out there", state("a=1 b=1"), state("a=1 b=1"), state("a=1", left={"b": "excluded"}), False, Act.NOTHING, "", "unchanged"),
    ("a name that only begins alike", state("a=1 d=1 dd=1"), state("a=1 d=1", left={"d": "device"}), state("a=1 d=1 dd=1"), False, Act.SEND, "", "one-side"),
    # large files stay where they are
    ("a large file is only there", state("a=1"), state("a=1"), state("a=1 film=9", left=BIG_DOC), False, Act.TAKE, "", "one-side"),
    ("never arrived, so not deleted", state("a=1 film=9", left=BIG_DOC), state("a=2"), state("a=1 film=9", left=BIG_DOC), False, Act.SEND, "", "one-side"),
    ("a large database is only there", state("a=1"), state("a=1"), state("a=1 lib=db:9", left=BIG), False, Act.HOLD, "", "large-database"),
    ("a large database there, used here last", state("lib=db:1"), state("lib=db:2", HERE), state("lib=db:9", THERE, left=BIG), False, Act.SEND, "remote", "used-last"),
    ("a large database there, used there last", state("lib=db:1"), state("lib=db:2", use("here", 5)), state("lib=db:9", THERE, left=BIG), False, Act.HOLD, "", "large-database"),
    ("a large database on a new device", None, state("lib=db:2", HERE), state("lib=db:9", THERE, left=BIG), False, Act.HOLD, "", "large-database"),
    ("large database here already", state("a=1 lib=db:9", left=BIG), state("a=1 lib=db:9", left=BIG), state("a=2 lib=db:9", left=BIG), False, Act.TAKE, "", "one-side"),
    # a folder nobody can read
    ("unreadable here, changed there", state("a=1 d/b=1"), state("a=1", left={"d": "unreadable"}), state("a=2 d/b=1"), False, Act.HOLD, "", "unreadable"),
    ("unreadable here, changed here", state("a=1 d/b=1"), state("a=2", left={"d": "unreadable"}), state("a=1 d/b=1"), False, Act.HOLD, "", "unreadable"),
    ("unreadable and never synced, changed here", state("a=1"), state("a=2", left={"d": "unreadable"}), state("a=1"), False, Act.HOLD, "", "unreadable"),
    ("unreadable here, both changed", state("a=1 d/b=1"), state("a=2", HERE, left={"d": "unreadable"}), state("a=3 d/b=1", THERE), False, Act.HOLD, "", "unreadable"),
]


class TableTests(unittest.TestCase):
    def test_table(self):
        for name, base, local, remote, app_open, act, keep, reason in TABLE:
            with self.subTest(name):
                got = decide(base, local, remote, app_open=app_open)
                self.assertEqual((got.act, got.keep, got.reason), (act, keep, reason))

    def test_the_same_large_database_is_no_obstacle(self):
        got = decide(state("a=1"), state("a=1 lib=db:9"), state("a=2 lib=db:9", THERE, left=BIG), app_open=False)
        self.assertEqual((got.act, got.keep), (Act.TAKE, "local"))

    def test_combined_names_every_file_and_its_side(self):
        got = decide(state("keep=1 gone=1 theirs=1 mine=1"), state("keep=1 gone=1 theirs=1 mine=2 a=1"),
                     state("keep=1 theirs=2 mine=1 b=1"), app_open=False)
        self.assertEqual(dict(got.combined), {"keep": "local", "theirs": "remote", "mine": "local", "a": "local", "b": "remote"})

    def test_combined_takes_the_settings_used_last(self):
        for here, side in ((20, "local"), (5, "remote")):
            got = decide(state("s=set:1"), state("s=set:2 a=1", use("here", here)), state("s=set:3 b=1", THERE), app_open=False)
            self.assertEqual(dict(got.combined), {"s": side, "a": "local", "b": "remote"})


class PropertyTests(unittest.TestCase):
    """Every small pair of changes to three files, one of them maybe a database."""

    def states(self, kinds: dict[str, str]):
        for picks in itertools.product(("", "1", "2", "3"), repeat=len(kinds)):
            yield " ".join(f"{rel}={kind}{pick}" for (rel, kind), pick in zip(kinds.items(), picks) if pick)

    def test_all(self):
        uses = ((None, None), (HERE, None), (None, THERE), (HERE, THERE), (use("here", 5), THERE))
        count = 0
        for kinds in ({"a": "", "b": "", "s": "set:"}, {"a": "", "lib": "db:"}):
            base = state(" ".join(f"{rel}={kind}1" for rel, kind in kinds.items()))
            for (ours, theirs), (here, there) in itertools.product(itertools.product(self.states(kinds), repeat=2), uses):
                local, remote = state(ours, here), state(theirs, there)
                got = decide(base, local, remote, app_open=False)
                count += 1
                mine, other = changes(base, local), changes(base, remote)
                shut = decide(base, local, remote, app_open=True)
                self.assertNotIn(shut.act, (Act.TAKE, Act.COMBINE))
                same = dict(local.files) == dict(remote.files)
                # Whoever's change doesn't become the common state is kept, or both stay where they are.
                if got.act is Act.TAKE:
                    self.assertTrue(other)
                    self.assertEqual(got.keep, "local" if mine else "")
                elif got.act is Act.SEND:
                    self.assertTrue(mine)
                    self.assertEqual(got.keep, "remote" if other and remote.files else "")
                elif got.act is Act.NOTHING:
                    self.assertTrue(same or not local.files or not mine and (not other or not remote.files), (ours, theirs))
                elif got.act is Act.COMBINE:
                    self.assertNotIn("db:", ours + theirs if mine.keys() & {"lib"} or other.keys() & {"lib"} else "")
                    for rel in ("a", "b"):
                        self.assertFalse(rel in mine and rel in other and mine[rel] != other[rel])
                    for rel, side in got.combined.items():
                        self.assertIn(rel, (local if side == "local" else remote).files)
                self.assertFalse(not local.files and got.act not in (Act.NOTHING, Act.HOLD), "an empty folder is no change")
        self.assertGreater(count, 5 * 4096)


class ContentIdTests(unittest.TestCase):
    def test_names_what_is_in_it(self):
        self.assertEqual(state("a=1 b=2").id, state("b=2 a=1", HERE, device="x", parent="y").id)
        self.assertNotEqual(state("a=1").id, state("a=2").id)
        self.assertNotEqual(state("a=1").id, state("b=1").id)
        self.assertEqual(state().id, "")

    def test_a_database_by_content(self):
        one, two = Entry("c", 4096, 0o600, "db"), Entry("c", 8192, 0o600, "db")
        self.assertEqual(content_id({"lib": one}), content_id({"lib": two}))

    def test_links_and_unreadable_names(self):
        self.assertTrue(content_id({"a\udcff": Entry("x")}))


if __name__ == "__main__":
    unittest.main()
