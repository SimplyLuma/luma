#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""Admit the offline app input into the declared OS composition."""
import argparse
import importlib.machinery
import importlib.util
import json
import platform
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
loader = importlib.machinery.SourceFileLoader(
    'luma_os_app_baseline', str(REPO/'image/luma-desktop/rootfs/usr/libexec/luma-app-baseline'))
spec = importlib.util.spec_from_loader(loader.name, loader)
baseline = importlib.util.module_from_spec(spec)
loader.exec_module(baseline)


def admit(root, shipping, architecture=None, inventory_only=False):
    manifest = baseline.validate(root, architecture or platform.machine(), inventory_only=inventory_only)
    if baseline.digest(root/'shipping.json') != baseline.digest(shipping):
        raise ValueError('The app baseline does not match this OS source selection.')
    return {'schema':'org.projectluma.os-app-input/v1',
            'manifest_sha256':baseline.digest(root/'manifest.json'),
            'architecture':manifest['architecture'],
            'applications':sum(row['ref'].startswith('app/') for row in manifest['bundles']),
            'runtimes':sum(row['ref'].startswith('runtime/') for row in manifest['bundles']),
            'bundle_bytes':sum(row['bytes'] for row in manifest['bundles']),
            'bundles':manifest['bundles']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('--shipping', type=Path, required=True)
    parser.add_argument('--arch', choices=('x86_64', 'aarch64'))
    parser.add_argument('--inventory-only', action='store_true',
                        help='the folder in the OS: the inventory without the bundles')
    args = parser.parse_args()
    print(json.dumps(admit(args.baseline, args.shipping, args.arch, args.inventory_only), sort_keys=True))
