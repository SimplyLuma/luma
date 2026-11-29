# SPDX-License-Identifier: Apache-2.0
"""A capsule's Chromium or Electron application reaches the camera through the portal.

A capsule has no /dev/video*. Chromium and Electron open V4L2 nodes unless
WebRtcPipeWireCamera is on, so without it they see no camera and the camera
portal never asks. The feature joins Luma's one --enable-features, which must
not replace features the publisher enables on its own command line.
"""
import os
import tempfile
import unittest

from luma_installer import capsule_runtime, closure_launcher, launch_guard, launcher

CHROMIUM = {"chromium": True, "application_id": "deb-camera-example"}


def features(flags: list[str]) -> list[str]:
    switches = [f for f in flags if f.startswith("--enable-features=")]
    assert len(switches) <= 1, flags
    return switches[0].split("=", 1)[1].split(",") if switches else []


class Isolated(unittest.TestCase):
    def setUp(self):
        self._previous = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
        os.environ.pop("LUMA_ENERGY_FLAGS", None)

    def tearDown(self):
        if self._previous is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._previous


class CameraFeature(Isolated):
    def test_chromium_uses_the_camera_portal(self):
        named = features(capsule_runtime.payload_arguments(CHROMIUM, wayland=True))
        self.assertIn("WebRtcPipeWireCamera", named)
        self.assertEqual(len(named), len(set(named)))

    def test_not_for_applications_that_are_not_chromium(self):
        self.assertEqual(capsule_runtime.payload_arguments({"chromium": False}, wayland=True), [])

    def test_the_person_can_turn_it_off_alone(self):
        capsule_runtime.record_flag_backoff("deb-camera-example", "camera")
        flags = capsule_runtime.payload_arguments(CHROMIUM, wayland=True)
        self.assertNotIn("WebRtcPipeWireCamera", features(flags))
        self.assertIn("WaylandWindowDecorations", features(flags))
        rows = {row["group"]: row for row in capsule_runtime.flag_overrides("deb-camera-example")}
        self.assertFalse(rows["camera"]["active"])
        self.assertTrue(rows["wayland"]["active"])


class PublishersOwnFeatures(Isolated):
    def test_its_enabled_features_are_kept_in_lumas_switch(self):
        own = ["/opt/app/app", "--enable-features=UseOzonePlatform,Foo:param/1", "%U"]
        named = features(capsule_runtime.payload_arguments(CHROMIUM, True, own))
        self.assertEqual(named[:2], ["UseOzonePlatform", "Foo:param/1"])
        self.assertIn("WebRtcPipeWireCamera", named)

    def test_the_last_of_its_switches_is_the_one_chromium_keeps(self):
        own = ["app", "--enable-features=Old", "--enable-features=New"]
        named = features(capsule_runtime.payload_arguments(CHROMIUM, True, own))
        self.assertIn("New", named)
        self.assertNotIn("Old", named)

    def test_a_feature_it_enables_is_not_named_twice(self):
        own = ["app", "--enable-features=WebRtcPipeWireCamera"]
        named = features(capsule_runtime.payload_arguments(CHROMIUM, True, own))
        self.assertEqual(named.count("WebRtcPipeWireCamera"), 1)

    def test_a_feature_it_disables_stays_disabled(self):
        own = ["app", "--disable-features=WebRtcPipeWireCamera,VaapiIgnoreDriverChecks"]
        named = features(capsule_runtime.payload_arguments(CHROMIUM, True, own))
        self.assertNotIn("WebRtcPipeWireCamera", named)
        self.assertNotIn("VaapiIgnoreDriverChecks", named)
        self.assertIn("WaylandWindowDecorations", named)

    def test_the_number_of_switches_does_not_change(self):
        # A handoff to a running browser counts the capsule's switches.
        own = ["app", "--enable-features=Foo"]
        self.assertEqual(len(capsule_runtime.payload_arguments(CHROMIUM, True, own)),
                         len(capsule_runtime.CHROMIUM_FLAGS))

    def test_a_store_tree_passes_its_command(self):
        record = {"id": "tree-camera", "exports": {"command": "/app/bin/app --enable-features=Foo", "chromium": True}}
        arguments = closure_launcher.payload(record, True, ["file.txt"])
        switches = [a for a in arguments if a.startswith("--enable-features=")]
        self.assertEqual(switches[0], "--enable-features=Foo")
        self.assertTrue(switches[-1].startswith("--enable-features=Foo,"))
        self.assertIn("WebRtcPipeWireCamera", switches[-1])
        self.assertEqual(arguments[-1], "file.txt")


class RetryWithoutLumasSwitches(Isolated):
    def test_a_merged_switch_is_dropped_and_the_publishers_kept(self):
        attempts: list[list[str]] = []
        own = ["/usr/bin/thing", "--enable-features=Foo"]
        ours = capsule_runtime.payload_arguments(CHROMIUM, True, own)

        def fake_run(arguments, **_kwargs):
            attempts.append(list(arguments))
            return (1, 0.2, ["boom"]) if len(attempts) == 1 else (0, 30.0, [])

        originals = (launch_guard.run, launch_guard.classify, launch_guard.report,
                     launch_guard.journal_backoff, launch_guard.should_capture)
        try:
            launch_guard.run = fake_run
            launch_guard.classify = lambda status, seconds, stderr: (
                None if status == 0 else launch_guard.Failure("crash", status, seconds))
            launch_guard.report = lambda *a, **k: None
            launch_guard.journal_backoff = lambda *a, **k: None
            launch_guard.should_capture = lambda: False
            self.assertEqual(launcher._guarded(CHROMIUM, [*own, *ours]), 0)
        finally:
            (launch_guard.run, launch_guard.classify, launch_guard.report,
             launch_guard.journal_backoff, launch_guard.should_capture) = originals
        self.assertEqual(attempts[1], own)


class PipeWireInTheCapsule(unittest.TestCase):
    def test_the_capsule_has_the_library_the_camera_stream_needs(self):
        self.assertIn("libpipewire-0.3-0", capsule_runtime.install_command("deb"))
        self.assertIn("pipewire-libs", capsule_runtime.install_command("rpm"))

    def test_capsules_installed_before_are_brought_up_to_date(self):
        for kind in ("deb", "rpm", "portable"):
            self.assertTrue(capsule_runtime.upgrade_needed(kind, capsule_runtime.RUNTIME_VERSION - 1), kind)


if __name__ == "__main__":
    unittest.main()
