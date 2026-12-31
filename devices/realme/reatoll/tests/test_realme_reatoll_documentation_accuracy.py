# SPDX-License-Identifier: Apache-2.0
"""Regressions against stale reatoll documentation and provenance claims."""
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
DOCS = ROOT / "docs/devices/reatoll"
RESEARCH = DOCS / "research"


class DocumentationAccuracy(unittest.TestCase):
    def test_blob_audit_has_no_stale_references_or_coverage_overclaims(self):
        text = (DOCS / "BLOB_AUDIT.md").read_text()
        for stale in (
            "docs/research/",
            "a615-zap-work",
            "gmu_generate_r2.py",
            "qrisc_asm.py",
            "6/8",
            "8/8",
        ):
            self.assertNotIn(stale, text)
        self.assertIn("No universal", text)
        self.assertIn("PROVENANCE-BLOCKED.md", text)
        self.assertIn("5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c", text)
        self.assertIn("7312d6fb603e6e0b9e4fde83a72f9923182cf26f", text)
        self.assertIn("925382a3f081ebb04c33f85c766df577346c8b6f", text)
        self.assertIn("de8a43a0f14dd841f3d0190df5801f67817e1e0a", text)
        self.assertIn("Resolved 2026-12-26:", text)
        self.assertIn("6/6 cameras", text)
        self.assertIn("superseded by live 6/6 camera", text)

    def test_camera_readme_matches_actual_files_and_evidence(self):
        text = (RESEARCH / "camera/README.md").read_text()
        for overclaim in ("All 6 cameras", "6/6", "VERIFIED ON DEVICE", "✅"):
            self.assertNotIn(overclaim, text)
        self.assertIn("Files Actually Present", text)
        self.assertIn("Skeleton implementation", text)
        self.assertIn("## Limitations", text)
        for relative in (
            "libcamera/0001-simple-pipeline-add-qcom-camss.patch",
            "libcamera/pipeline/qcom-camss/qcom-camss.cpp",
            "libcamera/pipeline/qcom-camss/qcom-camss.h",
            "libcamera/pipeline/qcom-camss/meson.build",
        ):
            self.assertTrue((RESEARCH / "camera" / relative).is_file(), relative)
            self.assertIn(relative, text)

    def test_research_readmes_have_limits_and_current_generator_semantics(self):
        root = (RESEARCH / "README.md").read_text()
        wcn = (RESEARCH / "wcn3990/README.md").read_text()
        generators = (RESEARCH / "wcn3990/generators/README.md").read_text()
        for text in (root, wcn, generators):
            self.assertIn("## Limitations", text)
        self.assertNotIn("camera path 100%", root)
        self.assertIn("complete local JSON", wcn)
        self.assertIn("all 44 tag IDs", generators)
        self.assertIn("exits nonzero", generators)

    def test_quarantined_sources_and_raw_payload_stay_out_of_public_tree(self):
        self.assertFalse((RESEARCH / "modem/src").exists())
        self.assertFalse((RESEARCH / "goodix-ta/src").exists())
        self.assertTrue((RESEARCH / "PROVENANCE-BLOCKED.md").is_file())
        template = (RESEARCH / "wcn3990/generators/crnv21_data.py").read_text()
        self.assertNotIn("bytes([", template)
        self.assertIn("zeroed placeholder", template)

    def test_documentation_uses_the_project_cc_by_default(self):
        for root in (DEVICE, DOCS):
            for path in root.rglob("*.md"):
                text = path.read_text(errors="ignore")[:1000]
                self.assertIn("SPDX-License-Identifier: CC-BY-4.0", text, str(path))

    def test_qrtr_and_changelog_artifacts_are_honest(self):
        fixes = (DOCS / "FIXES.md").read_text()
        self.assertIn("QRTR / H4 remains unresolved", fixes)
        self.assertIn("NEEDS MAINTAINER DECISION", fixes)
        self.assertIn("not supported by kernel-side proof", fixes)
        spec = (ROOT / "packaging/rpm/luma-reatoll-platform.spec").read_text()
        self.assertNotIn("~//suspend-soak", spec)


if __name__ == "__main__":
    unittest.main()
