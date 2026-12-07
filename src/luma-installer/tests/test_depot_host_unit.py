# SPDX-License-Identifier: Apache-2.0
"""Depot's host service runs as one of Depot's own units, and only one root unit may be started without asking."""
import configparser
from pathlib import Path
import re
import unittest

DATA = Path(__file__).resolve().parents[1] / 'data'
UNIT = 'app-org.projectluma.Depot@host.service'


def read(name, *, strict=True):
    parser = configparser.RawConfigParser(strict=strict, interpolation=None)
    parser.optionxform = str
    parser.read(DATA / name, encoding='utf-8')
    return parser


class DepotHostUnit(unittest.TestCase):
    def test_activation_runs_in_a_unit_named_for_depot(self):
        service = read('org.projectluma.DepotHost1.service')['D-BUS Service']
        self.assertEqual(service['SystemdService'], UNIT)
        unit = read(UNIT)['Service']
        self.assertEqual(unit['Type'], 'dbus')
        self.assertEqual(unit['BusName'], service['Name'])
        self.assertEqual(unit['ExecStart'], service['Exec'])

    def test_the_unit_name_resolves_to_depot(self):
        # Desktop application unit naming (app-[<launcher>-]<id>[@<instance>].service), the
        # pattern the Seal reads a requester's cgroup with (lumaSealCopy.appFromCgroup).
        match = re.fullmatch(r'app-(.+?)(?:-[0-9a-f]+\.scope|@[^@]*\.service|\.service)', UNIT)
        parts = match.group(1).split('-')
        app_id = '-'.join(parts[1:]) if len(parts) > 1 else parts[0]
        self.assertEqual(app_id, 'org.projectluma.Depot')
        entry = read('org.projectluma.Depot.desktop', strict=False)['Desktop Entry']
        self.assertEqual(entry['Name'], 'Depot')


class RelatedUnit(unittest.TestCase):
    def test_the_root_unit_adds_related_refs(self):
        unit = read('luma-system-app-related.service')
        self.assertEqual(unit['Service']['ExecStart'], '/usr/libexec/luma-system-app-updates related')
        self.assertEqual(unit['Service']['ReadWritePaths'], '/var/lib/flatpak')
        self.assertNotIn('User', unit['Service'])

    def test_the_rule_allows_starting_that_unit_and_nothing_else(self):
        rule = (DATA / '49-luma-system-app-related.rules').read_text()
        self.assertEqual(re.findall(r'action\.id == "([^"]+)"', rule), ['org.freedesktop.systemd1.manage-units'])
        self.assertEqual(re.findall(r'action\.lookup\("unit"\) == "([^"]+)"', rule),
                         ['luma-system-app-related.service'])
        self.assertEqual(re.findall(r'action\.lookup\("verb"\) == "([^"]+)"', rule), ['start'])
        self.assertEqual(re.findall(r'polkit\.Result\.(\w+)', rule), ['YES', 'NOT_HANDLED'])


if __name__ == '__main__':
    unittest.main()
