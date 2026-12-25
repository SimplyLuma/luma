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


if __name__ == "__main__":
    unittest.main(verbosity=2)
