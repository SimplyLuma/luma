# SPDX-License-Identifier: Apache-2.0
"""The histories of app_state_histories.py with real folders, real SQLite databases and the real AppData, over HTTP to the fake Hub.

A device is a folder; kill -9 is an exception at the n-th write after which no write reaches the disk any more. Large files are
those over ``LIMIT`` here (AppData's own limit is set to it), so nothing large is ever written."""
from __future__ import annotations

import builtins
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import sqlite3
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from app_state_histories import START, Killed
from app_state_model import DB, SETTINGS, Content, Fault, as_db, is_db, is_large
from fake_hub import FakeHub, serve
from harness import OWNER, enrol_fake, remove_root, temporary_root

APP, LIMIT = "org.example.App", 150_000
MODULES = ("account", "appdata", "apps", "engine", "hub", "keystore", "portal_secrets")


def package(tree: str = ""):
    """luma_connect_sync of this tree, or of another one beside it under a name of its own."""
    name = "luma_connect_sync"
    if tree:
        name = "older_" + hashlib.sha256(tree.encode()).hexdigest()[:8]
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, Path(tree, "luma_connect_sync/__init__.py"),
                                                          submodule_search_locations=[str(Path(tree, "luma_connect_sync"))])
            sys.modules[name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sys.modules[name])
    return type("Package", (), {m: importlib.import_module(f"{name}.{m}") for m in MODULES})


def pad(value: str) -> bytes:
    return (value.encode() + b"\n").ljust(LIMIT * 2, b".") if is_large(value) else value.encode()


class Faults:
    """Ends the process at its n-th write, or fills the disk from there on. Only writes of the thread that syncs count.

    ``power`` and ``dark``: the power goes. What was written since this pass began and not brought to the disk (fsync, syncfs) is
    an empty file then; with ``dark`` the renames nobody waited for never happened, though what was deleted after them is gone."""
    STOPS = ("crash", "power", "dark")

    def __init__(self, pkg, kind: str, at: int, between=None) -> None:
        self.pkg, self.kind, self.left, self.between, self.over = pkg, kind, at, between, False
        self.thread = threading.get_ident()
        self.written: set[tuple[int, int]] = set()
        self.renames: list[tuple[str, str, bytes | None]] = []

    # -- what is on the disk
    def wrote(self, opened) -> None:
        info = os.fstat(opened if isinstance(opened, int) else opened.fileno())
        if stat.S_ISREG(info.st_mode):
            self.written.add((info.st_dev, info.st_ino))

    def synced(self, descriptor) -> None:
        info = os.fstat(descriptor if isinstance(descriptor, int) else descriptor.fileno())
        self.written.discard((info.st_dev, info.st_ino))
        if stat.S_ISDIR(info.st_mode):
            self.renames = [row for row in self.renames if not os.path.isdir(os.path.dirname(row[1])) or
                            os.stat(os.path.dirname(row[1])).st_ino != info.st_ino]

    def all_synced(self) -> None:
        self.written, self.renames = set(), []

    def renamed(self, source, destination) -> tuple[str, str, bytes | None]:
        source, destination = os.path.abspath(os.fspath(source)), os.path.abspath(os.fspath(destination))
        return source, destination, Path(destination).read_bytes() if os.path.isfile(destination) else None

    def cut(self, root: Path) -> None:
        for source, destination, before in reversed(self.renames) if self.kind == "dark" else ():
            if os.path.lexists(destination) and not os.path.lexists(source) and os.path.isdir(os.path.dirname(source)):
                os.rename(destination, source)
                if before is not None:
                    Path(destination).write_bytes(before)
        for above, _folders, files in os.walk(root):
            for name in files:
                info = os.lstat(path := os.path.join(above, name))
                if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) in self.written:
                    os.chmod(path, 0o600)
                    os.truncate(path, 0)

    def tick(self, what: str, needs_room: bool) -> None:
        if self.kind == "" or threading.get_ident() != self.thread or self.kind == "race":
            return
        self.left -= 1
        if self.left < 0:
            self.over = True
        if self.over and self.kind in self.STOPS:
            raise Killed(what)
        if self.over and needs_room:
            raise OSError(28, "No space left on device") if what != "state" else sqlite3.OperationalError("database or disk is full")

    @contextlib.contextmanager
    def on(self):
        patches = []

        def wrap(owner, name, room, when=lambda *_a, **_k: True, label="", both=False):
            real = getattr(owner, name)

            def call(*args, **kw):
                if when(*args, **kw):
                    self.tick(label or name, room)
                out = real(*args, **kw)
                if both:
                    self.tick(label or name, False)
                return out
            patches.append(mock.patch.object(owner, name, call))
        for name in ("rename", "replace", "unlink", "remove", "rmdir", "truncate"):
            wrap(os, name, False)
        for name in ("mkdir", "link", "symlink"):
            wrap(os, name, True)
        wrap(os, "open", True, lambda _p, flags=0, *_a, **_k: bool(flags & (os.O_CREAT | os.O_TRUNC)))
        for owner in (io, builtins):
            wrap(owner, "open", True, lambda _f, mode="r", *_a, **_k: any(c in mode for c in "wax"))
        for name in ("put", "delete", "set_mirror", "set_token"):
            if hasattr(self.pkg.engine.LocalState, name):
                wrap(self.pkg.engine.LocalState, name, name != "delete", label="state")
        if self.kind in ("power", "dark"):
            self.watch_the_disk(patches)
        post, count = self.pkg.hub.Hub.post, [self.left]

        def send(this, path, body, **kw):
            if self.kind == "race" and threading.get_ident() == self.thread and "blob" not in path:
                count[0] -= 1
                if count[0] == -1:
                    self.between()
            self.tick(f"post {path}", False)
            out = post(this, path, body, **kw)
            self.tick(f"after post {path}", False)
            return out
        patches.append(mock.patch.object(self.pkg.hub.Hub, "post", send))
        for patch in patches:
            patch.start()
        try:
            yield
        finally:
            for patch in reversed(patches):
                patch.stop()


    def watch_the_disk(self, patches) -> None:
        mine = lambda: threading.get_ident() == self.thread                 # noqa: E731

        def after(owner, name, note, when=lambda *_a, **_k: True):
            real = getattr(owner, name)

            def call(*args, **kw):
                noted = self.renamed(*args[:2]) if name in ("rename", "replace") and mine() and not kw else None
                out = real(*args, **kw)
                if mine() and when(*args, **kw):
                    note(noted if noted else out if name in ("open", "sync_tree") else args[0])
                return out
            patches.append(mock.patch.object(owner, name, call))
        after(os, "open", self.wrote, lambda _p, flags=0, *_a, **_k: bool(flags & (os.O_WRONLY | os.O_RDWR)))
        for owner in (io, builtins):
            after(owner, "open", self.wrote, lambda _f, mode="r", *_a, **_k: any(c in mode for c in "wax+"))
        for name in ("rename", "replace"):
            after(os, name, lambda row: isinstance(row, tuple) and self.renames.append(row))
        for name in ("fsync", "fdatasync"):
            if hasattr(os, name):
                after(os, name, self.synced)
        if sys.platform == "linux":             # syncfs: everything there is
            prefix = self.pkg.appdata.__name__.rsplit(".", 1)[0]
            for module in [m for n, m in sys.modules.items() if n.startswith(prefix + ".") and hasattr(m, "sync_tree")]:
                after(module, "sync_tree", lambda _out: self.all_synced())


class Files:
    """name: today (per file, the newest wins) or new (whole states)."""

    def __init__(self, name: str) -> None:
        self.name, self.older = name, os.environ.get("LUMA_OLD_SYNC", "")

    # names an app may well use: not UTF-8 (where the file system has such names), what their written form looks like, a line's end
    ODD = {"data/doc1.txt": os.fsdecode(b"data/d\xffc.txt") if sys.platform == "linux" else "data/d\u200bc.txt",
           "data/doc2.txt": "data/a%FF\n.txt", "data/doc3.txt": "data/cafe\u0301 %41.txt"}
    DCONF = "/" + APP.replace(".", "/") + "/"

    def start(self, world) -> None:
        self.w, self.root, self.fake = world, temporary_root(), FakeHub()
        profile = world.h.get("profile", "")
        self.odd = self.ODD if profile == "names" else {}
        self.plain = {odd: rel for rel, odd in self.odd.items()}
        self.dconf: dict[str, str] | None = {} if profile == "settings" or world.h.get("dconf") else None     # device -> value; else settings are a file
        self.saved, self.fresh, self.faults = {}, set(), None
        self.server = serve(self.fake)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.patches = [mock.patch("time.time", self.clock)]
        self.active, self.thread = "", threading.get_ident()
        self.pkg = {d: package(self.older if self.name == "today" or d in world.old else "") for d in world.devices}
        self.pkg["Watch"] = package(self.older if self.name == "today" else "")
        for pkg in {id(p.appdata): p for p in self.pkg.values()}.values():
            self.patches += [mock.patch.object(pkg.appdata, n, v) for n, v in (("MAX_FILE", LIMIT), ("targets", self.installed), ("dconf_paths", self.dconf_paths),
                                                                                  ("dconf_dump", self.dconf_dump), ("dconf_load", self.dconf_load)) if hasattr(pkg.appdata, n)]
        self.real_time = time.time
        for patch in self.patches:
            patch.start()
        self.fault, self.fired = ("", 0), False
        self.keys, self.dev, self.cache, self.tokens = {}, {}, {}, {}
        for d in ("Watch", *world.devices):
            self.keys[d] = enrol_fake(self.url, "acct-proof", d)
            self.restart(d)
        first = self.dev["Watch"]
        first.account.setup(first.account.begin_setup().entropy)
        for d in world.devices:
            new = self.dev[d]
            new.account.request_join()
            first.account.join_requests()
            view = new.account.join_view()
            first.account.approve(first.account.join_requests()[0]["id"], view.code)
            new.account.confirm_join(True)
        if world.h.get("profile") == "hub" and not world.h.get("alone"):
            self.others_write()
        for d in world.devices:
            own = self.folder(d) / "cache"
            own.mkdir(parents=True)
            (own / "thumbs").write_text(f"{d}'s own")

    def close(self) -> None:
        for patch in reversed(getattr(self, "patches", [])):
            patch.stop()
        if hasattr(self, "server"):
            server = self.server                # its loop looks only twice a second whether to end
            threading.Thread(target=lambda: (server.shutdown(), server.server_close()), daemon=True).start()
        if hasattr(self, "root"):
            remove_root(self.root)

    # -- time: every device has a clock of its own; the server's is right
    def clock(self) -> float:
        d = self.active if threading.get_ident() == self.thread else ""
        return (self.w.now + self.w.skew[d]) / 1000 if hasattr(self.w, "skew") else START / 1000

    def dconf_paths(self, _app) -> list[str]:
        return [self.DCONF] if (self.dconf or {}).get(self.active) else []

    def dconf_dump(self, _path) -> str:
        value = (self.dconf or {}).get(self.active)
        return f"[/]\nvalue='{value}'\n" if value else ""

    def dconf_load(self, _path, dump: str) -> None:
        """Two calls of dconf(1): the settings are away between them."""
        tick = self.faults.tick if self.faults else lambda *_a: None
        tick("dconf", False)
        self.dconf.pop(self.active, None)
        tick("dconf", False)
        if found := re.search(r"#\d+", dump):
            self.dconf[self.active] = found[0]
        tick("dconf", False)

    def restart(self, d) -> None:
        """The sync process starts again from what is on the disk."""
        pkg, root = self.pkg[d], self.root / d
        root.mkdir(exist_ok=True)
        ident, token = self.keys[d]
        hub = pkg.hub.Hub(pkg.hub.Registration(ident, token, self.url, d))
        local = pkg.engine.LocalState(root / "state/state.sqlite")
        account = pkg.account.Account(hub, pkg.keystore.FileKeystore(root / "keys"), local)
        engine = pkg.engine.Engine(hub, account, local)
        data = pkg.appdata.AppData(engine, local, ident, d)
        data.versions_root = root / "versions"
        data.still_quiet = lambda _app: d not in getattr(self.w, "open", ())
        data.older_luma = lambda: bool(self.w.old)          # sync.py reads it from the devices' presence records
        if hasattr(data, "use_log"):
            from luma_connect_sync import appuse
            data.use_log = appuse.UseLog(local, ident, lambda: appuse.Moment(f"{d}-{self.w.boot[d]}", self.w.now - self.w.booted[d],
                                                                             self.w.now - self.w.booted[d]))
            hub.on_time = data.use_log.server_time
        self.dev[d] = type("Device", (), dict(hub=hub, local=local, account=account, engine=engine, appdata=data, hub_error=pkg.hub.HubError))

    def update(self, d) -> None:
        self.pkg[d] = package()
        self.restart(d)

    def folder(self, d) -> Path:
        return self.root / d / "home/.var/app" / APP

    def installed(self, _device="") -> dict:
        return {APP: self.target(self.active)} if self.active else {}

    def target(self, d):
        return self.pkg[d].appdata.Target(APP, "flatpak", self.folder(d), APP, owner=OWNER)

    # -- what the app and its person do
    def opened(self, d, is_open) -> None:
        if not is_open:
            self.dev[d].appdata.mark_opened(APP)

    def used(self, d) -> None:
        self.active = d
        self.dev[d].appdata.mark_opened(APP)
        self.note_use(d)

    def note_use(self, d) -> None:
        """A window in front, with input, then no longer."""
        if log := getattr(self.dev[d].appdata, "use_log", None):
            log.seen(APP, front=True, input=True)
            log.seen(APP, front=False, input=False)

    def write(self, d, before: Content, after: Content) -> None:
        folder = self.folder(d)
        stamp = (self.w.now + self.w.skew[d]) * 1_000_000
        for rel in before.keys() | after.keys():
            path = folder / self.odd.get(rel, rel)
            if before.get(rel) == after.get(rel):
                continue
            if rel == SETTINGS and self.dconf is not None:
                folder.mkdir(parents=True, exist_ok=True)
                self.dconf.pop(d, None) if rel not in after else self.dconf.update({d: after[rel]})
                continue
            if rel not in after:
                path.unlink(missing_ok=True)
            elif is_db(rel):
                self.write_db(path, value := json.loads(after[rel][3:]), killed=(value["seq"] + value["starts"] + len(after)) % 2 == 0)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                fresh = path.with_name(path.name + ".new")          # as apps save
                fresh.write_bytes(data := pad(after[rel]))
                self.tokens[hashlib.sha256(data).hexdigest()] = after[rel]
                fresh.replace(path)
            for each in (path, path.with_name(path.name + "-wal")):
                if each.exists():
                    os.utime(each, ns=(stamp, stamp))

    def write_db(self, path: Path, value: dict, killed: bool) -> None:
        """``killed``: the app ended without closing: what it wrote is in the -wal, with half of a change it never finished."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY, name TEXT, played INT);"
                             "CREATE TABLE IF NOT EXISTS app(key TEXT PRIMARY KEY, value INT); CREATE TABLE IF NOT EXISTS covers(picture BLOB);")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("BEGIN")
            db.execute("DELETE FROM games")
            db.executemany("INSERT INTO games VALUES(?,?,?)", [(int(i), g, p) for i, (g, p) in value["rows"].items()])
            db.executemany("INSERT OR REPLACE INTO app VALUES(?,?)", [(k, value[k]) for k in ("seq", "starts", "fat") if k in value])
            if "fat" in value and not db.execute("SELECT 1 FROM covers").fetchone():
                db.execute("INSERT INTO covers VALUES(zeroblob(?))", (LIMIT * 2,))
            db.execute("COMMIT")
            if killed:
                db.execute("PRAGMA cache_size=1")
                db.execute("BEGIN")
                db.execute("DELETE FROM games")
                db.executemany("INSERT INTO covers VALUES(?)", [(bytes([n]) * 3000,) for n in range(4)])
                left = {each: each.read_bytes() for each in (path, *(path.with_name(path.name + end) for end in ("-wal", "-shm")))}
                db.execute("ROLLBACK")
        for each, data in left.items() if killed else ():
            each.write_bytes(data)

    def vacuum(self, d) -> None:
        with contextlib.closing(sqlite3.connect(self.folder(d) / DB, isolation_level=None)) as db:
            db.execute("VACUUM")

    # -- what is there
    def content(self, folder: Path) -> Content | None:
        if not folder.is_dir():
            return None
        out = {}
        for path in sorted((folder / "data").rglob("*")) + sorted((folder / "config").rglob("*")):
            if not path.is_file() or path.name.endswith(("-wal", "-shm", "-journal")):
                continue
            rel = str(path.relative_to(folder))
            rel = self.plain.get(rel, rel)
            out[rel] = self.database(path) if is_db(rel) else path.read_bytes().split(b"\n")[0].decode()
        return out

    def database(self, path: Path) -> str:
        parts = [p for p in (path, *(path.with_name(path.name + s) for s in ("-wal", "-journal"))) if p.exists()]
        mark = tuple((str(p), p.stat().st_ino, p.stat().st_size, p.stat().st_mtime_ns) for p in parts)
        if mark not in self.cache:
            copy = self.root / "look"
            shutil.rmtree(copy, ignore_errors=True)
            copy.mkdir()
            for part in parts:
                shutil.copyfile(part, copy / part.name)
            try:
                with contextlib.closing(sqlite3.connect(copy / path.name)) as db:
                    state = db.execute("PRAGMA integrity_check").fetchone()[0]
                    if state != "ok":
                        raise sqlite3.DatabaseError(state)
                    value = {"starts": 0, "seq": 0, **dict(db.execute("SELECT key, value FROM app"))}
                    value["rows"] = {str(i): [g, p] for i, g, p in db.execute("SELECT * FROM games ORDER BY id")}
            except sqlite3.Error as error:
                raise Fault("torn-db", f"{path.relative_to(self.root)}: {error}") from None
            self.cache[mark] = as_db(value)
        return self.cache[mark]

    def read(self, d):
        content = self.content(self.folder(d))
        if content is not None and (self.dconf or {}).get(d):
            content[SETTINGS] = self.dconf[d]
        return content

    def large(self, d) -> set[str]:
        """The files over the limit that are on this device, in the folder or beside it."""
        folder = self.folder(d)
        return {path.read_bytes().split(b"\n")[0].decode() for path in (*(folder / "data").rglob("*.iso"), *folder.parent.glob(f".{APP}.luma-sync-large/*"))
                if path.is_file() and path.stat().st_size > LIMIT and path.read_bytes()[:1] == b"L"}

    def named(self, d) -> Content:
        """The large files the state in use on this device names without their being in its folder."""
        module, target = self.pkg[d].appdata, self.target(d)
        rows = module.view(module.passed_on(self.dev[d].appdata.base_manifest(target)), self.dev[d].appdata.arch)
        return {self.plain.get(rel, rel): self.tokens.get(entry["h"], "?") for rel, entry in rows.items()
                if entry.get("large") and not (target.folder / rel).is_file()}

    def own(self, d) -> str:
        path = self.folder(d) / "cache/thumbs"
        return "" if d in self.fresh else path.read_text() if path.exists() else "gone"

    def account(self) -> list[Content]:
        """The account's state, read as a device that was just added would."""
        if self.name == "today":
            return []                   # it has no whole states to speak of
        watch, target = self.dev["Watch"], self.target("Watch")
        head = self.zone(watch, target) and watch.engine.get(target.zone, "head")[1]
        content = self.state_in(watch, target, head) if head else None
        self.hidden = bool(head) and content is None        # there is one, with a database that is on no device any more
        return [content] if content is not None else []

    def in_the_old_place(self) -> Content | None:
        """What the old place has, read as a device that was just added would."""
        watch, target = self.dev["Watch"], self.target("Watch")
        old = self.zone(watch, target, target.old_zone) and watch.appdata._old_copy(target)
        return self.assembled(watch, target, old, target.old_zone) if old else None

    def zone(self, dev, target, label: str = "") -> bool:
        if dev.engine.zone(label or target.zone, create=False) is None:
            return False
        dev.engine.fetch(label or target.zone)
        return True

    def state_in(self, dev, target, record: dict) -> Content | None:
        """None: its database is too large to travel and is on no device, so nobody can look at it whole."""
        try:
            return self.assembled(dev, target, record)
        except dev.hub_error as error:
            raise Fault("missing-piece", f"a state in the account can't be read any more: {error.code or error}") from None

    def assembled(self, dev, target, record: dict, label: str = "") -> Content | None:
        if record["snapshot"] not in self.cache:
            manifest, place = dev.appdata.remote_manifest(target, {**record, "owner": target.owner}, label or target.zone), self.root / "whole"
            shutil.rmtree(place, ignore_errors=True)
            place.mkdir()
            zone, large, pieces = dev.engine.zone(label or target.zone, create=False)["zone"], {}, {}
            for rel, entry in sorted(manifest["files"].items()):
                if entry["t"] != "f":
                    continue
                (place / rel).parent.mkdir(parents=True, exist_ok=True)
                if entry.get("large") and is_db(rel.removesuffix("-wal")) and (there := self.on_a_device(entry["h"])):
                    shutil.copyfile(there, place / rel)
                    continue
                if entry.get("large"):
                    large[rel] = self.tokens.get(entry["h"])
                    continue
                dev.appdata._assemble(zone, entry, place / rel, pieces)
            if any(v is None for v in large.values()):
                return None
            content = {**(self.content(place) or {}), **large}
            if self.dconf is not None and (found := re.search(r"#\d+", "".join((manifest.get("dconf") or {}).values()))):
                content[SETTINGS] = found[0]
            self.cache[record["snapshot"]] = content
        return self.cache[record["snapshot"]]

    def on_a_device(self, digest: str) -> Path | None:
        """A database over the limit: wherever it is."""
        for d in self.w.devices:
            folder = self.folder(d)
            for path in (folder.parent / f".{APP}.luma-sync-large" / digest, folder / DB, folder / f"{DB}-wal"):
                if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                    return path
        return None

    def versions(self, d) -> list[tuple[str, Content, bool]]:
        if self.name == "today" or d in self.w.old:
            return []
        watch, target = self.dev["Watch"], self.target("Watch")
        if not self.zone(watch, target):
            return []
        out = []
        for entry in watch.appdata.versions(target):
            content = self.state_in(watch, target, watch.appdata._versions(target)[entry["id"]])
            if content is not None:
                out.append((entry["id"], content, bool(entry["seen"])))
        return out

    def automatic(self) -> set[str]:
        """The versions kept because a state replaced the account's (45 a), not for a person."""
        if self.name == "today" or not self.zone(self.dev["Watch"], self.target("Watch")):
            return set()
        return {state for state, row in self.dev["Watch"].appdata._versions(self.target("Watch")).items() if row.get("auto")}

    def kept(self, d) -> dict[str, tuple[str, int]]:
        if self.name == "today" or d in self.w.old or not self.zone(self.dev["Watch"], self.target("Watch")):
            return {}
        data, target = self.dev["Watch"].appdata, self.target("Watch")
        rows = data._versions(target)
        return {v["id"]: (v["device"], rows[v["id"]]["kept"]) for v in data.versions(target)}

    def status(self, d) -> tuple[str, str]:
        """What Luma Connect shows for the app."""
        if self.name == "today" or d in self.w.old:
            return "", ""
        with self.only_app(d):
            row = self.dev[d].appdata.overview()[0]
        return row["status"], row["reason"]

    def only_app(self, d):
        return mock.patch.object(self.pkg[d].appdata, "targets", lambda _device="": {APP: self.target(d)})

    def other(self, d):
        """The app's OtherState: the other state's id and the content of the folder it gets."""
        self.zone(self.dev[d], self.target(d))
        with self.only_app(d):
            row = self.dev[d].appdata.other_state(self.target(d))
            content = row and self.content(self.dev[d].appdata.open_version(self.target(d), row["id"]))
        return (row["id"], content) if content else None

    def offered(self, d):
        """What the app would be offered, without its asking: an offer once made stays (other_state), and the judge makes none."""
        local, key = self.dev[d].local, f"offered:{APP}"
        was = local.get(key)
        try:
            return self.other(d)
        finally:
            if was is None:
                local.delete(key)

    def merged(self, d, ident) -> None:
        self.dev[d].appdata.merged(self.target(d), ident)

    def size(self):
        """What the account and the devices hold: bytes there, files here."""
        with self.fake.lock:
            return len(self.fake.everything()), sum(1 for d in self.w.devices for _p in (self.root / d).rglob("*"))

    def notice(self, d):
        self.zone(self.dev[d], self.target(d))
        with self.only_app(d):
            return self.dev[d].appdata.overview()[0]["notice"]

    # -- what the person chooses
    def asked(self, d, call) -> str:
        self.zone(self.dev[d], self.target(d))
        (kind, at), self.fault, was, self.active = self.fault, ("", 0), self.active, d
        try:
            return self.guarded(d, Faults(self.pkg[d], kind, at, lambda: self.w.meanwhile()), lambda: call(self.dev[d].appdata, self.target(d)))
        finally:
            self.active = was

    def pick(self, d, ident) -> str:
        result = self.asked(d, lambda data, target: data.use_version(target, ident))
        if result == "ok":
            self.note_use(d)
        return result

    def seen(self, d, ident) -> None:
        self.asked(d, lambda data, target: data.seen(target, ident))

    def drop(self, d, ident) -> None:
        self.asked(d, lambda data, target: data.delete_version(target, ident))

    def unneeded(self) -> int:
        """Pieces in the account no state there names."""
        if self.name == "today":
            return 0
        watch, target = self.dev["Watch"], self.target("Watch")
        if not self.zone(watch, target):
            return 0
        zone, named = watch.engine.zone(target.zone, create=False)["zone"], set()
        for _name, (_v, record, _w) in watch.engine.all(target.zone).items():
            if not isinstance(record, dict) or not record.get("manifest"):
                continue
            named |= {p[0] for p in record["manifest"]}
            manifest = watch.appdata.remote_manifest(target, {**record, "owner": target.owner})
            for rows in (manifest["files"], *(manifest.get("arch_files") or {}).values()):
                named |= {p[0] for entry in rows.values() for p in (*(entry.get("p") or ()), *(entry.get("pad") or ()))}
        with self.fake.lock:
            return len(set(next(a["zones"][zone]["blobs"] for a in self.fake.accounts.values() if zone in a["zones"])) - named)

    # -- accidents
    def bad(self, d, how) -> None:
        folder, aside = self.folder(d), self.root / d / "aside"
        if how == "unreadable":
            next((p for p in (folder / "data", folder / "config") if p.is_dir()), folder).chmod(0)
            return
        folder.rename(aside)
        if how == "empty":
            folder.mkdir()

    def good(self, d, how) -> None:
        folder, aside = self.folder(d), self.root / d / "aside"
        if how == "unreadable":
            folder.chmod(0o700)
            for part in folder.iterdir():
                part.chmod(0o700)
            return
        shutil.rmtree(folder, ignore_errors=True)
        aside.rename(folder)

    def reinstall(self, d, how: str, keep: Content) -> None:
        """The app is removed with its files and installed again: no folder yet, or a new one with ``keep``; ``reset``: the same folder, emptied."""
        folder = self.folder(d)
        if how == "reset":
            for part in ("data", "config"):
                shutil.rmtree(folder / part, ignore_errors=True)
            return
        self.fresh.add(d)
        aside = folder.with_name("removed")             # so that the new folder can't get the old one's inode
        folder.rename(aside)
        if how != "none":
            folder.mkdir()
            self.write(d, {}, keep)
        shutil.rmtree(aside)

    # -- the Hub
    def others_write(self) -> None:
        """The account's other zones (settings, the devices' own records) change with nearly every pass, so a Hub that is put
        back shows it there, too."""
        with self.fake.lock:
            for account in self.fake.accounts.values():
                zone = account["zones"].setdefault("e" * 32, {"owner": None, "generation": 1, "seq": 0, "records": {}, "blobs": {}, "keys": {}})
                zone["seq"] = self.fake.bump(account)

    def hub(self, what: str, value: int = 0) -> None:
        with self.fake.lock:
            accounts = self.fake.accounts
            if what == "save":
                self.saved = copy.deepcopy(accounts)
            elif what == "clock":
                self.fake.ahead = value
            elif what == "restore":             # everything it had, and nothing since
                accounts.clear()
                accounts.update(copy.deepcopy(self.saved))
            elif what == "older":               # one that serves old records as if they were new
                for name, account in self.saved.items():
                    for ident, zone in account["zones"].items():
                        now = accounts[name]["zones"].get(ident)
                        for record, row in zone["records"].items() if now else ():
                            if (is_now := now["records"].get(record)) and is_now["version"] > row["version"]:
                                now["records"][record] = {**row, "seq": self.fake.bump(accounts[name])}
                                now["seq"] = accounts[name]["seq"]
                            for blob, body in zone["blobs"].items():
                                now["blobs"].setdefault(blob, body)
        if what in ("restore", "older"):        # the judge looks with the eyes of a device that was never there before
            db = self.dev["Watch"].local.db
            for table in [t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'") if t in ("mirror", "floors", "seqs", "marks", "tokens")]:
                db.execute(f"DELETE FROM {table}")
            db.commit()
            self.restart("Watch")

    def backup(self, d) -> None:
        there = self.root / f"backup-{d}"
        shutil.rmtree(there, ignore_errors=True)
        shutil.copytree(self.root / d, there, symlinks=True)

    def restore(self, d, what) -> None:
        if what == "all":
            self.dev[d].local.db.close()
            shutil.rmtree(self.root / d)
            shutil.copytree(self.root / f"backup-{d}", self.root / d, symlinks=True)
            self.restart(d)

    # -- Sync
    def sync(self, d, fault, at, other) -> str:
        was, self.active = self.active, d
        faults = Faults(self.pkg[d], fault, at, lambda: self.w.between(other))
        try:
            result = self.one(d, faults)
            if self.w.h.get("profile") == "hub" and result == "ok" and d not in self.w.offline and not self.w.h.get("alone"):
                self.others_write()
            if self.read(d) is not None:
                self.fresh.discard(d) if self.folder(d).joinpath("cache/thumbs").exists() else None
            return result
        finally:
            self.active = was

    def one(self, d, faults) -> str:
        """A pass as the service makes it: the zones are listed first. What it does once a day comes with every sync: versions
        past their time go, then the pieces nobody names."""
        data, target = self.dev[d].appdata, self.target(d)

        def both() -> None:
            if d not in self.w.offline and self.name != "today" and d not in self.w.old:
                self.dev[d].engine.refresh_zones()
            data.sync_app(target, quiet=d not in self.w.open)
            if self.name != "today" and d not in self.w.old and d not in self.w.offline and d not in self.w.bad:
                with self.only_app(d):
                    data.prune_versions()
        return self.guarded(d, faults, both)

    def guarded(self, d, faults, call) -> str:
        pkg, dev = self.pkg[d], self.dev[d]
        self.fired, self.faults = False, faults
        offline = d in self.w.offline

        def off(*_a, **_k):
            raise pkg.hub.Offline("offline")
        try:
            with faults.on(), (mock.patch.object(dev.hub, "post", off) if offline else contextlib.nullcontext()), \
                    (mock.patch.object(dev.hub, "get", off) if offline else contextlib.nullcontext()):
                try:
                    call()
                finally:
                    self.fired = faults.over
                if faults.over and faults.kind in faults.STOPS:
                    raise Killed                # it was caught on the way: the process is gone all the same
            return "ok"
        except Killed:
            self.w.dirty.add(d)
            dev.local.db.close()
            if faults.kind in ("power", "dark"):
                faults.cut(self.root / d)
            self.restart(d)
            return "killed"
        except (pkg.hub.Offline, pkg.appdata.SnapshotAborted):
            return "not now"
        except pkg.account.SyncStateError as error:
            if error.code in ("app_running", "no_version", "large_database"):
                return "refused"
            if error.code == "failed" or faults.kind == "full" and error.code == "no_room":
                return "failed"                 # said, and nothing done
            raise Fault("error", f"{d}: {error.code}: {error}") from error
        except (OSError, sqlite3.OperationalError, pkg.hub.HubError) as error:
            if getattr(error, "code", "") == "signature_required" and self.w.skew[d]:
                if self.name != "today" and d not in self.w.old:        # decision 19: the Hub's answer tells the time
                    raise Fault("clock", f"{d}, its clock {self.w.skew[d] // 3_600_000} h off, is refused for it") from error
                self.w.strict = False
                self.w.count["refused for its clock"] += 1
                return "not now"
            if faults.kind == "full" or d in self.w.bad:
                return "failed"
            raise Fault("error", f"{d}: {type(error).__name__}: {error}") from error
