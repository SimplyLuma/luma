# SPDX-License-Identifier: Apache-2.0
"""Random histories of apps whose database begins anew while other files stay.   began_anew_histories.py FROM TO PROCS [SHOW]

Three devices, one change at a time, the library one of db_shapes. A reset (new file or the same inode; empty, with the app's own rows
or with a few new ones; any of the other files unchanged; another device ahead or not) never reaches another device if half of the rows are gone (of an app that writes new files, most): the
account's state comes back, what was there is a version, said once. Any other use arrives and says nothing, unless most of a
library that is written as a new file is gone (a small one that is all there is may come back the first two times a device sees that). Nothing is ever nowhere: of a library
too small to tell, what a reset takes away is a version, too. Decision 45 e: whatever the change, every row the account held is in a folder,
the account's state or a version."""
from __future__ import annotations

import collections
import contextlib
import multiprocessing
import random
import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import db_shapes as shapes  # noqa: E402
import test_appdata_began_anew as rig  # noqa: E402

APPS = ("Notes", "Tasks", "Feeds", "History", "Queue", "Keys", "Cards", "Counter", "Prefs")


def row_set(data: bytes) -> set:
    """Every row of a library, by table (decision 45: a row is the content of a database the code can read)."""
    if not data:
        return set()
    with tempfile.TemporaryDirectory() as place:
        (Path(place) / "one.db").write_bytes(data)
        try:
            with contextlib.closing(sqlite3.connect(Path(place) / "one.db")) as db:
                return {(table, tuple(row)) for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%'").fetchall()
                        for row in db.execute(f'SELECT * FROM "{table}"').fetchall()}
        except sqlite3.Error:
            return set()


def content(files: dict[str, bytes]) -> tuple | None:
    """What the library holds, read with its -wal: its tables' definitions and rows; None if SQLite can't read it."""
    if not files.get(rig.DB):
        return None
    with tempfile.TemporaryDirectory() as place:
        for end in ("", "-wal"):
            if rig.DB + end in files:
                (Path(place) / f"one.db{end}").write_bytes(files[rig.DB + end])
        try:
            with contextlib.closing(sqlite3.connect(Path(place) / "one.db")) as db:
                tables = db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY 1, 2").fetchall()
                return frozenset(tables), frozenset((name, tuple(row)) for _t, name, sql in tables if _t == "table" and "VIRTUAL" not in (sql or "").upper()
                                                   for row in db.execute(f'SELECT * FROM "{name}"').fetchall())
        except sqlite3.Error:
            return None


def synced(here: dict[str, bytes], there: dict[str, bytes], ids: tuple) -> bool:
    """Decision 20, 45 n: the same files, or a library whose bytes differ with the same tables and rows on both and the
    same state id: equal by content is synced (35 is for contents that differ)."""
    if here == there:
        return True
    family = {rig.DB, rig.DB + "-wal", rig.DB + "-shm"}
    return ({k: v for k, v in here.items() if k not in family} == {k: v for k, v in there.items() if k not in family}
            and len(set(ids)) == 1 and None not in ids and (one := content(here)) is not None and one == content(there))


def rows(path: Path) -> int:
    with contextlib.closing(sqlite3.connect(path)) as db:
        return sum(db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())


class World(rig.BeganAnew):
    def runTest(self) -> None:
        pass

    def history(self, seed: int) -> tuple[list[str], list[str], collections.Counter]:
        rng = self.rng = random.Random(seed)
        name, how, wal = rng.choice(APPS), rng.choice(("in place", "in place", "anew", "copy")), rng.random() < .5
        app = shapes.APPS[name](min(shapes.APPS[name].size, rng.choice((60, 200))))
        stayed = rng.sample(tuple(rig.OTHERS), rng.randint(0, 3))
        log, faults, count = [f"{name} {app.size} {how}{' wal' if wal else ''}, {len(stayed)} other files"], [], collections.Counter()
        self.start(app, stayed, uses := rng.randint(2, 5), how, wal)
        devices, told, saves = {"a": self.a, "b": self.b}, {row["id"] for row in self.told()}, {"a": 0, "b": uses}       # what each saw of how the app saves: 2 is enough
        taken: dict[str, dict] = {}             # device -> the account's state that was put over its new start (45 c)
        at = {key: device.target(rig.APP).folder / rig.DB for key, device in devices.items()}

        def notices() -> int:
            """The new ones. A version that is just what is in use isn't listed, and is there again once that changes."""
            new = {row["id"] for row in self.told()} - told
            told.update(new)
            return len(new)
        for step in range(rng.randint(3, 9)):
            d = rng.choice("ab")
            here, others = devices[d], [devices[key] for key in devices if key != d]
            before, kind = self.files(here), rng.choices(("use", "all", "some", "most", "reset"), (5, 1, 1, 1, 4))[0]
            if app.size < 10 and kind in ("some", "most"):
                kind = "use"
            had = rows(at[d])
            if kind == "all" and not had:
                kind = "use"                    # else nothing changes but the bytes
            if kind == "reset":
                ahead = rng.random() < .3
                if ahead:
                    shapes.change(at["b" if d == "a" else "a"], app, rng, lambda db: app.add(db, rng, 2), how)
                    self.used(others[0]); self.sync(others[0]); before = self.files(others[0])
                more, same = rng.choice((0, 0, 1, 3)), rng.random() < .3
                new = at[d].with_name("new")
                shapes.make(new, app, rng, False, wal, more)
                had, has = rows(at[d]), rows(new)
                for end in ("-wal", "-shm"):
                    at[d].with_name(at[d].name + end).unlink(missing_ok=True)
                at[d].write_bytes(new.read_bytes()) if same else new.replace(at[d])
                new.unlink(missing_ok=True)
                log.append(f"{d}: reset, {more} new{', same inode' if same else ''}{', the other one is ahead' if ahead else ''}")
                self.used(here)
            else:
                part = {"some": .3, "most": .7}.get(kind, 0)
                shapes.change(at[d], app, rng, lambda db: app.all_of_them(db, rng) if kind == "all" else app.drop(db, rng, part) if part
                              else (app.edit(db, rng), app.add(db, rng, rng.randint(1, 3))), how)
                log.append(f"{d}: {kind}")
                self.used(here)
            mine, kept = self.files(here), {row["id"] for row in self.b.appdata.versions(self.b.target(rig.APP))}
            over = taken.get(d) == before       # nothing was synced since a new start on this device was taken back (45 k)
            self.sync(here, *others, here, *others)
            self.sync(self.b)
            now, theirs, after = self.files(here), [self.files(one) for one in others], notices()
            gained = len({row["id"] for row in self.b.appdata.versions(self.b.target(rig.APP))} - kept)
            ids = tuple(device.appdata.info(rig.APP).get("base") for device in devices.values())
            if any(not synced(now, one, ids) for one in theirs):
                faults.append(f"{step} apart")
            what = "taken back" if now == before and mine != before else "goes out" if now == mine else "mixed"
            count[f"{f'reset of {name}' if kind == 'reset' else kind}, {how}: {what}, told {after}"] += 1
            # 43 d, 44 a: a small library that is all there is, saved as a new file: the first two times a device sees that, it
            # can't be told from one begun anew, so it is a version, and said.
            early = how != "in place" and not stayed and had < 16 and saves[d] < 2 and (what, after, gained) == ("taken back", 1, 1)
            # 43, known limits: 16 rows fewer in a new file, before a device knows that the app saves like that, are what a library that came with the app has
            # when it is begun anew: a change, with a version, and said.
            early = early or kind == "some" and how != "in place" and saves[d] < 2 and (what, after, gained) == ("goes out", 1, 1)
            if kind != "reset":
                saves[d] += kind != "most"
            elif same and saves[d] < 2:
                saves[d] = 0
            if what == "mixed" or kind not in ("reset", "most") and (what != "goes out" or after) and not early:
                faults.append(f"{step} {kind}: {what}, told {after}")
            again = kind == "reset" and not more and any("reset, 0" in one for one in log[:-1])      # the same empty library is one version
            # 45 c, k: a state is taken back at most once; a second new start over it goes out, the state it replaces an
            # automatic version, with no second notice.
            second = over and what == "goes out" and not after and any(
                row["automatic"] and row["id"] not in kept for row in self.b.appdata.versions(self.b.target(rig.APP)))
            if kind == "reset" and had >= 16 and (2 * has <= had if how == "in place" else 5 * has <= had) and not (same and what == "goes out" and gained) \
                    and (what != "taken back" or after != 1 and not again) and not second:
                faults.append(f"{step} reset: {what}, told {after}")
            # 45 e: whatever the kind of change, the way the app saves and the size: every row the account held is in a folder,
            # in the account's state or in a version.
            gone = row_set(before.get(rig.DB, b"")) - row_set(now.get(rig.DB, b"")) - {row for one in theirs for row in row_set(one.get(rig.DB, b""))}
            for row in self.b.appdata.versions(self.b.target(rig.APP)) if gone else ():
                if (place := Path(self.b.appdata.open_version(self.b.target(rig.APP), row["id"])) / rig.DB).is_file():
                    gone -= row_set(place.read_bytes())
            if gone:
                faults.append(f"{step} {kind}: {len(gone)} of the account's rows are in no folder and in no version")
            if what == "taken back":
                taken[d] = now
            if faults:
                break
        return faults, log, count


def run(seed: int):
    world = World()
    world.setUp()
    try:
        return seed, *world.history(seed)
    except Exception:  # noqa: BLE001
        return seed, [traceback.format_exc()[-900:]], [], collections.Counter()
    finally:
        world.tearDown(); world.doCleanups()


if __name__ == "__main__":
    first, last, procs = (int(one) for one in sys.argv[1:4])
    show, bad, total = int((sys.argv[4:] or [3])[0]), [], collections.Counter()
    with multiprocessing.get_context("spawn").Pool(procs, maxtasksperchild=10) as pool:
        for seed, faults, log, count in pool.imap_unordered(run, range(first, last)):
            total.update(count)
            if faults:
                bad.append(seed)
                if len(bad) <= show:
                    print("seed", seed, faults, *log, sep="\n   ", flush=True)
    print(*(f"{n:5} {what}" for what, n in sorted(total.items())), sep="\n")
    print(f"{last - first} histories, {len(bad)} bad {sorted(bad)[:30]}")
    sys.exit(bool(bad))
