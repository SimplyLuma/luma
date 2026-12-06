# SPDX-License-Identifier: Apache-2.0
"""Layer guard: crafted bad and good layers, and the image readers."""

import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from luma_mods import layer_guard as guard
from luma_mods.layer_guard import Entry


def d(path, mode=0o755, uid=0, gid=0):
    return Entry(path, "d", mode, uid, gid)


def f(path, mode=0o644, uid=0, gid=0):
    return Entry(path, "f", mode, uid, gid)


BASE = guard.ListingBase([
    d("/usr"), d("/usr/bin"), d("/usr/share"), d("/usr/share/mime"), d("/usr/share/mime/packages"),
    d("/usr/share/glib-2.0"), d("/usr/share/glib-2.0/schemas"), d("/usr/share/icons"),
    d("/usr/share/icons/hicolor"), d("/usr/lib"), d("/usr/lib/fontconfig"), d("/usr/lib/fontconfig/cache"),
    Entry("/usr/sbin", "l", 0o777, 0, 0), f("/usr/bin/bash", 0o755), d("/etc"),
])
GOOD = [d("/usr"), d("/usr/bin"), f("/usr/bin/plasmashell", 0o755), d("/usr/share"), d("/usr/share/mime"),
        d("/usr/share/mime/packages"), f("/usr/share/mime/packages/kde.xml"), d("/usr/share/plasma"),
        d("/usr/share/icons"), d("/usr/share/icons/luma-plasma"), f("/usr/share/icons/luma-plasma/icon-theme.cache"),
        Entry("/usr/bin/kde-open", "l", 0o777, 0, 0), d("/usr/lib/extension-release.d"),
        f("/usr/lib/extension-release.d/extension-release.kde-plasma")]


def problems(*entries, declared=None):
    return guard.check(list(GOOD) + list(entries), BASE, declared)


class Rules(unittest.TestCase):
    def test_good_layer_passes(self):
        self.assertEqual(guard.check(GOOD, BASE), [])

    def test_0700_dir_over_base_is_refused(self):
        # The KDE Mod's /usr/share/mime: overlayfs takes a merged dir's mode from the top layer.
        found = guard.check([d("/usr"), d("/usr/share"), d("/usr/share/mime", 0o700)], BASE)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("/usr/share/mime: directory is 0:0 0700 here but 0:0 0755 in Luma"))

    def test_build_host_setgid_group_over_base_is_refused(self):
        found = guard.check([d("/usr", 0o2755, 0, 1003), d("/usr/bin", 0o2755, 0, 1003)], BASE)
        self.assertEqual([p.split(":")[0] for p in found], ["/usr", "/usr/bin"])
        self.assertIn("0:1003 2755", found[1])

    def test_new_setgid_dir_is_refused(self):
        found = problems(d("/usr/share/plasma/look", 0o2755, 0, 1003))
        self.assertEqual(found, ["/usr/share/plasma/look: setgid, owned by 0:1003 (2755), not declared by the Mod"])

    def test_world_writable_and_foreign_owner(self):
        self.assertIn("world-writable", problems(f("/usr/share/plasma/x", 0o666))[0])
        self.assertIn("owned by 1000:1000", problems(f("/usr/share/plasma/y", 0o644, 1000, 1000))[0])
        self.assertIn("world-writable", problems(d("/usr/share/plasma/t", 0o1777))[0])

    def test_setuid_only_when_declared_exactly(self):
        nic = f("/usr/libexec/lxc/lxc-user-nic", 0o4755)
        self.assertEqual(problems(nic), ["/usr/libexec/lxc/lxc-user-nic: setuid (4755), not declared by the Mod"])
        declared = guard.declared_modes({"special_modes": {nic.path: {"mode": "4755", "reason": "lxc"}}})
        self.assertEqual(problems(nic, declared=declared), [])
        other = guard.declared_modes({"special_modes": {nic.path: "4711"}})
        self.assertEqual(len(problems(nic, declared=other)), 1)
        utempter = f("/usr/libexec/utempter/utempter", 0o2711, 0, 22)
        self.assertEqual(problems(utempter, declared=guard.declared_modes(
            {"special_modes": {utempter.path: {"mode": "2711", "gid": 22}}})), [])

    def test_base_dir_change_cannot_be_declared(self):
        declared = guard.declared_modes({"special_modes": {"/usr/share/mime": "0700"}})
        self.assertEqual(len(guard.check([d("/usr/share/mime", 0o700)], BASE, declared)), 1)

    def test_directory_over_base_symlink_is_refused(self):
        found = problems(d("/usr/sbin"), f("/usr/sbin/tool", 0o755))
        self.assertEqual(found, ["/usr/sbin: a directory here would hide Luma's symlink"])
        self.assertEqual(problems(Entry("/usr/bin", "l", 0o777, 0, 0)),
                         ["/usr/bin: a symlink here would hide Luma's directory"])

    def test_device_node_is_refused(self):
        self.assertIn("device node", problems(Entry("/usr/bin/bash", "c", 0, 0, 0))[0])

    def test_mime_database_is_refused_package_xml_is_not(self):
        found = problems(f("/usr/share/mime/mime.cache"), f("/usr/share/mime/globs2"),
                         d("/usr/share/mime/application"), f("/usr/share/mime/application/x-kde.xml"))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("/usr/share/mime/mime.cache and 3 more files: generated cache"))
        self.assertIn("update-mime-database", found[0])
        self.assertEqual(len(problems(f("/usr/share/mime/packages/sub/x.xml"))), 1)

    def test_other_generated_caches(self):
        cases = {"/usr/share/glib-2.0/schemas/gschemas.compiled": "glib-compile-schemas",
                 "/usr/share/icons/hicolor/icon-theme.cache": "gtk-update-icon-cache",
                 "/etc/ld.so.cache": "ldconfig",
                 "/usr/lib/fontconfig/cache/0123-le64.cache-9": "fc-cache",
                 "/usr/share/fonts/noto/fonts.cache-9": "fc-cache",
                 "/usr/share/applications/mimeinfo.cache": "update-desktop-database",
                 "/usr/lib64/gio/modules/giomodule.cache": "gio-querymodules",
                 "/usr/lib64/gdk-pixbuf-2.0/2.10.0/loaders.cache": "gdk-pixbuf-query-loaders"}
        for path, tool in cases.items():
            found = guard.check([f(path)], BASE)
            self.assertEqual(len(found), 1, path)
            self.assertTrue(found[0].startswith(path) and tool in found[0], found)

    def test_a_mods_own_icon_theme_and_schema_prefix_may_carry_caches(self):
        self.assertEqual(guard.check([f("/usr/share/icons/luma-plasma/icon-theme.cache"),
                                      f("/usr/share/luma-plasma/glib-2.0/schemas/gschemas.compiled")], BASE), [])

    def test_listing_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "base.listing")
            with open(path, "w") as out:
                guard.write_listing(BASE.entries.values(), out)
            self.assertEqual(guard.ListingBase.load(path).entries, BASE.entries)


def tree(root: Path) -> Path:
    """A KDE-style layer with the agent-5 defects: 0700 mime dir, setgid group dir, mime cache, compiled schemas."""
    for directory in ("usr/share/mime/packages", "usr/share/glib-2.0/schemas", "usr/bin", "usr/share/plasma",
                      "usr/lib/extension-release.d"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "usr/share/mime/packages/kde.xml").write_text("<x/>")
    (root / "usr/share/mime/mime.cache").write_text("cache")
    (root / "usr/share/glib-2.0/schemas/gschemas.compiled").write_text("gvdb")
    (root / "usr/bin/plasmashell").write_text("elf")
    for index in range(400):  # a directory larger than one block
        (root / f"usr/share/plasma/look-and-feel-file-{index:04}.qml").write_text(str(index))
    (root / "usr/lib/extension-release.d/extension-release.kde").write_text("ID=_any\n")
    os.chmod(root / "usr/share/mime", 0o700)
    return root


@unittest.skipUnless(shutil.which("mksquashfs"), "needs squashfs-tools")
class Squashfs(unittest.TestCase):
    def build(self, directory, pseudo="", comp="gzip", root=None):
        # -all-root would also override the pseudo file's owners.
        image = Path(directory, f"layer-{comp}.raw")
        args = ["mksquashfs", str(root or tree(Path(directory, "tree"))), str(image), "-noappend", "-quiet", "-no-progress",
                "-no-xattrs", "-comp", comp] + ([] if pseudo else ["-all-root"])
        if pseudo:
            Path(directory, "pseudo").write_text(pseudo)
            args += ["-pf", str(Path(directory, "pseudo"))]
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL, env={**os.environ, "SOURCE_DATE_EPOCH": "0"})
        return image

    def test_bad_layer_is_refused_by_path(self):
        with tempfile.TemporaryDirectory() as directory:
            image = self.build(directory, '"/usr/share/mime" m 700 0 0\n"/usr/bin" m 2755 0 1003\n'
                                          '"/usr/share/plasma" m 2755 0 1003\n"/usr/bin/su2" c 4755 0 0 1 3\n')
            entries = guard.read_layer(image)
            self.assertIn(Entry("/usr/share/mime", "d", 0o700, 0, 0), entries)
            self.assertIn(Entry("/usr/bin", "d", 0o2755, 0, 1003), entries)
            self.assertEqual(len([e for e in entries if e.path.startswith("/usr/share/plasma/")]), 400)
            found = guard.check(entries, BASE)
            self.assertTrue(any(p.startswith("/usr/share/mime: directory is 0:0 0700") for p in found), found)
            self.assertTrue(any(p.startswith("/usr/bin: directory is 0:1003 2755") for p in found), found)
            self.assertIn("/usr/share/plasma: setgid, owned by 0:1003 (2755), not declared by the Mod", found)
            self.assertTrue(any(p.startswith("/usr/bin/su2: device node") for p in found), found)
            self.assertTrue(any(p.startswith("/usr/share/mime/mime.cache: generated cache") for p in found), found)
            self.assertTrue(any(p.startswith("/usr/share/glib-2.0/schemas/gschemas.compiled:") for p in found))

    def test_fixed_layer_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tree(Path(directory, "tree"))
            os.chmod(root / "usr/share/mime", 0o755)
            os.unlink(root / "usr/share/mime/mime.cache")
            os.unlink(root / "usr/share/glib-2.0/schemas/gschemas.compiled")
            for comp in ("gzip", "xz") + (("zstd",) if _has_zstd() else ()):
                self.assertEqual(guard.check_layer(self.build(directory, comp=comp, root=root), BASE), [], comp)

    def test_gpt_disk_image(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = self.build(directory).read_bytes()
            disk = bytearray(1 << 20)
            disk[512:520] = b"EFI PART"
            struct.pack_into("<QII", disk, 512 + 72, 2, 128, 128)
            struct.pack_into("<16s16sQQ", disk, 1024, b"\1" * 16, b"\2" * 16, 2048, 2047 + (len(fs) + 511) // 512)
            image = Path(directory, "disk.raw")
            image.write_bytes(bytes(disk) + fs + bytes(-len(fs) % 512))
            self.assertIn(Entry("/usr/share/mime", "d", 0o700, 0, 0), guard.read_layer(image))

    def test_truncated_image_is_a_layer_error(self):
        with tempfile.TemporaryDirectory() as directory:
            image = self.build(directory)
            Path(directory, "cut.raw").write_bytes(image.read_bytes()[:2000])
            with self.assertRaises(guard.LayerError):
                guard.read_layer(Path(directory, "cut.raw"))


def _has_zstd():
    try:
        from compression import zstd  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(shutil.which("mkfs.erofs"), "needs erofs-utils")
class Erofs(unittest.TestCase):
    def test_reader_and_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tree(Path(directory, "tree"))
            os.chmod(root / "usr/share/plasma", 0o2755)
            for options in ([], ["-zlz4hc"], ["-Eforce-inode-extended"]):
                image = Path(directory, "layer.raw")
                subprocess.run(["mkfs.erofs", "-d0", "-x-1", "--all-root", *options, str(image), str(root)],
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                entries = guard.read_layer(image)
                self.assertIn(Entry("/usr/share/mime", "d", 0o700, 0, 0), entries)
                self.assertEqual(len([e for e in entries if e.path.startswith("/usr/share/plasma/")]), 400)
                found = guard.check(entries, BASE)
                self.assertTrue(any(p.startswith("/usr/share/mime: directory is 0:0 0700") for p in found))
                self.assertIn("/usr/share/plasma: setgid (2755), not declared by the Mod", found)


class Directory(unittest.TestCase):
    def test_directory_layer_and_root_base(self):
        with tempfile.TemporaryDirectory() as directory:
            layer = tree(Path(directory, "layer"))
            base = Path(directory, "base")
            (base / "usr/share/mime").mkdir(parents=True)
            entries = {e.path: e for e in guard.read_layer(layer)}
            self.assertEqual(entries["/usr/share/mime"].mode, 0o700)
            found = guard.check(entries.values(), guard.RootBase(base))
            uid, gid = os.getuid(), os.getgid()
            self.assertTrue(any(p.startswith(f"/usr/share/mime: directory is {uid}:{gid} 0700") for p in found))


if __name__ == "__main__":
    unittest.main()
