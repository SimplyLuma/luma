# SPDX-License-Identifier: Apache-2.0
"""Devices that run the released code (0.2.1-1.luma.43 = 78121bf81), 9723d6d8 and this tree against one fake Hub, with real folders.

LUMA_43 and LUMA_97: src/luma-connect-sync of those commits (git archive). LUMA_SAFE: of the safety release, when it is given."""
from __future__ import annotations
import contextlib, hashlib, json, os, sqlite3, threading
from pathlib import Path
from unittest import mock
from app_state_files import package
from fake_hub import FakeHub, serve
from harness import OWNER, enrol_fake, remove_root, temporary_root
APP, LIMIT, DAY = "org.example.App", 150_000, 86400
TREES = {"43": os.environ.get("LUMA_43", ""), "97": os.environ.get("LUMA_97", ""), "new": "",
         **({"safe": os.environ["LUMA_SAFE"]} if os.environ.get("LUMA_SAFE") else {})}         # 9723d6d8 with the fixes people update from


class World:
    def __init__(self, **versions: str) -> None:
        self.t = 1_790_000_000.0
        self.root, self.fake = temporary_root(), FakeHub()
        self.server = serve(self.fake)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.version, self.open, self.seen_at, self.keys, self.dev, self.patches, self.gone = dict(versions), set(), {}, {}, {}, [], set()
        self.globs = {}
        self.home = os.environ.get("HOME")
        for tree in TREES.values():
            pkg = package(tree)
            for name, value in (("MAX_FILE", LIMIT), ("dconf_paths", lambda _app: [])):
                self.patches.append(mock.patch.object(pkg.appdata, name, value))
        self.patches.append(mock.patch("time.time", lambda: self.t))
        for patch in self.patches:
            patch.start()
        for d in ("Watch", *versions):
            self.keys[d] = enrol_fake(self.url, "acct-r3", d)
            self.version.setdefault(d, "new")
            self.start(d)
        first = self.dev["Watch"]
        first.account.setup(first.account.begin_setup().entropy)
        for d in versions:
            new = self.dev[d]
            new.account.request_join(); first.account.join_requests()
            view = new.account.join_view()
            first.account.approve(first.account.join_requests()[0]["id"], view.code)
            new.account.confirm_join(True)

    def close(self) -> None:
        for patch in reversed(self.patches):
            patch.stop()
        os.environ["HOME"] = self.home or ""
        threading.Thread(target=lambda: (self.server.shutdown(), self.server.server_close()), daemon=True).start()
        remove_root(self.root)

    def start(self, d, version: str = "") -> None:
        """The sync process starts (again), maybe as another version, on what is on the disk."""
        self.version[d] = version or self.version[d]
        pkg, root = package(TREES[self.version[d]]), self.root / d
        root.mkdir(exist_ok=True)
        os.environ["HOME"] = str(root / "home")
        ident, token = self.keys[d]
        hub = pkg.hub.Hub(pkg.hub.Registration(ident, token, self.url, d))
        local = pkg.engine.LocalState(root / "state/state.sqlite")
        account = pkg.account.Account(hub, pkg.keystore.FileKeystore(root / "keys"), local)
        engine = pkg.engine.Engine(hub, account, local)
        data = pkg.appdata.AppData(engine, local, ident, d)
        data.versions_root, data.still_quiet = root / "versions", lambda _app: d not in self.open
        data.older_luma = lambda: any(v != "new" and self.t - self.seen_at.get(o, self.t) < 90 * DAY and o not in self.gone for o, v in self.version.items())
        data.device_globs = lambda _app: self.globs.get(d, [])
        if self.version[d] == "new":
            from luma_connect_sync import appuse
            data.use_log = appuse.UseLog(local, ident, lambda: appuse.Moment(f"{d}-1", int(self.t * 1000) - 1_780_000_000_000, int(self.t * 1000) - 1_780_000_000_000))
            hub.on_time = data.use_log.server_time
            if d in self.seen_at:
                engine.refresh_zones()          # the service asks the Hub when it starts
        self.dev[d] = type("Dev", (), dict(hub=hub, local=local, account=account, engine=engine, data=data, pkg=pkg))

    def folder(self, d) -> Path:
        return self.root / d / "home/.var/app" / APP

    def target(self, d):
        return self.dev[d].pkg.appdata.Target(APP, "flatpak", self.folder(d), APP, owner=OWNER)

    def use(self, d, files: dict, *, seconds: int = 600) -> None:
        """The person uses the app: these files change (None: deleted; a dict: the rows of a database)."""
        self.t += seconds
        dev = self.dev[d]
        dev.data.mark_opened(APP)
        if self.version[d] == "new":
            dev.data.use_log.seen(APP, front=True, input=True)
            dev.data.use_log.seen(APP, front=False, input=False)
        self.put(d, files)

    def put(self, d, files: dict) -> None:
        for rel, value in files.items():
            path = self.folder(d) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if value is None:
                path.unlink(missing_ok=True)
            elif isinstance(value, (set, list, tuple)):
                with contextlib.closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE IF NOT EXISTS rows(id INTEGER PRIMARY KEY, name TEXT)")
                    db.execute("DELETE FROM rows")
                    db.executemany("INSERT INTO rows(name) VALUES(?)", [(x,) for x in sorted(value)])
                    db.commit()
            else:
                fresh = path.with_name(path.name + ".new")
                fresh.write_bytes(value if isinstance(value, bytes) else value.encode())
                fresh.replace(path)
            if path.exists():
                os.utime(path, ns=(int(self.t * 1e9), int(self.t * 1e9)))

    def sync(self, d, seconds: int = 60, quiet: bool | None = None) -> str:
        self.t += seconds
        self.seen_at[d] = self.t
        os.environ["HOME"] = str(self.root / d / "home")
        dev = self.dev[d]
        dev.engine.refresh_zones()
        return dev.data.sync_app(self.target(d), quiet=d not in self.open if quiet is None else quiet)

    def round(self, *devices, times: int = 3) -> None:
        for _ in range(times):
            for d in devices or [d for d in self.version if d != "Watch"]:
                self.sync(d)

    def read(self, folder: Path) -> dict:
        out = {}
        for path in sorted(folder.rglob("*")):
            rel = str(path.relative_to(folder))
            if path.is_file() and not rel.endswith(("-wal", "-shm", "-journal")) and not rel.startswith("cache/"):
                data = path.read_bytes()
                if data[:15] == b"SQLite format 3":
                    with contextlib.closing(sqlite3.connect(path)) as db:
                        out[rel] = tuple(row[0] for row in db.execute("SELECT name FROM rows ORDER BY name"))
                else:
                    out[rel] = data.decode() if len(data) < 1000 else f"big:{data[:1].decode()}"
        return out

    def now(self, d) -> dict:
        return self.read(self.folder(d))

    def kept(self, d="Watch", automatic: bool = True) -> list[dict]:
        """Every other version the account has, whole, as device d gets it. ``automatic`` False: the person's alone (45 f)."""
        dev, out = self.dev[d], []
        os.environ["HOME"] = str(self.root / d / "home")
        with mock.patch.object(dev.pkg.appdata, "targets", lambda *_a: {APP: self.target(d)}):
            dev.engine.refresh_zones()
            if dev.engine.zone(self.target(d).zone, create=False):
                dev.engine.fetch(self.target(d).zone)
            for row in dev.data.versions(APP):
                if row.get("automatic") and not automatic:
                    continue
                with contextlib.suppress(Exception):
                    out.append(self.read(Path(dev.data.open_version(APP, row["id"]))))
        return out

    def copies(self, d) -> list[str]:
        """File copies older versions kept here."""
        return [p.read_bytes()[:200].decode("latin1") for p in (self.root / d / "versions").rglob("*") if p.is_file()]
