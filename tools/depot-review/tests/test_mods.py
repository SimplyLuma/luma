# SPDX-License-Identifier: Apache-2.0
"""Depot's Mod review runs the Mods engine's own layer guard."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from depot_review import checks, examine  # noqa: E402


class ModLayers(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.layer = root / "layer"
        for path in ("usr/share/mime/packages", "usr/share/glib-2.0/schemas", "usr/bin"):
            (self.layer / path).mkdir(parents=True)
        (self.layer / "usr/share/mime/packages/mod.xml").write_text("<x/>")
        uid, gid = os.getuid(), os.getgid()
        self.base = root / "base.listing"
        self.base.write_text("".join(f"d 0755 {uid} {gid} {path}\n" for path in
                                     ("/usr", "/usr/bin", "/usr/share", "/usr/share/mime",
                                      "/usr/share/mime/packages", "/usr/share/glib-2.0",
                                      "/usr/share/glib-2.0/schemas")))
        self.declared = root / "mod.json"
        self.declared.write_text('{"special_modes": {"/usr/share/mime/packages/mod.xml": '
                                 f'{{"mode": "0644", "uid": {uid}, "gid": {gid}}}}}}}')

    def review(self, base=True):
        facts = examine.inspect_mod(self.layer, self.base if base else None, self.declared)
        facts["sha256"] = "x"
        return facts, checks.package_checks(facts, {"arch": "x86_64", "sha256": "x"}, {}, {}, set())

    def test_a_layer_that_leaves_the_base_alone_passes(self):
        facts, found = self.review()
        self.assertEqual(facts["mod_layer"]["problems"], [])
        self.assertTrue(next(c for c in found if c["key"].startswith("base-safety"))["ok"])

    def test_0700_directory_over_the_base_is_a_finding(self):
        os.chmod(self.layer / "usr/share/mime", 0o700)
        facts, found = self.review()
        problem = next(c for c in found if c["key"].startswith("base-safety"))
        self.assertFalse(problem["ok"])
        self.assertFalse(problem.get("internal"))
        self.assertIn("/usr/share/mime: directory is", problem["message"])
        self.assertIn("0700 here but", problem["message"])

    def test_compiled_schemas_and_mime_cache_are_findings(self):
        (self.layer / "usr/share/glib-2.0/schemas/gschemas.compiled").write_text("gvdb")
        (self.layer / "usr/share/mime/mime.cache").write_text("cache")
        facts, _ = self.review()
        problems = facts["mod_layer"]["problems"]
        self.assertTrue(any(p.startswith("/usr/share/glib-2.0/schemas/gschemas.compiled:") for p in problems))
        self.assertTrue(any(p.startswith("/usr/share/mime/mime.cache:") for p in problems))

    def test_without_a_base_the_mod_never_passes(self):
        facts, found = self.review(base=False)
        problem = next(c for c in found if c["key"].startswith("base-safety"))
        self.assertFalse(problem["ok"])
        self.assertTrue(problem["internal"])
        self.assertEqual(checks.outcome([c for c in found if c["key"].startswith("base-safety")]), "attention")

    def test_an_unreadable_image_is_refused(self):
        bad = Path(self.directory.name, "bad.raw")
        bad.write_bytes(b"not an image" * 100)
        with self.assertRaises(examine.Refused):
            examine.inspect_mod(bad, self.base, None)


if __name__ == "__main__":
    unittest.main()
