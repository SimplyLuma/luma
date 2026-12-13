# SPDX-License-Identifier: Apache-2.0
"""Random histories of one app on two devices of an account: edits, deletions, and the app's folder going away (a disk, a
reinstall, a copy in its place, emptied and filled again) with the sync cut off anywhere.

    PYTHONPATH=tests python tests/appdata_gone_histories.py FROM TO

Every content is written once and names what it was written over, so at the end: no content that was written over is in use,
and every one that wasn't is in use or kept as a version."""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import time
import traceback
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from harness import tree  # noqa: E402
from luma_connect_sync import appdata, engine as engine_module  # noqa: E402

APP = "org.example.Kiln"
NAMES = ["data/a.txt", "data/b.txt", "data/sub/c.txt", "config/d.txt"]


class Cut(BaseException):
    pass


class Case(test_sync.DataTests):
    def runTest(self) -> None:
        pass


class Side:
    def __init__(self, device) -> None:
        self.device, self.target = device, device.target(APP)
        self.folder = self.target.folder
        self.away: list[Path] = []
        self.unsent: set[str] = set()
        self.strange = False                    # this very folder wasn't synced yet: deletions in it can't be told
        self.touched = False                    # its times are those of a copy made since the last sync
        self.covered: dict[str, str] = {}       # name -> what an older file was moved over since the last sync
        self.cut = False                        # what was sent last may not be noted here


class History:
    def __init__(self, case: Case, seed: int) -> None:
        self.random, self.case = random.Random(seed), case
        self.sides = [Side(case.a), Side(case.b)]
        self.over: dict[str, str] = {}          # content -> what was written over it, or "deleted"
        self.made: set[str] = set()
        self.dropped: set[str] = set()          # only ever in a folder that was thrown away
        self.vague: set[str] = set()            # deleted, then the folder was replaced before that was sent
        self.anew: set[str] = set()
        self.marks: dict[Path, tuple[bool, bool, bool]] = {}
        self.number, self.log = 0, []

    # -- the person
    def files(self, side: Side) -> dict[str, str]:
        return {name: data.decode() for name, data in tree(side.folder).items()} if side.folder.is_dir() else {}

    def write(self, side: Side, name: str, what: str = "edit") -> None:
        path = side.folder / name
        self.number += 1
        text = f"{what} {self.number} of {name} on {side.device.name} " + "x" * self.random.randrange(4)
        if path.is_file():
            self.over[path.read_text()] = text
            self.unseen(side, path.read_text())
            if name in side.covered:
                self.over.setdefault(side.covered.pop(name), text)      # the same as writing over that one
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.made.add(text)
        side.unsent.add(text)

    def delete(self, side: Side) -> None:
        files = self.files(side)
        for name in self.random.sample(sorted(files), min(len(files), self.random.choice([1, 1, 1, 4]))):
            self.over.setdefault(files[name], "deleted")
            self.unseen(side, files[name])
            side.unsent.add(f"deleted {files[name]}")
            if side.strange:
                self.vague.add(files[name])
            (side.folder / name).unlink()

    def unseen(self, side: Side, text: str) -> None:
        """Written over before any sync: nobody else ever saw it."""
        if text in side.unsent:
            side.unsent.discard(text)
            self.dropped.add(text)

    def throw_away(self, side: Side) -> None:
        here = set(self.files(side).values())
        self.dropped |= here & side.unsent
        self.replaced(side)
        if side.folder.is_dir():
            shutil.rmtree(side.folder)

    def replaced(self, side: Side) -> None:
        """Another folder takes the place: what was deleted in this one and not sent isn't known any more."""
        self.vague |= {text[8:] for text in side.unsent if text.startswith("deleted ")}
        side.strange = True

    def step(self) -> None:
        side = self.random.choice(self.sides)
        kinds = ["edit"] * 5 + ["delete"] + ["sync"] * 6 + ["cut"] * 3 + ["away"] * 3 + ["back"] * 4 + ["reset", "copy", "emptied"]
        kind = self.random.choice(kinds)
        self.log.append(f"{kind} {side.device.name}")
        time.sleep(0.002)
        getattr(self, f"do_{kind}")(side)
        self.trace()

    def trace(self) -> None:
        if os.environ.get("TRACE"):
            print(self.log[-1].replace(" ", "-"), *("".join(self.files(side).get(os.environ["TRACE"], "-").split()[:2]) + f"({len(side.away)})"
                                  for side in self.sides), sep=" ", end="; ", flush=True)

    def do_edit(self, side: Side) -> None:
        if side.folder.is_dir() and self.files(side) or not side.away and self.random.random() < 0.5:
            self.write(side, self.random.choice(NAMES))

    def do_delete(self, side: Side) -> None:
        self.delete(side)

    def do_away(self, side: Side) -> None:
        """The disk with the folder goes; under it is nothing, an empty folder or what was there last time."""
        if not side.folder.is_dir() or len(side.away) > 1:
            return
        away = side.folder.parent / f"disk-{self.number}-{self.random.random()}"
        side.folder.rename(away)
        self.marks[away] = (side.strange, side.cut, side.touched)
        self.replaced(side)
        side.strange = True
        if side.away and self.random.random() < 0.6:
            under = side.away.pop(0)
            side.strange, _cut, side.touched = self.marks.get(under, (True, True, True))
            under.rename(side.folder)
        elif self.random.random() < 0.6:
            side.folder.mkdir()
            if self.random.random() < 0.4:
                (side.folder / "data").mkdir()
        side.away.append(away)

    def do_back(self, side: Side) -> None:
        if not side.away:
            return
        away = side.away.pop()
        how = self.random.choice(["same", "same", "copy", "touched", "into"])
        strange, cut, touched = self.marks.get(away, (True, True, side.touched))
        if how == "touched" and cut:
            how = "copy"                            # nothing tells such a file from one the person wrote
        if how == "into" and touched:
            how = "same"
        self.log[-1] += f" {how}"
        under = side.folder.is_dir() and bool(self.files(side))
        if how == "into" and side.folder.is_dir():      # moved back into the folder there now
            for path in sorted(p for p in away.rglob("*") if p.is_file()):
                to = side.folder / path.relative_to(away)
                if to.is_file() and to.read_text() in side.unsent - {path.read_text()}:
                    self.dropped.add(to.read_text())
                elif to.is_file() and path.read_text() in side.unsent - {to.read_text()}:
                    self.over.setdefault(to.read_text(), path.read_text())      # the same as writing it there
                elif to.is_file() and to.read_text() != path.read_text():
                    side.covered.setdefault(str(path.relative_to(away)), to.read_text())
                to.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, to)
            shutil.rmtree(away)
            self.replaced(side)
            return
        if under and self.random.random() < 0.7:
            hidden = side.folder.parent / f"under-{self.number}-{self.random.random()}"
            side.folder.rename(hidden)
            self.marks[hidden] = (side.strange, side.cut, side.touched)
            side.away.insert(0, hidden)
        else:
            self.throw_away(side)
        if how in ("copy", "touched"):
            shutil.copytree(away, side.folder, copy_function=shutil.copy2 if how == "copy" else shutil.copy)
            shutil.rmtree(away)
            self.replaced(side)
        else:
            away.rename(side.folder)
            side.strange = strange
        side.touched = touched or how == "touched"

    def do_reset(self, side: Side) -> None:
        """Uninstalled with its data, and installed again; maybe started once."""
        self.throw_away(side)
        if self.random.random() < 0.6:
            (side.folder / "data").mkdir(parents=True)
            (side.folder / "config").mkdir()
            if self.random.random() < 0.5:
                self.write(side, "config/d.txt", "default")

    def do_copy(self, side: Side) -> None:
        """Replaced by a copy of itself."""
        if side.folder.is_dir():
            copy = side.folder.parent / "copying"
            shutil.copytree(side.folder, copy, copy_function=shutil.copy2 if side.cut else shutil.copy)
            side.touched = side.touched or not side.cut
            shutil.rmtree(side.folder)
            copy.rename(side.folder)
            self.replaced(side)

    def do_emptied(self, side: Side) -> None:
        if side.folder.is_dir():
            away = side.folder.parent / f"moved-{self.number}-{self.random.random()}"
            away.mkdir()
            for path in list(side.folder.iterdir()):
                path.rename(away / path.name)
            side.away.append(away)
            self.replaced(side)
            self.marks[away] = (True, side.cut, side.touched)

    # -- the sync
    def looked_at(self, side: Side) -> None:
        here = set(self.files(side).values())
        if side.strange and here <= side.unsent:
            self.anew |= here                       # nothing in it was ever synced: taken for an app set up anew

    def do_sync(self, side: Side) -> None:
        self.looked_at(side)
        state = side.device.appdata.sync_app(side.target, quiet=True)
        assert state == "synced", state
        side.strange = side.cut = side.touched = False
        side.covered.clear()
        side.unsent -= set(self.files(side).values()) | {text for text in side.unsent if text.startswith("deleted ")}

    def do_cut(self, side: Side) -> None:
        """Stopped before or after any write to the disk, its own state or the Hub."""
        self.looked_at(side)
        left = [self.random.randrange(1, 40)]

        def cutting(real):
            def call(*args, **kw):
                left[0] -= 1
                if left[0] == 0:
                    raise Cut
                out = real(*args, **kw)
                left[0] -= 1
                if left[0] == 0:
                    raise Cut
                return out
            return call
        with mock.patch.object(appdata.os, "rename", cutting(os.rename)), mock.patch.object(appdata.os, "chmod", cutting(os.chmod)), \
                mock.patch.object(appdata.shutil, "rmtree", cutting(shutil.rmtree)), \
                mock.patch.object(appdata.shutil, "copy2", cutting(shutil.copy2)), \
                mock.patch.object(engine_module.LocalState, "put", cutting(engine_module.LocalState.put)), \
                mock.patch.object(engine_module.Engine, "save", cutting(engine_module.Engine.save)):
            try:
                side.device.appdata.sync_app(side.target, quiet=True)
            except Cut:
                self.log[-1] += " here"
                side.cut = True
        old = side.device.appdata
        side.device.appdata = appdata.AppData(side.device.engine, side.device.local, old.device, old.device_name)
        side.device.appdata.versions_root = old.versions_root

    # -- the end
    def finish(self) -> None:
        for side in self.sides:
            for _ in range(3):
                self.do_sync(side)
                while side.away and self.random.random() < 0.8:
                    self.log.append(f"back {side.device.name}")
                    self.do_back(side)
                    self.trace()
                    self.do_sync(side)
                    self.trace()
        for _ in range(2):
            for side in self.sides:
                self.do_sync(side)
        one, two = (self.files(side) for side in self.sides)
        assert one == two, f"not the same: {one} {two}"
        kept = {path.read_text() for side in self.sides for path in side.device.appdata.versions_root.rglob("*") if path.is_file()}
        hidden = {path.read_text() for side in self.sides for away in side.away for path in away.rglob("*") if path.is_file()}
        for name, text in one.items():
            last, over = text, self.over.get(text)
            while over in self.dropped:
                last, over = over, self.over.get(over)
            assert over is None or over == "deleted" and last in self.vague or over in self.anew & kept or over in hidden, f"{name}: {text!r} is back, over {over!r}{' (kept)' if over in kept else ''}"
        for text in self.made - set(self.over) - set(one.values()) - self.dropped:
            assert text in kept or text in hidden, f"lost: {text!r}"


def run(seed: int, steps: int = 30) -> str | None:
    case = Case()
    case.setUp()
    history = None
    try:
        with mock.patch.object(appdata, "dconf_paths", lambda _app: []):
            history = History(case, seed)
            for name in NAMES:
                history.write(history.sides[0], name)
            for side in history.sides:
                history.do_sync(side)
            for _ in range(steps):
                history.step()
            history.finish()
        return None
    except Exception as error:  # noqa: BLE001
        where = "" if isinstance(error, AssertionError) else traceback.format_exc()
        return f"seed {seed}: {error} {where}\n    {json.dumps(history.log if history else [])}"
    finally:
        case.tearDown()


if __name__ == "__main__":
    first, last = int(sys.argv[1]), int(sys.argv[2])
    wrong = [text for seed in range(first, last) if (text := run(seed))]
    print("\n".join(wrong[:15]))
    print(f"HISTORIES {first}-{last}: {last - first - len(wrong)} OK, {len(wrong)} wrong", flush=True)
    sys.exit(bool(wrong))
