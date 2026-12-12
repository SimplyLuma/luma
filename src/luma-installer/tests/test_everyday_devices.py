# SPDX-License-Identifier: Apache-2.0
"""What a person plugs in works in every application Luma runs (device_requests, session_boundary)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import device_requests
from luma_installer.app_permissions import MemoryStore, Permissions


class Home:
    def __enter__(self):
        self.folder = tempfile.TemporaryDirectory()
        return Path(self.folder.name).resolve()

    def __exit__(self, *_error):
        self.folder.cleanup()


class EverydayDevices(unittest.TestCase):
    def test_every_start_gets_what_the_person_plugged_in(self):
        """No package asked: a controller, a security key and a serial board still work."""
        with Home() as root:
            sys_root, dev_root = root / "sys", root / "dev"
            for folder in ("input", "bus/usb/001", "snd"):
                (dev_root / folder).mkdir(parents=True)
            for name in ("hidraw0", "hidraw1", "ttyACM0", "ttyS0", "video0", "sda", "input/event7", "snd/pcmC0D0c"):
                (dev_root / name).write_text("")
            usable = lambda path: path.name != "hidraw0"  # a keyboard's: root's alone
            expected = [str(dev_root / name) for name in ("input", "bus/usb", "hidraw1", "ttyACM0")]
            self.assertEqual(device_requests.nodes([], sys_root, dev_root, usable), expected)
            # A granted controller request adds nothing twice, and what is not in the folders still comes.
            (dev_root / "uinput").write_text("")
            self.assertEqual(device_requests.nodes([device_requests.parse_token("controller")], sys_root, dev_root,
                                                         usable), [*expected, str(dev_root / "uinput")])

    def test_a_start_asks_for_every_device_node(self):
        from luma_installer import sandbox_permissions
        with Home() as root, mock.patch.object(sandbox_permissions, "model", lambda: Permissions(MemoryStore(), home=root)), \
                mock.patch.object(device_requests, "everyday_nodes", lambda *_a: ["/dev/input"]), \
                mock.patch.object(sandbox_permissions.permission_views.View, "prepare", lambda _s: False), \
                mock.patch.object(sandbox_permissions.permission_views.View, "static_binds", lambda _s: []):
            self.assertEqual(sandbox_permissions.for_start("deb-game", {"application_id": "deb-game"}).devices, ["/dev/input"])

    def test_the_device_database_is_in_every_session(self):
        from luma_installer import session_boundary
        with Home() as root:
            (root / "udev/data").mkdir(parents=True)
            (root / "marker").write_text("luma\n")
            mounts = session_boundary.device_mounts(root / "udev", root / "marker")
            self.assertEqual([(str(mount.inside), mount.writable) for mount in mounts],
                             [("/run/udev", False), ("/run/host/container-manager", False)])
            self.assertEqual(session_boundary.device_mounts(root / "none", root / "none"), [])
            with mock.patch.object(session_boundary, "device_mounts", lambda: mounts):
                found = session_boundary.view(root, root / "inside", {}, sound=False)
            self.assertEqual(found.mounts, mounts)


if __name__ == "__main__":
    unittest.main()
