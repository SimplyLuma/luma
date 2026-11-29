# SPDX-License-Identifier: Apache-2.0
import configparser
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# In the package build the tests sit next to data/; in the repository they live in tests/.
DATA = next(path for path in (HERE.parent / "data", HERE.parents[1] / "src/luma-media-bridge/data")
            if (path / "luma-media-bridge.service").is_file())


def unit(name: str) -> dict[str, dict[str, list[str]]]:
    sections: dict[str, dict[str, list[str]]] = {}
    current = None
    for line in (DATA / name).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            current = sections.setdefault(line.strip("[]"), {})
            continue
        key, _, value = line.partition("=")
        current.setdefault(key, []).append(value)
    return sections


class Activation(unittest.TestCase):
    """The bridge runs only once Kodi is installed: no resident process, no 5 s reconnects without it."""

    def setUp(self):
        self.service = unit("luma-media-bridge.service")
        self.path = unit("luma-media-bridge.path")

    def test_the_service_is_started_by_the_path_unit_only(self):
        self.assertNotIn("Install", self.service)
        self.assertEqual(self.path["Path"]["Unit"], ["luma-media-bridge.service"])
        self.assertEqual(self.path["Install"]["WantedBy"], ["graphical-session.target"])

    def test_the_service_conditions_are_the_paths_that_start_it(self):
        conditions = {(key.removeprefix("Condition"), value.removeprefix("|"))
                      for key, values in self.service["Unit"].items() if key.startswith("ConditionPath")
                      for value in values}
        watched = {(key.removeprefix("Path"), value)
                   for key, values in self.path["Path"].items() if key.startswith("PathExists")
                   for value in values}
        self.assertEqual(conditions, {("Path" + kind, value) for kind, value in watched})
        for key, values in self.service["Unit"].items():
            if key.startswith("ConditionPath"):
                self.assertTrue(all(value.startswith("|") for value in values),
                                "any one Kodi path is enough: every path condition is triggering")

    def test_every_kodi_package_format_is_watched(self):
        watched = {value for key, values in self.path["Path"].items() for value in values if key.startswith("PathExists")}
        self.assertIn("/var/lib/flatpak/exports/share/applications/tv.kodi.Kodi.desktop", watched)
        self.assertIn("%h/.local/share/flatpak/exports/share/applications/tv.kodi.Kodi.desktop", watched)
        self.assertIn("/usr/share/applications/*[Kk]odi*.desktop", watched)
        self.assertIn("%h/.local/share/applications/*[Kk]odi*.desktop", watched)
        self.assertIn("%h/.var/app/tv.kodi.Kodi", watched)
        self.assertIn("%h/.kodi", watched)

    def test_the_login_screen_runs_neither(self):
        for parsed in (self.service, self.path):
            self.assertIn("XDG_SESSION_CLASS=user", parsed["Unit"]["ConditionEnvironment"])

    def test_units_parse(self):
        for name in ("luma-media-bridge.service", "luma-media-bridge.path"):
            parser = configparser.ConfigParser(strict=False, interpolation=None)
            parser.optionxform = str
            parser.read_string((DATA / name).read_text())
            self.assertTrue(parser.sections())


if __name__ == "__main__":
    unittest.main()
