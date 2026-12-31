# SPDX-License-Identifier: Apache-2.0
"""Positive controls for the redacting reatoll privacy scanner."""
import subprocess
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
SCANNER = ROOT / "scripts/privacy-scan.sh"


class PrivacyScanControls(unittest.TestCase):
    def run_scan(self, *args):
        return subprocess.run(
            [str(SCANNER), *map(str, args)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_identifier_forms_are_detected_and_redacted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging = root / "packaging"
            source = root / "src"
            packaging.mkdir()
            source.mkdir()
            octets = [2, 3, 4, 5, 6, 7]
            other = [8, 9, 10, 11, 12, 13]
            colon = ":".join(f"{value:02x}" for value in octets)
            hyphen = "-".join(f"{value:02x}" for value in other)
            hex_array = "bytes([\n  " + ", ".join(f"0x{value:02x}" for value in octets) + "\n])"
            c_array = "{ " + ", ".join(f"0x{value:02x}" for value in other) + " }"
            decimal_array = "bytes([" + ", ".join(str(value) for value in octets) + "])"
            escaped = "".join(f"\\x{value:02x}" for value in octets)
            double_escaped = "".join(f"\\\\x{value:02x}" for value in other)
            fromhex = "bytes.fromhex(\"" + "".join(f"{value:02x}" for value in octets) + "\")"
            labeled = "BD_ADDR=" + "".join(f"{value:02x}" for value in other)
            digits = "".join(str((index * 7) % 10) for index in range(15))
            controls = {
                packaging / "colon.txt": colon,
                packaging / "hyphen.txt": hyphen,
                source / "hex-array.py": hex_array,
                source / "c-array.c": c_array,
                source / "decimal-array.py": decimal_array,
                source / "escaped.c": escaped,
                source / "double-escaped.c": double_escaped,
                source / "fromhex.py": fromhex,
                source / "labeled.txt": labeled,
                source / "digits.txt": digits,
                source / "network.txt": "192.168." + "44.7",
                source / "home.txt": "/home/" + "alice" + "/project",
                source / "host.txt": "cali" + "mero",
            }
            for path, content in controls.items():
                path.write_text(content + "\n")
            result = self.run_scan(root)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            for expected in (
                "MAC address (colon)",
                "MAC address (hyphen)",
                "Python hex byte-array MAC candidate",
                "C hex byte-array MAC candidate",
                "Python decimal byte-array MAC candidate",
                "Escaped-byte MAC candidate",
                "Hex-string MAC candidate",
                "Labeled unseparated MAC candidate",
                "IMEI/ICCID/15-20 digit candidate",
                "RFC1918 IP address",
                "Home directory path",
                "Internal hostname candidate",
            ):
                self.assertIn(expected, output)
            for secret in controls.values():
                self.assertNotIn(secret, output)
            self.assertIn("[match redacted]", output)

    def test_documented_placeholders_are_clean(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "clean.txt").write_text(
                "XX:XX:XX:XX:XX:XX\n<RFC1918-address>\n<workspace>/\n"
                "<internal-host>\nbytes(6)\nordinary text\n"
            )
            result = self.run_scan(root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("CLEAN", result.stdout)

    def test_reatoll_scope_including_packaging_is_clean(self):
        result = self.run_scan("--reatoll")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("CLEAN", result.stdout)

    def test_missing_scope_is_an_operational_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing"
            result = self.run_scan(missing)
            self.assertEqual(result.returncode, 2)
            self.assertIn("scope error", result.stderr)


if __name__ == "__main__":
    unittest.main()
