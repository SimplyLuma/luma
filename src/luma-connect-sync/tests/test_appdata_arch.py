# SPDX-License-Identifier: Apache-2.0
"""Native binaries in an app's data folder follow only devices with the same CPU (REVIEW row 13)."""
from __future__ import annotations

import os
import time
import unittest

from test_sync import Base

from luma_connect_sync import appdata


def elf(machine: int, body: bytes = b"") -> bytes:
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4], header[5] = 2, 1                       # 64-bit, little-endian
    header[18:20] = machine.to_bytes(2, "little")
    return bytes(header) + body


X86, ARM = 62, 183


class ArchTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.x86, self.arm = self.device("Dell"), self.device("Surface")
        pending = self.x86.account.begin_setup()
        self.x86.account.setup(pending.entropy)
        self.joined(self.x86, self.arm)
        self.x86.appdata.arch, self.arm.appdata.arch = "x86_64", "aarch64"
        self.tx, self.ta = self.x86.target("org.example.Player"), self.arm.target("org.example.Player")

    def write(self, folder, rel: str, data: bytes, mode: int = 0o644) -> None:
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.chmod(path, mode)

    def test_elf_header(self) -> None:
        self.assertEqual(appdata.elf_arch(elf(X86)), "x86_64")
        self.assertEqual(appdata.elf_arch(elf(ARM)), "aarch64")
        self.assertIsNone(appdata.elf_arch(b"#!/bin/sh\n" + bytes(20)))
        self.assertTrue(appdata.maybe_binary("plugins/libfx.so.2", 0o644))
        self.assertTrue(appdata.maybe_binary("bin/tool", 0o755))
        self.assertFalse(appdata.maybe_binary("notes.txt", 0o644))

    def test_each_cpu_keeps_its_own_build(self) -> None:
        self.write(self.tx.folder, "data/settings.ini", b"volume=7\n")
        self.write(self.tx.folder, "data/plugins/libfx.so", elf(X86, b"x86 build"))
        self.assertEqual(self.x86.appdata.sync_app(self.tx, quiet=True), "synced")
        # The ARM device gets the settings, never the x86 library.
        self.assertEqual(self.arm.appdata.sync_app(self.ta, quiet=True), "synced")
        self.assertEqual((self.ta.folder / "data/settings.ini").read_bytes(), b"volume=7\n")
        self.assertFalse((self.ta.folder / "data/plugins/libfx.so").exists())
        # It downloads its own build of the plugin; that goes out for ARM devices only.
        self.write(self.ta.folder, "data/plugins/libfx.so", elf(ARM, b"arm build"))
        self.assertEqual(self.arm.appdata.sync_app(self.ta, quiet=True), "synced")
        time.sleep(0.01)
        self.write(self.ta.folder, "data/settings.ini", b"volume=9\n")
        self.assertEqual(self.arm.appdata.sync_app(self.ta, quiet=True), "synced")
        self.assertEqual(self.x86.appdata.sync_app(self.tx, quiet=True), "synced")
        self.assertEqual((self.tx.folder / "data/settings.ini").read_bytes(), b"volume=9\n")
        self.assertEqual((self.tx.folder / "data/plugins/libfx.so").read_bytes(), elf(X86, b"x86 build"))
        # Stable: neither device has anything left to send.
        for device, target in ((self.x86, self.tx), (self.arm, self.ta)):
            self.assertFalse(device.appdata.local_changed(target, device.appdata.base_manifest(target)), device.name)
        self.assertEqual((self.ta.folder / "data/plugins/libfx.so").read_bytes(), elf(ARM, b"arm build"))

    def test_an_untagged_foreign_binary_is_never_written(self) -> None:
        # A manifest from a device that doesn't tell binaries apart yet: the ARM device keeps its own copy.
        self.write(self.tx.folder, "data/plugins/libfx.so", elf(X86, b"x86 build"))
        self.assertEqual(self.x86.appdata.sync_app(self.tx, quiet=True), "synced")
        head = self.x86.engine.get(self.tx.zone, "head")[1]
        manifest = self.arm.appdata.remote_manifest(self.ta, head)
        for entry in manifest["files"].values():
            entry.pop("arch", None)
        manifest["arch_files"] = {}
        manifest["state"] = appdata.state_of({**manifest, "state": ""}, None).id
        self.write(self.ta.folder, "data/plugins/libfx.so", elf(ARM, b"arm build"))
        self.arm.appdata.apply(self.ta, manifest)
        self.assertEqual((self.ta.folder / "data/plugins/libfx.so").read_bytes(), elf(ARM, b"arm build"))

    def test_a_same_cpu_update_arrives(self) -> None:
        other = self.device("Laptop")
        self.joined(self.x86, other)
        other.appdata.arch = "x86_64"
        to = other.target("org.example.Player")
        self.write(self.tx.folder, "data/plugins/libfx.so", elf(X86, b"v1"))
        self.assertEqual(self.x86.appdata.sync_app(self.tx, quiet=True), "synced")
        self.assertEqual(other.appdata.sync_app(to, quiet=True), "synced")
        self.assertEqual((to.folder / "data/plugins/libfx.so").read_bytes(), elf(X86, b"v1"))
        time.sleep(0.01)
        self.write(self.tx.folder, "data/plugins/libfx.so", elf(X86, b"v2"))
        self.assertEqual(self.x86.appdata.sync_app(self.tx, quiet=True), "synced")
        self.assertEqual(other.appdata.sync_app(to, quiet=True), "synced")
        self.assertEqual((to.folder / "data/plugins/libfx.so").read_bytes(), elf(X86, b"v2"))


if __name__ == "__main__":
    unittest.main()
