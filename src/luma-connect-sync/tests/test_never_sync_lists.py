# SPDX-License-Identifier: Apache-2.0
"""What never syncs, as released. Changing it can delete files on devices that aren't updated yet.

A name added: the updated device passes such files on as the account has them (appdata.left_out), so nobody deletes theirs.
That holds only for versions that have left_out: one before it drops them, and devices with a shorter list then delete theirs.
A name removed: the updated device starts to sync such files, an older one drops them from the account again, and the
updated device reads that as a deletion and deletes its own.

Change a list only when no device of an account can have a version from before left_out any more, and change it here too.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_connect_sync import appdata, apptargets  # noqa: E402

RELEASED = {"every app": ["*-shm", "*.lock", "*.pid", "*.sock", ".cache", ".config/pulse/cookie", ".flatpak-info", ".ld.so",
               ".local/state/darkroom/recovery", ".local/state/luma/windows", ".luma-sync-*", "Code Cache", "Cookies",
               "Cookies-journal", "Crashpad", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "GPUCache",
               "GrShaderCache", "LOCK", "Network Persistent State", "Service Worker", "Session Storage",
               "ShaderCache", "Singleton*", "TransportSecurity", "Trust Tokens", "Trust Tokens-journal",
               "blob_storage", "cache", "config/pulse/cookie", "keyrings", "launcher_accounts_microsoft_store.json",
               "launcher_msa_credentials*", "lock", "machine-id", "mesa_shader_cache*", "shader-cache", "tmp"],
 "top only": [".cache", "cache", "tmp"],
 "org.projectluma.Streamy": ["fake"]}


class NeverSyncLists(unittest.TestCase):
    def test_as_released(self) -> None:
        with mock.patch.object(apptargets, "DATA_DIRS", [Path(appdata.__file__).resolve().parents[1] / "data" / "sync"]):
            now = {"every app": sorted(set(appdata.excludes())), "top only": sorted(appdata.TOP_ONLY),
                   **{spec["id"]: sorted(spec["exclude"]) for spec in appdata.native_apps() if spec["exclude"]}}
        for name in sorted({*now, *RELEASED}):
            with self.subTest(name):
                self.assertEqual(now.get(name, []), RELEASED.get(name, []), __doc__)

    def test_a_log_is_never_listed_without_its_database(self) -> None:
        """The database would sync without its newest writes, or beside another state's log. A -shm holds nothing."""
        for name, patterns in RELEASED.items():
            for pattern in patterns:
                if pattern.endswith(("-wal", "-journal")):
                    self.assertIn(pattern.rpartition("-")[0], patterns, name)


if __name__ == "__main__":
    unittest.main()
