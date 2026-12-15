# SPDX-License-Identifier: Apache-2.0
"""The install sheet's permission part (valet_access, valet_review): what it shows and what Install records."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_permissions, valet_review
from luma_installer.app_permissions import MemoryStore, Permissions
from luma_installer.valet_access import Access, NEVER, REVIEW

APP = "org.projectluma.Installed.deb-polychrome-0123456789ab"
FOLDERS = ["Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos"]


def plan(**kwargs):
    with mock.patch.object(app_permissions, "_xdg_folder", side_effect=lambda name: name):
        return app_permissions.plan(**kwargs)


class Sheet(unittest.TestCase):
    def test_suggested_level_per_app_kind_is_selected_and_tagged(self):
        for categories, level, folders in ((["Graphics", "Photography"], "folders", ["Pictures"]),
                                           (["AudioVideo", "Audio", "Player"], "folders", ["Music"]),
                                           (["System", "FileManager"], "all", []),
                                           (["Utility", "TextEditor"], "chooser", [])):
            access = Access(plan(categories=categories), folders=FOLDERS)
            self.assertEqual((access.level, access.suggested_level), (level, level))
            self.assertEqual(access.folders, folders)
        access = Access(plan(categories=["Graphics", "Photography"]), folders=FOLDERS)
        self.assertEqual(access.level_detail("folders"), "Pictures")
        self.assertEqual(access.level_detail("chooser"), "Only files you choose")
        self.assertEqual(access.level_detail("all"), "Your folders and drives")

    def test_desktop_app_has_every_folder_and_drive(self):
        access = Access(plan(categories=["Utility"], desktop_app=True), folders=FOLDERS)
        self.assertEqual((access.level, access.suggested_level), ("all", "all"))
        self.assertFalse(access.chooser_open())
        # Narrowed, it keeps the usual folders: the ones this person has, three by name.
        self.assertEqual(access.level_detail("folders"), "Documents, Downloads, Desktop and 3 more")
        self.assertEqual(access.chosen()["files"]["folders"], list(app_permissions.STANDARD_FOLDERS))

    def test_these_folders_not_suggested_opens_the_chooser(self):
        access = Access(plan(categories=["Utility"]), folders=FOLDERS)
        self.assertEqual(access.level_detail("folders"), "Pick folders")
        self.assertFalse(access.chooser_open())
        access.set_level("folders")
        self.assertTrue(access.chooser_open())
        access.set_folder("Music", True)
        access.set_folder("Downloads", True)
        self.assertEqual(access.level_detail("folders"), "Music, Downloads")
        chosen = access.chosen()
        self.assertEqual(chosen["files"]["level"], "folders")
        self.assertEqual(chosen["files"]["folders"], ["Music", "Downloads"])
        self.assertEqual(chosen["files"]["suggested_level"], "chooser")
        # A suggested These folders keeps its own folders and needs no chooser.
        suggested = Access(plan(categories=["Photography"]), folders=FOLDERS)
        suggested.set_level("chooser")
        suggested.set_level("folders")
        self.assertFalse(suggested.chooser_open())
        self.assertEqual(suggested.folders, ["Pictures"])

    def test_nothing_can_be_refused_on_the_sheet(self):
        """An app installed without the network opens a blank window days later (Settings has the switches)."""
        devices = {"name": "USB lighting and keyboards", "icon": "usb", "kinds": ["lighting", "hid"], "count": 2,
                   "requests": ["lighting:1d50:6089", "hid:1532:0084"], "default": True}
        uses = ["network", "camera", "background", "autostart"]
        access = Access(plan(uses=uses, devices=devices))
        for name in ("set_use", "set_device", "allowed", "device_granted"):
            self.assertFalse(hasattr(access, name), name)
        self.assertNotIn("blocked", access.chosen())
        with tempfile.TemporaryDirectory() as home:
            model = Permissions(MemoryStore(), home=Path(home))
            model.install(APP, access.chosen())
            self.assertTrue(model.network(APP))
            self.assertEqual(model.devices(APP), devices["requests"])
            for table, entry in (("devices", "camera"), ("background", "background"), ("luma", "autostart")):
                self.assertEqual(model.store.lookup(table, entry), {}, entry)

    def test_no_page_offers_to_block_anything(self):
        """The ticket and the phone page list what an app uses; neither is a place to refuse it."""
        from luma_installer import valet_access
        folder = Path(valet_access.__file__).parent
        for name in ("valet_access", "valet_phone", "valet_ticket"):
            self.assertNotIn("Tap to allow or block", (folder / f"{name}.py").read_text(encoding="utf-8"), name)
        ticket = (folder / "valet_ticket.py").read_text(encoding="utf-8")
        body = ticket.split("    def set_permissions(", 1)[1].split("\n    def ", 1)[0]
        self.assertNotIn(".connect(", body)

    def test_never_line_is_fixed(self):
        self.assertEqual(NEVER, "Never your keys, passwords, browser profiles, other apps’ data, "
                                "or anything that runs when you sign in.")
        self.assertEqual(REVIEW, "Installed from the command line with these. Change anything here.")


class Review(unittest.TestCase):
    def detail(self):
        return {"level": "folders", "folders": ["Pictures"], "suggested_level": "folders", "suggested_folders": ["Pictures"],
                "uses": ["network", "camera"], "network": False, "background": False, "autostart": False,
                "device_requests": ["lighting:1d50:6089"], "granted_devices": ["lighting:1d50:6089"]}

    def test_the_sheet_reads_what_the_command_line_recorded(self):
        access = Access(valet_review.plan_from_detail(self.detail()), review=True)
        self.assertTrue(access.review)
        self.assertEqual((access.level, access.folders, access.suggested_level), ("folders", ["Pictures"], "folders"))

    def test_a_change_applies_at_once(self):
        before = valet_review.plan_from_detail(self.detail())
        access = Access(before, review=True)
        access.set_level("chooser")
        service = valet_review.Service.__new__(valet_review.Service)
        calls = []
        service.call = lambda method, signature, *args, reply=None: calls.append((method, args))
        service.apply(APP, before, access)
        self.assertEqual(calls, [("SetFileLevel", (APP, "chooser"))])
        calls.clear()
        later = access.chosen()
        access.set_level("folders")
        access.set_folder("Music", True)
        service.apply(APP, later, access)
        self.assertEqual(calls, [("SetFileLevel", (APP, "folders")), ("SetFolder", (APP, "Music", True))])


class FlatpakRef(unittest.TestCase):
    def test_metadata_from_a_remote_this_computer_has(self):
        from luma_installer import package_access
        with tempfile.TemporaryDirectory() as folder:
            ref = Path(folder) / "kiln.flatpakref"
            ref.write_text("[Flatpak Ref]\nName=com.kilnlabs.Kiln\nBranch=stable\nUrl=https://dl.flathub.org/repo/\n")
            calls = []

            def runner(argv, **_kwargs):
                calls.append(argv)
                out = ("flathub\thttps://dl.flathub.org/repo/\n" if argv[1] == "remotes" else
                       "[Application]\nname=com.kilnlabs.Kiln\n[Context]\nshared=network;ipc;\nfilesystems=xdg-pictures;\n")
                return mock.Mock(returncode=0, stdout=out)
            details = package_access.remote_metadata(ref, runner=runner)
        self.assertEqual(calls[1], ["flatpak", "remote-info", "--show-metadata", "flathub", "app/com.kilnlabs.Kiln//stable"])
        with mock.patch.object(app_permissions, "_xdg_folder", side_effect=lambda name: name):
            found = app_permissions.plan(declared={"filesystems": details["Context · filesystems"].split(";")},
                                         uses=package_access.flatpak_uses(details))
        self.assertEqual((found["files"]["level"], found["files"]["folders"]), ("folders", ["Pictures"]))
        self.assertEqual(found["uses"], ["network"])

    def test_unknown_remote_suggests_from_nothing(self):
        from luma_installer import package_access
        with tempfile.TemporaryDirectory() as folder:
            ref = Path(folder) / "x.flatpakref"
            ref.write_text("[Flatpak Ref]\nName=org.example.X\nUrl=https://example.org/repo\n")
            runner = lambda argv, **_k: mock.Mock(returncode=0, stdout="flathub\thttps://dl.flathub.org/repo/\n")
            self.assertIsNone(package_access.remote_metadata(ref, runner=runner))


class AllFiles(unittest.TestCase):
    def test_flatpaks_that_declare_home_are_listed(self):
        service = app_permissions.AppPermissionsService.__new__(app_permissions.AppPermissionsService)
        with tempfile.TemporaryDirectory() as home:
            service.model = Permissions(MemoryStore(), home=Path(home))
            service.model.install(APP, {"files": {"level": "all", "reason": "sync"}})
            flatpaks = {"org.example.Files": {"format": "flatpak", "flatpak_id": "org.example.Files", "name": "Files",
                                              "origin": "flathub", "installation": "system"},
                        "org.example.Notes": {"format": "flatpak", "flatpak_id": "org.example.Notes", "name": "Notes",
                                              "origin": "flathub", "installation": "user"}}
            declared = {"org.example.Files": "all", "org.example.Notes": "chooser"}
            with mock.patch.object(app_permissions, "flatpak_apps", return_value=flatpaks), \
                    mock.patch.object(app_permissions, "installed_records", return_value={}), \
                    mock.patch.object(app_permissions, "declared_level", side_effect=lambda app: declared.get(app, "")):
                self.assertEqual(service.all_files(), ["org.example.Files", APP])
                apps = service.apps()
        self.assertEqual(apps[APP]["reason"], "sync")
        self.assertEqual(apps["org.example.Files"]["reason"], "declared")
        self.assertEqual(apps["org.example.Files"]["origin"], "Flathub")

    def test_built_in(self):
        record = {"format": "flatpak", "flatpak_id": "org.projectluma.Filer", "origin": "luma", "installation": "system"}
        self.assertEqual(app_permissions.origin(record), ("flatpak", "Built in"))
        self.assertEqual(app_permissions.origin({**record, "origin": "flathub"}), ("flatpak", "Flathub"))


class Depot(unittest.TestCase):
    """Depot asks with the same sheet; its catalogue keys make the plan."""

    def app(self, **kwargs):
        from types import SimpleNamespace
        base = dict(app_id="kiln", name="Kiln", categories=("Graphics",), permissions=(), channel_kind="",
                    package_kind="flatpak", flatpak_id="com.kilnlabs.Kiln")
        base.update(kwargs)
        return SimpleNamespace(**base)

    def test_plan_from_the_listing(self):
        from types import SimpleNamespace
        from luma_installer import depot_access
        keys = [SimpleNamespace(key=k) for k in ("files.pictures", "network", "devices.camera", "notifications")]
        with mock.patch.object(app_permissions, "_xdg_folder", side_effect=lambda name: name):
            found = depot_access.plan_for_app(self.app(permissions=keys))
        self.assertEqual((found["files"]["level"], found["files"]["folders"]), ("folders", ["Pictures"]))
        self.assertEqual(found["uses"], ["network", "camera", "notifications"])
        access = Access(found)
        self.assertEqual(access.suggested_level, "folders")

    def test_only_what_the_model_installs(self):
        from luma_installer import depot_access
        self.assertTrue(depot_access.shows_sheet(self.app()))
        self.assertTrue(depot_access.shows_sheet(self.app(package_kind="deb")))
        self.assertFalse(depot_access.shows_sheet(self.app(channel_kind="snap", package_kind="snap")))

    def test_the_choice_is_recorded_once(self):
        from luma_installer import depot_access
        depot_access.choose("kiln", {"files": {"level": "chooser"}})
        recorded = []
        depot_access.record_flatpak("com.kilnlabs.Kiln", depot_access.take("kiln"),
                                    record=lambda app, chosen, flatpak: recorded.append((app, chosen, flatpak)))
        self.assertEqual(recorded, [("com.kilnlabs.Kiln", {"files": {"level": "chooser"}}, True)])
        self.assertIsNone(depot_access.take("kiln"))


if __name__ == "__main__":
    unittest.main()
