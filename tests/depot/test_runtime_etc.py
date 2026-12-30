# SPDX-License-Identifier: Apache-2.0
"""The runtime's /etc is one folder with links to it: Flatpak mounts every other entry by itself at each start."""
import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "packaging/flatpak/runtime"
spec = importlib.util.spec_from_file_location("generate", ROOT / "scripts/depot/runtime/generate-container-yaml.py")
generate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate)


class RuntimeEtc(unittest.TestCase):
    def test_entries_move_and_every_path_still_works(self):
        cleanup = generate.render(RUNTIME / "org.projectluma.Platform.yaml")["flatpak"]["cleanup-commands"]
        step = re.search(r"<<'PY_ETC'\n(.*?)^PY_ETC$", cleanup, re.M | re.S).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            etc, store = Path(tmp).resolve() / "etc", Path(tmp).resolve() / "usr/lib/runtime-etc"
            for name in ("passwd", "ld.so.cache", "pkcs11/pkcs11.conf", "services", "ssl/openssl.cnf",
                         "pki/tls/certs/bundle.crt", "fonts/fonts.conf"):
                (etc / name).parent.mkdir(parents=True, exist_ok=True)
                (etc / name).write_text(name)
            (etc.parent / "share").mkdir()
            (etc.parent / "share/70-figtree.conf").write_text("font")
            (etc / "ssl/certs").symlink_to("../pki/tls/certs")
            (etc / "fonts/70-figtree.conf").symlink_to("../../share/70-figtree.conf")
            (etc / "os-release").symlink_to("../share/70-figtree.conf")
            step = step.replace("'/etc'", repr(str(etc))).replace("'/usr/lib/runtime-etc'", repr(str(store)))
            subprocess.run([sys.executable, "-c", step], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual({path.name for path in store.iterdir()}, {"services", "ssl", "pki"})
            self.assertEqual({path.name for path in etc.iterdir() if not path.is_symlink()},
                             {"passwd", "ld.so.cache", "pkcs11", "fonts"})
            self.assertEqual((etc / "ssl/certs/bundle.crt").read_text(), "pki/tls/certs/bundle.crt")
            self.assertEqual((etc / "fonts/70-figtree.conf").read_text(), "font")
            self.assertEqual((etc / "os-release").read_text(), "font")


if __name__ == "__main__":
    unittest.main()
