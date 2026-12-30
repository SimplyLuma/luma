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
    _FP6_MOUNT_ROTATIONS,
    _SENSOR_MODEL_ALIASES,
    image_rotation_from_mount,
    sensor_point_from_display,
    video_direction_for_transform,
)


class ImageRotationFromMountGeneric(unittest.TestCase):
    """image_rotation_from_mount() negates the CCW DT correction to CW.

    The devicetree `rotation` property is a counter-clockwise correction
    (video-interface-devices.yaml / V4L2_CID_CAMERA_SENSOR_ROTATION);
    Android/GStreamer expect a clockwise rotation, so the value is
    negated: 0->0, 90->270, 180->180, 270->90. No device-specific offset
    leaks into the generic function.
    """

    def test_zero_mount_rotation_returns_zero(self):
        # Standard webcam: identity transform, zero change.
        self.assertEqual(image_rotation_from_mount(0), 0)
        self.assertEqual(image_rotation_from_mount(0, front_facing=True), 0)

    def test_ccw_correction_is_negated_to_clockwise(self):
        # Spec-correct CCW->CW conversion. The Wave-2 code passed the CCW
        # DT value through unchanged, rotating every 90/270 sensor the
        # wrong way (a net 180-degree error on all four reatoll rear
        # cameras). The old shared +180 hack is also gone: mount=0 must
        # return 0 (not 180) and mount=180 must return 180 (not 0).
        self.assertEqual(image_rotation_from_mount(0), 0)
        self.assertNotEqual(image_rotation_from_mount(0), 180)
        self.assertEqual(image_rotation_from_mount(90), 270)
        self.assertEqual(image_rotation_from_mount(180), 180)
        self.assertEqual(image_rotation_from_mount(270), 90)

    def test_back_camera_rotations(self):
        self.assertEqual(image_rotation_from_mount(90, front_facing=False), 270)
        self.assertEqual(image_rotation_from_mount(270, front_facing=False), 90)
        self.assertEqual(image_rotation_from_mount(180, front_facing=False), 180)

    def test_front_camera_rotations(self):
        self.assertEqual(image_rotation_from_mount(90, front_facing=True), 270)
        self.assertEqual(image_rotation_from_mount(270, front_facing=True), 90)

    def test_display_rotation_back(self):
        # back: (sensor_cw - display + 360) % 360
        self.assertEqual(
            image_rotation_from_mount(90, display_rotation=90, front_facing=False), 180)
        self.assertEqual(
            image_rotation_from_mount(0, display_rotation=90, front_facing=False), 270)

    def test_display_rotation_front(self):
        # front: (sensor_cw + display) % 360
        self.assertEqual(
            image_rotation_from_mount(90, display_rotation=90, front_facing=True), 0)
        self.assertEqual(
            image_rotation_from_mount(0, display_rotation=90, front_facing=True), 90)


class Fp6MountRotationOverride(unittest.TestCase):
    """FP6 keeps the genuine DT override; the Wave-2 +180 correction is gone.

    _FP6_MOUNT_ROTATIONS (front sensor 90->270) corrects a real devicetree
    error and stays. _FP6_MOUNT_ROTATION_CORRECTION = 180 only compensated
    for the CCW/CW sign error in image_rotation_from_mount(); with the sign
    fixed at the source it would double-correct FP6 by 180 degrees, so it
    is removed. Zero regression: for every mount value FP6 sensors actually
    carry (90/270), (m+180)%360 == (360-m)%360, so the fixed code returns
    the EXACT same image rotations as the pre-Wave-2 code path.
    """

    def test_fp6_front_keeps_genuine_dt_override(self):
        # FP6 front: DT says 90, physical mount is 270 — the override
        # replaces the reported value (and a missing one) with 270,
        # with no +180 on top.
        self.assertEqual(_effective_mount_rotation(FP6_FRONT, 90), 270)
        self.assertEqual(_effective_mount_rotation(FP6_FRONT, 0), 270)

    def test_fp6_rear_sensors_pass_through_unchanged(self):
        for identifier in (FP6_MAIN, FP6_WIDE):
            for reported in (0, 90, 180, 270):
                with self.subTest(identifier=identifier, reported=reported):
                    self.assertEqual(
                        _effective_mount_rotation(identifier, reported), reported)

    def test_reatoll_gets_no_correction(self):
        # Reatoll paths must NOT match FP6 overrides — value passes through.
        for path in REATOLL_PATHS:
            with self.subTest(path=path):
                self.assertEqual(_effective_mount_rotation(path, 0), 0)
                self.assertEqual(_effective_mount_rotation(path, 90), 90)
                self.assertEqual(_effective_mount_rotation(path, 270), 270)

    def test_desktop_webcam_gets_no_correction(self):
        self.assertEqual(_effective_mount_rotation("/dev/video0", 0), 0)
        self.assertEqual(_effective_mount_rotation("usb-camera", 0), 0)
        self.assertEqual(_effective_mount_rotation("libcamera_input_123", 0), 0)

    def test_fp6_effective_rotation_matches_pre_wave2(self):
        # Zero-regression proof against the pre-Wave-2 reference
        # implementation (reference/fedora-work-20261225/var-tmp/
        # luma-phase2-final/src/prairie-core/prairie_apps/camera_backend.py):
        #   rotation = ((mount [+/- display]) % 360 + 180) % 360
        # with mount = _FP6_MOUNT_ROTATIONS.get(id, reported) chosen at
        # enumeration time — the same override the fixed code applies.
        # For every mount value FP6 hardware carries (90/270), the shared
        # +180 and the CCW->CW negation are mathematically identical, for
        # any display rotation and either camera facing.
        def pre_wave2(mount, display=0, front=False):
            sensor = mount % 360
            disp = display % 360
            if front:
                rotation = (sensor + disp) % 360
            else:
                rotation = (sensor - disp + 360) % 360
            return (rotation + 180) % 360

        for identifier in (FP6_MAIN, FP6_WIDE, FP6_FRONT):
            front = identifier == FP6_FRONT
            for reported in (90, 270):
                mount = _FP6_MOUNT_ROTATIONS.get(identifier, reported)
                for display in (0, 90, 180, 270):
                    with self.subTest(identifier=identifier, reported=reported,
                                      display=display):
                        self.assertEqual(
                            image_rotation_from_mount(
                                _effective_mount_rotation(identifier, reported),
                                display_rotation=display,
                                front_facing=front,
                            ),
                            pre_wave2(mount, display, front),
                        )

    def test_fp6_portrait_mount_270_returns_90_like_pre_wave2(self):
        # FP6 acceptance scenario: a sensor whose effective mount is 270
        # (rear/wide DT 270, or the front override 270) yielded a 90-degree
        # clockwise image rotation for portrait (display_rotation=0) under
        # the pre-Wave-2 code; the fixed code must return the exact same 90.
        self.assertEqual(_FP6_MOUNT_ROTATIONS[FP6_FRONT], 270)
        for identifier, reported in (
            (FP6_MAIN, 270),
            (FP6_WIDE, 270),
            (FP6_FRONT, 90),  # DT 90 replaced by the 270 override
        ):
            front = identifier == FP6_FRONT
            mount = _effective_mount_rotation(identifier, reported)
            with self.subTest(identifier=identifier):
                self.assertEqual(mount, 270)
                self.assertEqual(
                    image_rotation_from_mount(mount, front_facing=front), 90)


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
        # Front camera with mirror: the DT CCW correction is negated to a
        # CW rotation first, then composed with the horizontal mirror as
        # H o R_theta (rotate first, then mirror) — the composition order
        # proven in VideoFlipDihedralMath below.
        # reatoll front main (imx471, Nura DT=270): CW 90 -> vd=1, mirror vd=6.
        rotation = image_rotation_from_mount(270, front_facing=True)
        self.assertEqual(rotation, 90)
        self.assertEqual(video_direction_for_transform(rotation), 1)
        self.assertEqual(
            video_direction_for_transform(rotation, mirror_horizontal=True), 6)
        # reatoll front wide (gc8054, Nura DT=90): CW 270 -> vd=3, mirror vd=7.
        rotation = image_rotation_from_mount(90, front_facing=True)
        self.assertEqual(rotation, 270)
        self.assertEqual(video_direction_for_transform(rotation), 3)
        self.assertEqual(
            video_direction_for_transform(rotation, mirror_horizontal=True), 7)


class VideoFlipDihedralMath(unittest.TestCase):
    """Explicit 2x2 verification of GstVideoOrientationMethod semantics.

    Pixel mappings transcribed from gst-plugins-good
    gst/videofilter/gstvideoflip.c (fetched 2026-12-26); each method maps
    dest[y][x] to a source pixel. Applied to [[A, B], [C, D]] they produce
    the matrices asserted below, which proves the composition order behind
    video_direction_for_transform()'s mirror table:
      ul-lr (6) = horizontal flip AFTER 90r  (90 CW then mirror)
      ur-ll (7) = horizontal flip AFTER 90l  (90 CCW then mirror)
    and that the code tables encode R_theta (plain) and H o R_theta
    (mirror) exactly.
    """

    SRC = (("A", "B"), ("C", "D"))

    @staticmethod
    def _apply(method, src):
        h, w = len(src), len(src[0])
        dh, dw = (w, h) if method in (1, 3, 6, 7) else (h, w)
        out = [[None] * dw for _ in range(dh)]
        for y in range(dh):
            for x in range(dw):
                if method == 0:
                    out[y][x] = src[y][x]
                elif method == 1:
                    out[y][x] = src[h - 1 - x][y]
                elif method == 2:
                    out[y][x] = src[h - 1 - y][w - 1 - x]
                elif method == 3:
                    out[y][x] = src[x][w - 1 - y]
                elif method == 4:
                    out[y][x] = src[y][w - 1 - x]
                elif method == 5:
                    out[y][x] = src[h - 1 - y][x]
                elif method == 6:
                    out[y][x] = src[x][y]
                else:
                    out[y][x] = src[h - 1 - x][w - 1 - y]
        return out

    def test_method_matrices(self):
        a, b, c, d = "A", "B", "C", "D"
        self.assertEqual(self._apply(0, self.SRC), [[a, b], [c, d]])  # identity
        self.assertEqual(self._apply(1, self.SRC), [[c, a], [d, b]])  # 90r CW
        self.assertEqual(self._apply(2, self.SRC), [[d, c], [b, a]])  # 180
        self.assertEqual(self._apply(3, self.SRC), [[b, d], [a, c]])  # 90l CCW
        self.assertEqual(self._apply(4, self.SRC), [[b, a], [d, c]])  # horiz
        self.assertEqual(self._apply(5, self.SRC), [[c, d], [a, b]])  # vert
        self.assertEqual(self._apply(6, self.SRC), [[a, c], [b, d]])  # ul-lr
        self.assertEqual(self._apply(7, self.SRC), [[d, b], [c, a]])  # ur-ll

    def test_ul_lr_is_90cw_then_horizontal_flip(self):
        # ul-lr (6) = horiz AFTER 90r. The reverse order (horiz then 90r)
        # gives ur-ll (7), not ul-lr — the order genuinely matters.
        self.assertEqual(
            self._apply(4, self._apply(1, self.SRC)), self._apply(6, self.SRC))
        self.assertEqual(
            self._apply(1, self._apply(4, self.SRC)), self._apply(7, self.SRC))

    def test_ur_ll_is_90ccw_then_horizontal_flip(self):
        self.assertEqual(
            self._apply(4, self._apply(3, self.SRC)), self._apply(7, self.SRC))

    def test_code_tables_match_rotate_then_mirror_composition(self):
        # plain table = R_theta; mirror table = H o R_theta (rotate first,
        # then mirror) for every theta — exactly what
        # video_direction_for_transform() encodes.
        rotate_cw = {0: 0, 90: 1, 180: 2, 270: 3}
        for theta, method in rotate_cw.items():
            with self.subTest(theta=theta):
                self.assertEqual(video_direction_for_transform(theta), method)
                self.assertEqual(
                    self._apply(video_direction_for_transform(theta), self.SRC),
                    self._apply(method, self.SRC),
                )
                mirrored = video_direction_for_transform(
                    theta, mirror_horizontal=True)
                self.assertEqual(
                    self._apply(mirrored, self.SRC),
                    self._apply(4, self._apply(method, self.SRC)),
                )


class ReatollNuraOrientationTable(unittest.TestCase):
    """reatoll sensors with Nura DT values -> spec-correct video-direction.

    DT rotation is a CCW correction; image_rotation_from_mount() negates it
    to the CW rotation Android/GStreamer expect, and
    video_direction_for_transform() maps that to GstVideoOrientationMethod.
    Nura DT values per reference/.incoming-fedora-home/nura.dts.
    """

    def test_rear_sensors(self):
        # (sensor, Nura DT rotation, expected CW rotation, expected vd)
        cases = (
            ("s5kgw1 rear main", 270, 90, 1),    # 90r
            ("s5k3m5 rear tele", 90, 270, 3),     # 90l
            ("hi846 rear wide", 270, 90, 1),      # 90r
            ("gc2375h rear macro", 90, 270, 3),   # 90l
        )
        for name, dt, cw, vd in cases:
            with self.subTest(sensor=name):
                rotation = image_rotation_from_mount(dt, front_facing=False)
                self.assertEqual(rotation, cw)
                self.assertEqual(video_direction_for_transform(rotation), vd)

    def test_front_sensors_mirrored(self):
        # (sensor, Nura DT rotation, CW rotation, plain vd, mirrored vd)
        cases = (
            ("imx471 front main", 270, 90, 1, 6),   # 90r / ul-lr
            ("gc8054 front wide", 90, 270, 3, 7),   # 90l / ur-ll
        )
        for name, dt, cw, vd, vd_mirror in cases:
            with self.subTest(sensor=name):
                rotation = image_rotation_from_mount(dt, front_facing=True)
                self.assertEqual(rotation, cw)
                self.assertEqual(video_direction_for_transform(rotation), vd)
                self.assertEqual(
                    video_direction_for_transform(
                        rotation, mirror_horizontal=True),
                    vd_mirror,
                )

    def test_desktop_webcam_identity(self):
        rotation = image_rotation_from_mount(0, front_facing=False)
        self.assertEqual(rotation, 0)
        self.assertEqual(video_direction_for_transform(rotation), 0)


class SensorPointRoundTrip(unittest.TestCase):
    """Tap-to-focus mapping inverts the fixed rotation chain exactly.

    sensor_point_from_display() un-mirrors the display point, then applies
    the inverse of image_rotation_from_mount()'s CW rotation. Mapping a
    sensor point forward through display = H(R_theta(sensor)) and back must
    return the original sensor point for every mount/facing/mirror combo.
    """

    @staticmethod
    def _forward(sensor_x, sensor_y, rotation, mirror):
        x, y = sensor_x, sensor_y
        if rotation == 90:
            x, y = 1.0 - y, x
        elif rotation == 180:
            x, y = 1.0 - x, 1.0 - y
        elif rotation == 270:
            x, y = y, 1.0 - x
        if mirror:
            x = 1.0 - x
        return x, y

    def test_round_trip_all_rotations(self):
        # Dyadic-rational coordinates stay exact through the float math.
        for mount in (0, 90, 180, 270):
            for front in (False, True):
                for mirror in (False, True):
                    rotation = image_rotation_from_mount(
                        mount, front_facing=front)
                    for sx, sy in ((0.25, 0.75), (0.5, 0.5), (0.125, 0.625)):
                        dx, dy = self._forward(sx, sy, rotation, mirror)
                        point = sensor_point_from_display(
                            dx * 100, dy * 100, 100, 100, mount,
                            front_facing=front, mirror_horizontal=mirror)
                        with self.subTest(mount=mount, front=front,
                                          mirror=mirror, sensor=(sx, sy)):
                            self.assertEqual(
                                point, (round(sx * 1000), round(sy * 1000)))


# ==========================================================================
# Wave 3: Viewfinder double-rotation fix — strip image-orientation tag
# ==========================================================================
#
# Root cause (proven empirically on all 6 reatoll sensors, see
# build/orch-20261226/r3/reports/r3-cam-capture-audit.md):
#   pipewiresrc emits a GStreamer ``image-orientation`` tag derived from
#   the devicetree rotation.  The app also applies that rotation via an
#   explicit videoflip.  gtk4paintablesink honors the tag and rotates the
#   viewfinder a SECOND time -> every viewfinder is 90 degrees off.
#   jpegenc/appsink ignore the tag, so saved stills are correct.
#
# Fix: strip_image_orientation_tag() attaches an EVENT_DOWNSTREAM pad
# probe on the preview videoflip's src pad that removes the
# image-orientation tag from TAG events before they reach the sink.

from prairie_apps.camera_backend import strip_image_orientation_tag


class StripImageOrientationTagHelper(unittest.TestCase):
    """The helper attaches a probe and returns True/False appropriately."""

    def test_returns_false_for_none_element(self):
        self.assertFalse(strip_image_orientation_tag(None))

    def test_returns_false_for_element_without_get_static_pad(self):
        class NoPad:
            pass
        self.assertFalse(strip_image_orientation_tag(NoPad()))

    def test_returns_false_when_pad_is_none(self):
        class NoSrcPad:
            def get_static_pad(self, name):
                return None
        self.assertFalse(strip_image_orientation_tag(NoSrcPad()))

    def test_returns_true_and_attaches_probe_when_pad_exists(self):
        probes = []

        class FakePad:
            def add_probe(self, probe_type, callback, user_data):
                probes.append((probe_type, callback, user_data))
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad() if name == "src" else None

        # strip_image_orientation_tag imports Gst from gi.repository.
        # If gi is unavailable the import inside the function raises
        # ImportError; skip the functional assertion in that case.
        try:
            import gi  # noqa: F401
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst  # noqa: F401
        except (ImportError, ValueError):
            self.skipTest("gi/Gst unavailable in this environment")
            return

        result = strip_image_orientation_tag(FakeElement())
        self.assertTrue(result)
        self.assertEqual(len(probes), 1)


class StripImageOrientationTagProbeLogic(unittest.TestCase):
    """Functional tests of the probe callback using mocked Gst objects.

    These tests verify the probe logic without requiring a real GStreamer
    runtime: they mock Gst.Event, Gst.TagList, Gst.PadProbeInfo and check
    that the probe correctly strips image-orientation while preserving
    other tags and passing non-TAG events through.
    """

    def _make_probe(self):
        """Build the probe callback with a mocked Gst module."""
        import sys
        from unittest import mock

        # Build a fake Gst module with the constants and types we need.
        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG_EVENT_TYPE"
        fake_gst.PadProbeReturn.OK = "PROBE_OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, probe_type, callback, user_data):
                captured["probe_type"] = probe_type
                captured["callback"] = callback
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad() if name == "src" else None

        # Patch the gi.repository import inside strip_image_orientation_tag.
        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            # Re-import to pick up the mocked Gst.
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            result = backend.strip_image_orientation_tag(FakeElement())

        return captured.get("callback"), fake_gst, result

    def test_probe_passes_non_tag_events_through(self):
        """Non-TAG events must pass through untouched (return OK, no set_event)."""
        import sys
        from unittest import mock

        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG"
        fake_gst.PadProbeReturn.OK = "OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, ptype, cb, ud):
                captured["cb"] = cb
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad()

        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            backend.strip_image_orientation_tag(FakeElement())

        cb = captured["cb"]

        # Non-TAG event: EOS
        eos_event = mock.MagicMock()
        eos_event.type = "EOS"
        info = mock.MagicMock()
        info.get_event.return_value = eos_event

        result = cb(None, info, None)
        self.assertEqual(result, "OK")
        info.set_event.assert_not_called()

    def test_probe_passes_tag_event_without_orientation_through(self):
        """TAG events without image-orientation must pass through untouched."""
        import sys
        from unittest import mock

        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG"
        fake_gst.PadProbeReturn.OK = "OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, ptype, cb, ud):
                captured["cb"] = cb
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad()

        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            backend.strip_image_orientation_tag(FakeElement())

        cb = captured["cb"]

        # TAG event with only a title tag (no image-orientation)
        taglist = mock.MagicMock()
        taglist.get_string.return_value = (False, None)  # not present
        tag_event = mock.MagicMock()
        tag_event.type = "TAG"
        tag_event.parse_tag.return_value = taglist
        info = mock.MagicMock()
        info.get_event.return_value = tag_event

        result = cb(None, info, None)
        self.assertEqual(result, "OK")
        info.set_event.assert_not_called()

    def test_probe_strips_orientation_preserving_other_tags(self):
        """TAG events with image-orientation must have it removed, other tags kept."""
        import sys
        from unittest import mock

        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG"
        fake_gst.PadProbeReturn.OK = "OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, ptype, cb, ud):
                captured["cb"] = cb
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad()

        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            backend.strip_image_orientation_tag(FakeElement())

        cb = captured["cb"]

        # TAG event with image-orientation=rotate-90 AND title=test
        original_taglist = mock.MagicMock()
        original_taglist.get_string.return_value = (True, "rotate-90")
        cleaned_taglist = mock.MagicMock()
        original_taglist.copy.return_value = cleaned_taglist

        tag_event = mock.MagicMock()
        tag_event.type = "TAG"
        tag_event.parse_tag.return_value = original_taglist
        info = mock.MagicMock()
        info.get_event.return_value = tag_event

        new_event = mock.MagicMock()
        fake_gst.Event.new_tag.return_value = new_event

        result = cb(None, info, None)
        self.assertEqual(result, "OK")

        # Verify: copy was made, orientation was removed, new event was set.
        original_taglist.copy.assert_called_once()
        cleaned_taglist.remove_tag.assert_called_once_with("image-orientation")
        fake_gst.Event.new_tag.assert_called_once_with(cleaned_taglist)
        info.set_event.assert_called_once_with(new_event)

    def test_probe_handles_none_event(self):
        """A probe info with no event must pass through safely."""
        import sys
        from unittest import mock

        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG"
        fake_gst.PadProbeReturn.OK = "OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, ptype, cb, ud):
                captured["cb"] = cb
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad()

        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            backend.strip_image_orientation_tag(FakeElement())

        cb = captured["cb"]
        info = mock.MagicMock()
        info.get_event.return_value = None

        result = cb(None, info, None)
        self.assertEqual(result, "OK")
        info.set_event.assert_not_called()

    def test_probe_handles_none_taglist(self):
        """A TAG event that fails to parse must pass through safely."""
        import sys
        from unittest import mock

        fake_gst = mock.MagicMock()
        fake_gst.EventType.TAG = "TAG"
        fake_gst.PadProbeReturn.OK = "OK"
        fake_gst.TAG_IMAGE_ORIENTATION = "image-orientation"
        fake_gst.PadProbeType.EVENT_DOWNSTREAM = "EVENT_DOWNSTREAM"

        captured = {}

        class FakePad:
            def add_probe(self, ptype, cb, ud):
                captured["cb"] = cb
                return 1

        class FakeElement:
            def get_static_pad(self, name):
                return FakePad()

        with mock.patch.dict(sys.modules, {"gi": mock.MagicMock(), \
                                            "gi.repository": mock.MagicMock(Gst=fake_gst)}):
            import importlib
            import prairie_apps.camera_backend as backend
            importlib.reload(backend)
            backend.strip_image_orientation_tag(FakeElement())

        cb = captured["cb"]
        tag_event = mock.MagicMock()
        tag_event.type = "TAG"
        tag_event.parse_tag.return_value = None
        info = mock.MagicMock()
        info.get_event.return_value = tag_event

        result = cb(None, info, None)
        self.assertEqual(result, "OK")
        info.set_event.assert_not_called()


class TagStripWiringInSource(unittest.TestCase):
    """AST/source checks: the helper must be wired into every preview path."""

    def _apps_dir(self):
        from pathlib import Path
        return Path(__file__).resolve().parent.parent / "prairie_apps"

    def test_camera_backend_defines_strip_helper(self):
        import ast
        source = (self._apps_dir() / "camera_backend.py").read_text()
        tree = ast.parse(source)
        functions = {
            node.name for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("strip_image_orientation_tag", functions)

    def test_camera_backend_helper_uses_event_downstream_probe(self):
        source = (self._apps_dir() / "camera_backend.py").read_text()
        self.assertIn("Gst.PadProbeType.EVENT_DOWNSTREAM", source)
        self.assertIn("Gst.TAG_IMAGE_ORIENTATION", source)
        self.assertIn("remove_tag", source)
        self.assertIn("set_event", source)
        self.assertIn("Gst.Event.new_tag", source)
        self.assertIn("parse_tag", source)

    def test_camera_py_imports_strip_helper(self):
        import ast
        source = (self._apps_dir() / "camera.py").read_text()
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "camera_backend":
                imported.update(alias.name for alias in node.names)
        self.assertIn("strip_image_orientation_tag", imported)

    def test_camera_py_wires_strip_on_preview_videoflip(self):
        source = (self._apps_dir() / "camera.py").read_text()
        # The call must appear in _start_camera near the mount-rotation flip.
        self.assertIn("strip_image_orientation_tag(flip)", source)

    def test_camera_video_py_imports_and_wires_strip(self):
        import ast
        source = (self._apps_dir() / "camera_video.py").read_text()
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "camera_backend":
                imported.update(alias.name for alias in node.names)
        self.assertIn("strip_image_orientation_tag", imported)
        self.assertIn("strip_image_orientation_tag(flip)", source)

    def test_notes_capture_py_imports_and_wires_strip(self):
        source = (self._apps_dir() / "notes_capture.py").read_text()
        self.assertIn("strip_image_orientation_tag", source)
        self.assertIn("strip_image_orientation_tag(parts[4])", source)

    def test_set_mirror_keeps_probe_active(self):
        """_set_mirror only changes video-direction; the probe on the src pad
        is independent of the property and stays active across mirror toggles."""
        source = (self._apps_dir() / "camera.py").read_text()
        # _set_mirror must NOT tear down and rebuild the pipeline (which
        # would lose the probe). It only sets the video-direction property.
        self.assertIn("def _set_mirror", source)
        # Verify _set_mirror does not call _start_camera or _stop_camera.
        import ast
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_set_mirror":
                calls = {
                    n.func.id for n in ast.walk(node)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                }
                self.assertNotIn("_start_camera", calls)
                self.assertNotIn("_stop_camera", calls)
                return
        self.fail("_set_mirror not found in camera.py")


if __name__ == "__main__":
    unittest.main(verbosity=2)
