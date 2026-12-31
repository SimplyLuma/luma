# SPDX-License-Identifier: Apache-2.0
"""After staging, the staged release brings GRUB's hidden menu up to date; that
never stops an update. One that GRUB could not start is not staged."""

from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock

import fakes
from fakes import commit, graph_doc, release
from luma_update import bootmenu


class Command(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root)

    def carry(self, *paths):
        for path in paths:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text("x\n")

    def test_release_without_the_helper_or_piece_is_left_to_itself(self):
        self.assertIsNone(bootmenu.command(self.root))
        self.carry(bootmenu.HELPER)
        self.assertIsNone(bootmenu.command(self.root))
        self.assertIsNone(bootmenu.refresh(self.root, run=lambda *a, **k: self.fail("ran")))

    def test_staged_release_helper_runs_in_a_private_mount_namespace(self):
        self.carry(bootmenu.HELPER, bootmenu.PIECE)
        argv = bootmenu.command(self.root)
        self.assertEqual(argv[:2], ["systemd-run", "--wait"])
        self.assertIn("MountFlags=slave", argv)
        self.assertIn(str(self.root / bootmenu.HELPER), argv)
        # SELinux: the message bus takes no pipe from a system service.
        self.assertNotIn("--pipe", argv)
        self.assertIn("SyslogIdentifier=luma-boot-hidden-menu", argv)
        self.assertEqual(argv[argv.index("--source") + 1], str(self.root / bootmenu.PIECE))

    def test_helper_failure_is_reported(self):
        self.carry(bootmenu.HELPER, bootmenu.PIECE)
        done = subprocess.CompletedProcess([], 1, "luma-boot-hidden-menu: could not change x\n", "")
        with self.assertRaisesRegex(RuntimeError, "exited 1: luma-boot-hidden-menu: could not change x"):
            bootmenu.refresh(self.root, run=lambda *a, **k: done)
        silent = subprocess.CompletedProcess([], 1, "", "")
        with self.assertRaisesRegex(RuntimeError, "exited 1: see luma-boot-hidden-menu in the journal"):
            bootmenu.refresh(self.root, run=lambda *a, **k: silent)
        ok = subprocess.CompletedProcess([], 0, "", "")
        self.assertIn("up to date", bootmenu.refresh(self.root, run=lambda *a, **k: ok))


class BootFolder(unittest.TestCase):
    """/boot as a folder of the root file system (one directory tree here)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for directory in ("boot/grub2", "boot/loader/entries", "ostree/repo"):
            (self.root / directory).mkdir(parents=True)
        (self.root / "boot/grub2/grub.cfg").write_text("x\n")
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=(hd0,gpt2)/boot/ostree/luma-abc/vmlinuz rw\n")
        self.config = self.root / "ostree/repo/config"
        self.config.write_text("[core]\nmode=bare\n\n[sysroot]\nreadonly=true\n")

    def unprepared(self):
        return bootmenu.unprepared(self.root / "boot", self.root, self.cmdline)

    def test_only_without_the_prefix(self):
        self.assertTrue(self.unprepared())
        self.config.write_text(self.config.read_text() + "bootprefix=true\n")
        self.assertFalse(self.unprepared())
        self.config.write_text("not a key file")
        self.assertTrue(self.unprepared())

    def test_a_computer_that_does_not_start_that_way(self):
        (self.root / "boot/grub2/grub.cfg").unlink()
        self.assertFalse(self.unprepared())

    def test_only_where_grub_started_it_from_that_folder(self):
        for line in ("BOOT_IMAGE=(hd0,gpt2)/ostree/luma-abc/vmlinuz rw", "ostree=aboot androidboot.slot_suffix=_a rw",
                     "initrd=\\ostree\\luma-abc\\initramfs.img rw"):
            self.cmdline.write_text(line + "\n")
            self.assertFalse(self.unprepared(), line)

    def test_boot_of_its_own_or_not_with_the_prefix_or_not(self):
        real = Path.stat

        def separate(path, **kwargs):
            result = real(path, **kwargs)
            if path != self.root / "boot":
                return result
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        without = self.config.read_text()
        for own_boot, prefix, held in ((True, False, False), (True, True, False), (False, True, False),
                                       (False, False, True)):
            with self.subTest(own_boot=own_boot, prefix=prefix):
                self.config.write_text(without + ("bootprefix=true\n" if prefix else ""))
                with unittest.mock.patch.object(Path, "stat", separate if own_boot else real):
                    self.assertEqual(self.unprepared(), held)


class Staging(unittest.TestCase):
    def setUp(self):
        self.rig = fakes.Rig()
        self.backend = self.rig.backend
        self.rig.publish(graph_doc([release("1.0.0", 1), release("1.0.1", 2)]))

    def tearDown(self):
        self.rig.close()

    def test_staged_release_refreshes_the_menu(self):
        engine = self.rig.engine()
        engine.automatic()
        self.assertEqual(self.backend.boot_menu_calls, [commit(2)])
        self.assertEqual(engine.status().state, "staged")

    def test_a_failed_refresh_never_stops_the_update(self):
        self.backend.boot_menu_fail_with = RuntimeError("luma-boot-hidden-menu exited 1")
        engine = self.rig.engine()
        with self.assertLogs("luma-update", level="WARNING") as logs:
            engine.automatic()
        status = engine.status()
        self.assertEqual((status.state, status.staged_commit), ("staged", commit(2)))
        self.assertNotIn(("cleanup",), self.backend.calls)
        self.assertTrue(any("retries at boot" in line for line in logs.output))

    def test_the_boot_entries_are_prepared_before_anything_is_staged(self):
        self.backend.boot_unprepared = True
        engine = self.rig.engine()
        engine.automatic()
        self.assertEqual((self.backend.boot_prepare_calls, engine.status().state), (1, "staged"))

    def test_an_update_that_could_not_start_is_held_back(self):
        self.backend.boot_unprepared, self.backend.boot_prepare_works = True, False
        engine = self.rig.engine()
        engine.automatic()
        status = engine.status()
        self.assertEqual((status.staged_commit, status.last_error_class), ("", "boot-entries"))
        self.assertIn("held back", status.last_error)
        self.assertEqual([call for call in self.backend.calls if call[0] == "update"], [])


if __name__ == "__main__":
    unittest.main()
