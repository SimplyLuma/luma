# SPDX-License-Identifier: Apache-2.0
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ccf", ROOT / "scripts/kernel/check-config-fragments.py")
ccf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ccf)


class CheckConfigFragments(unittest.TestCase):
    def test_effective_value_wins(self):
        frags = [("a.fragment", "CONFIG_X=y\n"), ("b.fragment", "CONFIG_X=m\n")]
        self.assertEqual(ccf.problems("CONFIG_X=m\n", frags), [])

    def test_lost_line_fails(self):
        frags = [("a.fragment", "CONFIG_X=y\n# CONFIG_Y is not set\n")]
        errors = ccf.problems("CONFIG_X=m\nCONFIG_Y=y\n", frags)
        self.assertEqual(len(errors), 2)

    def test_unset_matches_absent(self):
        self.assertEqual(ccf.problems("", [("a.fragment", "# CONFIG_X is not set\n")]), [])

    def test_release_must_settle_disagreements(self):
        frags = [("luma/config/a.fragment", "CONFIG_X=y\n"), ("luma/config/b.fragment", "CONFIG_X=m\n"),
                 ("luma/config/release.fragment", "")]
        self.assertIn("settle it", ccf.problems("CONFIG_X=m\n", frags)[0])
        frags[-1] = ("luma/config/release.fragment", "CONFIG_X=m\n")
        self.assertEqual(ccf.problems("CONFIG_X=m\n", frags), [])


if __name__ == "__main__":
    unittest.main()
