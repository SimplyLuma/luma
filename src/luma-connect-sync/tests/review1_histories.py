# SPDX-License-Identifier: Apache-2.0
"""Random histories of app data sync with a model of their own: python review1_histories.py FIRST LAST [profile]

A state is what a person sees: documents, and a library whose rows name the saves beside it. Every value is written once in
a history, so a folder tells where each part is from. After every sync: rows and saves belong together (no mix). At the end
(everything connected, closed, synced until quiet): every state that was on a screen, or one made from it, is in a folder,
the account or a version; all folders are equal; every device says synced."""
import contextlib
import json
import os
import random
import shutil
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_sync  # noqa: E402
from harness import AppData, LocalState, Uses, make_device  # noqa: E402
from luma_connect_sync import appdata, engine as engine_module  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402

APP = "org.example.Review"
PROFILES = {
    "stops": dict(doc=6, play=6, sync=10, kill=7, race=4, net=1, set=2, rm=2),
    "disk": dict(doc=6, play=6, sync=10, reinstall=2, backup=3, restore=3, image=2, kill=2, net=2, set=1, rm=2, start=2),
    "time": dict(doc=5, play=6, sync=10, days=4, seen=4, pick=4, net=2, tidy=4, kill=2, race=2, set=1, start=2),
    "clock": dict(doc=6, play=6, sync=9, net=4, noclock=4, image=2, start=4, pick=1, rm=2, kill=1),
    "openrace": dict(doc=6, play=6, sync=8, openrace=6, kill=3, race=3, net=2, pick=2, start=2),
    "full": dict(doc=6, play=6, sync=8, full=7, kill=3, net=1, pick=2, set=1, rm=1),
}


class Killed(BaseException):
    pass


class World:
    """One computer's calls, counted; at one of them something happens."""
    at = left = 0
    what = thread = None
    dead = False
    busy = False
    patched = False


W = World()


def tick(name: str, room: bool) -> None:
    if W.busy or threading.current_thread() is not W.thread:
        return
    if W.dead:
        raise Killed(name)
    if W.what is None:
        return
    W.left -= 1
    if W.left > 0:
        return
    kind = W.what
    if kind == "kill":
        W.dead = True
        raise Killed(name)
    if kind == "full":
        if room:
            raise OSError(28, "No space left on device")
        return
    W.what, W.busy = None, True
    try:
        W.between()
    finally:
        W.busy = False


def patch_calls() -> None:
    def wrap(owner, name, room=False):
        real = getattr(owner, name)

        def call(*args, **kwargs):
            tick(name, room)
            return real(*args, **kwargs)
        setattr(owner, name, call)
    for name in ("rename", "link", "unlink", "rmdir", "symlink"):
        wrap(os, name, name in ("link", "symlink"))
    wrap(os, "mkdir", True)
    wrap(shutil, "copyfileobj", True)
    wrap(appdata, "remove_tree")
    wrap(Path, "write_text", True), wrap(Path, "write_bytes", True), wrap(Path, "replace"), wrap(Path, "rename")
    wrap(engine_module.LocalState, "put"), wrap(engine_module.Engine, "save"), wrap(engine_module.Engine, "upload")
    wrap(engine_module.Engine, "fetch"), wrap(engine_module.Engine, "delete_blobs")


class Fault(AssertionError):
    pass


class History:
    def __init__(self, seed: int, profile: str) -> None:
        self.r = random.Random(f"{profile}:{seed}")
        History.now = self
        self.base = test_sync.Base("setUp")
        self.base.setUp()
        self.n, self.day, self.log = 0, 0, []
        self.parents: dict[str, set[str]] = {}          # state -> what it was made from
        self.screen: dict[str, int] = {}                # states a person had -> the last day one was in use
        self.names = ["A", "B", "C"][:self.r.choice((2, 2, 3))]
        self.d = {}
        for name in self.names:
            self.d[name] = self.base.device(name)
            if name == "A":
                self.d[name].account.setup(self.d[name].account.begin_setup().entropy)
            else:
                self.base.joined(self.d["A"], self.d[name])
        self.net = dict.fromkeys(self.names, True)
        self.saved, self.images, self.thrown = {}, {}, set()
        self.shared, self.old = set(), set()       # values that were in the account
        self.profile = PROFILES[profile]
        for name in self.names:
            self.fresh(name)

    def fresh(self, name: str) -> None:
        """The service starts (again)."""
        device = self.d[name]
        log = device.appdata.use_log if isinstance(device.appdata.use_log, Uses) else Uses(device.hub.device)
        local = LocalState(device.local.path)
        with contextlib.suppress(Exception):
            device.local.db.close()
        device.local = device.engine.local = device.account.local = local
        data = AppData(device.engine, local, device.hub.device, name)
        data.versions_root = device.root / "versions"
        data.use_log, device.appdata = log, data
        log.now = lambda: int((time.time() + self.day * 86400) * 1000)
        data.now = lambda: int(time.time() + self.day * 86400)

    def folder(self, name) -> Path:
        return self.d[name].target(APP).folder

    # -- what is seen
    def read(self, folder: Path) -> str:
        out = {}
        for path in sorted(folder.rglob("*")) if folder.is_dir() else ():
            rel = path.relative_to(folder).as_posix()
            if path.is_file() and not rel.endswith(("-wal", "-shm", "-journal")):
                if rel == "data/lib.db":
                    copy = self.base.root / f"copy-{self.n}-{self.r.random()}"
                    shutil.copyfile(path, copy)
                    if Path(f"{path}-wal").exists():
                        shutil.copyfile(f"{path}-wal", f"{copy}-wal")
                    db = sqlite3.connect(copy)
                    out[rel] = dict(db.execute("SELECT id,save FROM games").fetchall())
                    db.close()
                    for end in ("", "-wal", "-shm"):
                        Path(f"{copy}{end}").unlink(missing_ok=True)
                else:
                    out[rel] = path.read_text()
        return json.dumps(out, sort_keys=True)

    def whole(self, state: str, where: str) -> None:
        files = json.loads(state)
        rows = files.get("data/lib.db", {})
        saves = {rel[11:]: value for rel, value in files.items() if rel.startswith("data/saves/")}
        if rows != saves:
            raise Fault(f"mix: {where}: library {rows} beside {saves}")

    # -- what a person does
    def edit(self, name: str, change, used: bool = True) -> None:
        folder, before = self.folder(name), self.read(self.folder(name))
        change(folder)
        after = self.read(folder)
        if after != before:
            self.parents.setdefault(after, set()).add(before)
            if used:
                self.screen[after] = self.day
        if used:
            log = self.d[name].appdata.use_log
            log.seen(APP)
            if self.unclocked.get(name):
                log.at = None

    unclocked: dict = {}

    def put(self, folder: Path, rel: str, text: str) -> None:
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_name("." + path.name + ".new")
        new.write_text(text)
        new.replace(path)

    def value(self) -> str:
        self.n += 1
        return f"v{self.n}"

    def play(self, folder: Path, game: str | None = None) -> None:
        (folder / "data").mkdir(parents=True, exist_ok=True)
        game, value = game or str(self.r.randint(1, 4)), self.value()
        db = sqlite3.connect(folder / "data/lib.db")
        if self.r.random() < .5:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS games(id TEXT PRIMARY KEY, save TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS log(n INTEGER PRIMARY KEY, what TEXT)")
        db.execute("INSERT OR REPLACE INTO games VALUES(?,?)", (game, value))
        db.commit()
        if self.r.random() < .3:            # killed: the log stays beside it
            beside = {end: (folder / f"data/lib.db{end}").read_bytes() for end in ("", "-wal") if (folder / f"data/lib.db{end}").exists()}
            db.close()
            for end, data in beside.items():
                (folder / f"data/lib.db{end}").write_bytes(data)
        else:
            db.close()
        self.put(folder, f"data/saves/{game}", value)

    def started(self, folder: Path) -> None:
        """The app runs by itself and writes in its library, nothing a person sees."""
        if (folder / "data/lib.db").exists():
            db = sqlite3.connect(folder / "data/lib.db")
            db.execute("INSERT INTO log(what) VALUES(?)", (self.value(),))
            db.commit()
            db.close()

    # -- a pass
    def sync(self, name: str, what: str | None = None, between=None) -> None:
        if not self.net[name]:
            return
        device, before, self.old = self.d[name], self.read(self.folder(name)), set(self.shared)
        COMBINED.discard(name)
        W.what, W.left, W.dead, W.thread, W.between = what, self.r.randint(1, 60), False, threading.current_thread(), between
        try:
            device.appdata.sync_app(device.target(APP), quiet=True)
            self.log.append(f"   {name}: {device.appdata.info(APP).get('state')} {device.appdata.info(APP).get('reason')}")
        except Killed as error:
            self.log.append(f"   {name} killed at {error}")
        except (appdata.SnapshotAborted, HubError, OSError, sqlite3.Error) as error:
            self.log.append(f"   {name}: {type(error).__name__} {error}")
        finally:
            W.what, W.dead = None, False
        device.appdata.still_quiet = lambda _app: True
        if any("killed" in line for line in self.log[-1:]):
            self.fresh(name)
            if not self.folder(name).exists():
                return                      # between its two renames: the next start puts it back
        self.came(name, before)

    def came(self, name: str, before: str) -> None:
        now = self.read(self.folder(name))
        for lines in (json.loads(now).values() if self.log[-1].endswith("synced ") else ()):
            self.shared.update(lines.values() if isinstance(lines, dict) else [lines])
        if now != before:
            self.whole(now, name)
            self.old = set(self.shared)
            if now not in self.parents and now not in self.screen:
                # made by nobody: only an allowed combination, the library as both had it
                self.parents[now] = {before, *self.sources(json.loads(before), json.loads(now))}
        for state in {now, before}:
            if state in self.screen:
                self.screen[state] = self.day

    def took(self, name: str, before: str) -> None:
        """Right after a folder was replaced within a pass."""
        now = self.read(self.folder(name))
        self.whole(now, name)
        if name in COMBINED:
            COMBINED.discard(name)
            mine, files = json.loads(before), json.loads(now)
            for rel, value in mine.items():
                if files.get(rel) != value and "keyfile" not in rel and value not in self.old:
                    raise Fault(f"a combination on {name} dropped {rel}={value}, which no other device had")
            if mine.get("data/lib.db") != files.get("data/lib.db"):
                raise Fault("a library was combined")
            if now != before:
                self.parents.setdefault(now, set()).update({before, *self.sources(mine, files)})

    def sources(self, mine: dict, files: dict) -> list[str]:
        """The states whose parts are all in the combination, or under this device's own change."""
        return [s for s in {*self.parents, *self.screen} if all(files.get(rel) in (value, mine.get(rel)) for rel, value in json.loads(s).items())]

    def step(self) -> None:
        r, name = self.r, self.r.choice(self.names)
        op = r.choices(list(self.profile), list(self.profile.values()))[0]
        device, folder, target = self.d[name], self.folder(name), self.d[name].target(APP)
        self.log.append(f"day {self.day} {name} {op}")
        if op == "doc":
            rel = f"data/doc{r.randint(1, 4)}"
            self.edit(name, lambda f: self.put(f, rel, self.value()))
        elif op == "rm":
            docs = sorted(folder.glob("data/doc*"))
            if docs:
                self.edit(name, lambda f: r.choice(docs).unlink())
        elif op == "play":
            self.edit(name, self.play)
        elif op == "start":
            self.edit(name, self.started, used=False)
        elif op == "set":
            self.edit(name, lambda f: self.put(f, "config/glib-2.0/settings/keyfile", f"[a]\nk={self.value()}\n"))
        elif op == "sync":
            self.sync(name)
        elif op in ("kill", "full"):
            self.sync(name, op)
        elif op == "race":
            other = r.choice([n for n in self.names if n != name])

            def between():
                keep, self.r = self.r, random.Random(self.n)
                state = (W.what, W.left)
                self.sync(other)
                W.what, W.left = state
                self.r = keep
            self.sync(name, "race", between)
        elif op == "openrace":
            self.sync(name, "open", lambda: setattr(device.appdata, "still_quiet", lambda _app: False))
            self.edit(name, self.play) if folder.exists() else None
        elif op == "net":
            self.net[name] = not self.net[name]
        elif op == "noclock":
            self.unclocked = {**self.unclocked, name: not self.unclocked.get(name)}
        elif op == "days":
            self.day += r.choice((1, 20, 70, 100))
        elif op == "reinstall" and folder.is_dir():
            old, before = folder.with_name(f"gone-{self.n}"), self.read(folder)
            if before not in [self.read(self.folder(n)) for n in self.names if n != name]:
                self.thrown.add(before)         # with the app's data, by the person; nobody else had it
            folder.rename(old)
            self.gone = getattr(self, "gone", []) + [old]
            self.edit(name, self.play)
        elif op == "backup" and folder.is_dir():
            place = self.base.root / f"backup-{name}"
            shutil.rmtree(place, ignore_errors=True)
            shutil.copytree(folder, place)
            self.saved[name] = place
        elif op == "restore" and name in self.saved:
            before = self.read(folder)
            if folder.exists():
                folder.rename(folder.with_name(f"replaced-{self.n}-{r.random()}"))
            shutil.copytree(self.saved[name], folder)
            after = self.read(folder)
            self.screen[after] = self.day
            # the person put it there over the other one: that isn't a loss
            self.parents.setdefault(after, set()).add(before)
            self.edit(name, lambda f: None)
        elif op == "image":
            place = self.base.root / f"image-{name}"
            if name not in self.images:
                device.local.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                shutil.copytree(device.root, place)
                self.images[name] = (place, device.appdata.use_log.uses, device.appdata.use_log.at)
            elif r.random() < .5:
                before = self.read(folder)
                device.local.db.close()
                for child in ("home", "state", "versions"):
                    shutil.rmtree(device.root / child, ignore_errors=True)
                    if (place / child).exists():
                        shutil.copytree(place / child, device.root / child, symlinks=True)
                _place, device.appdata.use_log.uses, device.appdata.use_log.at = self.images[name]
                self.fresh(name)
                self.parents.setdefault(self.read(folder), set()).add(before)      # the disk is another one now
        elif op in ("seen", "pick", "tidy") and self.net[name]:
            with contextlib.suppress(appdata.SyncStateError, HubError, appdata.SnapshotAborted):
                rows = device.appdata.versions(target)
                if op == "tidy":
                    with mock.patch.object(appdata, "targets", lambda _d="": {APP: target}):
                        device.appdata.prune_versions()
                elif rows and op == "seen":
                    device.appdata.seen(target, r.choice(rows)["id"])
                elif rows:
                    before = self.read(folder)
                    device.appdata.use_version(target, r.choice(rows)["id"])
                    self.came(name, before)

    def end(self) -> None:
        self.net = dict.fromkeys(self.names, True)
        self.log.append("end")
        for _ in range(4):
            for name in self.names:
                self.sync(name)
        now = {name: self.read(self.folder(name)) for name in self.names}
        if len(set(now.values())) > 1:
            raise Fault(f"apart: {now}")
        if bad := {n: (i.get("state"), i.get("reason")) for n in self.names if (i := self.d[n].appdata.info(APP)).get("state") != "synced"}:
            raise Fault(f"status: {bad}")
        data, target = self.d["A"].appdata, self.d["A"].target(APP)
        present = {*now.values(), *self.thrown}
        for row in data.versions(target):
            state = self.read(data.open_version(target, row["id"]))
            self.whole(state, f"version of {row['device']}")
            present.add(state)
        reach, todo = set(), list(present)
        while todo:
            state = todo.pop()
            if state not in reach:
                reach.add(state)
                todo.extend(self.parents.get(state, ()))
        for state, day in self.screen.items():
            if state not in reach and state not in self.forgiven and self.day - day < 90:
                raise Fault(f"lost (last in use on day {day} of {self.day}): {state}\n  present: {present}")

    forgiven: frozenset = frozenset()

    def run(self) -> None:
        try:
            for _ in range(self.r.randint(12, 32)):
                self.step()
                if os.environ.get("LOG"):
                    self.log.append("      " + " | ".join(f"{n} {self.read(self.folder(n))}" for n in self.names))
            self.end()
        finally:
            for device in self.d.values():
                device.local.db.close()
            self.base.tearDown()


COMBINED: set[str] = set()          # whose last pass combined


def note_combined() -> None:
    real = AppData._combined
    AppData._combined = lambda self, *args: (COMBINED.add(self.device_name), real(self, *args))[1]
    take = AppData._take

    def took(self, *args, **kwargs):
        history, before = History.now, None
        before = history.read(history.folder(self.device_name))
        try:
            return take(self, *args, **kwargs)
        finally:
            if history.folder(self.device_name).exists():
                history.took(self.device_name, before)
    AppData._take = took


def kept_again(fixed: bool) -> None:
    """Finding 3, mended here so that it doesn't hide others."""
    real = AppData._keep_state

    def keep(self, target, manifest, *, winner, notice=True, label=None, picked=False):
        state = manifest.get("state")
        was = self.engine.get(target.zone, f"version:{state}")[1]
        real(self, target, manifest, winner=winner, notice=notice, label=label, picked=picked)
        row = self.engine.get(target.zone, f"version:{state}")[1]
        if was and row:
            self.engine.save(target.zone, f"version:{state}", {**row, "kept": self.now(), "seen": None if notice else self.now()})
    if fixed:
        AppData._keep_state = keep


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    first, last = int(sys.argv[1]), int(sys.argv[2])
    appdata.dconf_paths = lambda _app: []
    kept_again(os.environ.get("MEND", "1") == "1")
    note_combined()
    patch_calls()
    done = bad = 0
    for profile in sys.argv[3:] or PROFILES:
        for seed in range(first, last):
            history = History(seed, profile)
            done += 1
            try:
                history.run()
            except Exception as error:  # noqa: BLE001
                bad += 1
                print(f"{profile} {seed}: {type(error).__name__} {str(error)[:700]}", flush=True)
                if not isinstance(error, Fault):
                    print("".join(traceback.format_exc()[-900:]))
                if os.environ.get("LOG"):
                    print("\n".join(history.log))
    print(f"{done} histories, {bad} faults", flush=True)
