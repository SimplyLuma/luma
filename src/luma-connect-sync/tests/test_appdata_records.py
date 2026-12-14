# SPDX-License-Identifier: Apache-2.0
"""What app data reads from the account is checked whole (appdata_records.py): nothing but BadRecord comes out of a bad one."""
from __future__ import annotations

import copy
import hashlib
import json
import random
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma_connect_sync import appdata, appdata_records as records  # noqa: E402
from luma_connect_sync.appdata_records import BadRecord  # noqa: E402

APP, OWNER = "org.example.Editor", "flatpak:test-remote"
DCONF = "/org/example/Editor/"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def a_file(text: str, **more) -> dict:
    return {"t": "f", "s": len(text), "h": digest(text), "m": 0o600, "mt": 1_700_000_000_123_456_789, "p": [[digest("p" + text), 1, 0, len(text)]], **more}


def a_state(**more) -> dict:
    state = {"v": 3, "parent": "ab" * 16, "used": {"device": "d1", "at": 1_800_000_000_000, "sure": True, "near": 5}, "left_out": {"data/big.iso": "large"},
             "emptied": False, "app": APP, "owner": OWNER, "kind": "flatpak",
             "files": {"data": {"t": "d", "m": 0o700}, "data/notes.txt": a_file("hello"), "data/ünï.txt": a_file("other"),
                       "data/lib.db": a_file("rows", k="db", c=digest("content"), u="data/lib.db"), "data/now": {"t": "l", "to": "notes.txt"},
                       "data/big.iso": {"t": "f", "s": 2 ** 31, "h": digest("big"), "m": 0o644, "mt": 5, "large": "d2"},
                       "data/plug.so": a_file("arm", arch="aarch64", pad=[[digest("pad"), 2]])},
             "arch_files": {"aarch64": {"data/plug.so": a_file("arm", arch="aarch64")}, "x86_64": {"data/plug.so": a_file("x86", arch="x86_64")}},
             "dconf": {DCONF: "[/]\nkey=1\n"}, "version_date": 0, "version": "1.2", "device": "d1", "created": 1_800_000_000, **more}
    state["state"] = appdata.state_of({**state, "state": ""}, None).id
    return state


def a_head(**more) -> dict:
    return {"snapshot": "1" * 32, "parent": None, "manifest": [[digest("m"), 1]], "device": "d1", "owner": OWNER, "device_name": "Desk", "created": 1_800_000_000,
            "version_date": 0, "version": "", "state": "2" * 32, "old": None, "since": 1_800_000_000, "bytes": 5, "line": ["3" * 32],
            "sweep": {"device": "d2", "at": 1_800_000_000_000}, **more}


def a_version(**more) -> dict:
    return {"state": "4" * 32, "snapshot": "5" * 32, "manifest": [[digest("v"), 1]], "device": "d1", "device_name": "Desk", "time": 1, "kept": 2, "size": 3,
            "winner": "Couch", "seen": None, "picked": False, **more}


def read(body, **more):
    return records.read_state(body, **{"app": APP, "owner": OWNER, "dconf": [DCONF], **more})


class WhatIsFine(unittest.TestCase):
    def test_a_state_comes_back_as_it_was(self) -> None:
        state = a_state()
        body = json.dumps(state, sort_keys=True).encode()
        self.assertEqual(read(body, snapshot=hashlib.sha256(body).hexdigest()[:32]), state)
        self.assertEqual(read(state), state)
        self.assertEqual(read({**state, "_snapshot": "x"})["_snapshot"], "x")

    def test_nothing_handed_in_is_changed(self) -> None:
        state = a_state(dconf={DCONF: "a", "/other/": "b"})
        before = copy.deepcopy(state)
        self.assertEqual(read(state)["dconf"], {DCONF: "a"})
        self.assertEqual(state, before)

    def test_fields_of_a_newer_luma_stay(self) -> None:
        self.assertEqual(records.read_head(a_head(new={"a": [1, None, "x"]}))["new"], {"a": [1, None, "x"]})
        self.assertEqual(read(a_state(merged=["6" * 32]))["merged"], ["6" * 32])

    def test_a_state_of_an_older_luma(self) -> None:
        old = {"v": 2, "app": APP, "owner": OWNER, "kind": "flatpak", "files": {"data/a": a_file("a"), "data/out": {"t": "l", "to": "../../x"}}, "dconf": {}, "device": "d1"}
        self.assertEqual(sorted(read(old)["files"]), ["data/a"])
        self.assertNotIn("state", read(old))

    def test_own_files_may_have_no_pieces_yet(self) -> None:
        state = a_state()
        del state["files"]["data/notes.txt"]["p"]
        self.assertRaises(BadRecord, read, state)
        self.assertEqual(read(state, here={"data/notes.txt"}), state)

    def test_the_lists_and_small_records(self) -> None:
        self.assertEqual(records.read_presence({"apps": ["flatpak:org.example.Editor"], "app_data": 3})["app_data"], 3)
        self.assertEqual(records.read_presence({"apps": ["a"]}), {"apps": ["a"], "app_data": 0})
        self.assertEqual(records.read_devices([{"device": "d1", "name": "Desk", "last_seen_at": None, "class": "phone"}])[0]["class"], "phone")
        self.assertEqual(records.read_blobs([{"id": digest("a"), "size": 4}]), {digest("a")})
        self.assertEqual(records.read_mark({"at": 5}), {"at": 5})
        self.assertIsNone(records.read_use(None))
        self.assertEqual(records.read_use({"device": "d", "at": None, "sure": False, "near": 0})["at"], None)
        self.assertEqual(records.read_sweep({"device": "d", "at": 1}), {"device": "d", "at": 1})

    def test_a_bad_version_hides_no_other(self) -> None:
        rows = {"head": (3, a_head(), "d1"), f"version:{'4' * 32}": (1, a_version(), "d1"), f"version:{'6' * 32}": (1, a_version(), "d1"),
                "version:gone": (4, None, "d1"), "unsent:d2": (1, {"at": 4}, "d2"), "gone:d3": (1, {"at": "x"}, "d2"), "later:thing": (1, 5, "d2")}
        zone = records.read_zone(rows, owner=OWNER)
        self.assertEqual((zone.head["snapshot"], list(zone.versions), list(zone.marks)), ("1" * 32, ["4" * 32], ["unsent:d2"]))
        self.assertEqual(sorted(zone.bad), ["gone:d3", f"version:{'6' * 32}"])
        self.assertRaises(BadRecord, zone.stop)
        self.assertIsNone(records.read_zone({"head": (1, a_head(owner="else"), "")}, owner=OWNER).head)
        for good in ({"ids": []}, {"old": "1" * 32, "snapshot": "2" * 32, "manifest": [["3" * 64, 1]], "era": {"1": "a" * 16}, "ids": ["1" * 32]}):
            self.assertEqual(records.read_zone({"old": (1, good, "")}).old, good)
        for bad in ([], {}, {"ids": "1"}, {"ids": [5]}, {"ids": [], "era": {"1": 5}}, {"ids": [], "manifest": [["3" * 64, 1]]}):
            self.assertEqual(list(records.read_zone({"old": (1, bad, "")}).bad), ["old"], bad)


class NamesThatAreNoText(unittest.TestCase):
    def state(self, **more) -> dict:
        files = {"data/a\udcff": a_file("1", u="data/a\udcff"), "data/a\udcfe": a_file("2"), "data/a%FF": a_file("3"), "d\udcc3/100%": a_file("4"), "data/ü\udc80": a_file("5"),
                 "data/to": {"t": "l", "to": "a\udcff"}, "d\udcc3": {"t": "d", "m": 0o700}}
        return a_state(files=files, arch_files={"x86_64": {"p\udcff.so": a_file("6", arch="x86_64")}}, left_out={"data/a\udcfe": "large", "x\udcff": "excluded"}, **more)

    def test_there_and_back(self) -> None:
        state = self.state()
        body = records.write_state({**state, "_own": 1})
        raw = json.loads(body)
        self.assertEqual(read(body, snapshot=hashlib.sha256(body).hexdigest()[:32]), state)
        self.assertEqual(sorted(raw["files"]), ["//d%C3", "//d%C3/100%25", "//data/a%FE", "//data/a%FF", "//data/ü%80", "data/a%FF", "data/to"])
        self.assertNotIn(b"\\ud", body)
        self.assertEqual([rel for rel, entry in raw["files"].items() if not entry.get("raw")], ["data/a%FF"])
        self.assertEqual((raw["files"]["data/to"]["to"], sorted(raw["left_out"])), ("//a%FF", ["//data/a%FE", "//x%FF"]))
        self.assertEqual((read(state), read(raw)), (state, state))

    def test_ordinary_states_are_written_as_ever(self) -> None:
        self.assertEqual(records.write_state(a_state()), json.dumps(a_state(), sort_keys=True).encode())

    def test_the_old_place_has_the_characters_themselves(self) -> None:
        old = {"v": 2, "app": APP, "owner": OWNER, "files": {"data/a\udcff": a_file("a"), "data/a\udcfe": a_file("b"), "l": {"t": "l", "to": "a\udcff"}}}
        self.assertEqual(read(json.dumps(old).encode())["files"], old["files"])
        self.assertEqual(read(records.write_state(old))["files"], old["files"])
        for name in ("\ud800", "data/\udcc3\udca9", "../\udcff", "a\0\udcff", "//a%FF"):
            self.assertRaises(BadRecord, read, {**old, "files": {name: a_file("a")}})

    def test_one_form_only(self) -> None:
        for name in ("//a", "//a%25", "//a%ff", "//a%C3%A9", "//a%F", "//a%", "//%2E%2E/%FF", "//a%2Fb%FF", "//a%00%FF", "//../%FF", "///%FF", "//%FF/", "//a/./%FF", "//%41%FF",
                     "//a\udcff", "a\udcff", "//%FF%zz", "//" + "%FF" * 256, "//" + "/".join(["%FF"] * 65), "//" + "/".join(["%FF" * 250] * 20)):
            for flag in ({"raw": True}, {}):
                state = a_state(files={})
                state["files"] = {name: {"t": "d", "m": 448, **flag}}
                try:
                    state["state"] = appdata.state_of({**state, "files": {records.unescaped(name): {"t": "d", "m": 448}}, "state": ""}, None).id
                except BadRecord:
                    pass
                with self.subTest(name), self.assertRaises(BadRecord):
                    read(json.dumps(state).encode())
        for change in ({"raw": 1}, {"raw": False}, {"raw": None}):
            raw = json.loads(records.write_state(self.state()))
            raw["files"]["//data/a%FF"].update(change)
            self.assertRaises(BadRecord, read, json.dumps(raw).encode())
        raw = json.loads(records.write_state(self.state()))
        raw["files"]["data/a%FF"]["raw"] = True
        self.assertRaises(BadRecord, read, json.dumps(raw).encode())

    def test_a_name_twice(self) -> None:
        body = records.write_state(a_state(files={"a\udcff": {"t": "d", "m": 448}}))
        row = b'"//a%FF": {"m": 448, "raw": true, "t": "d"}'
        self.assertIn(row, body)
        self.assertRaises(BadRecord, read, body.replace(row, row + b", " + row))
        both = json.loads(body)
        both["files"]["a\udcff"] = {"t": "d", "m": 448}
        self.assertRaises(BadRecord, read, both)

    def test_any_bytes(self) -> None:
        rng = random.Random(11)
        for _ in range(5000):
            data = bytes(rng.choice(b"a%F/.\xc3\xa9\xff\x80\xed\xf0\x00" if rng.random() < 0.8 else bytes(range(256))) for _ in range(rng.randrange(1, 12)))
            name = data.decode("utf-8", "surrogateescape")
            self.assertEqual(records.path_ok(name), not (data.startswith(b"/") or 0 in data or any(part in (b"", b".", b"..") for part in data.split(b"/"))))
            form = records.escaped(name)
            json.dumps(form).encode(), form.encode(), records.shown(name).encode()
            if form != name:
                self.assertEqual(records.unescaped(form).encode("utf-8", "surrogateescape"), data)
            text = "//" + "".join(rng.choice(("a", "%", "%FF", "%ff", "%25", "%C3", "%A9", "é", "/", "F", "\ud800", "\udcff", "%2F", "%00")) for _ in range(rng.randrange(6)))
            try:
                self.assertEqual(records.escaped(records.unescaped(text)), text)
            except BadRecord:
                pass


class WhatIsnt(unittest.TestCase):
    def test_states(self) -> None:
        def entry(name="data/notes.txt", **values):
            def change(state):
                state["files"][name] = {**state["files"][name], **values}
            return change

        def at(path, value=None):
            return lambda state: state["files"].update({path: value or a_file("x")})
        cases = {
            "lone surrogate": at("data/\ud800"), "NUL": at("data/a\0b"), "..": at("data/../../x"), "absolute": at("/etc/passwd"), "dot": at("data/./x"), "empty": at(""),
            "trailing": at("data/"), "long name": at("data/" + "x" * 256), "long name in bytes": at("data/" + "ü" * 128), "deep": at("/".join("a" * 65)),
            "below a link": at("data/now/x"), "no mode": lambda s: s["files"]["data/notes.txt"].pop("m"), "no mtime": lambda s: s["files"]["data/notes.txt"].pop("mt"),
            "mode": entry(m=0o10000), "mode is true": entry(m=True), "mode is a float": entry(m=384.0), "size": entry(s=-1), "another size": entry(s=4), "hash": entry(h="x"),
            "hash with a newline": entry(h=digest("a") + "\n"), "piece": entry(p=[["x", 1, 0, 5]]), "pieces": entry(p=5), "huge time": entry(mt=2 ** 63), "pad": entry(pad=[[1]]),
            "a piece of 2^60": entry(p=[[digest("a"), 1, 2 ** 60, 5]]), "pieces of a large one": entry("data/big.iso", p=[[]]), "type": entry(t="x"), "type is a list": entry(t=[]),
            "folder without mode": at("data/d", {"t": "d"}), "link to nothing": at("data/d", {"t": "l", "to": ""}), "link to a surrogate": at("data/d", {"t": "l", "to": "\udfff"}),
            "content": entry("data/lib.db", c=7), "left_out a list": lambda s: s.update(left_out=["a"]), "left_out": lambda s: s.update(left_out={"../x": "large"}),
            "files a list": lambda s: s.update(files=[]), "no files": lambda s: s.pop("files"), "another app": lambda s: s.update(app="org.example.Other"),
            "another owner": lambda s: s.update(owner="x"), "another id": lambda s: s.update(state="7" * 32), "no id": lambda s: s.pop("state"), "used": lambda s: s.update(used=[]),
            "newer": lambda s: s.update(v=4), "settings": lambda s: s.update(dconf={DCONF: 5}), "settings surrogate": lambda s: s.update(dconf={"/x/": "\ud800"}),
            "cpu": lambda s: s.update(arch_files={"../x": {}}), "cpu files": lambda s: s.update(arch_files={"x86_64": []}),
            "cpu folder": lambda s: s["arch_files"]["x86_64"].update(d={"t": "d", "m": 0o700}), "cpu link": lambda s: s["arch_files"]["x86_64"].update({"data/now": a_file("x")}),
            "nested": lambda s: s.update(more=[[[[[[[[[[[]]]]]]]]]]])}
        for name, change in cases.items():
            state = a_state()
            change(state)
            with self.subTest(name):
                if state.get("state") == a_state()["state"] and name not in ("no id",):
                    try:                        # the rule itself, not the id that no longer fits
                        state["state"] = appdata.state_of({**state, "state": ""}, None).id
                    except Exception:
                        pass
                with self.assertRaises(BadRecord) as caught:
                    read(state)
                self.assertNotIn("notes", str(caught.exception))
                self.assertRaises(BadRecord, read, json.dumps(state).encode())

    def test_bodies(self) -> None:
        for body in (b"", b"{", b"null", b"[]", b"\xff\xfe", b"[" * 200_000, b'{"a":' * 50_000, b'{"v": NaN}', b"[" + b"9" * 5000 + b"]", b"[" + b"[]," * 5_000_000 + b"0]",
                     b" " * (records.MAX_BODY + 1), json.dumps(a_state()).encode()[:-5]):
            started = time.monotonic()
            self.assertRaises(BadRecord, read, body)
            self.assertLess(time.monotonic() - started, 2)
        self.assertRaises(BadRecord, read, json.dumps(a_state()).encode(), snapshot="0" * 32)

    def test_too_many_files(self) -> None:
        entry = {"t": "d", "m": 448}
        self.assertRaises(BadRecord, read, a_state() | {"files": {f"d{i}": entry for i in range(records.MAX_ENTRIES + 1)}})

    def test_small_records(self) -> None:
        for value in (None, [], 5, {}, a_head(manifest=[]), a_head(manifest=[[digest("a"), 1]] * 65), a_head(line="x"), a_head(line=["x"]), a_head(created="now"), a_head(sweep=[]),
                      a_head(sweep={"device": "d", "at": 1.5}), a_head(snapshot="1" * 31), a_head(device_name="\ud800"), a_head(bytes=True), a_head(owner=None)):
            self.assertRaises(BadRecord, records.read_head, value)
        for value in (None, {}, a_version(kept=None), a_version(seen="x"), a_version(picked=1), a_version(device="../x"), a_version(device=None), a_version(time=-1)):
            self.assertRaises(BadRecord, records.read_version, value)
        for check, value in ((records.read_mark, {}), (records.read_use, {"device": "", "at": 1}), (records.read_use, 5), (records.read_presence, {"apps": [""]}),
                             (records.read_presence, {"apps": "a"}), (records.read_devices, {}), (records.read_devices, [{"name": "x"}]), (records.read_blobs, [{"id": 5}]),
                             (records.read_sweep, {"device": "d", "at": True})):
            self.assertRaises(BadRecord, check, value)


class Fuzz(unittest.TestCase):
    """Records with anything anywhere: BadRecord or a result the rest of the code can work with."""
    ROUNDS = 6000

    @staticmethod
    def junk(rng: random.Random):
        deep: list = []
        for _ in range(rng.choice((3, 50, 5000))):
            deep = [deep]
        return rng.choice([None, True, False, 0, -1, 1, 2 ** 63, 10 ** 400, -(2 ** 70), 0.5, float("nan"), float("inf"), "", "\0", "\ud800", "..", "/", "a/../b", "x" * 300, "é" * 5000,
                           [], {}, [[]], [None], {"": None}, {"\ud800": 1}, {"t": "f"}, {"t": "l", "to": "/etc"}, {"t": "d", "m": -1}, deep, list(range(300)), "f", "l", "d", "db",
                           digest("x"), "1" * 32, [[digest("x"), 1, 0, 5]], b"bytes", (1, 2), {1: 2}, {"device": "d", "at": 1, "sure": 1}, object()])

    def mutate(self, rng: random.Random, value):
        """One or more places, however deep, become something else."""
        for _ in range(rng.choice((1, 1, 1, 2, 5))):
            places, stack = [], [value]
            while stack:
                one = stack.pop()
                for key in list(one) if isinstance(one, dict) else range(len(one)):
                    places.append((one, key))
                    if isinstance(one[key], (dict, list)) and len(places) < 2000:
                        stack.append(one[key])
            if not places:
                return value
            holder, key = rng.choice(places)
            what = rng.random()
            if what < 0.2:
                del holder[key]
            elif what < 0.4 and isinstance(holder, dict):
                with_name = rng.choice(["", "..", "/x", "//a%FF", "//a%41", "a\udcff", "\ud800", "a\0", "data/now/x", "data/new", "x" * 5000, "a/" * 100 + "b", 5, None, "t", "p", "large", "v", "state"])
                holder[with_name] = holder[key] if rng.random() < 0.5 else self.junk(rng)
            elif what < 0.5 and isinstance(holder, list):
                holder.insert(rng.randrange(len(holder) + 1), self.junk(rng))
            else:
                holder[key] = self.junk(rng)
        return value

    def test_mutated_records(self) -> None:
        rng, slowest, fine, makers = random.Random(20261213), 0.0, 0, [
            (a_state, read), (lambda: json.loads(records.write_state(NamesThatAreNoText().state())), read), (a_head, lambda v: records.read_head(v, owner=OWNER)), (a_version, records.read_version), (lambda: {"at": 5}, records.read_mark),
            (lambda: a_state()["used"], records.read_use), (lambda: {"device": "d", "at": 4}, records.read_sweep), (lambda: {"apps": ["a", "b"], "app_data": 3}, records.read_presence),
            (lambda: [{"device": "d", "name": "n", "class": "c", "last_seen_at": 4}] * 2, records.read_devices), (lambda: [{"id": digest("a")}], records.read_blobs)]
        for number in range(self.ROUNDS):
            make, check = makers[number % len(makers)]
            value = self.mutate(rng, copy.deepcopy(make()))
            if check is read and rng.random() < 0.7 and isinstance(value, dict):
                try:
                    value["state"] = appdata.state_of({**value, "state": ""}, None).id
                except Exception:
                    pass
            started = time.perf_counter()
            try:
                out = check(value)
            except BadRecord as error:
                self.assertNotIn("\ud800", str(error))
            else:
                fine += 1
                if check is read:
                    json.dumps(out, default=str).encode()
                    for arch in ("x86_64", None):
                        appdata.state_of(out, arch)
                    appdata.pieces(out), appdata.travels(out), appdata.view(out, "aarch64")
            slowest = max(slowest, time.perf_counter() - started)
            if number % 3 == 0:
                rows = {"head": (1, value, ""), f"version:{'4' * 32}": (1, self.mutate(rng, a_version()), ""), "said:x": (1, self.junk(rng), ""), "unsent:d": self.junk(rng)}
                records.read_zone(rows, owner=OWNER).bad
        self.assertLess(slowest, 0.5)
        self.assertGreater(fine, 100)

    def test_mutated_bytes(self) -> None:
        rng, body = random.Random(7), json.dumps(a_state(), sort_keys=True).encode()
        for _ in range(4000):
            raw = bytearray(body)
            for _ in range(rng.choice((1, 2, 8))):
                at = rng.randrange(len(raw))
                what = rng.random()
                if what < 0.5:
                    raw[at] = rng.randrange(256)
                elif what < 0.8:
                    del raw[at:at + rng.randrange(1, 40)]
                else:
                    raw[at:at] = rng.choice((b"[", b"{", b'"', b"\\ud800", b"\\u0000", b"9" * 5000, b"1e999", b"Infinity", b"null", b"-"))
            try:
                read(bytes(raw))
            except BadRecord:
                pass


if __name__ == "__main__":
    unittest.main()
