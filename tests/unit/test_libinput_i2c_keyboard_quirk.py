# SPDX-License-Identifier: Apache-2.0
"""libinput quirk: built-in I2C-HID keyboards are internal (disable-while-typing)."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
QUIRKS = ROOT / "image/luma-desktop/rootfs/usr/share/libinput/10-luma-i2c-keyboard.quirks"
LIBINPUT_QUIRKS = Path("/usr/libexec/libinput/libinput-quirks")


def sections(path: Path) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    current = None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = out.setdefault(line[1:-1], {})
            continue
        key, sep, value = line.partition("=")
        assert sep and current is not None, raw
        current[key] = value
    return out


class I2CKeyboardQuirkTest(unittest.TestCase):
    def test_i2c_keyboards_are_internal(self):
        self.assertEqual(sections(QUIRKS), {
            "I2C Keyboards": {
                "MatchUdevType": "keyboard",
                "MatchBus": "i2c",
                "AttrKeyboardIntegration": "internal",
            },
        })

    def test_loads_after_generic_and_before_vendor_and_system_quirks(self):
        # libinput applies files in name order; later sections override.
        self.assertLess("10-generic-keyboard.quirks", QUIRKS.name)
        self.assertLess(QUIRKS.name, "30-vendor-a4tech.quirks")
        self.assertLess(QUIRKS.name, "50-system-asus.quirks")

    @unittest.skipUnless(LIBINPUT_QUIRKS.exists() and Path("/usr/share/libinput").is_dir(),
                         "libinput-utils not installed")
    def test_libinput_parses_it_with_the_shipped_quirks(self):
        with tempfile.TemporaryDirectory() as tmp:
            for f in Path("/usr/share/libinput").glob("*.quirks"):
                shutil.copy(f, tmp)
            shutil.copy(QUIRKS, tmp)
            run = subprocess.run([str(LIBINPUT_QUIRKS), "validate", "--data-dir", tmp],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
