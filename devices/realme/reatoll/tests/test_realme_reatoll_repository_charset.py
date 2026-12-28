# SPDX-License-Identifier: Apache-2.0
"""Regression test for the build-reatoll-repository.sh filename charset (F1).

The staging EVR scheme mandates a `^` caret in RPM filenames
(e.g. `pkg-1.0-1.fc44^staging.beta2.01.noarch.rpm`). The repository
builder's safe-filename charset must accept `^` while still rejecting
unsafe characters like `;`, `/`, spaces, `$`, etc.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BUILDER = ROOT / "scripts/devices/build-reatoll-repository.sh"


class RepositoryFilenameCharset(unittest.TestCase):
    def _extract_charset_pattern(self):
        """Extract the case pattern from build-reatoll-repository.sh."""
        text = BUILDER.read_text()
        # Match: case "$base" in *[!CHARSET]*)
        match = re.search(r'case "\$base" in \*\[!\^?([^\]]+)\]\*\)', text)
        self.assertIsNotNone(match, "could not find filename charset case pattern")
        return match.group(1)

    def test_caret_is_in_allowed_charset(self):
        """F1: ^ must be in the allowed filename charset for staging EVRs."""
        charset = self._extract_charset_pattern()
        self.assertIn("^", charset, "caret ^ missing from allowed charset")

    def test_staging_caret_filename_pattern_matches(self):
        """A ^staging. filename must match the safe pattern (not be rejected)."""
        text = BUILDER.read_text()
        match = re.search(r'case "\$base" in \*\[!\^?([^\]]+)\]\*\)', text)
        self.assertIsNotNone(match)
        charset = match.group(1)
        # Build a Python regex that mimics the shell case pattern:
        # *[!charset]* means "contains a character NOT in charset"
        # We need to verify that a staging filename does NOT contain
        # any character outside the charset.
        safe_name = "luma-reatoll-firmware-20261212-1.luma.1.fc44^staging.beta2.rehearsal.20261225.01.noarch.rpm"
        # Check each character is in the allowed set
        # The charset string is like: A-Za-z0-9._+~^
        # Expand ranges
        allowed = set()
        i = 0
        while i < len(charset):
            if i + 2 < len(charset) and charset[i + 1] == "-":
                for c in range(ord(charset[i]), ord(charset[i + 2]) + 1):
                    allowed.add(chr(c))
                i += 3
            else:
                allowed.add(charset[i])
                i += 1
        for c in safe_name:
            self.assertIn(c, allowed, f"character {c!r} in staging filename not in allowed charset")

    def test_unsafe_characters_remain_rejected(self):
        """Unsafe characters must NOT be in the allowed charset."""
        charset = self._extract_charset_pattern()
        allowed = set()
        i = 0
        while i < len(charset):
            if i + 2 < len(charset) and charset[i + 1] == "-":
                for c in range(ord(charset[i]), ord(charset[i + 2]) + 1):
                    allowed.add(chr(c))
                i += 3
            else:
                allowed.add(charset[i])
                i += 1
        for unsafe in (";", "/", " ", "$", "|", "&", "<", ">", "(", ")", "`", "\\", "'", '"'):
            self.assertNotIn(unsafe, allowed, f"unsafe character {unsafe!r} is in allowed charset")


if __name__ == "__main__":
    unittest.main()
