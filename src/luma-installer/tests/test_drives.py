# SPDX-License-Identifier: Apache-2.0
"""Drives and every visible folder for the applications Luma runs (ADR-052, Amendment 3)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_permissions, closure_launcher, drives, permission_views
from luma_installer.app_permissions import MemoryStore, Permissions
from luma_installer.drives import Mount

APP = "org.projectluma.Installed.deb-player-0123456789ab"
HOME = "/var/home/sam"
SOURCE = str(Path(permission_views.__file__).resolve().parent.parent)
TREE = "/root/ostree/deploy/luma"
SYSTEM = [Mount("/", "0:30", "/", "overlay"), Mount("/sysroot", "0:40", "/root", "btrfs"),
          Mount("/etc", "0:40", TREE + "/deploy/a.0/etc", "btrfs"), Mount("/var", "0:40", TREE + "/var", "btrfs"),
          Mount("/boot", "252:2", "/", "ext4"), Mount("/boot/efi", "252:1", "/", "vfat"),
          Mount("/run", "0:25", "/", "tmpfs")]


def places(*extra, fstab=()):
    with mock.patch.object(drives, "_other_homes", return_value=["/var/home/alex"]), \
            mock.patch.object(drives.os.path, "isdir", return_value=True), \
            mock.patch.object(drives.os.path, "realpath", side_effect=lambda path: path):
        return drives.places(HOME, [*SYSTEM, *extra], list(fstab), standard=("/run/media", "/var/mnt"))


class Places(unittest.TestCase):
    def test_mount_table_names(self):
        with tempfile.TemporaryDirectory() as root:
            table = Path(root, "mountinfo")
            table.write_text("36 35 8:17 / /run/media/sam/Données\\0402 rw shared:1 - ext4 /dev/sdb1 rw\n"
                             "37 35 0:5 / /dev rw - devtmpfs devtmpfs rw\n", encoding="utf-8")
            self.assertEqual(drives.mounts(str(table))[0], Mount("/run/media/sam/Données 2", "8:17", "/", "ext4"))
            table.write_text("# note\nLABEL=G /var/games2 ext4 nofail 0 0\nUUID=1 none swap sw 0 0\n//n/s /mnt/My\\040NAS cifs x 0 0\n")
            self.assertEqual(drives.fstab_points(str(table)), ["/var/games2", "/mnt/My NAS"])

    def test_drives_outside_the_usual_places(self):
        found = places(Mount("/var/games2", "8:17", "/", "exfat"), Mount("/run/media/sam/USB", "8:33", "/", "ext4"),
                       Mount("/var/home/games", "8:49", "/", "xfs"), Mount("/data", "0:60", "/", "nfs4"),
                       fstab=["/var/later", "/home", "/var/log"])
        self.assertEqual(found, ["/run/media", "/var/mnt", "/data", "/var/games2", "/var/home/games", "/var/later"])

    def test_the_system_and_other_homes_are_no_place(self):
        for point in ("/var/lib/containers", "/var/log", "/boot", "/usr/local", "/tmp/x", "/var/home", "/home", "/run/user/1000/x",
                      "/var/home/alex", "/var/home/alex/Disk", HOME, HOME + "/Games", "/var/home/.snap"):
            with self.subTest(point):
                self.assertEqual(places(Mount(point, "8:17", "/", "ext4")), ["/run/media", "/var/mnt"])

    def test_the_running_systems_partitions_are_closed(self):
        for mount, closed in (
                (Mount("/run/media/sam/fedora", "0:40", "/", "btrfs"), True),           # the whole system disk
                (Mount("/var/mnt/x", "0:40", "/root", "btrfs"), True),
                (Mount("/var/mnt/x", "0:40", TREE + "/var/home", "btrfs"), True),       # everyone's home
                (Mount("/var/mnt/x", "0:40", TREE + "/var/home/sam", "btrfs"), True),   # the home with its keys
                (Mount("/var/mnt/x", "0:40", TREE + "/var/home/sam/.ssh", "btrfs"), True),
                (Mount("/var/mnt/x", "0:40", TREE + "/var/home/sam/Games", "btrfs"), False),
                (Mount("/var/mnt/x", "0:40", TREE + "/var/lib", "btrfs"), True),
                (Mount("/run/media/sam/EFI", "252:1", "/", "vfat"), True),
                (Mount("/var/mnt/x", "0:40", "/games", "btrfs"), False),                # a subvolume of its own
                (Mount("/run/media/sam/USB", "8:33", "/", "ext4"), False)):
            with self.subTest(mount):
                self.assertEqual(drives.closed(mount, [*SYSTEM, mount], HOME), closed)
                self.assertEqual(drives.closed_below("/run/media", [*SYSTEM, mount], HOME),
                                 [mount.point] if closed and mount.point.startswith("/run/media") else [])

    def test_a_drive_a_person_names(self):
        usb = Mount("/run/media/sam/USB", "8:33", "/", "ext4")
        disk = Mount("/run/media/sam/fedora", "0:40", "/", "btrfs")
        with mock.patch.object(drives.os.path, "realpath", side_effect=lambda path: path):
            for path, allowed in (("/run/media/sam/USB", True), ("/run/media/sam/USB/Films", True), ("/run/media", True),
                                  ("/run/media/sam/USB/.ssh", False), ("/run/media/sam/fedora/root", False),
                                  ("/run/media/../../etc", False), ("/etc", False), ("/", False), ("/var/home/alex", False),
                                  ("/var/mnt", True)):
                with self.subTest(path):
                    self.assertEqual(drives.allowed(path, HOME, [*SYSTEM, usb, disk], ["/run/media", "/var/mnt"]), allowed)


class Records(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        for name in ("Documents", "MyGames", ".ssh"):
            Path(self.home.name, name).mkdir()
        for target, patch in ((app_permissions, ("_xdg_folder", {"side_effect": lambda name: name})),
                              (drives, ("places", {"return_value": ["/run/media", "/var/mnt"]})),
                              (drives, ("allowed", {"side_effect": lambda path, home: path.startswith("/run/media/")}))):
            patcher = mock.patch.object(target, patch[0], **patch[1])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.model = Permissions(MemoryStore(), home=Path(self.home.name))

    def install(self, app, level, folders=(), reason="desktop-app", by="install", suggested=None):
        self.model.install(app, {"files": {"level": level, "folders": list(folders), "reason": reason,
                                           "suggested_level": suggested or level}}, by=by)

    def test_default(self):
        self.model.install(APP, {"files": app_permissions.suggest(["Game"], desktop_app=True)})
        self.assertEqual(self.model.granted_folders(APP), {"Documents", "MyGames", "/run/media", "/var/mnt"})

    def test_old_defaults_move_up_and_choices_stay(self):
        usual = app_permissions.STANDARD_FOLDERS
        self.install(APP + "-usual", "folders", usual)
        self.install(APP + "-earlier", "folders", ["Documents"], reason="", by="earlier")
        self.install(APP + "-music", "folders", ["Music"], reason="music")
        self.install(APP + "-picker", "chooser", reason="default")
        untouched = [APP + name for name in ("-earlier", "-music", "-picker", "-usual")]
        self.install(APP + "-sheet", "folders", ["Documents"])            # fewer folders on the sheet
        self.install(APP + "-sheet2", "chooser", suggested="folders")
        for name, change in (("-minus", lambda app: self.model.set_folder(app, "Music", False)),
                             ("-plus", lambda app: self.model.set_folder(app, "MyGames", True)),
                             ("-offer", lambda app: self.model.answer_offer(app, "MyGames", True)),
                             ("-notnow", lambda app: self.model.answer_offer(app, "MyGames", False)),
                             ("-level", lambda app: (self.model.set_level(app, "all"), self.model.set_level(app, "folders")))):
            self.install(APP + name, "folders", usual)
            change(APP + name)
        self.install("com.example.Flatpak", "folders", usual)
        self.assertEqual(self.model.widen_old_default(), untouched)
        self.assertEqual({self.model.level(app) for app in untouched}, {"all"})
        self.assertEqual(self.model.widen_old_default(), [])

    def test_naming_a_drive(self):
        self.install(APP, "folders", ["Documents"])
        self.model.set_folder(APP, "/run/media/sam/USB/Films", True)
        self.assertEqual(self.model.granted_folders(APP), {"Documents", "/run/media/sam/USB/Films"})
        with mock.patch.object(drives, "allowed", return_value=False):  # unplugged
            with self.assertRaises(ValueError):
                self.model.set_folder(APP, "/run/media/sam/Other", True)
            self.model.set_folder(APP, "/run/media/sam/USB/Films", False)
        self.assertEqual(self.model.granted_folders(APP), {"Documents"})
        for bad in ("/etc", "../x", "/run/media/../../etc"):
            with self.assertRaises(ValueError):
                self.model.set_folder(APP, bad, True)

    def test_naming_a_drive_for_a_flatpak(self):
        from luma_installer import flatpak_places
        flatpak, drive = "com.example.Flatpak", os.path.join(self.home.name, "disk")
        os.mkdir(drive)
        drive = os.path.realpath(drive)
        with mock.patch.object(flatpak_places, "on_drive", side_effect=lambda path: path.startswith(drive)), \
                mock.patch.object(flatpak_places, "closed", side_effect=lambda path, app: "your keys" if "secret" in path else ""):
            self.install(flatpak, "folders", ["Documents"])
            self.model.set_folder(flatpak, drive, True)
            self.assertEqual(self.model.named_folders(flatpak), ["Documents", drive])
            # With all files a drive outside the usual places is still written down, and stays all files.
            self.install(flatpak + "2", "all")
            self.model.set_folder(flatpak + "2", drive, True)
            self.assertEqual((self.model.level(flatpak + "2"), self.model.named_folders(flatpak + "2")), ("all", [drive]))
            os.mkdir(drive + "/secret")
            for bad in (drive + "/gone", drive + "/secret", "/etc"):
                with self.assertRaises(ValueError):
                    self.model.set_folder(flatpak, bad, True)
            self.model.set_folder(flatpak, drive, False)
            self.assertEqual(self.model.named_folders(flatpak), ["Documents"])

    def test_a_path_a_person_gave_a_flatpak_survives_another_change(self):
        flatpak, hidden = "com.example.Flatpak", "/var/mnt/disk/.library"  # written with Flatseal
        self.install(flatpak, "folders", ["Documents"])
        self.model.store.set("luma", "folders", flatpak, ["Documents", hidden])
        self.model.set_folder(flatpak, "MyGames", True)
        self.assertEqual(self.model.named_folders(flatpak), ["Documents", hidden, "MyGames"])

    def test_taking_one_drive_away_keeps_the_others(self):
        table = [*SYSTEM, *(Mount(f"/run/media/sam/{name}", f"8:{number}", "/", "ext4") for number, name in enumerate(("A", "B", "C"), 60))]
        with mock.patch.object(drives, "mounts", return_value=table):
            for part in ("/run/media/sam/A/Films", "/run/media/sam/Empty"):
                self.install(APP, "all")
                with self.assertRaises(ValueError):  # a part of a drive the application has: say so, change nothing
                    self.model.set_folder(APP, part, False)
                self.assertEqual(self.model.level(APP), "all")
            self.model.set_folder(APP, "/run/media/sam/B", False)
        self.assertEqual(self.model.granted_folders(APP),
                         {"Documents", "MyGames", "/var/mnt", "/run/media/sam/A", "/run/media/sam/C"})

    def test_taking_one_folder_away_keeps_the_drives(self):
        self.install(APP, "all")
        self.model.set_folder(APP, "Documents", False)
        self.assertEqual(self.model.granted_folders(APP), {"MyGames", "/run/media", "/var/mnt"})


class Sandbox(unittest.TestCase):
    def test_one_definition_of_each_function(self):
        import ast
        for module in (permission_views, drives, app_permissions, closure_launcher):
            names = [node.name for node in ast.parse(Path(module.__file__).read_text()).body if isinstance(node, ast.FunctionDef)]
            self.assertEqual(sorted(names), sorted(set(names)))

    def test_mount_points_in_a_read_only_tree(self):
        with tempfile.TemporaryDirectory() as root:
            tree = Path(root)
            (tree / "var").mkdir()
            (tree / "mnt").symlink_to("var/mnt")
            home = Path(HOME)
            self.assertTrue(closure_launcher.mount_point(tree, "/var/games2/a", home))
            self.assertTrue((tree / "var/games2/a").is_dir())
            self.assertFalse(closure_launcher.mount_point(tree, "/mnt", home))
            self.assertTrue(closure_launcher.mount_point(tree, "/run/media", home))
            self.assertFalse((tree / "run").exists())

    def test_links_to_drives(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(os.path.realpath(root))
            home, data, drive = base / "home", base / "data", base / "drive"
            for folder in (home / "Docs", home / ".ssh", data, drive / "Games"):
                folder.mkdir(parents=True)
            (home / "Games").symlink_to(drive / "Games")
            (home / "Keys").symlink_to(home / ".ssh")
            (home / "Root").symlink_to("/")
            (data / "Docs").symlink_to("/elsewhere")
            permission_views.link_folders(data, [str(drive)], home)
            self.assertEqual(os.readlink(data / "Games"), str(drive / "Games"))
            self.assertEqual(sorted(entry.name for entry in data.iterdir()), ["Games"])

    def test_narrowed_to_one_drive(self):
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(drives, "places", return_value=["/run/media", "/var/mnt"]), \
                mock.patch.object(drives, "allowed", return_value=True):
            view = permission_views.View(APP, "1", {"Documents", "/run/media/sam/USB"}, root=Path(root))
            self.assertEqual(view.places, ["/var/mnt", "/run/media/sam/USB"])
            self.assertEqual({entry["real"]: entry["granted"] for entry in view.entries()},
                             {"/var/mnt": False, "/run/media/sam/USB": True})
            self.assertEqual(permission_views.View(APP, "1", set(), root=Path(root)).places, ["/run/media", "/var/mnt"])


    def test_a_path_is_resolved_without_a_look_at_a_drive(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "var/mnt/nas").mkdir(parents=True)
            (root / "var/mnt/nas/link").symlink_to("/etc")
            (root / "mnt").symlink_to("var/mnt")
            table = [Mount(str(root / "var/mnt/nas"), "0:9", "/", "nfs4")]
            with mock.patch.object(drives.os, "readlink", wraps=os.readlink) as looked:
                self.assertEqual(drives.real(f"{root}/mnt/nas/link/x", table), f"{root}/var/mnt/nas/link/x")
                self.assertEqual(drives.real(f"{root}/mnt/../mnt/other", table), f"{root}/var/mnt/other")
            self.assertFalse([call for call in looked.call_args_list if "/var/mnt/nas" in call.args[0]])
            self.assertEqual(drives.real(f"{root}/mnt/nas/link", []), "/etc")
            with mock.patch.object(drives.os.path, "isdir", side_effect=lambda path: self.fail(path)), \
                    mock.patch.object(drives.os.path, "realpath", side_effect=lambda path: path):
                self.assertEqual(drives.places("/home/sam", table, [f"{root}/mnt/nas"], (f"{root}/mnt/nas",)),
                                 [f"{root}/var/mnt/nas"])

    def test_a_drive_that_does_not_answer_holds_neither_the_start_nor_another_drive(self):
        import time
        with tempfile.TemporaryDirectory() as root, mock.patch.object(permission_views, "DRIVE_WAIT", 1.0):
            told = Path(root)

            def sync(entries, share_root=""):
                if any(entry["real"] == "/dead" for entry in entries):
                    time.sleep(20)
                (told / os.path.basename(entries[0]["real"])).touch()
                return [entry["real"] for entry in entries]

            entries = [{"kind": "place", "real": "/dead", "granted": True}, {"kind": "place", "real": "/usb", "granted": True},
                       {"kind": "place", "real": "/off", "granted": False}, {"real": "/h/Docs", "granted": True}]
            before = time.monotonic()
            with mock.patch.object(permission_views, "sync", sync):
                self.assertEqual(permission_views.spread(entries), ["/off", "/h/Docs", "/usb"])
            self.assertLess(time.monotonic() - before, 5)
            self.assertTrue((told / "usb").exists() and not (told / "dead").exists())

            def broken(entries, share_root=""):
                raise OSError("no view")
            with mock.patch.object(permission_views, "sync", broken), self.assertRaisesRegex(OSError, "no view"):
                permission_views.spread(entries)
            # A start has one thread and needs no second Python; the permission service has several.
            with mock.patch.object(permission_views, "_helper", return_value=["helper"]) as helper, \
                    mock.patch.object(permission_views, "spread", return_value=["fork"]):
                with mock.patch.object(permission_views.threading, "active_count", return_value=1):
                    self.assertEqual(permission_views.run_in_keeper(7, []), ["fork"])
                with mock.patch.object(permission_views.threading, "active_count", return_value=2):
                    self.assertEqual(permission_views.run_in_keeper(7, []), ["helper"])

    def test_the_flatpak_guard_runs_when_the_home_disk_is_mounted_again(self):
        from luma_installer import app_permissions, flatpak_places
        import subprocess
        import threading
        ran = []

        def runner(command, **_options):
            ran.append(command[2])
            return subprocess.CompletedProcess(command, 0, "activating\n" if command[2] == "show" else "", "")

        again = [("/sysroot", "/sysroot/home/sam")]
        with mock.patch.object(app_permissions, "_home_again", None), \
                mock.patch.object(flatpak_places, "home_again", side_effect=lambda: list(again)):
            self.assertFalse(app_permissions.guard_flatpaks(None, runner))
            self.assertFalse(app_permissions.guard_flatpaks([], runner), "another drive")
            again.append(("/run/media/sam/sys", "/run/media/sam/sys/home/sam"))
            self.assertTrue(app_permissions.guard_flatpaks([], runner))
            for thread in threading.enumerate():
                if thread.name == "flatpak-guard":
                    thread.join(5)
            self.assertEqual(ran, ["show", "start", "start"], "a run that had begun does not count")
            again.pop()
            self.assertTrue(app_permissions.guard_flatpaks([], runner), "its folder is nobody's to hide any more")


KERNEL = r'''
import os, subprocess, sys
from pathlib import Path
from luma_installer import drives, permission_views as views
base, home, media = Path(os.environ["BASE"]), Path(os.environ["HOME"]), Path(os.environ["BASE"]) / "media"
drives._DRIVES.add("tmpfs")
closed = base / "closed"; closed.mkdir(mode=0); views.CLOSED_STUB = closed
views.stub = lambda name: closed
listed = [str(media)]
drives.places = lambda *a, **k: listed
def mount(*a): subprocess.run(["mount", *map(str, a)], check=True)
def drive(path, text):
    path.mkdir(parents=True, exist_ok=True); mount("-t", "tmpfs", "tmpfs", path); (path / "file").write_text(text)
drive(media / "USB", "usb"); drive(home / "Games/Disk", "in home")
(media / "sys").mkdir(); mount("--rbind", "/usr", media / "sys"); (home / "Docs").mkdir()
drives.SYSTEM = (*drives.SYSTEM, "/usr")
if not drives.closed_below(str(media), drives.mounts(), str(home)):
    drives.closed_below = lambda place, table, home: [m.point for m in table if m.point == str(media / "sys") and drives.within(m.point, place)]
view = views.View("app", "1", {"Games", str(media)}, root=home)
for entry in view.entries(): os.close(views.open_beneath(views.runtime_dir(), views._view_path(entry["view"]), create=True))
def sync(granted): return views.sync([dict(e, granted=e["real"] in granted or os.path.basename(e["real"]) in granted) for e in view.entries()])
show = Path(view._place_view(str(media)))
sync(set()); assert views._same(show, closed)
other = views.View("other", "1", set(), root=home)  # another application, given nothing
for entry in other.entries(): os.close(views.open_beneath(views.runtime_dir(), views._view_path(entry["view"]), create=True))
views.sync(other.entries())
# What an application has: a copy of the mounts as they are before the grants, that follows this one.
app = subprocess.Popen(["unshare", "--mount", "--propagation", "slave", "sh", "-c", "echo; exec sleep 60"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
app.stdout.readline(); inside = lambda path: Path(f"/proc/{app.pid}/root{path}")
looked = []; same = views._same
views._same = lambda path, other: looked.append(str(path)) or same(path, other)
sync(view.granted); views._same = same
assert str(show / "sys") in looked and str(show / "USB") not in looked, "a drive that stopped answering would hang here"
assert views._same(other.root / "Games", closed) and views._same(other._place_view(str(media)), closed), "a grant stays with its application"
assert views._same(view.root / "Docs", closed), "and with its folder"
assert (show / "USB/file").read_text() == "usb"
assert (view.root / "Games/Disk/file").read_text() == "in home", "a drive inside a home folder"
assert views._same(show / "sys", closed), "the system's partition is covered"
assert views._same(inside(show / "sys"), closed), "in the application as well"
assert (inside(show / "USB/file")).read_text() == "usb"
(show / "USB/new").write_text("w"); assert (media / "USB/new").exists()
drive(media / "Later", "later"); sync(view.granted)
assert (show / "Later/file").read_text() == "later", "mounted while running"
assert inside(show / "Later/file").read_text() == "later"
(media / "Later/sys").mkdir(); mount("--bind", "/usr", media / "Later/sys")
drives.closed_below = lambda place, table, home: [m.point for m in table if m.point in (str(media / "sys"), str(media / "Later/sys")) and drives.within(m.point, place)]
assert (inside(show / "Later/sys/bin")).exists(); sync(view.granted)
assert views._same(inside(show / "Later/sys"), closed), "a system partition mounted while running is covered in the application"
subprocess.run(["umount", str(media / "USB")], check=True); sync(view.granted)
assert not (show / "USB/file").exists(), "unmounted outside, gone inside"
assert not any(m.point == str(show / "USB") for m in drives.mounts()), "and not kept in use"
subprocess.run(["umount", "-R", "-l", str(media / "sys")], check=True); sync(view.granted)
assert not views._same(show / "sys", closed), "the cover goes with its mount"
# A place that is the drive itself: unmounted, then mounted again.
listed.append(str(base / "nas")); drive(base / "nas", "nas")
view = views.View("app", "2", {str(base / "nas")}, root=home)
for entry in view.entries(): os.close(views.open_beneath(views.runtime_dir(), views._view_path(entry["view"]), create=True))
sync({str(base / "nas")}); show = Path(view._place_view(str(base / "nas")))
assert (show / "file").read_text() == "nas"
subprocess.run(["umount", str(base / "nas")], check=True); sync({str(base / "nas")})
assert not (show / "file").exists(), "a drive at a place of its own is let go"
drive(base / "nas", "back"); sync({str(base / "nas")})
assert (show / "file").read_text() == "back"
subprocess.run(["umount", str(base / "nas")], check=True); (base / "nas").rmdir(); sync({str(base / "nas")})
assert views._same(show, closed) and views.mount_points()[str(show)] == 1, "its folder went too"
drive(base / "nas", "again"); sync({str(base / "nas")})
sync(set()); assert views._same(show, closed), "taken away"
try: views.sync([{"kind": "place", "view": str(view.root / ".places/%2Fetc"), "stub": str(closed), "real": "/etc", "granted": True}])
except OSError: pass
assert not (view.root / ".places/%2Fetc/passwd").exists()
app.kill(); print("kernel ok")
'''


class Kernel(unittest.TestCase):
    def test_mounts_come_and_go(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(os.path.realpath(root))
            (base / "home/Games").mkdir(parents=True)
            (base / "run").mkdir()
            (base / "media").mkdir()
            enter = ["unshare", "--user", "--map-root-user", "--mount", "--propagation", "shared"]
            try:
                if subprocess.run([*enter, "mount", "-t", "tmpfs", "tmpfs", str(base / "media")], capture_output=True).returncode:
                    self.skipTest("no user namespaces with mounts here")
            except FileNotFoundError:
                self.skipTest("no unshare")
            done = subprocess.run([*enter, sys.executable, "-c", KERNEL], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BASE": str(base), "HOME": str(base / "home"), "PYTHONPATH": SOURCE,
                                       "XDG_RUNTIME_DIR": str(base / "run")})
            self.assertEqual(done.stdout.strip(), "kernel ok", done.stderr)


if __name__ == "__main__":
    unittest.main()
