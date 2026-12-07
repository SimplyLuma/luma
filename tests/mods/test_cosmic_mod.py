#!/usr/bin/python3
"""cosmic Mod source and the desktop Mod build every desktop Mod shares."""

import configparser
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MODS = ROOT / 'config/mods'
MOD = MODS / 'cosmic'
LAYER = MOD / 'layer/sysext'
BUILD = ROOT / 'scripts/mods/desktop'


def lines(path):
    return [l.split() for l in path.read_text().splitlines() if l.strip() and not l.startswith('#')]


def conf(mod):
    """desktop-mod.conf as bash sees it."""
    out = subprocess.run(['bash', '-c', 'set -eu; . "$1"; declare -p DESKTOP SESSION_EXEC SESSION_WRAPPER '
                          'SESSION_TARGET SESSION_TARGETS_RE EXCLUDE REFUSE_PATHS 2>/dev/null; '
                          'echo "LUMA=${LUMA_BUILDS[*]:-}"; echo "DROP=${DROP_PATHS[*]:-}"', 'conf', str(MODS / mod / 'desktop-mod.conf')],
                         capture_output=True, text=True, check=True).stdout
    return out


class DesktopBuild(unittest.TestCase):
    def test_scripts_parse(self):
        for script in ('build.sh', 'container.sh', 'mod-by-hand.sh'):
            subprocess.run(['bash', '-n', str(BUILD / script)], check=True)

    def test_every_desktop_mod_configured(self):
        for mod in ('kde-plasma', 'cosmic', 'cinnamon'):
            out = conf(mod)
            for key in ('DESKTOP', 'SESSION_EXEC', 'SESSION_TARGET', 'SESSION_TARGETS_RE'):
                self.assertRegex(out, rf'declare -- {key}="[^"]+"', (mod, key))
            # No mod.json: that would make it a built-in Mod (build-mod-layers.py).
            self.assertFalse((MODS / mod / 'mod.json').exists())

    def test_kde_keeps_its_build(self):
        out = conf('kde-plasma')
        self.assertIn('SESSION_WRAPPER="plasma-session"', out)
        self.assertIn('kde-gtk-config', out)
        self.assertTrue((MODS / 'kde-plasma/layer/sysext/usr/libexec/luma-mod-kde-plasma/plasma-session').exists())
        self.assertIn('org.projectluma.plasma.$v.desktop', (MODS / 'kde-plasma/build-hook.sh').read_text())

    def test_mod_files_copied_without_host_metadata(self):
        text = (BUILD / 'container.sh').read_text()
        self.assertIn('--no-preserve=mode,ownership,xattr', text)
        self.assertIn('umask 022', text)


class Cosmic(unittest.TestCase):
    def test_session_runs_as_fedora_ships_it(self):
        out = conf('cosmic')
        self.assertIn('DESKTOP="COSMIC"', out)
        self.assertIn('SESSION_WRAPPER=""', out)
        self.assertIn('SESSION_TARGET="cosmic-session.target"', out)

    def test_apps_stay_apps(self):
        want = {l[0] for l in lines(MOD / 'packages.txt')}
        for app in ('cosmic-files', 'cosmic-term', 'cosmic-edit', 'cosmic-player', 'cosmic-store',
                    'cosmic-greeter', 'cosmic-initial-setup'):
            self.assertNotIn(app, want)
        split = {l[0]: l[1:] for l in lines(MOD / 'split.txt')}
        self.assertEqual(split['cosmic-files'], ['/usr/bin/cosmic-files-applet'])
        self.assertEqual(split['cosmic-term'], [])
        self.assertEqual(split['cosmic-initial-setup'], [])

    def test_gdm_stays_the_display_manager(self):
        split = {l[0]: l[1:] for l in lines(MOD / 'split.txt')}
        self.assertEqual(split['cosmic-greeter'], ['/usr/bin/cosmic-greeter', '/usr/lib/pam.d/cosmic-greeter'])

    def test_lock_screen_is_lumas_build(self):
        # Fedora's locker never sets logind's LockedHint; Luma's build does (patches/cosmic-greeter).
        self.assertEqual(conf('cosmic').split('LUMA=')[1].splitlines()[0].split(), ['cosmic-greeter'])
        pins = [l for l in (ROOT / 'config/desktop/repository-packages.txt').read_text().splitlines()
                if l.startswith('cosmic-greeter-')]
        self.assertEqual(len(pins), 1)
        release = re.search(r'^COSMIC_GREETER_LUMA_RELEASE=(.+)$',
                            (ROOT / 'config/desktop/inputs.env').read_text(), re.M).group(1)
        self.assertTrue(pins[0].startswith(f'cosmic-greeter-1.12.0-{release}.fc44.'))
        patch = (ROOT / 'patches/cosmic-greeter/0001-locker-set-logind-LockedHint-while-the-session-is-locked.patch')
        self.assertIn('session.set_locked_hint(locked).await', patch.read_text())
        self.assertIn('0001-locker-set-logind-LockedHint-while-the-session-is-locked.patch',
                      (ROOT / 'patches/cosmic-greeter/0000-luma-fedora-spec.patch').read_text())

    def test_no_fedora_distribution_config(self):
        # cosmic-config-fedora turns on apply_theme_global (GTK's gtk.css, read by every session).
        split = {l[0]: l[1:] for l in lines(MOD / 'split.txt')}
        self.assertEqual(split['cosmic-config-fedora'], [])
        self.assertFalse(list(LAYER.rglob('apply_theme_global')))

    def test_polkit_rules_left_out(self):
        drop = conf('cosmic').split('DROP=')[1].split()
        self.assertIn('/usr/share/polkit-1/rules.d/cosmic-settings-daemon.rules', drop)
        self.assertIn('/usr/share/polkit-1/rules.d/cosmic-settings.rules', drop)

    def test_portals(self):
        p = configparser.ConfigParser()
        p.read(LAYER / 'usr/share/xdg-desktop-portal/cosmic-portals.conf')
        pref = p['preferred']
        self.assertEqual(pref['default'], 'cosmic;gtk;')
        self.assertEqual(pref['org.freedesktop.impl.portal.Secret'], 'oo7-portal;gnome-keyring;')
        self.assertEqual(pref['org.freedesktop.impl.portal.Settings'], 'cosmic;luma;')
        self.assertEqual(pref['org.freedesktop.impl.portal.AudioCapture'], 'luma;')
        self.assertTrue(pref['org.freedesktop.impl.portal.AppChooser'].startswith('luma;'))
        self.assertEqual(pref['org.freedesktop.impl.portal.Background'], 'luma-background;')

    def test_health_provider(self):
        text = (LAYER / 'usr/lib/luma-os/session-shells.d/cosmic.conf').read_text()
        values = dict(l.split('=', 1) for l in text.splitlines() if l and not l.startswith('#'))
        self.assertEqual(values['BusName'], 'com.system76.CosmicSession')
        self.assertEqual(values['ObjectPath'], '/com/system76/CosmicSession')
        self.assertIn('COSMIC', values['Desktops'].split(';'))
        # No program is admitted to the shell-only calls.
        self.assertNotIn('Executables', values)
        self.assertNotIn('PostureReporter', values)

    def test_dock_has_depot_in_the_store_slot(self):
        fav = re.findall(r'"([^"]+)"', (LAYER / 'usr/share/cosmic/com.system76.CosmicAppList/v1/favorites').read_text())
        self.assertIn('org.projectluma.Depot', fav)
        self.assertNotIn('com.system76.CosmicStore', fav)
        self.assertEqual(fav[0], 'viola-browser')
        self.assertEqual(fav[-1], 'com.system76.CosmicSettings')

    def test_cosmic_wallpaper_every_theme(self):
        for v in ('', '.Dark', '.Light'):
            text = (LAYER / f'usr/share/cosmic/com.system76.CosmicBackground{v}/v1/all').read_text()
            self.assertIn('/usr/share/backgrounds/cosmic/', text)
            self.assertIn("filter_by_theme: false,", text)

    def test_dconf_profile(self):
        profile = (LAYER / 'usr/share/dconf/profile/cosmic').read_text().split()
        self.assertEqual(profile[:2], ['user-db:cosmic', 'user-db:user'])
        self.assertIn('system-db:luma', profile)

    def test_no_etc_in_layer(self):
        self.assertEqual(sorted(p.name for p in LAYER.iterdir()), ['usr'])


if __name__ == '__main__':
    unittest.main()
