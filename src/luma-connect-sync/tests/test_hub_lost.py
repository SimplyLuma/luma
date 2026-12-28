# SPDX-License-Identifier: Apache-2.0
"""The Hub is back without anything of Connect Sync (a dead server): the devices keep all they have, one sets Sync up again,
the other joins by code with the new key, though both keys are the first of their account."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_files  # noqa: E402

ZONE = test_files.ZONE


class HubLostTests(test_files.FilesBase):
    def test_everything_comes_back_from_the_devices(self) -> None:
        photo = self.photo()
        self.store(self.fa, *photo)
        fb = self.second()
        fb.listing(ZONE, -1)
        self.a.engine.save("settings-shared", "theme", "dark")
        old = self.a.account.bundle()
        account = self.hub()
        for key, empty in (("zones", {}), ("devices", {}), ("joins", {})):
            self.assertIsInstance(account[key], dict)
            account[key] = empty
        account.update(epoch=0, rekey=False, seq=0)
        for name in ("recovery", "log", "statements"):
            if name in account:
                account[name] = type(account[name])() if account[name] is not None else None
        for device in (self.a, self.b):
            self.assertEqual(device.account.refresh(), "new", "not signed out, nothing thrown away: Sync waits to be set up")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.assertNotEqual(self.a.account.bundle().names, old.names)
        self.assertEqual(self.a.account.bundle().epoch, old.epoch)
        self.store(self.fa, *photo)
        self.a.engine.save("settings-shared", "theme", "light")
        self.joined(self.a, self.b)
        self.assertEqual(self.b.account.refresh(), "member")
        self.assertEqual(self.b.account.bundle().names, self.a.account.bundle().names, "the new key, not the one it had")
        self.fresh(fb)
        self.assertEqual([row["sha256"] for row in fb.listing(ZONE, -1)["items"]], [photo[0]])
        self.loads(fb, photo)
        self.b.engine.fetch("settings-shared")
        self.assertEqual(self.b.engine.get("settings-shared", "theme")[1], "light")


if __name__ == "__main__":
    unittest.main()
