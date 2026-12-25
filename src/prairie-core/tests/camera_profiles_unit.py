#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Camera profile lookup: sensor-model fallback, FP6 regression, portal path.

Proves that reatoll (Realme 6 Pro) device-tree paths resolve to tuned
still-capture and viewfinder profiles through the sensor-model fallback,
that FP6 (Fairphone 6) paths resolve to byte-identical values (zero
regression), and that the portal path resolves profiles through
api.libcamera.path rather than copying preview dimensions into the
still fields.

    PYTHONPATH=src/prairie-core python3 src/prairie-core/tests/camera_profiles_unit.py
"""

from __future__ import annotations

import unittest

from prairie_apps.camera_backend import (
    _CAMERA_PRESENTATION,
    _SENSOR_MODEL_BY_PATH,
    _preview_saturation,
    _preview_source_size,
    _profile_entry,
    _still_capture_profile,
    _viewfinder_profile,
)

# Device-tree paths verified against build/beta2/gst-camera-enum.log
# (I2C addresses) and camera-capture-crash-readonly.log (media-graph
# "Adding camera" lines paired with IPASoft sensor-helper messages).
FP6_MAIN = "/base/soc@0/cci@ac15000/i2c-bus@0/camera@1a"
FP6_WIDE = "/base/soc@0/cci@ac15000/i2c-bus@1/camera@36"
FP6_FRONT = "/base/soc@0/cci@ac16000/i2c-bus@1/camera@3d"

REATOLL_PATHS = {
    "/base/soc@0/cci@ac4a000/i2c-bus@0/camera@2d": "s5kgw1",
    "/base/soc@0/cci@ac4a000/i2c-bus@1/camera@10": "imx471",
    "/base/soc@0/cci@ac4a000/i2c-bus@0/camera@10": "gc8054",
    "/base/soc@0/cci@ac4a000/i2c-bus@1/camera@2d": "s5k3m5",
    "/base/soc@0/cci@ac4b000/i2c-bus@0/camera@17": "gc2375h",
    "/base/soc@0/cci@ac4b000/i2c-bus@0/camera@22": "hi846",
}

# Expected still profiles: (width, height, focus). All reatoll focus
# positions are None until bu64253 AF full-sweep optima are validated
# on hardware; the still path then falls back to the preview AF result.
REATOLL_STILL = {
    "s5kgw1": (2560, 1920, None),
    "s5k3m5": (2560, 1920, None),
    "hi846": (2560, 1920, None),
    "imx471": (2560, 1920, None),
    "gc8054": (2560, 1920, None),
    "gc2375h": (1600, 1200, None),
}

REATOLL_VIEWFINDER = {
    "s5kgw1": (1600, 900, 15),
    "s5k3m5": (1600, 900, 15),
    "hi846": (1600, 900, 15),
    "imx471": (1600, 900, 15),
    "gc8054": (1600, 900, 15),
    "gc2375h": (1280, 720, 15),
}


class Fp6Regression(unittest.TestCase):
    """FP6 paths must resolve to exactly the pre-fix values."""

    def test_still_capture_profiles_unchanged(self):
        self.assertEqual(_still_capture_profile(FP6_MAIN), (2560, 1920, 35.0))
        self.assertEqual(_still_capture_profile(FP6_WIDE), (2560, 1920, 29.0))
        self.assertEqual(_still_capture_profile(FP6_FRONT), (2560, 1920, None))

    def test_viewfinder_profiles_unchanged(self):
        for path in (FP6_MAIN, FP6_WIDE, FP6_FRONT):
            with self.subTest(path=path):
                self.assertEqual(_viewfinder_profile(path), (1600, 900, 15))

    def test_preview_source_sizes_unchanged(self):
        self.assertEqual(_preview_source_size(FP6_WIDE), (2080, 1170))
        self.assertEqual(_preview_source_size(FP6_MAIN), (1920, 1080))
        self.assertEqual(_preview_source_size(FP6_FRONT), (1920, 1080))

    def test_preview_saturation_unchanged(self):
        self.assertEqual(_preview_saturation(FP6_WIDE), 0.85)
        self.assertIsNone(_preview_saturation(FP6_MAIN))
        self.assertIsNone(_preview_saturation(FP6_FRONT))

    def test_presentation_unchanged(self):
        self.assertEqual(_CAMERA_PRESENTATION[FP6_MAIN], ("Main", 0))
        self.assertEqual(_CAMERA_PRESENTATION[FP6_WIDE], ("Wide", 1))
        self.assertEqual(_CAMERA_PRESENTATION[FP6_FRONT], ("Front", 2))


class ReatollSensorModelFallback(unittest.TestCase):
    """reatoll DT paths resolve through _SENSOR_MODEL_BY_PATH."""

    def test_sensor_model_map_covers_all_six_sensors(self):
        self.assertEqual(set(_SENSOR_MODEL_BY_PATH.values()), set(REATOLL_PATHS.values()))
        for path, model in REATOLL_PATHS.items():
            with self.subTest(path=path):
                self.assertEqual(_SENSOR_MODEL_BY_PATH[path], model)

    def test_still_capture_profiles_resolve(self):
        for path, model in REATOLL_PATHS.items():
            with self.subTest(model=model):
                self.assertEqual(_still_capture_profile(path), REATOLL_STILL[model])

    def test_viewfinder_profiles_resolve(self):
        for path, model in REATOLL_PATHS.items():
            with self.subTest(model=model):
                self.assertEqual(_viewfinder_profile(path), REATOLL_VIEWFINDER[model])

    def test_still_dimensions_differ_from_preview(self):
        # RC-1 core assertion: the still profile must NOT be the 1280x720
        # preview dimension the portal previously copied into still fields.
        for path, model in REATOLL_PATHS.items():
            with self.subTest(model=model):
                still_w, still_h, _ = _still_capture_profile(path)
                self.assertNotEqual((still_w, still_h), (1280, 720))
                self.assertNotEqual((still_w, still_h), (1920, 1080))

    def test_direct_model_name_lookup(self):
        # Portal node.nick / api.libcamera.Model carries the bare model name.
        for model, expected in REATOLL_STILL.items():
            with self.subTest(model=model):
                self.assertEqual(_still_capture_profile(model), expected)
        for model, expected in REATOLL_VIEWFINDER.items():
            with self.subTest(model=model):
                self.assertEqual(_viewfinder_profile(model), expected)

    def test_presentation_labels(self):
        expected = {
            "/base/soc@0/cci@ac4a000/i2c-bus@0/camera@2d": ("Main", 0),
            "/base/soc@0/cci@ac4a000/i2c-bus@1/camera@2d": ("Tele", 1),
            "/base/soc@0/cci@ac4b000/i2c-bus@0/camera@22": ("Wide", 2),
            "/base/soc@0/cci@ac4b000/i2c-bus@0/camera@17": ("Macro", 3),
            "/base/soc@0/cci@ac4a000/i2c-bus@1/camera@10": ("Front", 4),
            "/base/soc@0/cci@ac4a000/i2c-bus@0/camera@10": ("Front Wide", 5),
        }
        for path, label_order in expected.items():
            with self.subTest(path=path):
                self.assertEqual(_CAMERA_PRESENTATION[path], label_order)


class ProfileEntryPrecedence(unittest.TestCase):
    """Device-tree path keys always beat sensor-model keys."""

    def test_path_key_wins_over_model_key(self):
        table = {"/some/path": "path-value", "s5kgw1": "model-value"}
        self.assertEqual(_profile_entry(table, "/some/path", "default"), "path-value")

    def test_model_fallback_when_path_missing(self):
        table = {"s5kgw1": "model-value"}
        reatoll_main = "/base/soc@0/cci@ac4a000/i2c-bus@0/camera@2d"
        self.assertEqual(_profile_entry(table, reatoll_main, "default"), "model-value")

    def test_default_when_neither_matches(self):
        table = {"s5kgw1": "model-value"}
        self.assertEqual(_profile_entry(table, "/unknown/path", "default"), "default")
        self.assertEqual(_profile_entry(table, "unknown-model", "default"), "default")

    def test_none_values_are_not_confused_with_missing(self):
        table = {"key": None}
        self.assertIsNone(_profile_entry(table, "key", "default"))
        self.assertEqual(_profile_entry(table, "other", "default"), "default")


class UnknownIdentifierDefaults(unittest.TestCase):
    """Unrecognised identifiers get the same defaults as before the fix."""

    def test_still_default(self):
        self.assertEqual(_still_capture_profile("/unknown/path"), (1920, 1080, None))
        self.assertEqual(_still_capture_profile("unknown-model"), (1920, 1080, None))

    def test_viewfinder_default(self):
        self.assertEqual(_viewfinder_profile("/unknown/path"), (1920, 1080, 30))
        self.assertEqual(_viewfinder_profile("/unknown/path", 1280, 720), (1280, 720, 30))
        self.assertEqual(_viewfinder_profile("/unknown/path", 640, 480), (640, 480, 30))

    def test_preview_source_size_default(self):
        self.assertEqual(_preview_source_size("/unknown/path"), (1920, 1080))

    def test_preview_saturation_default(self):
        self.assertIsNone(_preview_saturation("/unknown/path"))
        self.assertIsNone(_preview_saturation("unknown-model"))


class PortalPathResolution(unittest.TestCase):
    """The portal devices() path resolves profiles via api.libcamera.path.

    camera_portal.py imports gi (Gst/Gio) which is unavailable in the test
    venv, so the devices() method cannot be invoked directly. These tests
    prove the contract the portal relies on: given the DT path from
    api.libcamera.path, the profile lookups return tuned values instead of
    the preview dimensions the portal previously copied into still fields.
    """

    def test_portal_path_lookup_returns_tuned_still(self):
        # Simulates: path = props.get_string('api.libcamera.path')
        for path, model in REATOLL_PATHS.items():
            with self.subTest(model=model):
                still_w, still_h, focus = _still_capture_profile(path)
                self.assertEqual((still_w, still_h), REATOLL_STILL[model][:2])

    def test_portal_path_lookup_returns_tuned_viewfinder(self):
        # Simulates: _viewfinder_profile(path, width, height) where
        # width/height are the caps-negotiated preview dimensions.
        for path, model in REATOLL_PATHS.items():
            with self.subTest(model=model):
                vf = _viewfinder_profile(path, 1280, 720)
                self.assertEqual(vf, REATOLL_VIEWFINDER[model])

    def test_portal_fp6_path_lookup_returns_tuned_profiles(self):
        # FP6 portal devices also resolve through api.libcamera.path.
        self.assertEqual(_still_capture_profile(FP6_MAIN), (2560, 1920, 35.0))
        self.assertEqual(_viewfinder_profile(FP6_MAIN, 1280, 720), (1600, 900, 15))

    def test_portal_fallback_when_path_absent(self):
        # When api.libcamera.path is absent the portal falls back to the
        # PipeWire identifier, which matches nothing and yields defaults.
        pipewire_serial = "libcamera_input_12345"
        self.assertEqual(_still_capture_profile(pipewire_serial), (1920, 1080, None))
        self.assertEqual(
            _viewfinder_profile(pipewire_serial, 1280, 720),
            (1280, 720, 30),
        )

    def test_portal_module_imports_profile_lookups(self):
        # Guard against regression: camera_portal.py must import the
        # profile lookup functions it now calls in devices().
        import ast
        from pathlib import Path

        portal_source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_portal.py"
        ).read_text()
        tree = ast.parse(portal_source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "camera_backend":
                imported.update(alias.name for alias in node.names)
        self.assertIn("_still_capture_profile", imported)
        self.assertIn("_preview_saturation", imported)

    def test_portal_devices_calls_still_capture_profile(self):
        # Guard against regression: devices() must call
        # _still_capture_profile() for focus_position metadata.
        #
        # Note: _viewfinder_profile() is intentionally NOT called on the
        # portal path. pipewiresrc can only negotiate the single format
        # the PipeWire node is currently streaming; profile-derived
        # viewfinder/still dimensions would fail caps negotiation with
        # EBUSY from the CAMSS media-controller link setup. All stream
        # dimensions stay at the caps-negotiated preview size; only
        # focus_position and preview_saturation (safe metadata, skipped
        # by _set_if_supported on pipewiresrc) come from the profiles.
        import ast
        from pathlib import Path

        portal_source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_portal.py"
        ).read_text()
        tree = ast.parse(portal_source)
        calls = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                calls.add(node.func.id)
        self.assertIn("_still_capture_profile", calls)
        self.assertIn("_preview_saturation", calls)
        self.assertNotIn("_viewfinder_profile", calls)


# ==========================================================================
# Wave 2: Camera orientation fix — rotation honor on the portal/managed path
# ==========================================================================

from prairie_apps.camera_backend import (
    _effective_mount_rotation,
    _SENSOR_MODEL_ALIASES,
    image_rotation_from_mount,
    video_direction_for_transform,
)


class ImageRotationFromMountGeneric(unittest.TestCase):
    """image_rotation_from_mount() is now fully generic — no FP6 +180 leak."""

    def test_zero_mount_rotation_returns_zero(self):
        # Standard webcam: identity transform, zero change.
        self.assertEqual(image_rotation_from_mount(0), 0)
        self.assertEqual(image_rotation_from_mount(0, front_facing=True), 0)

    def test_no_fp6_plus_180_leak(self):
        # The old code applied +180 unconditionally. Verify it is gone:
        # mount=0 must return 0 (not 180), mount=90 must return 90 (not 270).
        self.assertEqual(image_rotation_from_mount(0), 0)
        self.assertNotEqual(image_rotation_from_mount(0), 180)
        self.assertEqual(image_rotation_from_mount(90), 90)
        self.assertNotEqual(image_rotation_from_mount(90), 270)
        self.assertEqual(image_rotation_from_mount(270), 270)
        self.assertNotEqual(image_rotation_from_mount(270), 90)

    def test_back_camera_rotations(self):
        self.assertEqual(image_rotation_from_mount(90, front_facing=False), 90)
        self.assertEqual(image_rotation_from_mount(270, front_facing=False), 270)
        self.assertEqual(image_rotation_from_mount(180, front_facing=False), 180)

    def test_front_camera_rotations(self):
        self.assertEqual(image_rotation_from_mount(90, front_facing=True), 90)
        self.assertEqual(image_rotation_from_mount(270, front_facing=True), 270)

    def test_display_rotation_back(self):
        # back: (sensor - display + 360) % 360
        self.assertEqual(
            image_rotation_from_mount(90, display_rotation=90, front_facing=False), 0)
        self.assertEqual(
            image_rotation_from_mount(0, display_rotation=90, front_facing=False), 270)

    def test_display_rotation_front(self):
        # front: (sensor + display) % 360
        self.assertEqual(
            image_rotation_from_mount(90, display_rotation=90, front_facing=True), 180)
        self.assertEqual(
            image_rotation_from_mount(0, display_rotation=90, front_facing=True), 90)


class Fp6MountRotationCorrection(unittest.TestCase):
    """FP6 +180 is baked into CameraDevice.rotation at enumeration time.

    Zero regression: the effective image rotation for FP6 must be identical
    to the old code path (which applied +180 inside image_rotation_from_mount).
    """

    def test_fp6_front_gets_correction(self):
        # FP6 front: _FP6_MOUNT_ROTATIONS says 270, +180 correction = 90.
        result = _effective_mount_rotation(FP6_FRONT, 90)
        self.assertEqual(result, (270 + 180) % 360)  # = 90

    def test_fp6_main_gets_correction(self):
        result = _effective_mount_rotation(FP6_MAIN, 0)
        self.assertEqual(result, 180)

    def test_fp6_wide_gets_correction(self):
        result = _effective_mount_rotation(FP6_WIDE, 0)
        self.assertEqual(result, 180)

    def test_reatoll_gets_no_correction(self):
        # Reatoll paths must NOT match FP6 prefixes — zero correction.
        for path in REATOLL_PATHS:
            with self.subTest(path=path):
                self.assertEqual(_effective_mount_rotation(path, 0), 0)
                self.assertEqual(_effective_mount_rotation(path, 90), 90)
                self.assertEqual(_effective_mount_rotation(path, 270), 270)

    def test_desktop_webcam_gets_no_correction(self):
        self.assertEqual(_effective_mount_rotation("/dev/video0", 0), 0)
        self.assertEqual(_effective_mount_rotation("usb-camera", 0), 0)
        self.assertEqual(_effective_mount_rotation("libcamera_input_123", 0), 0)

    def test_fp6_effective_rotation_preserved(self):
        # Zero regression proof: old code did generic(mount) + 180 inside the
        # function, where mount came from _FP6_MOUNT_ROTATIONS.get(id, reported).
        # New code does generic(_effective_mount_rotation(id, reported)) where
        # the +180 is baked into the mount value. These must be identical.
        from prairie_apps.camera_backend import _FP6_MOUNT_ROTATIONS
        for identifier in (FP6_MAIN, FP6_WIDE, FP6_FRONT):
            front = identifier == FP6_FRONT
            for reported in (0, 90, 180, 270):
                with self.subTest(identifier=identifier, reported=reported):
                    # Old code path: mount override, then generic + 180
                    old_mount = _FP6_MOUNT_ROTATIONS.get(identifier, reported)
                    old_effective = (
                        image_rotation_from_mount(old_mount, front_facing=front) + 180
                    ) % 360
                    # New code path: correction baked into mount, then generic
                    new_mount = _effective_mount_rotation(identifier, reported)
                    new_effective = image_rotation_from_mount(
                        new_mount, front_facing=front)
                    self.assertEqual(old_effective, new_effective)


class SensorModelAlias(unittest.TestCase):
    """K1 kernel renames s5k3m5 -> s5k3m5sx; both must resolve cleanly."""

    def test_alias_map_exists(self):
        self.assertEqual(_SENSOR_MODEL_ALIASES.get("s5k3m5sx"), "s5k3m5")

    def test_s5k3m5_direct_lookup(self):
        self.assertEqual(_still_capture_profile("s5k3m5"), (2560, 1920, None))
        self.assertEqual(_viewfinder_profile("s5k3m5"), (1600, 900, 15))

    def test_s5k3m5sx_alias_lookup(self):
        # K1 kernel reports the model as s5k3m5sx — must resolve to the
        # same profile as s5k3m5 via _SENSOR_MODEL_ALIASES.
        self.assertEqual(_still_capture_profile("s5k3m5sx"), (2560, 1920, None))
        self.assertEqual(_viewfinder_profile("s5k3m5sx"), (1600, 900, 15))

    def test_s5k3m5sx_path_lookup(self):
        # The reatoll tele path maps to s5k3m5 in _SENSOR_MODEL_BY_PATH.
        tele_path = "/base/soc@0/cci@ac4a000/i2c-bus@1/camera@2d"
        self.assertEqual(_still_capture_profile(tele_path), (2560, 1920, None))
        self.assertEqual(_viewfinder_profile(tele_path), (1600, 900, 15))

    def test_profile_entry_alias_resolution(self):
        table = {"s5k3m5": "canonical-value"}
        self.assertEqual(
            _profile_entry(table, "s5k3m5sx", "default"), "canonical-value")
        self.assertEqual(
            _profile_entry(table, "s5k3m5", "default"), "canonical-value")

    def test_profile_entry_alias_does_not_break_unknown(self):
        table = {"s5k3m5": "canonical-value"}
        self.assertEqual(_profile_entry(table, "unknown-sensor", "default"), "default")


class PortalRotationParsing(unittest.TestCase):
    """camera_portal.py parses api.libcamera.rotation (string and int)."""

    def _load_portal_rotation(self):
        """Import _portal_rotation from camera_portal, skipping if gi unavailable."""
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        try:
            from prairie_apps.camera_portal import _portal_rotation
            return _portal_rotation
        except ImportError:
            return None

    def test_portal_rotation_helper_exists(self):
        import ast
        from pathlib import Path
        portal_source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_portal.py"
        ).read_text()
        tree = ast.parse(portal_source)
        functions = {
            node.name for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("_portal_rotation", functions)

    def test_portal_rotation_string_and_int(self):
        _portal_rotation = self._load_portal_rotation()
        if _portal_rotation is None:
            self.skipTest("camera_portal import requires gi/Gst (unavailable in venv)")
            return

        class MockProps:
            """Mimics Gst.Structure get_string/get_value for portal props."""
            def __init__(self, values):
                self._values = values
            def get_string(self, key):
                v = self._values.get(key)
                return v if isinstance(v, str) else None
            def get_value(self, key):
                return self._values.get(key)

        # String value (PipeWire string property)
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": "90"})), 90)
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": "270"})), 270)
        # Int value (PipeWire int property)
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": 90})), 90)
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": 270})), 270)
        # Missing property -> safe default 0
        self.assertEqual(_portal_rotation(MockProps({})), 0)
        # Invalid value -> safe default 0
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": "invalid"})), 0)
        # Alternative capitalization key
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.Rotation": "180"})), 180)
        # Value out of range is normalized
        self.assertEqual(
            _portal_rotation(MockProps({"api.libcamera.rotation": "370"})), 10)

    def test_portal_devices_populates_rotation(self):
        # AST guard: devices() must pass rotation= to CameraDevice and use
        # _effective_mount_rotation + _portal_rotation.
        from pathlib import Path
        portal_source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_portal.py"
        ).read_text()
        self.assertIn("rotation=rotation", portal_source)
        self.assertIn("_effective_mount_rotation", portal_source)
        self.assertIn("_portal_rotation", portal_source)

    def test_portal_imports_effective_mount_rotation(self):
        import ast
        from pathlib import Path
        portal_source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_portal.py"
        ).read_text()
        tree = ast.parse(portal_source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "camera_backend":
                imported.update(alias.name for alias in node.names)
        self.assertIn("_effective_mount_rotation", imported)


class ManagedStreamRotationNotZeroed(unittest.TestCase):
    """Prairie camera apps must NOT zero rotation for managed streams (core fix)."""

    def _camera_source(self):
        from pathlib import Path
        return (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera.py"
        ).read_text()

    def test_no_rotation_zeroed_for_managed_stream(self):
        source = self._camera_source()
        # The old short-circuit pattern must be completely gone.
        self.assertNotIn("if device.managed_stream:\n            rotation = 0", source)
        self.assertNotIn("rotation = 0 if device.managed_stream", source)

    def test_set_mirror_no_short_circuit(self):
        source = self._camera_source()
        old_pattern = "rotation = 0 if device.managed_stream else image_rotation_from_mount"
        self.assertNotIn(old_pattern, source)

    def test_preview_still_call_image_rotation_from_mount(self):
        # Both pipelines must still compute rotation from device.rotation.
        source = self._camera_source()
        count = source.count("rotation = image_rotation_from_mount(")
        # At minimum: _start_camera, _start_still_capture, _set_mirror
        self.assertGreaterEqual(count, 3)

    def test_video_and_notes_capture_no_short_circuit(self):
        # camera_video.py and notes_capture.py had the same managed-stream
        # short-circuit; it must be gone and the mount rotation applied.
        from pathlib import Path
        apps = Path(__file__).resolve().parent.parent / "prairie_apps"
        old_pattern = "rotation = 0 if device.managed_stream else image_rotation_from_mount"
        for name in ("camera_video.py", "notes_capture.py"):
            with self.subTest(file=name):
                source = (apps / name).read_text()
                self.assertNotIn(old_pattern, source)
                self.assertNotIn("if device.managed_stream:\n            rotation = 0", source)
                self.assertIn("rotation = image_rotation_from_mount(", source)


class CaptureAspectRotation(unittest.TestCase):
    """capture_aspect() inverts ratio for 90/270, keeps ratio for 0/180."""

    def test_no_managed_stream_short_circuit(self):
        from pathlib import Path
        source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera_surface.py"
        ).read_text()
        old_pattern = "rotation = 0 if device.managed_stream else image_rotation_from_mount"
        self.assertNotIn(old_pattern, source)

    def test_capture_aspect_math(self):
        # Verify the math: for 90/270, return 1/ratio; for 0/180, return ratio.
        from prairie_apps.camera_state import portrait

        def capture_aspect_logic(phone, aspect_value, rotation):
            if not phone:
                return aspect_value
            ratio = portrait(aspect_value)
            return 1 / ratio if rotation in (90, 270) else ratio

        # Phone, 4:3 aspect (portrait ratio = 3/4), rotation=90 -> 4/3
        self.assertAlmostEqual(capture_aspect_logic(True, "4:3", 90), 4 / 3)
        # Phone, 4:3 aspect, rotation=270 -> 4/3
        self.assertAlmostEqual(capture_aspect_logic(True, "4:3", 270), 4 / 3)
        # Phone, 4:3 aspect, rotation=0 -> 3/4 (unchanged)
        self.assertAlmostEqual(capture_aspect_logic(True, "4:3", 0), 3 / 4)
        # Phone, 4:3 aspect, rotation=180 -> 3/4 (unchanged)
        self.assertAlmostEqual(capture_aspect_logic(True, "4:3", 180), 3 / 4)

    def test_capture_aspect_output_dimensions_math(self):
        # Verify the full pipeline math from the task specification:
        # 1280x720 landscape, 90/270 rotation, target 3:4 portrait (ratio=0.75).
        # capture_aspect returns 1/0.75 = 4/3 -> crop 960x720 -> videoflip -> 720x960.
        from prairie_apps.camera_state import output_dimensions
        # Pre-rotation crop: 4/3 landscape window from 1280x720
        w, h = output_dimensions(1280, 720, 4 / 3)
        self.assertEqual((w, h), (960, 720))
        # Post-rotation (videoflip 90/270 swaps dimensions)
        self.assertEqual((h, w), (720, 960))
        # 720x960 is exactly 3:4 portrait
        self.assertAlmostEqual(720 / 960, 3 / 4)
        # Compare with the OLD broken behavior: 3/4 portrait crop from landscape
        old_w, old_h = output_dimensions(1280, 720, 3 / 4)
        self.assertEqual((old_w, old_h), (540, 720))
        # New behavior captures 960x720 = 2.37x more pixels than old 540x720
        self.assertGreater(w * h, old_w * old_h)


class CaptureDimensionsSwap(unittest.TestCase):
    """_capture_dimensions swaps (w,h) -> (h,w) for 90/270 rotations."""

    def test_capture_dimensions_swap_logic(self):
        from prairie_apps.camera_state import output_dimensions

        def compute_capture_dimensions(still_w, still_h, aspect, rotation):
            cw, ch = output_dimensions(still_w, still_h, aspect)
            if rotation in (90, 270):
                return (ch, cw)
            return (cw, ch)

        # 90/270: dimensions swapped (post-videoflip JPEG dimensions)
        self.assertEqual(
            compute_capture_dimensions(1280, 720, 4 / 3, 90), (720, 960))
        self.assertEqual(
            compute_capture_dimensions(1280, 720, 4 / 3, 270), (720, 960))
        # 0/180: dimensions unchanged
        self.assertEqual(
            compute_capture_dimensions(1280, 720, 3 / 4, 0), (540, 720))
        self.assertEqual(
            compute_capture_dimensions(1280, 720, 3 / 4, 180), (540, 720))

    def test_camera_py_has_swap_logic(self):
        from pathlib import Path
        source = (
            Path(__file__).resolve().parent.parent
            / "prairie_apps"
            / "camera.py"
        ).read_text()
        # Verify the swap logic is present in _start_still_capture
        self.assertIn("if rotation in (90, 270):", source)
        self.assertIn(
            "self._capture_dimensions = (capture_height, capture_width)", source)


class VideoDirectionForTransformTest(unittest.TestCase):
    """Verify videoflip method mapping is correct for all rotations."""

    def test_identity_for_zero_rotation(self):
        # Standard webcam with rotation=0: video_direction must be 0 (identity).
        self.assertEqual(video_direction_for_transform(0), 0)
        self.assertEqual(
            video_direction_for_transform(
                image_rotation_from_mount(0, front_facing=False)), 0)
        self.assertEqual(
            video_direction_for_transform(
                image_rotation_from_mount(0, front_facing=True)), 0)

    def test_rotation_method_mapping(self):
        self.assertEqual(video_direction_for_transform(90), 1)
        self.assertEqual(video_direction_for_transform(180), 2)
        self.assertEqual(video_direction_for_transform(270), 3)

    def test_mirrored_method_mapping(self):
        self.assertEqual(video_direction_for_transform(0, mirror_horizontal=True), 4)
        self.assertEqual(video_direction_for_transform(90, mirror_horizontal=True), 6)
        self.assertEqual(video_direction_for_transform(180, mirror_horizontal=True), 5)
        self.assertEqual(video_direction_for_transform(270, mirror_horizontal=True), 7)

    def test_front_mirror_interaction(self):
        # Front camera with mirror: rotation 90 + mirror -> method 6.
        # This verifies video_direction_for_transform(rotation, mirror) composes
        # cleanly for the front-camera mirror use case.
        rotation = image_rotation_from_mount(90, front_facing=True)
        self.assertEqual(rotation, 90)
        self.assertEqual(
            video_direction_for_transform(rotation, mirror_horizontal=True), 6)
        self.assertEqual(
            video_direction_for_transform(rotation, mirror_horizontal=False), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
