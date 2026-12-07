# SPDX-License-Identifier: Apache-2.0
"""kde-plasma Mod source: stock KDE defaults, its session wrapper, and the layer check."""

import configparser
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
import unittest.mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
MOD = ROOT / 'config/mods/kde-plasma'
LAYER = MOD / 'layer/sysext'
PREFIX = '/usr/share/luma/mods/kde-plasma'
XDG = LAYER / PREFIX.lstrip('/') / 'xdg'
LNF = LAYER / 'usr/share/plasma/look-and-feel'

spec = importlib.util.spec_from_file_location('check_layer', ROOT / 'scripts/mods/check-layer.py')
check_layer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_layer)


def ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read(path)
    return parser


class StockKdeDefaults(unittest.TestCase):
    def test_light_and_dark_use_breeze(self):
        expected = {'light': ('org.projectluma.plasma.breeze.desktop', 'BreezeLight', 'breeze'),
                    'dark': ('org.projectluma.plasma.breezedark.desktop', 'BreezeDark', 'breeze-dark')}
        for look, (package, scheme, icons) in expected.items():
            globals_ = ini(XDG / look / 'kdeglobals')
            self.assertEqual(globals_['KDE']['LookAndFeelPackage'], package)
            self.assertEqual(globals_['General']['ColorScheme'], scheme)
            self.assertEqual(globals_['Icons']['Theme'], icons)

    def test_no_luma_restyle(self):
        # KDE's own font (Noto Sans), accent (from the colour scheme) and icons: nothing Luma-specific.
        for path in XDG.rglob('*'):
            if path.is_file():
                text = path.read_text()
                for word in ('Figtree', 'AccentColor', 'Prairie', 'luma-plasma', 'font='):
                    self.assertNotIn(word, text, f'{path}: {word}')

    def test_look_and_feel_packages(self):
        for variant in ('breeze', 'breezedark'):
            package = f'org.projectluma.plasma.{variant}.desktop'
            meta = json.loads((LNF / package / 'metadata.json').read_text())
            self.assertEqual(meta['KPlugin']['Id'], package)
            self.assertEqual(meta['KPackageStructure'], 'Plasma/LookAndFeel')
            # Everything else is copied from KDE's own package at build time.
            self.assertEqual(sorted(p.name for p in (LNF / package).iterdir()), ['metadata.json'])

    def test_panel_is_kde_default_with_launchers(self):
        layout = (MOD / 'panel-layout.js').read_text()
        self.assertIn('loadTemplate("org.kde.plasma.desktop.defaultPanel")', layout)
        for launcher in ('applications:systemsettings.desktop', 'applications:org.projectluma.Depot.desktop',
                         '"org.kde.dolphin.desktop", "org.gnome.Nautilus.desktop"',
                         '"org.kde.konsole.desktop", "org.projectluma.Terminal.desktop"', 'preferred://browser'):
            self.assertIn(launcher, layout)

    def test_apps_stay_apps(self):
        packages = [line.strip() for line in (MOD / 'packages.txt').read_text().splitlines()
                    if line.strip() and not line.startswith('#')]
        for app in ('dolphin', 'konsole', 'plasma-discover', 'kde-gtk-config'):
            self.assertNotIn(app, packages)
        self.assertIn('plasma-workspace', packages)

    def test_portal_settings_kde_first(self):
        text = (LAYER / 'usr/share/xdg-desktop-portal/kde-portals.conf').read_text()
        self.assertIn('org.freedesktop.impl.portal.Settings=kde;luma;', text)

    def test_special_modes_declared(self):
        # The only non-root, setgid entries the layer carries, declared for the Mods layer guard.
        modes = json.loads((MOD / 'manifest.json').read_text())['special_modes']
        self.assertEqual(sorted(modes), ['/usr/libexec/utempter', '/usr/libexec/utempter/utempter'])
        self.assertEqual((modes['/usr/libexec/utempter/utempter']['mode'], modes['/usr/libexec/utempter/utempter']['gid']),
                         ('2711', 22))

    def test_file_capabilities_declared(self):
        # Fedora's kwin, libksysguard and ksystemstats packages set these (rpm %caps); the Mods layer guard
        # refuses a security.capability the manifest does not declare with exactly this text.
        caps = json.loads((MOD / 'manifest.json').read_text())['capabilities']
        self.assertEqual(caps, {
            '/usr/bin/kwin_wayland': 'cap_sys_nice=ep',
            '/usr/libexec/ksysguard/ksgrd_network_helper': 'cap_net_raw=ep',
            '/usr/libexec/ksystemstats_intel_helper': 'cap_perfmon=ep',
            '/usr/libexec/ksystemstats_xe_helper': 'cap_perfmon=ep',
        })

    def test_no_etc_in_layer(self):
        self.assertEqual(sorted(p.name for p in LAYER.iterdir()), ['usr'])


class PlasmaSession(unittest.TestCase):
    WRAPPER = LAYER / 'usr/libexec/luma-mod-kde-plasma/plasma-session'

    def run_with(self, scheme, env_extra=None):
        with tempfile.TemporaryDirectory() as bindir:
            fake = pathlib.Path(bindir, 'gsettings')
            fake.write_text(f"#!/bin/sh\n[ \"$*\" = 'get org.gnome.desktop.interface color-scheme' ] && echo \"'{scheme}'\"\n")
            fake.chmod(0o755)
            env = {'PATH': f'{bindir}:/usr/bin:/bin', **(env_extra or {})}
            out = subprocess.run(['sh', str(self.WRAPPER), 'env'], env=env, check=True,
                                 capture_output=True, text=True).stdout
        return dict(line.split('=', 1) for line in out.splitlines() if '=' in line)

    def test_executable(self):
        self.assertTrue(os.access(self.WRAPPER, os.X_OK))

    def test_dark_follows_luma(self):
        env = self.run_with('prefer-dark')
        self.assertEqual(env['XDG_CONFIG_DIRS'], f'{PREFIX}/xdg/dark:{PREFIX}/xdg:/etc/xdg')
        self.assertNotIn('XDG_DATA_DIRS', env)  # MIME and schema data are the base's, regenerated by Luma

    def test_light_and_existing_dirs_kept(self):
        env = self.run_with('default', {'XDG_CONFIG_DIRS': '/etc/xdg', 'XDG_DATA_DIRS': '/a:/usr/share'})
        self.assertEqual(env['XDG_CONFIG_DIRS'], f'{PREFIX}/xdg/light:{PREFIX}/xdg:/etc/xdg')
        self.assertEqual(env['XDG_DATA_DIRS'], '/a:/usr/share')


class LayerCheck(unittest.TestCase):
    def tree(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        for d in ('usr/share/mime', 'usr/share/luma/mods/kde-plasma/data/mime', 'usr/share/glib-2.0/schemas'):
            (root / d).mkdir(parents=True)
        for d in [root, *root.rglob('*')]:
            d.chmod(0o755)
        return root

    def problems(self, root, **kw):
        found = check_layer.problems(str(root), **kw)
        # Ownership is root only inside the build container; tests run as anyone.
        return [p for p in found if 'not root' not in p]

    def test_clean_tree(self):
        root = self.tree()
        (root / 'usr/share/mime/packages').mkdir(mode=0o755)
        (root / 'usr/share/mime/packages/kde5.xml').write_bytes(b'')
        (root / 'usr/share/glib-2.0/schemas/org.example.gschema.xml').write_bytes(b'')
        self.assertEqual(self.problems(root), [])

    def test_file_capabilities_need_declaring(self):
        root = self.tree()
        (root / 'usr/bin').mkdir(mode=0o755)
        (root / 'usr/bin/kwin_wayland').write_bytes(b'')
        has_caps = lambda path: path.endswith('/usr/bin/kwin_wayland')
        with unittest.mock.patch.object(check_layer, 'capabilities', has_caps):
            self.assertEqual(self.problems(root),
                             ['usr/bin/kwin_wayland: file capabilities the Mod\'s manifest does not declare ("capabilities")'])
            declared = json.loads((MOD / 'manifest.json').read_text())['capabilities']
            self.assertEqual(self.problems(root, declared_caps=set(declared)), [])

    def test_private_directory(self):
        root = self.tree()
        (root / 'usr/share/mime').chmod(0o700)
        self.assertTrue(any('usr/share/mime: directory mode 0700' in p for p in self.problems(root)))

    def test_setgid_and_build_group(self):
        root = self.tree()
        (root / 'usr/share/glib-2.0').chmod(0o2755)
        found = self.problems(root, build_group=os.stat(root).st_gid)
        self.assertTrue(any('usr/share/glib-2.0: setgid' in p for p in found))
        self.assertTrue(any("is the build host's" in p for p in found))

    def test_caches_over_base(self):
        root = self.tree()
        (root / 'usr/share/mime/image').mkdir(mode=0o755)
        for path in ('usr/share/mime/mime.cache', 'usr/share/mime/image/x-kde.xml',
                     'usr/share/glib-2.0/schemas/gschemas.compiled',
                     'usr/share/luma/mods/kde-plasma/data/mime/mime.cache'):
            (root / path).write_bytes(b'')
        (root / 'usr/share/icons/hicolor').mkdir(parents=True)
        (root / 'usr/share/icons/hicolor/icon-theme.cache').write_bytes(b'')
        (root / 'usr/share/icons').chmod(0o755)
        (root / 'usr/share/icons/hicolor').chmod(0o755)
        found = self.problems(root)
        for path in ('usr/share/mime/mime.cache', 'usr/share/mime/image/x-kde.xml',
                     'usr/share/glib-2.0/schemas/gschemas.compiled',
                     'usr/share/luma/mods/kde-plasma/data/mime/mime.cache', 'usr/share/icons/hicolor/icon-theme.cache'):
            self.assertTrue(any(p.startswith(path + ': generated cache') for p in found), path)

    def test_base_directory_metadata(self):
        root = self.tree()
        (root / 'usr/share/glib-2.0').chmod(0o750)
        (root / 'usr/libexec/utempter').mkdir(parents=True)
        (root / 'usr/libexec').chmod(0o755)
        (root / 'usr/libexec/utempter').chmod(0o710)
        listing = root.parent / (root.name + '.dirs')
        self.addCleanup(listing.unlink)
        uid, gid = os.getuid(), os.getgid()
        listing.write_text(f'd00755 {uid} {gid}      0 /usr/share/glib-2.0\nd00755 {uid} {gid}      0 /usr/share/mime\n')
        found = check_layer.problems(str(root), base=check_layer.base_listing(listing))
        self.assertTrue(any('usr/share/glib-2.0: directory mode 0750, the base has 0755' in p for p in found))
        # A directory only the Mod has keeps its own mode.
        self.assertFalse(any('utempter' in p for p in found))

    def test_base_files_never_shadowed(self):
        root = self.tree()
        (root / 'usr/lib64').mkdir(mode=0o755)
        (root / 'usr/lib64/libdbus-1.so.3').write_bytes(b'newer build')  # a file the base has
        (root / 'usr/lib64/libKF6BluezQt.so.6').write_bytes(b'')         # a file only the Mod has
        (root / 'usr/sbin').mkdir(mode=0o755)                            # a directory over the base's symlink
        (root / 'usr/share/mime/kde.xml').symlink_to('x')                # a symlink over the base's file
        listing = root.parent / (root.name + '.usr')
        self.addCleanup(listing.unlink)
        uid, gid = os.getuid(), os.getgid()
        listing.write_text(f'd00755 {uid} {gid}      0 /usr/lib64\n'
                           f'-00755 0 0 352000 /usr/lib64/libdbus-1.so.3\n'
                           f'l00777 0 0      0 /usr/sbin -> bin\n'
                           f'-00644 0 0     10 /usr/share/mime/kde.xml\n'
                           f'd00755 {uid} {gid}      0 /usr/share/my dir\n')
        base = check_layer.base_listing(listing)
        self.assertEqual(base['usr/sbin'][0], 'symlink')
        self.assertIn('usr/share/my dir', base)
        found = check_layer.problems(str(root), base=base)
        self.assertIn("usr/lib64/libdbus-1.so.3: path over the base's file (a Mod only adds)", found)
        self.assertIn("usr/sbin: directory over the base's symlink (a Mod only adds)", found)
        self.assertIn("usr/share/mime/kde.xml: path over the base's file (a Mod only adds)", found)
        self.assertFalse(any('libKF6BluezQt' in p for p in found))
        self.assertFalse(any(p.startswith('usr/lib64:') for p in found))

    def test_cli_refuses(self):
        root = self.tree()
        (root / 'usr/share/mime').rmdir()
        listing = root.parent / (root.name + '.cli')
        self.addCleanup(listing.unlink)
        listing.write_text('-00644 0 0 1 /usr/share/luma/mods/kde-plasma/data/mime/x\n')
        (root / 'usr/share/luma/mods/kde-plasma/data/mime/x').write_bytes(b'')
        run = subprocess.run(['python3', str(ROOT / 'scripts/mods/check-layer.py'), str(root), '--base', str(listing)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("REFUSED: usr/share/luma/mods/kde-plasma/data/mime/x: path over the base's file", run.stdout)

    def test_etc_refused(self):
        root = self.tree()
        (root / 'etc').mkdir(mode=0o755)
        self.assertIn('etc: outside /usr and /opt', self.problems(root))


if __name__ == '__main__':
    unittest.main()
