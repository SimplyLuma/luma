"""Filer reads the icon of a Windows program with Relay's own reader: one source, two places."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class FilerIcon(unittest.TestCase):
    def test_filer_has_relays_reader(self) -> None:
        patch = (ROOT / "patches/nautilus/0171-filer-windows-icons.patch").read_text(encoding="utf-8")
        added = patch.split("+++ b/data/windows-programs/luma-windows-icon\n", 1)[1].split("\n--- ", 1)[0]
        lines = [line[1:] for line in added.splitlines() if line.startswith("+")]
        self.assertEqual("\n".join(lines) + "\n",
                         (ROOT / "src/luma-relay/luma_relay/identify.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
