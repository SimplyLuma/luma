# SPDX-License-Identifier: Apache-2.0
"""A write's records have one sequence number at the Hub: a page that ends among them loses none."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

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


if __name__ == "__main__":
    unittest.main()
