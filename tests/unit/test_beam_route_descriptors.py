# SPDX-License-Identifier: MPL-2.0
"""Beam route descriptors and activation files (docs/beam/routes.md section 1)."""

import configparser
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKENDS = ROOT / 'src/luma-cast/backends'
CLASSES = ('beam', 'native', 'receiver-app', 'media')
MODES = ('mirror', 'extend', 'window', 'stage', 'media')


def read(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


class RouteDescriptors(unittest.TestCase):
    def descriptors(self):
        found = sorted(BACKENDS.glob('*/data/*.route'))
        self.assertTrue(found)
        return found

    def test_descriptor_names_its_bus_exec_and_unit(self):
        for path in self.descriptors():
            with self.subTest(route=path.name):
                route = read(path)['Route']
                name = route['Name']
                self.assertEqual(path.name, f'{name}.route')
                self.assertEqual(route['BusName'], f'org.projectluma.Beam1.Route.{name}')
                self.assertIn(route['Direction'], ('out', 'in'))
                self.assertIn(route['Class'], CLASSES)
                int(route['Priority'])
                self.assertTrue(route['Protocols'].strip(';'))
                self.assertTrue(set(filter(None, route['Modes'].split(';'))) <= set(MODES))
                service = path.parent / f"org.projectluma.Beam1.Route.{name}.service"
                activation = read(service)['D-BUS Service']
                self.assertEqual(activation['Name'], route['BusName'])
                self.assertEqual(activation['Exec'], route['Exec'])
                self.assertEqual(activation['SystemdService'], f'luma-nearby-route-{name}.service')

    def test_every_route_is_packaged(self):
        specs = {p.name: p.read_text() for p in (ROOT / 'packaging/rpm').glob('luma-cast*.spec')}
        for path in self.descriptors():
            name = path.stem
            with self.subTest(route=name):
                owners = [spec for spec, text in specs.items()
                          if f'%{{_datadir}}/luma-nearbyd/routes/{name}.route' in text]
                self.assertEqual(len(owners), 1, owners)
                text = specs[owners[0]]
                self.assertIn(f'org.projectluma.Beam1.Route.{name}.service', text)
                self.assertIn(f'%{{_userunitdir}}/luma-nearby-route-{name}.service', text)


if __name__ == '__main__':
    unittest.main()
