# SPDX-License-Identifier: Apache-2.0
"""The Cinnamon desktop Mod's build inputs (config/mods/cinnamon)."""

import json
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

from tests.mods.test_cosmic_mod import conf, lines

ROOT = pathlib.Path(__file__).resolve().parents[2]
MOD = ROOT / 'config/mods/cinnamon'
LAYER = MOD / 'layer/sysext'
LIBEXEC = LAYER / 'usr/libexec/luma-mod-cinnamon'


class Cinnamon(unittest.TestCase):
    def test_x11_session_through_the_wrapper(self):
        out = conf('cinnamon')
        self.assertIn('declare -- DESKTOP="X-Cinnamon"', out)
        self.assertIn('SESSION_EXEC="cinnamon-session-cinnamon"', out)
        self.assertIn('SESSION_WRAPPER="cinnamon-start"', out)
        # One session: the experimental Wayland session has no lock screen, cinnamon2d is the software fallback.
        drop = out.split('DROP=')[1].splitlines()[0].split()
        self.assertIn('/usr/share/wayland-sessions/cinnamon-wayland.desktop', drop)
        self.assertIn('/usr/share/xsessions/cinnamon2d.desktop', drop)
        self.assertIn('/usr/share/dbus-1/services/nemo.FileManager1.service', drop)
        self.assertIn('/usr/libexec/Xorg.wrap', drop)
        wanted = [l[0] for l in lines(MOD / 'packages.txt')]
        self.assertIn('xorg-x11-server-Xorg', wanted)
        self.assertNotIn('xorg-x11-server-Xwayland', wanted)

    def test_wrapper(self):
        wrapper = LIBEXEC / 'cinnamon-start'
        self.assertTrue(os.access(wrapper, os.X_OK))
        with tempfile.TemporaryDirectory() as d:
            out = subprocess.run([str(wrapper), 'sh', '-c', 'echo "$XDG_CONFIG_DIRS|$DCONF_PROFILE"'],
                                 env={'PATH': os.environ['PATH'], 'HOME': d, 'XDG_CONFIG_DIRS': '/etc/xdg'},
                                 capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, '/usr/share/luma/mods/cinnamon/xdg:/etc/xdg|cinnamon')

    def test_dconf_profile(self):
        profile = (LAYER / 'usr/share/dconf/profile/cinnamon').read_text().split()
        self.assertEqual(profile[:2], ['user-db:cinnamon', 'user-db:user'])
        self.assertIn('system-db:luma', profile)

    def test_gdm_stays_the_display_manager(self):
        out = conf('cinnamon')
        for name in ('lightdm', 'slick-greeter'):
            self.assertIn(name, out)

    def test_lock_screen_is_lumas_build(self):
        self.assertEqual(conf('cinnamon').split('LUMA=')[1].splitlines()[0].split(), ['cinnamon-screensaver'])
        pins = [l for l in (ROOT / 'config/desktop/repository-packages.txt').read_text().splitlines()
                if l.startswith('cinnamon-screensaver-')]
        self.assertEqual(len(pins), 1)
        release = re.search(r'^CINNAMON_SCREENSAVER_LUMA_RELEASE=(.+)$',
                            (ROOT / 'config/desktop/inputs.env').read_text(), re.M).group(1)
        self.assertTrue(pins[0].startswith(f'cinnamon-screensaver-6.6.1-{release}.fc44.'))
        name = '0001-manager-set-logind-LockedHint-while-the-session-is-locked.patch'
        patch = (ROOT / 'patches/cinnamon-screensaver' / name).read_text()
        self.assertIn('"SetLockedHint"', patch)
        self.assertIn('+        self.set_locked_hint(locked)', patch)
        self.assertIn(name, (ROOT / 'patches/cinnamon-screensaver/0000-luma-fedora-spec.patch').read_text())
        groups = json.loads((ROOT / 'config/os/desktop-build-groups.json').read_text())
        self.assertIn('build-cinnamon-screensaver.sh', json.dumps(groups))

    def test_health_provider(self):
        text = (LAYER / 'usr/lib/luma-os/session-shells.d/cinnamon.conf').read_text()
        values = dict(l.split('=', 1) for l in text.splitlines() if l and not l.startswith('#'))
        self.assertEqual(values['BusName'], 'org.Cinnamon')
        self.assertEqual(values['Desktops'], 'X-Cinnamon')
        self.assertNotIn('Executables', values)

    def test_luma_defaults_only_own_schemas(self):
        text = (LAYER / 'usr/share/glib-2.0/schemas/20_luma-cinnamon.gschema.override').read_text()
        sections = re.findall(r'^\[([^\]]+)\]', text, re.M)
        self.assertTrue(sections)
        for s in sections:
            self.assertTrue(s.startswith('org.cinnamon'), s)
        self.assertIn("'org.projectluma.Depot.desktop'", text)
        self.assertIn("'viola-browser.desktop'", text)

    @unittest.skipUnless(subprocess.run(['sed', '--version'], capture_output=True).returncode == 0,
                         'the hook runs in the Fedora build container (GNU sed)')
    def test_build_hook_drops_foreign_override_sections(self):
        with tempfile.TemporaryDirectory() as d:
            p, o = pathlib.Path(d, 'tree'), pathlib.Path(d, 'out')
            schemas = p / 'usr/share/glib-2.0/schemas'
            apps = p / 'usr/share/applications'
            sessions = p / 'usr/share/xsessions'
            for x in (schemas, apps, sessions, o):
                x.mkdir(parents=True)
            (schemas / 'org.cinnamon.gschema.xml').write_text('<schemalist><schema id="org.cinnamon" path="/x/"/></schemalist>')
            (schemas / '10_x.gschema.override').write_text(
                "[org.cinnamon]\na=1\n\n[org.gnome.desktop.interface]\nmonospace-font-name='X'\n")
            (apps / 'nemo.desktop').write_text('[Desktop Entry]\nName=Files\nNotShowIn=KDE;\n')
            (apps / 'hidden.desktop').write_text('[Desktop Entry]\nNoDisplay=true\n')
            (apps / 'cs.desktop').write_text('[Desktop Entry]\nOnlyShowIn=X-Cinnamon;\n')
            (sessions / 'cinnamon.desktop').write_text('[Desktop Entry]\nName=Cinnamon\nExec=x\n')
            gwl = p / 'usr/share/cinnamon/applets/grouped-window-list@cinnamon.org/settings-schema.json'
            gwl.parent.mkdir(parents=True)
            gwl.write_text(json.dumps({'pinned-apps': {'type': 'generic', 'default': ['org.mozilla.firefox.desktop']}}))
            subprocess.run(['bash', '-c', 'set -euo pipefail; P=$1; O=$2; . "$3"', 'hook', str(p), str(o),
                            str(MOD / 'build-hook.sh')], check=True)
            self.assertEqual((schemas / '10_x.gschema.override').read_text(), '[org.cinnamon]\na=1\n\n')
            self.assertIn('[org.gnome.desktop.interface]', (o / 'overrides-dropped.txt').read_text())
            nemo = (apps / 'nemo.desktop').read_text()
            self.assertIn('OnlyShowIn=X-Cinnamon;', nemo)
            self.assertNotIn('NotShowIn', nemo)
            self.assertNotIn('OnlyShowIn', (apps / 'hidden.desktop').read_text())
            self.assertEqual((apps / 'cs.desktop').read_text().count('OnlyShowIn'), 1)
            self.assertIn('DesktopNames=X-Cinnamon', (sessions / 'cinnamon.desktop').read_text())
            self.assertEqual(json.loads(gwl.read_text())['pinned-apps']['default'],
                             ['nemo.desktop', 'viola-browser.desktop', 'org.projectluma.Terminal.desktop'])

    def test_manifest(self):
        m = json.loads((MOD / 'manifest.json').read_text())
        self.assertEqual(m['id'], 'org.projectluma.mod.cinnamon')
        self.assertEqual(m['title'], 'Cinnamon')

    def test_no_etc_in_layer(self):
        self.assertEqual(sorted(p.name for p in LAYER.iterdir()), ['usr'])


if __name__ == '__main__':
    unittest.main()
