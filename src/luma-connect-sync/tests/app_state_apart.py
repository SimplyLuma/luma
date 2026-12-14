# SPDX-License-Identifier: Apache-2.0
"""One app's trouble is its own (contract 25, 26, 27, 28): two apps on two devices; a seed picks what goes wrong with the first.

    PYTHONPATH=.:tests python tests/app_state_apart.py FROM TO [kind=record]"""
from __future__ import annotations

import builtins
import contextlib
import copy
import io
import json
import os
import random
import sys
import time
import types
from collections import Counter
from pathlib import Path
from unittest import mock

import app_state_files
from app_state_histories import DAY, World
from app_state_model import Fault
from luma_connect_sync import appdata_records as records

A, B = "org.example.A", "org.example.B"
KINDS = ("record", "record", "manifest", "unreadable", "deep", "opened", "unchanged", "chosen")
JUNK = (None, "", 0, -1, 1 << 70, 1.5, True, [], {}, [[]], {"a": []}, "x" * 5000, "../../etc", "/", "\u0000", "\ud800", [None], {"": None}, "00" * 32)


class Apart:
    def __init__(self, seed: int) -> None:
        self.rng, self.seed = random.Random(f"apart:{seed}"), seed
        self.files = app_state_files.Files("new")
        self.world = World({"devices": ["Desk", "Lap"], "old": [], "steps": [], "seed": seed, "profile": ""}, self.files)
        self.told: list[str] = []
        self.number = 0
        self.read: list[str] = []

    def targets(self, d: str) -> dict:
        one = self.files.target(d)
        make = self.files.pkg[d].appdata.Target
        return {name: make(name, "flatpak", one.folder.with_name(name), name, owner=one.owner) for name in (A, B)}

    def write(self, d: str, app: str, rel: str = "data/notes.txt") -> None:
        self.number += 1
        self.world.now += 60_000
        path = self.targets(d)[app].folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{d} {self.number}")
        stamp = self.world.now * 1_000_000
        os.utime(path, ns=(stamp, stamp))
        self.files.active = d
        if log := getattr(self.files.dev[d].appdata, "use_log", None):
            log.seen(app, front=True, input=True)
            log.seen(app, front=False, input=False)
        self.files.dev[d].appdata.mark_opened(app)

    def pass_(self, d: str) -> dict[str, tuple[str, str]]:
        """Sync.sync_appdata over both apps, as the service calls it; what Luma Connect shows for each."""
        from luma_connect_sync import appdata, sync
        self.world.now += 60_000
        self.files.active, dev = d, self.files.dev[d]
        me = types.SimpleNamespace(hub=dev.hub, local=dev.local, appdata=dev.appdata, watcher=types.SimpleNamespace(quiet=lambda _a: True, wait_for=lambda _a: None),
                                   emit=lambda *_a: None, _ask_for_update=lambda *_a: None)
        self.read = []
        real_open, real_os_open = builtins.open, os.open

        def note(path) -> None:
            if isinstance(path, (str, os.PathLike)) and os.path.basename(os.fspath(path)) in ("notes.txt", "two.txt", "three.txt"):
                self.read.append(os.path.basename(os.fspath(path)))

        def opened(path, *args, **kw):
            note(path)
            return real_open(path, *args, **kw)

        def os_opened(path, *args, **kw):
            note(path)
            return real_os_open(path, *args, **kw)
        with mock.patch.object(appdata, "targets", lambda _d="": self.targets(d)), mock.patch.object(sync, "_held", lambda *_a: False), \
                mock.patch.object(sync.apps, "flatpak_build", lambda _a: ("", 0)), mock.patch.object(builtins, "open", opened), \
                mock.patch.object(io, "open", opened), mock.patch.object(os, "open", os_opened):
            try:
                dev.engine.refresh_zones()
                sync.Sync.sync_appdata(me)
                dev.appdata.prune_versions()
                return {row["app"][-1]: (row["status"], row["reason"]) for row in dev.appdata.overview()}
            except Exception as error:
                raise Fault("one-stops-all", f"a pass on {d} ended with {type(error).__name__}: {str(error)[:200]}") from error

    def folder(self, d: str, app: str) -> dict[str, str]:
        folder = self.targets(d)[app].folder
        return {str(p.relative_to(folder)): p.read_text() for p in sorted(folder.rglob("*.txt")) if os.access(p, os.R_OK)}

    def good_goes_on(self, d: str, why: str) -> dict:
        """The other app's newest change reaches the other device."""
        self.write(d, B)
        said = self.pass_(d)
        if said["B"][0] != "synced":
            raise Fault("one-stops-all", f"{why}: on {d} the other app says {said['B']}")
        return said

    def run(self, kind: str) -> None:
        for app in (A, B):
            for name in ("notes", "two", "three"):
                self.write("Desk", app, f"data/{name}.txt")
        self.told.append(f"both apps on both devices; {kind}")
        for d in ("Desk", "Lap", "Desk"):
            said = self.pass_(d)
            if {row[0] for row in said.values()} != {"synced"}:
                raise Fault("start", f"{d}: {said}")
        getattr(self, kind)()

    # -- what goes wrong
    def record(self) -> None:
        target, engine = self.targets("Lap")[A], self.files.dev["Lap"].engine
        self.files.active = "Lap"
        rng, rows = self.rng, engine.all(target.zone)
        base, head, _who = rows["head"]
        name = rng.choice(("head", "head", f"version:{'ab' * 16}", "version:", "version:../../x", "unsent:Desk", "unsent:", "gone:Lap", "said:x", "old", "junk", "devices"))
        value = copy.deepcopy(head) if name.startswith(("head", "version", "unsent")) else {"at": 1, "id": "x"}
        for _ in range(rng.randint(1, 3)):
            if rng.random() < .15:
                value = rng.choice(JUNK[3:])
            if isinstance(value, dict) and value:
                inner = value
                at = rng.choice(sorted(inner))
                if isinstance(inner[at], dict) and inner[at] and rng.random() < .5:
                    inner, at = inner[at], rng.choice(sorted(inner[at]))
                if rng.random() < .25:
                    del inner[at]
                else:
                    inner[at] = rng.choice(JUNK)
        self.told.append(f"Lap writes {name} = {json.dumps(value)[:300]}")
        before = self.folder("Desk", A)
        engine.write(engine.zone_id(target.zone), name, value, base if name == "head" else 0)
        for turn in range(2):
            self.good_goes_on("Desk", f"a bad record {name}")
            if self.folder("Desk", A) != before:
                raise Fault("bad-record", f"Desk's folder of the app changed to {self.folder('Desk', A)}")
        self.files.restart("Desk")
        self.good_goes_on("Desk", "after a restart")

    def manifest(self) -> None:
        """The record is sound, the list of files it names isn't."""
        lap, target = self.files.dev["Lap"], self.targets("Lap")[A]
        self.files.active = "Lap"
        rng, (base, head, _who) = self.rng, lap.engine.all(target.zone)["head"]
        manifest = json.loads(json.dumps({k: v for k, v in lap.appdata.remote_manifest(target, {**head, "owner": target.owner}).items() if not k.startswith("_")}))
        rel = rng.choice(sorted(manifest["files"]))
        what = rng.choice(("field", "field", "path", "top", "link"))
        if what == "field":
            entry = manifest["files"][rel]
            entry[rng.choice(sorted(entry))] = rng.choice(JUNK[:15])
        elif what == "path":
            path = rng.choice(("../../../evil.txt", "/etc/evil.txt", "data/../../evil.txt", "cache/evil.txt", "a/" * 200 + "evil.txt", "data/\u0000evil.txt"))
            manifest["files"][path] = manifest["files"].pop(rel)
        elif what == "top":
            manifest[rng.choice(sorted(manifest))] = rng.choice(JUNK[:15])
        else:
            manifest["files"]["data/out"] = {"t": "l", "to": "/etc/passwd"}
        self.told.append(f"Lap's state with a wrong {what}")
        before, sound = self.folder("Desk", A), what in ("field", "top") or what == "path" and path.startswith("cache/")       # the rest may be a state like any other
        with contextlib.suppress(Exception):            # whoever can write a state can name it, too: its id is the one of its content
            manifest["state"] = self.files.pkg["Lap"].appdata.state_of({**manifest, "state": ""}, None).id
        try:
            made = lap.appdata.store_manifest(lap.engine.zone_id(target.zone), manifest, head["snapshot"])
        except (TypeError, AttributeError, ValueError, records.BadRecord):      # its own writer refuses: nothing reaches the account
            self.told.append("which can't even be written")
            return
        state = {"state": manifest["state"]} if isinstance(manifest.get("state"), str) else {}
        lap.engine.write(lap.engine.zone_id(target.zone), "head", {**head, **state, "snapshot": made["_snapshot"], "manifest": made["_blobs"]}, base)
        for _turn in range(2):
            self.good_goes_on("Desk", "a bad list of files")
            now = self.folder("Desk", A)
            if now != before and (not sound or set(now) - set(before)):
                raise Fault("bad-record", f"Desk's folder of the app changed to {sorted(now)}")
        if found := [p for p in self.files.root.rglob("*evil*") if "cache" not in p.parts or "Desk" in p.parts]:
            raise Fault("bad-record", f"a path that leaves the folder was written: {found[0].relative_to(self.files.root)}")

    def unreadable(self) -> None:
        path = self.targets("Desk")[A].folder / "data/two.txt"
        self.write("Desk", A, "data/two.txt")
        path.chmod(0)
        wrong = ""
        self.told.append("a file of the first app can't be read any more")
        for turn in range(3):
            time.sleep(.15)
            said = self.good_goes_on("Desk", "an unreadable file")
            if said["A"][0] == "synced":
                raise Fault("false-synced", "an app with a file nobody can read says it is synced")
            if said["A"][1] != "unreadable":            # 17: "A folder with any unreadable part is held whole ("unreadable")"
                wrong = f"an app with a file nobody can read says {said['A']}"
            if turn > 1 and "three.txt" in self.read:
                raise Fault("read-again", f"pass {turn + 1} with nothing new in the first app read {Counter(self.read)}")
        path.chmod(0o600)
        self.good_goes_on("Desk", "readable again")
        if (said := self.good_goes_on("Desk", "readable again"))["A"][0] != "synced":
            raise Fault("stuck", f"the file can be read again and the app says {said['A']}")
        if wrong:
            raise Fault("not-unreadable", wrong)

    def deep(self) -> None:
        self.write("Desk", A, "data/" + "d/" * self.rng.choice((66, 90, 300)) + "x.txt")
        self.told.append("the first app has more than 64 folders inside each other")
        for _turn in range(2):
            said = self.good_goes_on("Desk", "a deep folder")
            if said["A"][0] == "synced" or not said["A"][1]:
                raise Fault("false-synced", f"an app whose folder is too deep says {said['A']}")

    def opened(self) -> None:
        for d in ("Desk", "Lap"):
            self.write(d, A)
        for d in ("Desk", "Lap", "Desk"):
            self.pass_(d)
        data, target = self.files.dev["Desk"].appdata, self.targets("Desk")[A]
        self.files.active = "Desk"
        with mock.patch.object(self.files.pkg["Desk"].appdata, "targets", lambda _d="": self.targets("Desk")):
            kept = data.versions(target)
            if not kept:
                raise Fault("start", "no version after a conflict")
            place = Path(data.open_version(target, kept[0]["id"]))
            whole = {p.name: p.read_text() for p in place.rglob("*.txt")}
            how, file = self.rng.choice(("changed", "deleted", "added", "link")), place / "data/notes.txt"
            self.told.append(f"a version is opened, something in it is {how}, and it is opened again")
            for each in (place, place / "data"):
                each.chmod(0o700)
            if how == "added":
                (place / "data/more.txt").write_text("more")
            else:
                file.chmod(0o600)
                info = file.stat()
                file.write_text("X" * info.st_size) if how == "changed" else file.unlink()
                if how == "changed":
                    os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
                if how == "link":
                    file.symlink_to("/etc/passwd")
            again = Path(data.open_version(target, kept[0]["id"]))
            now = {p.name: p.read_text() for p in again.rglob("*.txt")}
            if now != whole:
                raise Fault("opened", f"an opened version that was {how} is handed out as {now}")
            if (again.stat().st_mode | again.parent.stat().st_mode) & 0o077 and (again.parent.parent.stat().st_mode & 0o077):
                raise Fault("opened", "others may look into an opened version")
        self.world.now = int(self.files.real_time() * 1000) + 10 * DAY           # the folder's own time is the real one
        for _day in range(2):
            self.pass_("Desk")
            self.world.now += DAY
        if again.exists():
            raise Fault("opened", "an opened version nobody used for 10 days is still there")

    def chosen(self) -> None:
        """40a: a version another Luma made says it left a large file out, or knows nothing of it; the person uses it."""
        rng, big = self.rng, "data/disc.iso"
        holder, user = rng.choice(("Desk", "Lap")), rng.choice(("Desk", "Lap"))
        why, sent = rng.choice(("unreadable", "excluded", "device", "", "")), rng.random() < .6
        for d in ("Desk", "Lap"):
            (self.targets(d)[A].folder / "data/three.txt").unlink()         # so that no state is like the first one
        for d in ("Desk", "Lap", "Desk"):
            self.pass_(d)
        self.files.active = "Lap"
        lap, target = self.files.dev["Lap"], self.targets("Lap")[A]
        with mock.patch.object(self.files.pkg["Lap"].appdata, "targets", lambda _d="": self.targets("Lap")):
            head = lap.engine.all(target.zone)["head"][1]
            made = {k: v for k, v in lap.appdata.remote_manifest(target, {**head, "owner": target.owner}).items() if not k.startswith("_")}
            made.update(left_out={big: why} if why else {}, device="another", used={"device": "another", "at": self.world.now})
            made["files"] = {rel: entry for rel, entry in made["files"].items() if rel != "data/two.txt"}
            made["state"] = self.files.pkg["Lap"].appdata.state_of({**made, "state": ""}, None).id
            lap.appdata._keep_state(target, lap.appdata.store_manifest(lap.engine.zone_id(target.zone), made, None), winner="x", notice=False)
        self.write(holder, A, big)
        path, data = self.targets(holder)[A].folder / big, app_state_files.pad("L1")
        path.write_bytes(data)
        self.told += [f"a version of another device without two.txt, {'which left the large file out: ' + why if why else 'whose folder has no large file'}",
                      f"{holder} saves a large file" + (", and both sync" if sent else "")]
        if sent:
            for d in (holder, "Desk", "Lap"):
                self.pass_(d)
        elif holder != user:
            self.pass_(user)
        self.world.now += 60_000
        self.files.active, dev, target = user, self.files.dev[user], self.targets(user)[A]
        self.told.append(f"{user}: Use This Version")
        with mock.patch.object(self.files.pkg[user].appdata, "targets", lambda _d="": self.targets(user)):
            dev.engine.fetch(target.zone)
            dev.appdata.use_version(target, made["state"])
        at_once = path.is_file()
        for d in (user, holder, "Desk", "Lap"):
            said = self.pass_(d)
        if said["A"][0] not in ("synced", "held"):
            raise Fault("stuck", f"afterwards the app says {said['A']}")
        left = [p for p in path.parents[1].parent.glob(f".{A}.luma-sync-large/*") if p.read_bytes() == data]
        if not path.is_file() and not left:
            raise Fault("only-copy", f"the large file is nowhere on {holder} any more")
        if not sent and holder != user:             # both changed, as with any two states: one is used, the other is kept whole
            return
        if any("data/two.txt" in self.folder(d, A) for d in ("Desk", "Lap")):
            raise Fault("pick", f"two.txt isn't in the version and is on {[d for d in ('Desk', 'Lap') if 'data/two.txt' in self.folder(d, A)]}")
        if why and not path.is_file():
            raise Fault("not-held", f"the version says it left the large file out ({why}), and it isn't in {holder}'s folder any more" + (" from the next pass on" if at_once else ""))
        if not why and path.is_file():
            raise Fault("mix", f"the version's folder has no large file, and {holder}'s folder has it beside the version's files")

    def unchanged(self) -> None:
        self.told.append("nothing changes, then one file does")
        time.sleep(.15)                 # a file changed this moment may change again within the same time stamp: it is read once more
        self.pass_("Desk")
        self.pass_("Desk")
        if self.read:
            raise Fault("read-again", f"a pass with nothing new read {Counter(self.read)}")
        self.write("Desk", A, "data/two.txt")
        time.sleep(.15)
        self.pass_("Desk")
        if others := {n for n in self.read if n not in ("two.txt",)}:
            raise Fault("read-again", f"one file changed, and these were read, too: {sorted(others)}")


def trial(seed: int, kind: str = "") -> Fault | None:
    one = None
    try:
        one = Apart(seed)
        one.run(kind or KINDS[seed % len(KINDS)])
    except Fault as fault:
        return Fault(fault.kind, str(fault).split(": ", 1)[-1] + "".join(f"\n   {line}" for line in one.told if one))
    except Exception as error:          # noqa: BLE001
        import traceback
        at = traceback.extract_tb(error.__traceback__)[-1]
        return Fault(f"exception-{type(error).__name__}", f"{error} at {Path(at.filename).name}:{at.lineno}" + "".join(f"\n   {line}" for line in (one.told if one else ())))
    finally:
        if one:
            for path in one.files.root.rglob("*") if hasattr(one.files, "root") else ():
                if path.is_dir() and not path.is_symlink():
                    path.chmod(0o700)
            one.files.close()
    return None


def main() -> int:
    first, last, *rest = sys.argv[1:]
    kind, found = next((a[5:] for a in rest if a.startswith("kind=")), ""), Counter()
    for seed in range(int(first), int(last)):
        if fault := trial(seed, kind):
            found[fault.kind] += 1
            if found[fault.kind] <= 2:
                print(f"seed {seed} {kind or KINDS[seed % len(KINDS)]} => {str(fault)[:900]}", flush=True)
    print(f"apart: {int(last) - int(first)} histories, {dict(found) or 'no faults'}", flush=True)
    return bool(found)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    sys.exit(main())
