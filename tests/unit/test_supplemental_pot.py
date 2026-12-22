# SPDX-License-Identifier: Apache-2.0
"""The supplemental template holds every string only the patched tree has."""
import contextlib
import importlib.util
import io
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("supplemental_pot", ROOT / "tools/i18n/supplemental_pot.py")
pot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pot)

CATALOG = '''msgid ""
msgstr "Content-Type: text/plain; charset=UTF-8\\n"

msgid "Rename"
msgstr "Herbenoem"
'''


@unittest.skipUnless(shutil.which("xgettext") and shutil.which("msgcat"), "gettext is not installed")
class SupplementalPot(unittest.TestCase):
    def template(self, upstream, patched):
        with tempfile.TemporaryDirectory() as tmp:
            for tree, files in (("upstream", upstream), ("patched", patched)):
                for name, text in files.items():
                    path = Path(tmp, tree, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
            out = Path(tmp, "out.pot")
            with contextlib.redirect_stdout(io.StringIO()):
                pot.main([f"{tmp}/upstream", f"{tmp}/patched", str(out)])
            return re.findall(r'^msgid "(.+)"$', out.read_text(encoding="utf-8"), re.M)

    def test_a_stale_catalog_does_not_hide_a_new_string(self):
        self.assertEqual(self.template({"src/a.c": '_("Open");', "po/af.po": CATALOG},
                                       {"src/a.c": '_("Open"); _("Rename");'}), ["Rename"])

    def test_blueprint_files_are_read(self):
        self.assertEqual(self.template({"src/a.blp": 'label: _("Open");'},
                                       {"src/a.blp": 'label: _("Open"); title: _("Color space");'}), ["Color space"])


if __name__ == "__main__":
    unittest.main()
