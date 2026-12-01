# SPDX-License-Identifier: Apache-2.0
"""luma-hop runs in every session; incoming Hop stays gated on HopAuth1.Enabled inside the daemon."""
import configparser
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA = ROOT / "src/luma-hop/data"


class PresetTest(unittest.TestCase):
    def test_preset_enables_the_daemon(self):
        rules = [l.split() for l in (DATA / "85-luma-hop.preset").read_text().splitlines()
                 if l.strip() and not l.startswith("#")]
        self.assertIn(["enable", "luma-hop.service"], rules)
        self.assertNotIn(["disable", "luma-hop.service"], rules)

    def test_package_applies_the_preset(self):
        # Without a --global preset in %post the image gets no graphical-session.target.wants link.
        spec = (ROOT / "packaging/rpm/luma-hop.spec").read_text()
        post = spec[spec.index("\n%post\n"):spec.index("\n%files\n")]
        self.assertIn("systemctl --no-reload --global preset luma-hop.service", post)

    def test_unit_starts_with_the_session_and_restarts_to_serve(self):
        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read(DATA / "luma-hop.service")
        self.assertEqual(unit["Install"]["WantedBy"], "graphical-session.target")
        self.assertEqual(unit["Service"]["BusName"], "org.projectluma.Hop1")
        self.assertIn("75", unit["Service"]["RestartForceExitStatus"].split())

    def test_daemon_idles_until_hop_is_allowed(self):
        main = (ROOT / "src/luma-hop/src/main.rs").read_text()
        idle = main.index("if !allow {")
        serve = main.index("grd::start()")
        self.assertLess(idle, serve)
        self.assertRegex(main[idle:serve], r"wait_allowed\(\) => \{ return 75; \}")
        self.assertRegex((ROOT / "src/luma-hop/src/auth.rs").read_text(),
                         re.compile(r"get\(\"Enabled\"\).*unwrap_or\(false\)"))


if __name__ == "__main__":
    unittest.main()
