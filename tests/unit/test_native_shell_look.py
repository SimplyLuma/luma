"""The native shell pieces' look is generated from one source, and that source says what today's Dock says."""
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOOK = json.loads((ROOT / "config/shared/native-shell.json").read_text())


class NativeShellLook(unittest.TestCase):
    def test_generated_file_is_current(self):
        run = subprocess.run([sys.executable, ROOT / "scripts/developer/generate-native-shell-look.py", "--check"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_badge_ink_is_readable(self):
        def light(color):
            parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
        ink, fill = light(LOOK["badge"]["ink"]), light(LOOK["badge"]["fill"])
        self.assertGreaterEqual((ink + 0.05) / (fill + 0.05), 4.5)

    def test_every_treatment_says_everything(self):
        fields = set(LOOK["treatments"]["dark"])
        for name, treatment in LOOK["treatments"].items():
            self.assertEqual(set(treatment), fields, name)


if __name__ == "__main__":
    unittest.main()
