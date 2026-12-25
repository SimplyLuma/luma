# SPDX-License-Identifier: Apache-2.0
"""Exercise firmware mapping with synthetic LP metadata and mocked mounts."""
import hashlib
import importlib.machinery
import importlib.util
from pathlib import Path
import os
import struct
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader(
    "titan_fw", str(Path(__file__).with_name("luma-titan2e-connsys-fw"))
)
fw = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(fw)

A = [(8192 * 512, 2048 * 512), (1024 * 512, 128 * 512)]
B = [A[0], (1024 * 512, 64 * 512)]


def seal(header, tables):
    """Give an LP header its size, table size and checksums."""
    struct.pack_into("<I", header, 8, 128)
    struct.pack_into("<I", header, 44, len(tables))
    header[48:80] = hashlib.sha256(tables).digest()
    header[12:44] = bytes(32)
    header[12:44] = hashlib.sha256(header[:128]).digest()


class VendorTest(unittest.TestCase):
    def test_parser_and_boundary(self):
        # A minimal LP header and two linear extents. The second is physically earlier.
        with tempfile.NamedTemporaryFile() as f:
            f.seek(4096)
            f.write(struct.pack("<II32sI", 0x616C4467, 52, b"", 65536))
            header = bytearray(128)
            struct.pack_into("<I", header, 0, 0x414C5030)
            struct.pack_into("<IIIIII", header, 80, 0, 1, 52, 52, 2, 24)
            tables = bytearray(100)
            struct.pack_into("<36sIIII", tables, 0, b"vendor_a", 1, 0, 2, 0)
            struct.pack_into("<QIQI", tables, 52, 2, 0, 96, 0)
            struct.pack_into("<QIQI", tables, 76, 1, 0, 64, 0)

            def write(sealed=True):
                if sealed:
                    seal(header, tables)
                f.seek(3 * 4096)
                f.write(header + tables)
                f.flush()

            write()
            f.seek(96 * 512)
            f.write(b"A" * 1024)
            f.seek(64 * 512)
            f.write(b"B" * 512)
            f.flush()
            ext = fw.lp_extents(f.name, "vendor_a")
            self.assertEqual(ext, [(96 * 512, 1024), (64 * 512, 512)])
            table = fw.linear_table(ext, 98 * 512, "8:5")
            data = bytearray()
            for row in table.splitlines():
                s, n, kind, dev, off = row.split()
                self.assertEqual(int(s) * 512, len(data))
                f.seek(int(off) * 512)
                data.extend(f.read(int(n) * 512))
            self.assertEqual(data[1019:1029], b"AAAAABBBBB")

            # Reject another device, zero-fill targets and out-of-bounds runs.
            good = bytes(header), bytes(tables)
            for offset, value in ((76 + 20, 1), (76 + 8, 1), (44, 3)):
                struct.pack_into("<I", tables, offset, value)
                write()
                with self.assertRaises(RuntimeError):
                    fw.lp_extents(f.name, "vendor_a")
                tables[:] = good[1]

            # Reject partition entries that are too small or past the tables.
            for offset, value in ((84, 3), (88, 0)):
                struct.pack_into("<I", header, offset, value)
                write()
                with self.assertRaises(RuntimeError):
                    fw.lp_extents(f.name, "vendor_a")
                header[:] = good[0]

            # Damage without matching checksums: a size, a table position, a
            # moved run and a name that is not UTF-8.
            for block, offset, value in (
                (header, 8, 0xFFFFFFF0),
                (header, 44, 0xFFFFFFF0),
                (header, 80, 8),
                (tables, 76 + 12, 8),
                (tables, 0, 0xFFFFFFFF),
            ):
                struct.pack_into("<I", block, offset, value)
                write(sealed=False)
                with self.assertRaises(RuntimeError):
                    fw.lp_extents(f.name, "vendor_a")
                header[:], tables[:] = good
            write()
            self.assertEqual(fw.lp_extents(f.name, "vendor_a"), ext)

    def test_lp_order(self):
        for ext, tail in ((A, 128), (B, 64)):
            self.assertEqual(
                fw.linear_table(ext, 8 * 1024**2, "8:5"),
                f"0 2048 linear 8:5 8192\n2048 {tail} linear 8:5 1024",
            )

    def test_invalid_ranges(self):
        for e in [
            [],
            [(512, 0)],
            [(0, 512)],
            [(512, 511)],
            [(1, 512)],
            [(512, 1024)],
            [(-512, 512)],
            [(512, 512), (512, 512)],
        ]:
            with self.assertRaises(RuntimeError):
                fw.linear_table(e, 1024, "8:5")

    def test_single_extent_unchanged(self):
        with (
            patch.object(fw, "lp_extents", return_value=[A[0]]),
            patch.object(fw, "mount_ro") as mount,
        ):
            fw.vendor_mount()
            mount.assert_called_once_with(
                os.path.join(fw.BYNAME, "super"), ("erofs", "ext4"), *A[0]
            )

    def test_mount_and_cleanup(self):
        for success in [True, False]:
            with (
                patch.object(fw, "lp_extents", return_value=A),
                patch.object(
                    fw.subprocess, "check_output", return_value=str(8 * 1024**2)
                ),
                patch.object(
                    fw.os,
                    "stat",
                    return_value=SimpleNamespace(st_rdev=os.makedev(8, 5)),
                ),
                patch.object(fw.subprocess, "run") as run,
                patch.object(fw, "mount_ro") as mount,
            ):
                if success:
                    mount.return_value = ("loop", "mnt")
                    self.assertEqual(fw.vendor_mount(), ("loop", "mnt"))
                else:
                    mount.side_effect = RuntimeError("mount failed")
                    with self.assertRaises(RuntimeError):
                        fw.vendor_mount()
                create, remove = [c.args[0] for c in run.call_args_list]
                self.assertEqual(create[:2], ["dmsetup", "create"])
                self.assertIn("--readonly", create)
                self.assertEqual(
                    remove,
                    ["dmsetup", "remove", "--deferred", create[2]],
                )
                mount.assert_called_once_with(
                    "/dev/mapper/" + create[2], ("erofs", "ext4")
                )

    def test_cleanup_retry(self):
        with (
            patch.object(fw.subprocess, "check_output", return_value=str(8 * 1024**2)),
            patch.object(
                fw.os, "stat", return_value=SimpleNamespace(st_rdev=os.makedev(8, 5))
            ),
            patch.object(
                fw.subprocess,
                "run",
                side_effect=[None, subprocess.CalledProcessError(1, "dmsetup"), None],
            ) as run,
            patch.object(fw, "mount_ro", return_value=("loop", "mnt")),
            patch.object(fw, "umount") as umount,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                fw.mount_fragmented_vendor("super", A)
            umount.assert_called_once_with("loop", "mnt")
            self.assertEqual(
                run.call_args_list[-1].args[0],
                ["dmsetup", "remove", run.call_args_list[0].args[0][2]],
            )

    def test_create_error_does_not_delete_existing_mapping(self):
        with (
            patch.object(fw.subprocess, "check_output", return_value=str(8 * 1024**2)),
            patch.object(
                fw.os, "stat", return_value=SimpleNamespace(st_rdev=os.makedev(8, 5))
            ),
            patch.object(
                fw.subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, "dmsetup"),
            ) as run,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                fw.mount_fragmented_vendor("super", A)
            self.assertEqual(run.call_count, 1)

    def test_missing_partition(self):
        with patch.object(fw, "lp_extents", return_value=[]):
            with self.assertRaises(RuntimeError):
                fw.vendor_mount()


if __name__ == "__main__":
    unittest.main()
