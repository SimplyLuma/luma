# SPDX-License-Identifier: Apache-2.0
"""Review 3: accounts on one device, over the update from 9723d6d8 (run for real, LUMA_97) to this tree, and back."""
from __future__ import annotations
import importlib, importlib.util, os, sys, types, unittest
from pathlib import Path
import fcntl, shutil
for _n, _name in enumerate(("F_SEAL_WRITE", "F_SEAL_SHRINK", "F_SEAL_GROW", "F_SEAL_SEAL", "F_ADD_SEALS", "F_GET_SEALS")):
    if not hasattr(fcntl, _name):
        setattr(fcntl, _name, 1 << _n)        # macOS: only so that the modules load
import test_device_data as new_tests
from app_state_files import package
from review3_rig import TREES

APP = new_tests.APP
if shutil.which("gpg") is None:
    import apps_harness
    from unittest import mock as _mock

    class _Gpg:                         # the publishers of apps that use the API: nothing here needs them
        def new_key(self, *_a, **_k):
            return {"primary": "A" * 40, "signing": "A" * 40}

        def __getattr__(self, _name):
            return lambda *_a, **_k: b""
    apps_harness.kit.Gpg = _Gpg
    apps_harness.AppsBase.publish = lambda *_a, **_k: None


def older():
    """tests/test_device_data.py of 9723d6d8 with its own luma_connect_sync, beside this tree's."""
    if "older_device_data_tests" not in sys.modules:
        name = package(TREES["97"]).appdata.__name__.split(".")[0]
        text = Path(TREES["97"], "tests/test_device_data.py").read_text().replace("from luma_connect_sync", f"from {name}").replace("import luma_connect_sync", f"import {name}")
        text = text.replace('"luma_connect_sync.', f'"{name}.')
        module = types.ModuleType("older_device_data_tests")
        module.__file__ = new_tests.__file__
        sys.modules[module.__name__] = module
        exec(compile(text, "older_device_data_tests", "exec"), module.__dict__)
    return sys.modules["older_device_data_tests"]


class Update(unittest.TestCase):
    def setUp(self) -> None:
        self.old, self.new = older().DeviceDataTests("run"), new_tests.DeviceDataTests("run")
        for case in (self.old, self.new):
            type(case).setUpClass()
            self.addCleanup(type(case).tearDownClass)
            self.addCleanup(case.doCleanups)
            case.setUp()
            self.addCleanup(case.tearDown)
        for key in ("root", "url", "home", "installed", "portal", "keyring", "nm", "account", "other", "members", "hub", "server"):
            if hasattr(self.old, key) and key not in ("server", "hub"):
                setattr(self.new, key, getattr(self.old, key))
        for key in ("HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            os.environ[key] = os.environ[key].replace(os.environ["HOME"], str(self.old.home)) if key == "HOME" else \
                str(self.old.home / {"XDG_DATA_HOME": ".local/share", "XDG_STATE_HOME": ".local/state"}[key])
        os.environ["LUMA_CONNECT_SYNC_KEYSTORE"] = f"file:{self.old.home / 'keys'}"
        self.A, self.B, self.case = self.old.account, self.old.other, self.old

    def cycle(self, count=3) -> None:
        for _ in range(count):
            self.case.sync.recheck = True
            self.case.sync.cycle()

    def to(self, case) -> None:
        self.case = case

    def row(self) -> dict:
        return {key: self.case.sync.appdata.info(APP).get(key) for key in ("state", "reason")}

    def test_update_while_another_account_is_signed_in(self):
        """Back on the own account after the update, this app never syncs again ("local_only"), with no reason said."""
        self.case.file("f1", "a1"); self.case.sign_in(self.A); self.cycle()
        self.case.sign_in(self.B); self.cycle()
        self.to(self.new)
        self.case.sign_in(self.A); self.cycle()
        self.case.file("f1", "a2"); self.cycle()
        self.assertEqual(self.row()["state"], "synced")

    def test_control_without_an_update(self):
        self.to(self.new)
        self.case.file("f1", "a1"); self.case.sign_in(self.A); self.cycle()
        self.case.sign_in(self.B); self.cycle()
        self.case.sign_in(self.A); self.cycle()
        self.case.file("f1", "a2"); self.cycle()
        self.assertEqual(self.row()["state"], "synced")

    def test_update_while_signed_out(self):
        """Signed out, updated, signed in to the same account again."""
        self.case.file("f1", "a1"); self.case.sign_in(self.A); self.cycle()
        self.to(self.new)
        self.case.file("f1", "a2"); self.case.sign_in(self.A); self.cycle()
        self.assertEqual(self.row()["state"], "synced")
        self.assertEqual(self.case.file("f1"), "a2")

    def test_another_account_sees_no_versions(self):
        """B, signed in on this device, sees (and can send to its own account) the copies of A's files."""
        self.to(self.new)
        self.case.file("f1", "a secret"); self.case.sign_in(self.A); self.cycle()
        self.case.sign_in(self.B); self.cycle(); self.case.file("f1", "made under b")
        self.case.sign_in(self.A); self.cycle()
        rows = self.case.sync.appdata.versions(APP)
        self.case.sign_in(self.B); self.cycle()
        self.assertEqual([row for row in self.case.sync.appdata.versions(APP)], [], f"A saw {len(rows)}")


if __name__ == "__main__":
    unittest.main()
