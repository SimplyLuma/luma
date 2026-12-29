# SPDX-License-Identifier: Apache-2.0
"""A write's records have one sequence number at the Hub: a page that ends among them loses none."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from luma_connect_sync import engine  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402
from test_sync import Base  # noqa: E402


class WholeWriteTests(Base):
    def test_every_record_arrives(self) -> None:
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        for number, writes in enumerate(((1, 450), (199, 5), (200, 200, 1), (150, 150, 150), (1, 200, 200), (3, 198, 2, 200))):
            with self.subTest(writes):
                label, names = f"settings-{number}", set()
                for write, count in enumerate(writes):
                    values = {f"{write}-{i}": {"v": i} for i in range(count)}
                    b.engine.save_many(label, values)
                    names |= set(values)
                a.engine.refresh_zones()
                fetched = [name for name, _value, _writer in a.engine.fetch(label)]
                self.assertEqual(sorted(fetched), sorted(names), "each once")
                self.assertEqual(set(a.engine.all(label)), names)
                zone = a.engine.zone(label)["zone"]
                listed = [name for name, *_rest in a.engine.changes(zone, 0) if name]
                self.assertEqual(sorted(listed), sorted(names))
                a.engine.refresh_zones()
                self.assertEqual(a.engine.fetch(label), [])

    def test_a_large_write_is_cut_to_what_the_hub_takes(self) -> None:
        """A library of many photos: 256 records that together are more than the 2 MiB one request may have."""
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        values = {f"p:{i:02x}": {os.urandom(32).hex(): {"f": 1, "al": {os.urandom(16).hex(): 1}} for _ in range(200)} for i in range(256)}
        sent = []
        post = b.hub.post
        with mock.patch.object(b.hub, "post", side_effect=lambda path, body, **more: (sent.append(body), post(path, body, **more))[1]):
            answer = b.engine.save_many("photos-library", values)
        self.assertEqual(sum(saved for saved, _now in answer.values()), 256)
        writes = [body["records"] for body in sent if "records" in body]
        self.assertGreater(len(writes), 2)
        self.assertEqual(sorted(record["name"] for records in writes for record in records), sorted({record["name"] for records in writes for record in records}))
        self.assertGreater(sum(len(json.dumps(records)) for records in writes), 2 << 20)
        self.assertLess(max(len(json.dumps(records)) for records in writes), 2 << 20)
        a.engine.refresh_zones()
        a.engine.fetch("photos-library")
        self.assertTrue({name: row[1] for name, row in a.engine.all("photos-library").items()} == values)
        with mock.patch.object(engine, "MAX_REQUEST", 1 << 40), self.assertRaises(HubError):
            b.engine.save_many("photos-library", values)            # what happened before
        self.assertTrue(all(saved for saved, _now in b.engine.save_many("photos-library", {name: None for name in values}).values()))

    def missing(self):
        """a as an earlier version left it: it never saw the end of a long write, and has read on since."""
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        b.engine.save_many("passwords", {f"p{i}": {"v": i} for i in range(199)})
        b.engine.save_many("passwords", {f"q{i}": {"v": i} for i in range(5)})
        self.look_as_before(a)
        self.assertEqual(len(a.engine.all("passwords")), 200, "the earlier fault")
        return a, b

    def look(self, device) -> list[str]:
        device.engine.refresh_zones()
        return sorted(name for name, _value, _writer in device.engine.fetch("passwords"))

    def look_as_before(self, device) -> None:
        """The earlier version's: it kept no word of having read everything."""
        with mock.patch.object(engine, "whole_writes", lambda page: (page["records"], page["seq"])):
            self.look(device)
        device.local.delete(f"read_whole:{device.engine.zone('passwords')['zone']}")

    def test_what_was_missed_comes_once(self) -> None:
        a, _b = self.missing()
        self.assertEqual(self.look(a), ["q1", "q2", "q3", "q4"], "nothing that was known is said to have changed")
        self.assertEqual(len(a.engine.all("passwords")), 204)
        with mock.patch.object(a.engine.hub, "get", side_effect=a.engine.hub.get) as get:
            a.engine.refresh_zones()
            get.reset_mock()
            self.assertEqual(a.engine.fetch("passwords"), [])
            self.assertFalse([c for c in get.call_args_list if "after=0" in c.args[0]], "once, not at every look")

    def test_nothing_deleted_comes_back(self) -> None:
        a, b = self.missing()
        b.engine.save("passwords", "q1", None)                          # missed here, deleted there since
        b.engine.save("passwords", "p7", None)
        self.assertEqual(self.look(a)[:1], ["p7"])
        self.assertTrue(a.engine.save("passwords", "p3", None)[0])       # deleted here and sent
        gone = {"q1", "p7", "p3"}
        self.assertFalse(gone & set(a.engine.all("passwords")))
        self.look(b)
        self.assertFalse(gone & set(b.engine.all("passwords")))

    def test_a_deletion_on_its_way_is_not_undone(self) -> None:
        """Deleted in the store, not sent yet: a store goes by what a look says has changed and by the version it knew."""
        a, _b = self.missing()
        known = a.local.mirror(a.engine.zone("passwords")["zone"], "p9")
        self.assertNotIn("p9", self.look(a))
        self.assertEqual(a.local.mirror(a.engine.zone("passwords")["zone"], "p9"), known)
        self.assertTrue(a.engine.save("passwords", "p9", None)[0], "the deletion goes out without a conflict")
        self.look(a)
        self.assertNotIn("p9", a.engine.all("passwords"))

    def test_a_deletion_that_was_missed(self) -> None:
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        b.engine.save_many("passwords", {f"p{i}": {"v": i} for i in range(199)} | {"y": {"v": 0}, "z": {"v": 0}})
        self.look(a)
        b.engine.save_many("passwords", {f"p{i}": {"v": -i} for i in range(199)})
        b.engine.save_many("passwords", {"y": None, "z": None})
        self.look_as_before(a)
        left = {"y", "z"} & set(a.engine.all("passwords"))
        self.assertEqual(len(left), 1, "the earlier fault")
        self.assertEqual(self.look(a), sorted(left))
        self.assertFalse({"y", "z"} & set(a.engine.all("passwords")))

    def test_stopped_in_the_middle(self) -> None:
        a, _b = self.missing()
        a.engine.refresh_zones()
        with mock.patch.object(type(a.local), "set_token", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            a.engine.fetch("passwords")
        self.look(a)
        self.assertEqual(len(a.engine.all("passwords")), 204)

    def reads_again(self, device) -> bool:
        with mock.patch.object(device.engine.hub, "get", side_effect=device.engine.hub.get) as get:
            self.look(device)
        return any("after=0" in call.args[0] for call in get.call_args_list)

    def test_once_also_after_this_devices_own_changes(self) -> None:
        a, b = self.missing()
        self.assertTrue(self.reads_again(a))
        for i in range(3):
            a.engine.refresh_zones()
            a.engine.save("passwords", f"own{i}", {"v": i})
            self.assertFalse(self.reads_again(a))
            b.engine.save_many("passwords", {f"theirs{i}": {"v": i}})
            self.assertFalse(self.reads_again(a))

    def test_again_after_an_earlier_version_ran(self) -> None:
        """It moves the position but not the note."""
        a, b = self.missing()
        self.look(a)
        zone = a.engine.zone("passwords")["zone"]
        b.engine.save_many("passwords", {"later": {"v": 1}})
        with a.local.lock:
            a.local.db.execute("UPDATE tokens SET seq=seq+1 WHERE zone=?", (zone,))
        b.engine.save_many("passwords", {"last": {"v": 1}})
        self.assertTrue(self.reads_again(a))
        self.assertLessEqual({"later", "last"}, set(a.engine.all("passwords")))
        self.assertFalse(self.reads_again(a))

    def test_a_list_made_again_meanwhile(self) -> None:
        """Its versions start at 1 again: they are new all the same."""
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        b.engine.save_many("passwords", {f"p{i}": {"v": i} for i in range(160)})
        self.look(a)
        a.local.delete(f"read_whole:{a.engine.zone('passwords')['zone']}")      # as after an earlier version
        b.engine.delete_zone("passwords")
        b.engine.save_many("passwords", {f"p{i}": {"v": f"new {i}"} for i in range(160)})
        self.look(a)
        self.assertEqual(a.engine.all("passwords")["p7"][1], {"v": "new 7"})

    def test_a_short_list_is_not_read_again(self) -> None:
        a, b = self.device("a"), self.device("b")
        a.account.setup(os.urandom(32))
        self.joined(a, b)
        b.engine.save_many("passwords", {f"p{i}": {"v": i} for i in range(40)})
        self.look(a)
        a.local.delete(f"read_whole:{a.engine.zone('passwords')['zone']}")      # as after an earlier version
        with mock.patch.object(a.engine.hub, "get", side_effect=a.engine.hub.get) as get:
            self.look(a)
            self.assertFalse([c for c in get.call_args_list if "after=0" in c.args[0]])


if __name__ == "__main__":
    unittest.main()
