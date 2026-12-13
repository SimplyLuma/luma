# SPDX-License-Identifier: Apache-2.0
"""Who uses the camera, the microphone and the location now (app_in_use)."""
import mmap
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_in_use, app_permissions

APP = "org.projectluma.Installed.film"


def batch(*entries, name=app_in_use.METADATA):
    return [{"id": 40, "props": {"metadata.name": name},
             "metadata": [{"subject": 0, "key": key, "value": value} for key, value in entries]}]


class Metadata(unittest.TestCase):
    def test_only_wireplumbers_object_and_only_application_ids(self):
        said = app_in_use.uses_in(batch((APP, {"camera": True}), ("../x", {"camera": True}), ("b", "{}")))
        self.assertEqual(said, {APP: frozenset({"camera"}), "b": frozenset()})
        self.assertEqual(app_in_use.uses_in(batch((APP, {"camera": True}), name="default")), {})
        self.assertEqual(app_in_use.uses_in(None), {})

    def test_a_later_batch_has_only_what_changed(self):
        uses = app_in_use.Uses()
        both = {APP: frozenset({"microphone"}), "b": frozenset({"camera"})}
        self.assertEqual(uses.read(batch((APP, {"microphone": True}))), [({APP: both[APP]},)])
        self.assertEqual(uses.read(batch(("b", {"camera": True}))), [(both,)])
        self.assertEqual(uses.read([{"id": 41, "info": {}}]), [])
        self.assertEqual(uses.read([{"id": 40, "info": None}]), [({},)])  # WirePlumber ended
        self.assertEqual(uses.read(batch((APP, {"microphone": True}))), [({APP: both[APP]},)])
        self.assertEqual(uses.read(None), [({},)])  # PipeWire ended

    def test_a_host_units_application(self):
        self.assertEqual(app_in_use.unit_app("app-gnome-org.example.Chat-4021.scope"), "org.example.Chat")
        self.assertEqual(app_in_use.unit_app("app-org.example.Chat@1.service"), "org.example.Chat")
        self.assertEqual(app_in_use.unit_app("pipewire.service"), "")


class Answer(unittest.TestCase):
    def setUp(self):
        self.model = app_permissions.Permissions(app_permissions.MemoryStore())
        self.said = 0
        self.people = {7: (APP, "Film"), 8: ("", "ffmpeg")}
        self.use = app_in_use.InUse(self.model, self.change, who=self.people.__getitem__, name=lambda app: "Film")

    def change(self):
        self.said += 1

    def row(self, kind):
        return self.model.store.lookup(*app_permissions.PORTAL_DEVICES[kind]).get(APP)

    def test_the_first_use_is_stored_and_a_no_is_not_undone(self):
        self.use.through_pipewire({APP: frozenset({"microphone"})})
        self.assertEqual(self.row("microphone"), ["yes"])
        self.assertIn("microphone", self.model.used(APP))
        self.model.set_device(APP, "camera", False)
        self.use.through_devices([("camera", 7)])  # it was running when the person said no
        self.assertEqual(self.row("camera"), ["no"])
        self.assertEqual(self.use.entries(), [("camera", APP, "Film"), ("microphone", APP, "Film")])

    def test_one_line_per_application_and_the_nameless_are_there(self):
        self.use.through_pipewire({APP: frozenset({"camera"})})
        self.use.through_devices([("camera", 0), ("camera", 7), ("camera", 8)])
        self.assertEqual(self.use.entries(), [("camera", "", ""), ("camera", "", "ffmpeg"), ("camera", APP, "Film")])
        said = self.said
        self.use.through_devices([("camera", 0), ("camera", 7), ("camera", 8)])
        self.assertEqual(self.said, said)
        self.use.through_devices([])
        self.use.through_pipewire({APP: frozenset()})
        self.assertEqual(self.use.entries(), [])

    def test_the_location_names_who_asked_last(self):
        self.use.answers_changed("location", "location", {APP: ["EXACT", "90"], "other": ["NONE", "95"]})
        self.assertEqual(self.use.entries(), [("location", APP, "Film")])
        self.use.answers_changed("location", "location", {APP: ["NONE", "0"]})
        self.assertEqual(self.use.entries(), [])


@unittest.skipUnless(sys.platform == "linux", "inotify and /proc")
class Opened(unittest.TestCase):
    """Real opens by another process, seen by inode; plain files stand in for the devices."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dev = Path(self.folder.name)
        (self.dev / "snd").mkdir()
        (self.dev / "video0").write_bytes(bytes(mmap.PAGESIZE))
        self.timers, self.users = [], []
        self.devices = app_in_use.Devices(self.users.append, lambda after, run: self.timers.append(
            (time.monotonic() + after, run)), dev=self.dev, camera=lambda node: node.name != "video9")
        self.run_for(0.5)

    def run_for(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.devices.event()
            for timer in [timer for timer in self.timers if timer[0] <= time.monotonic()]:
                self.timers.remove(timer)
                timer[1]()
            time.sleep(0.01)

    def other(self, path, hold, how="os.open(sys.argv[1], 0)", *, prefix=()):
        process = subprocess.Popen([*prefix, sys.executable, "-c",
                                    f"import mmap,os,sys,time; fd = {how}; time.sleep({hold})", str(path)])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_holding_a_camera_shows_until_it_is_let_go(self):
        process = self.other(self.dev / "video0", 30)
        self.run_for(1)
        self.assertEqual(self.users, [[("camera", process.pid)]])
        process.kill()
        self.run_for(app_in_use.SHOWN + 0.6)
        self.assertEqual(self.users[-1], [])

    def test_looking_for_cameras_is_not_using_one(self):
        self.other(self.dev / "video0", 0.02)
        self.run_for(1.2)
        self.assertEqual(self.users, [])

    def test_again_and_again_is(self):
        script = "[os.close(os.open(sys.argv[1], 0)) or time.sleep({}) for _ in range({})] and 0"
        self.other(self.dev / "video0", 0, script.format(0.05, 20))  # PipeWire trying a new device
        self.run_for(1.8)
        self.assertEqual(self.users, [])
        self.other(self.dev / "video0", 0, script.format(0.25, 20))
        self.run_for(5)
        self.assertEqual(self.users[:1], [[("camera", 0)]])

    def test_a_mapping_is_enough_without_a_descriptor(self):
        how = ("os.open(sys.argv[1], os.O_RDWR); m = mmap.mmap(fd, 0, mmap.MAP_SHARED); os.close(fd); fd = m")
        self.assertIn("video0", str(self.dev / "video0"))
        process = self.other(self.dev / "video0", 30, how)
        self.run_for(1)
        self.assertEqual(self.users[:1], [[("camera", process.pid)]])

    def test_one_plugged_in_later_and_a_capture_device(self):
        (self.dev / "video4").touch()
        (self.dev / "video9").touch()  # a codec
        (self.dev / "snd/pcmC1D0c").touch()
        (self.dev / "snd/pcmC1D0p").touch()
        self.run_for(0.5)
        camera = self.other(self.dev / "video4", 30)
        for name in ("video9", "snd/pcmC1D0p"):
            self.other(self.dev / name, 30)
        sound = self.other(self.dev / "snd/pcmC1D0c", 30)
        self.run_for(1.2)
        self.assertEqual(self.users[-1], [("camera", camera.pid), ("microphone", sound.pid)])

    def test_another_name_in_a_sandbox_hides_nothing(self):
        prefix = ["bwrap", "--ro-bind", "/", "/", "--tmpfs", "/mnt", "--bind", str(self.dev / "video0"), "/mnt/x"]
        if subprocess.run([*prefix, "true"], capture_output=True).returncode:
            self.skipTest("no bubblewrap here")
        self.other("/mnt/x", 30, prefix=prefix)
        self.run_for(1.2)
        self.assertEqual([kind for kind, pid in self.users[-1] if pid], ["camera"])

    def test_what_pipewire_has_open_is_known_and_no_applications(self):
        for unit in ("pipewire.service", "wireplumber.service", "wireplumber@video-capture.service"):
            self.assertTrue(app_in_use._SOUND_SERVERS.search(f"0::/session.slice/{unit}"), unit)
        with mock.patch.object(app_in_use, "_SOUND_SERVERS", re.compile("")):
            self.other(self.dev / "video0", 30)
            self.run_for(1.2)
        self.assertEqual(self.users, [])

    def test_an_open_nobody_can_be_found_for_is_shown(self):
        self.devices.find = lambda nodes: {}
        process = self.other(self.dev / "video0", 30)
        self.run_for(1)
        self.assertEqual(self.users, [[("camera", 0)]])
        process.kill()
        self.run_for(app_in_use.SHOWN + 0.6)
        self.assertEqual(self.users[-1], [])


if __name__ == "__main__":
    unittest.main()
