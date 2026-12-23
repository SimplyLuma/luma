# SPDX-License-Identifier: Apache-2.0
"""The runtime's locales still load after cleanup moves them into the Locale extension."""
import importlib.util
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "packaging/flatpak/runtime"
spec = importlib.util.spec_from_file_location("generate", ROOT / "scripts/depot/runtime/generate-container-yaml.py")
generate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate)


class RuntimeLocales(unittest.TestCase):
    def test_links_to_the_c_locale_survive_the_move(self):
        for name in ("org.projectluma.Platform.yaml", "org.projectluma.Sdk.yaml"):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cleanup = generate.render(RUNTIME / name)["flatpak"]["cleanup-commands"]
                loop = re.search(r"^cd /usr/lib/locale\n.*?^done$", cleanup, re.M | re.S).group(0)
                usr = Path(tmp, "usr")
                locales = usr / "lib/locale"
                # As glibc's langpacks install them: a shared LC_CTYPE links to C.utf8's.
                for locale in ("C.utf8", "de_DE.utf8", "pl_PL.utf8", "pt_BR.utf8", "pt_PT.utf8"):
                    (locales / locale).mkdir(parents=True)
                    (locales / locale / "LC_TIME").write_text(locale)
                (locales / "C.utf8/LC_CTYPE").write_text("C")
                (locales / "de_DE.utf8/LC_CTYPE").write_text("de")
                for locale in ("pl_PL.utf8", "pt_BR.utf8", "pt_PT.utf8"):
                    (locales / locale / "LC_CTYPE").symlink_to("../C.utf8/LC_CTYPE")
                subprocess.run(["bash", "-euc", loop.replace("/usr/", f"{usr}/")], check=True)
                self.assertTrue((usr / "share/runtime/locale/pl/lib/pl_PL.utf8").is_dir())
                broken = [str(path.relative_to(locales)) for path in sorted(locales.glob("*/LC_*"))
                          if not path.exists()]
                self.assertEqual(broken, [])
                self.assertEqual((locales / "pl_PL.utf8/LC_CTYPE").read_text(), "C")


if __name__ == "__main__":
    unittest.main()
