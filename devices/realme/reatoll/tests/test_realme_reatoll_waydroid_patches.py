# SPDX-License-Identifier: Apache-2.0
"""Reatoll Android patches: structural validation and apply-check gating.

Defect (coordinator-verified): the Task 2 patches under
patches/android-device-reatoll/ are illustrative — they were never
'git apply --check'ed against the real pinned Android tree
(device/waydroid/waydroid @ 2234f4b...). build-prairie-waydroid-windowing.sh
applies them for LUMA_WAYDROID_DEVICE=reatoll (clean and incremental builds,
failing closed when they are missing); the real apply-check below still
requires the synced source tree.

These rules (a) validate patch structure, (b) reject prebuilt-image artifacts
and functional NotchBarKiller/cutout-hiding use, and (c) run a real
'git apply --check' only when the pinned source tree is actually present
(LUMA_WAYDROID_SOURCE_ROOT). They do NOT claim the patches apply cleanly —
that requires the source sync.
"""
import os
import subprocess
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PATCH_DIR = ROOT / "patches/android-device-reatoll"
DEVICE_REVISION = "2234f4b75220be7065546a2a23f9a4091b8c77d4"

# Prebuilt artifacts that must never be referenced (task constraints).
FORBIDDEN_PREBUILT = ("waydroid-boot.img", "waydroid-system.zip")


def patch_files():
    return sorted(PATCH_DIR.glob("*.patch")) if PATCH_DIR.exists() else []


def functional_added_lines(text):
    """Added ('+') lines that are functional content, not comments.

    Skips shell/make '#' line comments and XML '<!-- ... -->' comment blocks
    (tracked across added lines). A comment noting a tool is unused is
    documentation, not use; only functional added lines are checked for
    forbidden tools.
    """
    lines = []
    in_xml_comment = False
    for line in text.splitlines():
        if not (line.startswith("+") and not line.startswith("+++")):
            continue
        body = line[1:].lstrip()
        if not body:
            continue
        # Track XML comment blocks across added lines.
        if in_xml_comment:
            if "-->" in body:
                in_xml_comment = False
                body = body.split("-->", 1)[1].lstrip()
                if not body:
                    continue
            else:
                continue
        while "<!--" in body:
            before, _, rest = body.partition("<!--")
            if "-->" in rest:
                body = (before + rest.split("-->", 1)[1]).lstrip()
            else:
                in_xml_comment = True
                body = before.lstrip()
                break
        if body and not body.startswith("#"):
            lines.append(body)
    return lines


class PatchStructure(unittest.TestCase):
    def test_patch_dir_exists_with_patches(self):
        self.assertTrue(PATCH_DIR.exists(), "patches/android-device-reatoll missing")
        self.assertTrue(patch_files(), "no .patch files present")

    def test_each_patch_is_well_formed_git_diff(self):
        for p in patch_files():
            text = p.read_text(encoding="utf-8")
            self.assertIn("diff --git", text, f"{p.name}: no diff --git header")
            self.assertRegex(text, r"(?m)^--- ", f"{p.name}: no --- header")
            self.assertRegex(text, r"(?m)^\+\+\+ ", f"{p.name}: no +++ header")

    def test_no_forbidden_prebuilt_artifacts(self):
        """Prebuilt image zips / boot images must never be referenced."""
        for p in patch_files():
            text = p.read_text(encoding="utf-8")
            for bad in FORBIDDEN_PREBUILT:
                self.assertNotIn(bad, text, f"{p.name} references prebuilt {bad}")

    def test_no_functional_notchbarkiller_use(self):
        """NotchBarKiller must not be added functionally (package/module/apk)."""
        for p in patch_files():
            for body in functional_added_lines(p.read_text(encoding="utf-8")):
                self.assertNotIn(
                    "notchbarkiller", body.lower(),
                    f"{p.name} functionally references NotchBarKiller: {body}")

    def test_cutout_not_hidden(self):
        """The cutout must be avoided via insets, never hidden/masked."""
        for p in patch_files():
            for body in functional_added_lines(p.read_text(encoding="utf-8")):
                low = body.lower().replace("_", "")
                self.assertNotIn("maskdisplaycutout", low,
                                 f"{p.name} may mask the cutout: {body}")
                self.assertNotIn("hidecutout", low,
                                 f"{p.name} hides the cutout: {body}")


class PatchApplyCheck(unittest.TestCase):
    """Real git apply --check only when the pinned source tree is present."""

    def setUp(self):
        self.source_root = os.environ.get("LUMA_WAYDROID_SOURCE_ROOT", "")
        self.device_root = (Path(self.source_root) / "device/waydroid/waydroid"
                            if self.source_root else None)

    def test_apply_check_when_source_available(self):
        if not self.device_root or not self.device_root.exists():
            self.skipTest(
                "pinned Android source not synced (set LUMA_WAYDROID_SOURCE_ROOT); "
                "patches are structural-only until a real apply-check runs"
            )
        head = subprocess.run(["git", "-C", str(self.device_root), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(head, DEVICE_REVISION,
                         f"device tree at {head}, expected {DEVICE_REVISION}")
        for p in patch_files():
            r = subprocess.run(["git", "-C", str(self.device_root), "apply", "--check", str(p)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0,
                             f"{p.name} does not apply cleanly: {r.stderr}")

    def test_build_script_wiring_status(self):
        """The build script applies the reatoll patches for reatoll builds.

        Wired: build-prairie-waydroid-windowing.sh references the
        patches/android-device-reatoll series and applies it to the pinned
        device tree when LUMA_WAYDROID_DEVICE=reatoll, failing closed when
        the patches are missing or not applied.
        """
        build = ROOT / "scripts/android/build-prairie-waydroid-windowing.sh"
        text = build.read_text(encoding="utf-8")
        wired = "android-device-reatoll" in text
        print(f"build-script reatoll wiring present: {wired}")
        self.assertTrue(wired, "build script is not wired for the reatoll patches")


if __name__ == "__main__":
    unittest.main()
