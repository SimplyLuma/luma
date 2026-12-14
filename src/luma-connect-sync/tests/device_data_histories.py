# SPDX-License-Identifier: Apache-2.0
"""Random sign-in histories on one device, with everything both accounts and the device hold compared.

    PYTHONPATH=tests python tests/device_data_histories.py two FROM TO [absent] [large] [apps]    two accounts; files over the limit, too; mostly an app's files
    PYTHONPATH=tests python tests/device_data_histories.py one FROM TO OUT          one account: writes the end state per seed
                                                                               (run it on both trees and compare OUT)
Every value names the sign-in it was made under: A (first account), B, N (signed out, or in and never joined)."""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from fakes_wifi_passwords import FakeKeyring  # noqa: E402
from luma_connect_sync import appdata, engine, passwords, settings_sync, sync as sync_module, wifi  # noqa: E402
from luma_connect_sync.hub import Hub, HubError, Offline  # noqa: E402
try:
    from luma_connect_sync import device_data
except ImportError:
    device_data = None

LIMIT, BIG = 400, ("big1.bin", "big2.bin", "big2.bin-wal")
NAMES, FILES, NETS = ("p1", "p2", "p3", "p4"), ("f1.txt", "f2.txt", "f3.txt"), ("Net1", "Net2", "Net3")
HELD = base.DeviceDataTests
TICK = 1_700_000_000_000_000_000


class Killed(BaseException):
    """kill -9 at this write."""


class History(HELD):
    MODE, SEED, ABSENT, KILLS, LARGE, APPS = "two", 0, False, True, False, False
    result: dict

    def runTest(self) -> None:
        self.rng, self.n, self.left, self.log = random.Random(self.SEED), 0, None, []
        self.now = "N"              # whose sign-in this is, N while signed out or not joined
        self.snap = None            # A's server as A was left
        self.stores: list = []      # dconf as it was at some time, whoever was signed in
        self.seen: set = {None}     # the accent colours that a whole pass saw
        self.hook()
        patch = mock.patch("luma_connect_sync.account.Account.JOIN_ANSWERS_PER_DAY", 10_000)
        patch.start()
        self.addCleanup(patch.stop)
        if self.LARGE:
            patch = mock.patch.object(appdata, "MAX_FILE", LIMIT)
            patch.start()
            self.addCleanup(patch.stop)
        try:
            (self.two if self.MODE == "two" else self.one)()
        except BaseException:
            print(f"seed {self.SEED}:", *self.log, sep="\n   ", flush=True)
            raise

    # -- kills: the process ends at the n-th write, whichever it is
    def hook(self) -> None:
        def wrap(owner, name, after=False):
            real = getattr(owner, name)

            def call(this, *args, **kw):
                self.write(f"{name} {args[0] if args else ''}")
                out = real(this, *args, **kw)
                if after:
                    self.write(f"after {name}")
                return out
            patch = mock.patch.object(owner, name, call)
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("put", "delete", "set_mirror", "set_token"):
            wrap(engine.LocalState, name)
        wrap(appdata.AppData, "apply", True)
        wrap(appdata.AppData, "keep_version", True)
        wrap(appdata.AppData, "_keep_base")
        wrap(FakeKeyring, "store", True)
        wrap(FakeKeyring, "delete", True)
        wrap(base.FakeNetworkManager, "add", True)
        wrap(base.FakeNetworkManager, "update", True)
        wrap(settings_sync.Backend, "write", True)
        if hasattr(settings_sync.Backend, "put_mark"):
            wrap(settings_sync.Backend, "put_mark", True)
        if device_data:
            wrap(device_data.Owners, "_save", True)
        post = Hub.post

        def send(this, path, body, **kw):
            if self.offline and this is self.sync.hub:
                raise Offline("offline")
            self.write(f"post {path}")
            out = post(this, path, body, **kw)
            self.write(f"after post {path}")
            return out
        get = Hub.get

        def read(this, *args, **kw):
            if self.offline and this is self.sync.hub:
                raise Offline("offline")
            return get(this, *args, **kw)
        for name, call in (("post", send), ("get", read)):
            patch = mock.patch.object(Hub, name, call)
            patch.start()
            self.addCleanup(patch.stop)
        self.offline, self.sync = False, None

    def write(self, what: str) -> None:
        if self.left is None:
            return
        self.left -= 1
        if self.left < 0:
            self.left = None
            self.log.append(f"killed at: {what}")
            raise Killed(what)

    # -- what a person and a device do
    def value(self, who: str | None = None) -> str:
        self.n += 1
        return f"made-{who or self.now}-{self.n}."

    def put_file(self, name: str, text: str) -> None:
        self.file(name, text)
        path = self.home / ".var/app" / base.APP / "data" / name
        os.utime(path, ns=(TICK + self.n * 10**9,) * 2)

    def net(self, name: str, psk: str | None) -> None:
        for found in self.nm.by_ssid(name):
            del self.nm.profiles[found["path"]]
        if psk is not None:
            self.nm.make(name, psk=psk)

    DCONF = ("gsettings.ini", "gsettings.ini.mark")

    def keep_settings(self) -> None:
        if self.rng.random() < .4:
            self.stores.append([path.read_bytes() if path.exists() else None for path in (self.home / name for name in self.DCONF)])

    @staticmethod
    def accent_in(store: bytes | None) -> str | None:
        return next((line for line in (store or b"").decode().splitlines() if line.startswith("accent-color=")), None)

    def put_settings_back(self) -> None:
        """dconf from a backup, or a fresh one. Not one with a value that no pass ever saw: nothing tells it from one that the
        person chose after it was put back, and it is sent like that one (test_store_mark_settings)."""
        saved = self.rng.choice([*(s for s in self.stores if self.accent_in(s[0]) in self.seen), [None, None]])
        self.log.append(f"{self.now} dconf {self.stores.index(saved) if saved in self.stores else 'reset'}: {saved[0]}")
        for name, content in zip(self.DCONF, saved):
            (self.home / name).unlink(missing_ok=True)
            if content is not None:
                (self.home / name).write_bytes(content)
        self.backend = settings_sync.Backend(self.schemas, self.home / self.DCONF[0])
        self.sync.system_settings._backend = self.backend

    def big(self) -> str:
        """A file around the limit: made, written on, cut off, renamed, replaced as apps save, or deleted."""
        path = self.home / ".var/app" / base.APP / "data" / self.rng.choice(BIG)
        what, text = self.rng.choice(("make", "make", "more", "cut", "cut", "rename", "replace", "delete")), self.value() * self.rng.choice((1, 60))
        path.parent.mkdir(parents=True, exist_ok=True)
        if what == "make":
            path.write_text(text)
        elif what == "replace":
            path.with_name("new").write_text(text)
            path.with_name("new").rename(path)
        elif path.exists():
            if what == "more":
                with path.open("a") as file:
                    file.write(text)
            elif what == "cut":
                os.truncate(path, min(path.stat().st_size, 40))
            elif what == "rename":
                path.rename(path.with_name(self.rng.choice(BIG)))
            else:
                path.unlink()
        return f"{what} {path.name}={text[:12]}x{len(text)}"

    def change(self) -> str:
        if self.LARGE and self.rng.random() < .5:
            return self.big()
        if self.APPS and self.rng.random() < .7:
            what, name, value = self.rng.choice(("file", "file", "del-file")), self.rng.choice(FILES), self.value()
            if what == "file":
                self.put_file(name, value)
            else:
                (self.home / ".var/app" / base.APP / "data" / name).unlink(missing_ok=True)
            return f"{what} {name}={value}"
        what, value = self.rng.choice(("password", "password", "file", "file", "wifi", "look", "accent", "accent", "sign", "app", "del-password", "del-file",
                                       "del-wifi")), self.value()
        if what == "password":
            name = self.rng.choice(NAMES)
            self.edit(name, value)
        elif what == "file":
            name = self.rng.choice(FILES)
            self.put_file(name, value)
        elif what == "wifi":
            name = self.rng.choice(NETS)
            self.net(name, value)
        elif what == "look":
            self.look(name := self.rng.choice(("default", "prefer-dark", "prefer-light")))
        elif what == "accent":
            self.backend.write(base.LOOK, name := "accent-color", "s", f"'{value}'")
        elif what == "sign":
            self.sign(value)
            name = ""
        elif what == "app":
            self.installed.add(f"flatpak:org.example.{self.now}{self.rng.randint(1, 3)}")
            name = ""
        elif what == "del-password":
            name = self.rng.choice(NAMES)
            self.keyring.items = [i for i in self.keyring.items if i["attributes"].get("account") != name]
        elif what == "del-file":
            path = self.home / ".var/app" / base.APP / "data" / (name := self.rng.choice(FILES))
            path.unlink(missing_ok=True)
        else:
            self.net(name := self.rng.choice(NETS), None)
        return f"{what} {name}={value}"

    def cycle(self, *, kill: int | None = None) -> bool:
        self.sync.recheck, self.left = True, kill
        try:
            state = self.sync.cycle()["state"]
        except Killed:
            self.sync = self.start()
            return False
        except Offline:
            state = "offline"
        finally:
            self.left = None
        if self.offline:
            return False
        self.assertEqual(state, "up_to_date" if self.sync.account.bundle() else "new", self.sync.last)
        if state == "up_to_date" and (store := self.home / self.DCONF[0]).exists():
            self.seen.add(self.accent_in(store.read_bytes()))
        return True

    def elsewhere(self, account: str) -> str:
        mine, self.portal = self.portal, getattr(self.members[account], "portal", [])      # the fakes know one portal keyring
        mark = self.home / ".var/app" / base.APP / "data/keyrings/.luma-sync"                # and one home folder
        marks = [mark.with_name(name) for name in ("of-the-device", "of-the-other")]
        for source, to in ((mark, marks[0]), (marks[1], mark)):
            if source.exists():
                source.replace(to)
        try:
            return self._elsewhere(account)
        finally:
            for source, to in ((mark, marks[1]), (marks[0], mark)):
                if source.exists():
                    source.replace(to)
            self.members[account].portal, self.portal = self.portal, mine

    def _elsewhere(self, account: str) -> str:
        """The account's other device, with the version before (no owners): a password and a file of its own."""
        member = self.members[account]
        if not hasattr(member, "ring"):
            member.ring = FakeKeyring()
            member.part = passwords.Passwords(member.engine, member.local, member.hub.device, "computer", keyring=member.ring, entries=[],
                                              installed=set)
        member.account.refresh()
        member.part.run()
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        tag = "A2" if account == self.account else "B2"
        name, value = self.rng.choice(NAMES), self.value(tag)
        member.ring.store(name, base.secret_item(name), value)
        member.part.run()
        path = member.root / "home/.var/app" / base.APP / "data" / self.rng.choice(FILES)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text := self.value(tag))
        os.utime(path, ns=(TICK + self.n * 10**9,) * 2)
        member.appdata.sync_app(member.target(base.APP), quiet=True)
        return f"{tag}: password {name}={value}, file {path.name}={text}"

    # -- what is where
    def account_holds(self, account: str) -> dict:
        offline, self.offline = self.offline, False
        held = self.held_by(account, live=True)
        self.offline = offline
        out = {"all": json.dumps(held)}
        out["passwords"] = {r["attributes"]["account"]: r["secret"] for n, r in held.get("keychain", {}).items()
                            if n.startswith("item:") and not r.get("gone")}
        out["sign"] = [r["items"] for n, r in held.get("keychain", {}).items() if n.startswith("portal:")]
        out["files"] = held.get(f"appstate:{base.OWNER}:{base.APP}", {}).get("files", {})
        out["wifi"] = {bytes.fromhex(r["ssid"]).decode(): r["secret"] for r in held.get("wifi", {}).values() if not r.get("gone") and "ssid" in r}
        out["settings"] = {k: {n: r.get("v") for n, r in v.items()} for k, v in held.items() if k.startswith("settings-")}
        out["zones"] = sorted(held)
        return out

    def device_holds(self) -> dict:
        folder = self.home / ".var/app" / base.APP
        versions = {}
        root = self.sync.appdata.versions_root
        for path in sorted(root.rglob("*")) if root.is_dir() else []:
            if path.is_file():
                versions.setdefault(path.name, []).append(path.read_text())
        return {"passwords": self.secrets(), "sign": self.portal, "look": self.look(), "accent": self.backend.read(base.LOOK, "accent-color")[1],
                "files": {p.name: p.read_text() for p in folder.rglob("*.txt")} if folder.is_dir() else {},
                "wifi": {v["settings"][wifi.WIRELESS]["ssid"].decode(): v["secrets"].get(wifi.SECURITY, {}).get("psk") for v in self.nm.profiles.values()},
                "versions": {k: sorted(v) for k, v in versions.items()}}

    PARTS = ("passwords", "sign", "files", "wifi", "settings")

    def none(self, text: str, pattern: str, what: str) -> None:
        found = re.search(pattern, text)
        if found:
            raise AssertionError(f"{what}: ...{text[max(0, found.start() - 130):found.end() + 12]}...")

    def check_apart(self, where: str) -> None:
        a = self.account_holds(self.account)
        self.none(a["all"], r'made-B', f"{where}: B's in A's account")
        self.none(a["all"], r"org\.example\.B", f"{where}: B's app in A's account")
        if self.other in self.members:
            b = self.account_holds(self.other)
            self.none(b["all"], r'made-[AN]', f"{where}: A's in B's account")
            self.none(b["all"], r"org\.example\.[AN]", f"{where}: A's app in B's account")
            self.none(b["all"], "color-scheme", f"{where}: A's look in B's account")
        if self.now == "B":
            self.none(json.dumps(self.device_holds()), "made-B2", f"{where}: B's on the device of A")
        if self.snap is not None:
            for part in self.PARTS:
                self.assertEqual(a[part], self.snap[part], f"{where}: A's account changed while it was away ({part})")

    def two(self) -> None:
        rng = self.rng
        for name in NAMES[:3]:
            self.edit(name, self.value("A"))
        for name in FILES[:2]:
            self.put_file(name, self.value("A"))
        self.net("Net1", self.value("A"))
        self.look("prefer-dark")
        self.sign(self.value("A"))
        self.sign_in(self.account)
        self.now = "A"
        self.cycle()
        for step in range(rng.randint(2, 3)):
            for _ in range(rng.randint(0, 3)):
                self.log.append(f"A {self.change()}")
                self.keep_settings()
            self.cycle(kill=rng.randint(0, 60) if self.KILLS and rng.random() < .3 else None)
            self.cycle()
            if rng.random() < .4:
                self.log.append(self.elsewhere(self.account))
                if rng.random() < .5:
                    self.cycle()
            self.cycle()
            self.snap = self.account_holds(self.account)
            if rng.random() < .4:
                self.put_settings_back()
                for _ in range(2):
                    self.cycle(kill=rng.randint(0, 25) if self.KILLS and rng.random() < .3 else None)
                self.cycle()
                self.assertEqual(self.account_holds(self.account)["settings"], self.snap["settings"], "settings put back on A")
                self.assertEqual(self.device_holds()["accent"], self.snap["settings"]["settings-appearance-shared"][f"{base.LOOK}/accent-color"]
                                 if f"{base.LOOK}/accent-color" not in self.sync.device_only_settings() else self.device_holds()["accent"])
            self.away()
            self.back()

    def away(self) -> None:
        rng = self.rng
        self.now, joined = "N", False
        if rng.random() < .3:
            self.log.append(f"signed out {self.change()}")
        for _ in range(rng.randint(1, 3)):
            join = rng.random() < .75
            self.log.append(f"sign in B join={join}")
            self.sign_in(self.other, join=join)
            joined = joined or join
            self.now = "B"
            for _ in range(rng.randint(1, 4)):
                what = rng.random()
                if what < .5:
                    self.log.append(f"B {self.change()}")
                    self.keep_settings()
                elif what < .6:
                    self.put_settings_back()
                elif what < .7 and join:
                    self.log.append(self.elsewhere(self.other))
                elif what < .8:
                    self.offline = not self.offline
                elif what < .9 and self.KILLS:
                    self.cycle(kill=rng.randint(0, 25))
                else:
                    self.cycle()
            self.offline = False
            self.cycle()
            self.check_apart("under B")
        if rng.random() < .3:
            self.now = "B"      # signed out of B: whatever is made now isn't A's to take
            self.log.append(f"signed out {self.change()}")

    def back(self) -> None:
        rng, was = self.rng, self.device_holds()
        if rng.random() < .3:
            self.log.append("sign in A, never joined")
            self.sign_in(self.account, join=False)
        self.log.append("sign in A")
        self.sign_in(self.account)
        if rng.random() < .3:
            self.offline = True
            self.cycle()
            self.offline = False
        if self.KILLS:
            for _ in range(rng.randint(0, 3)):
                self.cycle(kill=rng.randint(0, 90))
        if self.ABSENT:
            odd = rng.choice(("no networks", "locked", "nm off", "no apps", "no folder", "no folders"))
            self.log.append(odd)
            self.nm.unreadable, self.keyring.locked, self.nm.running = odd == "no networks", odd == "locked", odd != "nm off"
            patch = mock.patch.object(appdata, "targets", lambda _d="": {})
            folder, away = self.home / ".var/app" / (base.APP if odd == "no folder" else ""), self.home / "disk"
            installed = self.installed
            if odd == "no apps":
                self.installed = set()
                patch.start()
            elif odd.startswith("no folder") and folder.is_dir():
                folder.rename(away)
                folder.mkdir()
            self.cycle()
            if odd == "no apps":
                self.installed = installed
                patch.stop()
            elif away.exists():
                shutil.rmtree(folder)
                away.rename(folder)
            self.nm.unreadable, self.keyring.locked, self.nm.running = False, False, True
        for _ in range(3):
            self.cycle()
        for kind in ("passwords", "wifi"):      # five minutes later
            if since := self.sync.local.get(f"empty:{kind}"):
                self.sync.local.put(f"empty:{kind}", since - 301)
        self.cycle()
        self.cycle()
        self.now = "A"
        self.check_apart("back on A")
        # nothing made under B is gone from the device
        now = self.device_holds()
        for name, value in was["passwords"].items():
            if value.startswith("made-B-"):
                self.assertEqual(now["passwords"].get(name), value, f"password {name} made under B is gone")
        for name, value in was["wifi"].items():
            if value.startswith("made-B-"):
                self.assertEqual(now["wifi"].get(name), value, f"network {name} made under B is gone")
        for name, value in was["files"].items():
            if value.startswith("made-B-"):
                self.assertIn(value, [now["files"].get(name), *now["versions"].get(name, [])], f"file {name} made under B is gone")
        # and A has all of its own
        for name, value in self.snap["passwords"].items():
            self.assertIn(name, now["passwords"], f"A's password {name} didn't come back")
        self.assertEqual({n: now["files"].get(n) for n in self.snap["files"] if n.endswith(".txt") for n in [Path(n).name]},
                         {Path(n).name: v for n, v in self.snap["files"].items() if n.endswith(".txt")}, "A's files")
        for _ in range(rng.randint(0, 2)):
            self.put_settings_back()
            self.cycle(kill=rng.randint(0, 25) if self.KILLS and rng.random() < .3 else None)
            self.cycle()
            self.check_apart("settings put back on A again")
        self.snap = None
        for path in (self.home / ".var/app" / base.APP / "data").glob("big*") if self.LARGE else ():
            os.truncate(path, min(path.stat().st_size, 40))
            self.cycle()
        self.check_apart("large files cut off on A")
        if rng.random() < .4:
            self.sign_in(self.account)
            self.cycle()
            self.cycle()
            self.check_apart("once more on A")

    # -- one account
    def one(self) -> None:
        rng = self.rng
        self.now = "A"
        for _ in range(3):
            self.change()
        self.sign_in(self.account)
        self.cycle()
        joined, upgrade = True, rng.randint(0, 8)
        for step in range(rng.randint(5, 10)):
            if self.UPGRADE and step == upgrade:
                self.log.append("update")
                self.UPGRADE.pop()()
                self.sync = self.start()
                if self.sync.account.bundle() and not self.offline:
                    self.cycle()
            what = rng.random()
            if what < .45:
                self.log.append(self.change())
            elif what < .6:
                if joined:
                    self.log.append(self.elsewhere(self.account))
            elif what < .7:
                self.offline = not self.offline
                self.log.append(f"offline={self.offline}")
            elif what < .85:
                self.offline = False
                join = rng.random() < self.JOIN
                self.log.append(f"sign in join={join}")
                joined = join
                self.sign_in(self.account, join=join)
                if rng.random() < .5:
                    self.cycle()
            else:
                self.log.append("cycle")
                self.cycle()
        self.offline = False
        if not joined:
            self.sign_in(self.account)
        for _ in range(3):
            self.cycle()
        self.log.append("end")
        end = {"device": self.device_holds(), "server": {k: v for k, v in self.account_holds(self.account).items() if k not in ("all", "zones")}}
        self.result = {**end, "log": self.log, "other_account": self.sync.state().get("other_account", {}),
                       "device_only": self.sync.device_only_settings()}

    UPGRADE: list = []
    JOIN = 1.0


for name in [n for n in dir(HELD) if n.startswith("test")]:
    setattr(History, name, None)


def main() -> int:
    mode, first, last, *rest = sys.argv[1:]
    bad = 0
    History.schemas = None
    History.setUpClass()
    for seed in range(int(first), int(last)):
        one = type("One", (History,), {"MODE": mode, "SEED": seed, "ABSENT": "absent" in rest, "KILLS": "nokill" not in rest, "LARGE": "large" in rest, "APPS": "apps" in rest,
                                       "JOIN": .6 if "unjoined" in rest else 1.0})
        case = one("runTest")
        if mode == "one" and "upgrade" in rest and not device_data:
            one.UPGRADE = [lambda: None]
        elif mode == "one" and "upgrade" in rest:
            patches = [mock.patch.object(device_data.Owners, n, f) for n, f in
                       (("signed_in", lambda _s: None), ("settle", lambda _s: None), ("held", lambda *_: ""), ("status", lambda _s: {}))]
            if hasattr(device_data, "store_mark"):      # nor did the version before mark the stores
                patches += [mock.patch.object(device_data.store_mark.Mark, n, f) for n, f in
                            (("compare", lambda _s: "same"), ("renew", lambda *_, **_kw: True), ("use", lambda _s: None))]
            for patch in patches:
                patch.start()
            one.UPGRADE = [lambda p=patches: [x.stop() for x in p]]
        result = unittest.TestResult()
        started = time.time()
        case.run(result)
        if os.environ.get("TIMES"):
            print(seed, round(time.time() - started, 1), flush=True)
        if one.UPGRADE:
            one.UPGRADE.pop()()
        for _case, text in result.failures + result.errors:
            bad += 1
            print(f"SEED {seed} {text.strip().splitlines()[-1][-300:]}", flush=True)
            if not text.strip().splitlines()[-1].startswith("AssertionError"):
                print(text[-1500:])
        if mode == "one" and hasattr(case, "result"):
            Path(rest[0], f"{seed}.json").write_text(json.dumps(case.result, indent=1, sort_keys=True))
    print(f"{mode}: {int(last) - int(first)} histories, {bad} bad", flush=True)
    History.tearDownClass()
    return bool(bad)


if __name__ == "__main__":
    import faulthandler
    import logging
    logging.disable(logging.CRITICAL)
    if os.environ.get("STUCK"):
        faulthandler.dump_traceback_later(int(os.environ["STUCK"]), exit=True)
    sys.exit(main())
