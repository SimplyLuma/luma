import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_identity, closure_launcher, launcher


class Stop(Exception):
    pass


class Identify(unittest.TestCase):
    """A Podman capsule's portal caller is luma-host-files: its own ID, real paths."""

    def identify(self, records, *, label="unconfined_u:unconfined_r:unconfined_t:s0", scope="", categories=None):
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "luma/installer/applications"
            folder.mkdir(parents=True)
            for key, record in records.items():
                (folder / f"{key}.json").write_text(json.dumps(record))
            files = {"/proc/7/attr/current": label, "/proc/7/cgroup": f"0::/user.slice/app.slice/{scope}\n"}
            with mock.patch.object(app_identity, "_data_home", return_value=Path(home)), \
                    mock.patch.object(app_identity, "store_levels", return_value=categories or {}), \
                    mock.patch.object(app_identity, "_read", side_effect=lambda path: files.get(path, "")):
                return app_identity.identify(7)

    def test_capsule_scope_is_named_with_host_files(self):
        for record in ({"format": "deb"}, {"format": "rpm"}, {"format": "portable", "image": "localhost/x"}):
            self.assertEqual(self.identify({"deb-x": record}, scope="app-luma-deb_x-42.scope"),
                             ("org.projectluma.Installed.deb-x", "luma-host-files"))

    def test_capsule_level_is_named_with_host_files(self):
        self.assertEqual(self.identify({"rpm-x": {"format": "rpm", "mcs_level": "s0:c3,c4"}},
                                       label="system_u:system_r:luma_application.process:s0:c3,c4"),
                         ("org.projectluma.Installed.rpm-x", "luma-host-files"))

    def test_bubblewrap_and_store_applications_stay_sandboxed(self):
        self.assertEqual(self.identify({"img": {"format": "appimage"}}, scope="app-luma-img-42.scope"),
                         ("org.projectluma.Installed.img", "luma"))
        self.assertEqual(self.identify({"p": {"format": "portable"}}, scope="app-luma-p-42.scope"),
                         ("org.projectluma.Installed.p", "luma"))
        self.assertEqual(self.identify({}, scope="app-luma-tree-42.scope", categories={"tree": "s0:c5,c6"}),
                         ("org.projectluma.Installed.tree", "luma"))

    def test_host_and_unknown_scopes_are_the_host(self):
        self.assertEqual(self.identify({"deb-x": {"format": "deb"}}, scope="app-gnome-foo-42.scope"), ("", "host"))
        self.assertEqual(self.identify({"deb-x": {"format": "deb"}},
                                       label="system_u:system_r:luma_application.process:s0:c9,c10"), ("", "luma"))


class LaunchScope(unittest.TestCase):
    def launch(self, record):
        order = []
        with mock.patch.object(launcher, "_running_capsule", return_value=False), \
                mock.patch.object(launcher, "_private_home", return_value=Path("/nonexistent")), \
                mock.patch.object(closure_launcher, "enter_scope",
                                  side_effect=lambda app: order.append(("scope", app)) or True), \
                mock.patch.object(launcher, "_start_bus_proxy",
                                  side_effect=lambda *_a, **_k: (order.append(("proxy",)), (_ for _ in ()).throw(Stop))[1]):
            with self.assertRaises(Stop):
                launcher._launch_deb(record)
        return order

    def test_capsule_enters_its_scope_before_the_bus_proxy(self):
        self.assertEqual(self.launch({"sha256": "f", "application_id": "deb-x", "image": "localhost/x", "command": "x"}),
                         [("scope", "deb-x"), ("proxy",)])

    def test_record_without_an_application_id_keeps_its_scope(self):
        self.assertEqual(self.launch({"sha256": "f", "image": "localhost/x", "command": "x"}), [("proxy",)])


if __name__ == "__main__":
    unittest.main()
