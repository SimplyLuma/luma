#!/usr/bin/python3
"""gnome Mod source: stock GNOME built under its own prefix and the session that runs it."""

import json
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MOD = ROOT / 'config/mods/gnome'
LAYER = MOD / 'layer/sysext'
SOURCES = ROOT / 'config/desktop/gnome-stack-sources.txt'
BUILD = ROOT / 'scripts/packages/build-gnome-stack.sh'
SPEC = ROOT / 'packaging/rpm/luma-mod-gnome-stack.spec'
PREFIX = '/usr/lib/luma-mod-gnome'


def conf():
    return subprocess.run(['bash', '-c', 'set -eu; . "$1"; declare -p DESKTOP SESSION_EXEC SESSION_WRAPPER '
                           'SESSION_TARGET SESSION_TARGETS_RE; echo "LUMA=${LUMA_BUILDS[*]}"',
                           'conf', str(MOD / 'desktop-mod.conf')], capture_output=True, text=True, check=True).stdout


def keys(path):
    return '\n'.join(l for l in path.read_text().splitlines() if not l.startswith('#'))


def sources():
    return [l.split() for l in SOURCES.read_text().splitlines() if l.strip() and not l.startswith('#')]


class Stack(unittest.TestCase):
    def test_sources_are_fedora_44_srpms_pinned(self):
        rows = sources()
        self.assertEqual([r[0].rsplit('-', 2)[0] for r in rows],
                         ['gtk4', 'libadwaita', 'mutter', 'gnome-shell', 'nautilus', 'gnome-control-center',
                          'xdg-desktop-portal-gnome'])
        for srpm, sha256 in rows:
            self.assertRegex(srpm, r'\.fc44\.src\.rpm$')
            self.assertRegex(sha256, r'^[0-9a-f]{64}$')

    def test_no_luma_patches_and_own_prefix(self):
        text = BUILD.read_text()
        self.assertNotIn('patches/', text)
        self.assertIn('rpmbuild -bi', text)
        self.assertIn(f'P={PREFIX}', text)
        self.assertIn('LUMA_RPM_BUILDER_MODE=build', text)
        for flag in ('_prefix', '_libdir', '_datadir', '_sysconfdir', '_libexecdir'):
            self.assertIn(f'--define "{flag} $P', text)

    def test_package_provides_nothing_and_requires_no_stack_soname(self):
        text = SPEC.read_text()
        self.assertIn('%global __provides_exclude_from ^%{prefix}/', text)
        self.assertIn('%global __requires_exclude ^(%{private_sonames})\\\\.so', text)
        files = text.split('%files', 1)[1].split()
        self.assertEqual(files, ['%defattr(-,root,root,0755)', '%{prefix}/'])

    def test_pinned_and_built(self):
        self.assertEqual(re.search(r'^LUMA=(.*)$', conf(), re.M).group(1).split(), ['luma-mod-gnome-stack'])
        pins = [l for l in (ROOT / 'config/desktop/repository-packages.txt').read_text().splitlines()
                if l.startswith('luma-mod-gnome-stack-')]
        self.assertEqual(len(pins), 1)
        version = re.search(r'^Version:\s+(\S+)', SPEC.read_text(), re.M).group(1)
        self.assertTrue(pins[0].startswith(f'luma-mod-gnome-stack-{version}-'))
        groups = json.loads((ROOT / 'config/os/desktop-build-groups.json').read_text())
        self.assertIn('scripts/packages/build-gnome-stack.sh', json.dumps(groups))


class Session(unittest.TestCase):
    def test_session_file(self):
        text = (LAYER / 'usr/share/wayland-sessions/luma-gnome.desktop').read_text()
        self.assertIn('Name=GNOME\n', text)
        self.assertIn('DesktopNames=GNOME\n', text)
        exec_line = re.search(r'^Exec=(.*)$', text, re.M).group(1)
        self.assertIn(re.search(r'SESSION_EXEC="([^"]*)"', conf()).group(1), exec_line)
        self.assertTrue((LAYER / 'usr/share/gnome-session/sessions/luma-gnome.session').is_file())

    def test_only_this_session_runs_the_stock_shell(self):
        dropin = keys(LAYER / 'usr/lib/systemd/user/gnome-session@luma-gnome.target.d/luma-mod-gnome.conf')
        self.assertIn('Requires=luma-mod-gnome-shell@user.service', dropin)
        self.assertNotIn('org.gnome.Shell@', dropin)
        hook = (MOD / 'build-hook.sh').read_text()
        self.assertIn('luma-mod-gnome-shell@', hook)
        self.assertIn(f'ExecStart={PREFIX}/bin/gnome-shell', hook)

    def test_nothing_of_the_base_shadowed(self):
        names = {p.relative_to(LAYER).as_posix() for p in LAYER.rglob('*') if p.is_file()}
        for path in names:
            self.assertNotRegex(path, r'(^|/)(gnome\.desktop|gnome\.session|org\.gnome\.Shell@\.service)$')
            self.assertFalse(path.startswith('etc/'), path)

    def test_wrapper_compiles_settings_into_the_runtime_dir(self):
        wrapper = (LAYER / 'usr/libexec/luma-mod-gnome/gnome-session-env').read_text()
        self.assertIn('glib-compile-schemas --targetdir="$run/schemas"', wrapper)
        self.assertIn('run=${XDG_RUNTIME_DIR:?}/luma-mod-gnome', wrapper)
        self.assertIn('export DCONF_PROFILE=luma-gnome', wrapper)
        self.assertNotIn('LD_LIBRARY_PATH', wrapper)
        self.assertNotIn('/usr/share/glib-2.0/schemas/*.override', wrapper)
        subprocess.run(['sh', '-n', str(LAYER / 'usr/libexec/luma-mod-gnome/gnome-session-env')], check=True)

    def test_environment_restored_when_the_session_ends(self):
        unit = keys(LAYER / 'usr/lib/systemd/user/luma-mod-gnome-environment.service')
        self.assertIn('PartOf=gnome-session@luma-gnome.target', unit)
        self.assertIn('ExecStop=/usr/libexec/luma-mod-gnome/gnome-session-env --end', unit)
        wrapper = (LAYER / 'usr/libexec/luma-mod-gnome/gnome-session-env').read_text()
        self.assertIn('vars="XDG_DATA_DIRS XDG_CONFIG_DIRS GSETTINGS_SCHEMA_DIR DCONF_PROFILE"', wrapper)
        dropin = keys(LAYER / 'usr/lib/systemd/user/gnome-session@luma-gnome.target.d/luma-mod-gnome.conf')
        self.assertIn('Wants=luma-mod-gnome-environment.service', dropin)

    def test_stack_bus_services_for_this_session_only(self):
        wrapper = (LAYER / 'usr/libexec/luma-mod-gnome/gnome-session-env').read_text()
        # The runtime service directory is read before every other; the bus reloads; nothing in /usr.
        self.assertIn('services=$XDG_RUNTIME_DIR/dbus-1/services', wrapper)
        self.assertIn("grep -v '^SystemdService=' \"$f\" > \"$services/$name.service\"", wrapper)
        self.assertEqual(wrapper.count('reload_bus\n'), 2)
        end = wrapper.split('if [ "${1:-}" = --end ]; then', 1)[1].split('\nfi\n', 1)[0]
        self.assertIn('rm -f "$services/$name.service"', end)
        self.assertIn('stop_owners stack', end)

    def test_gnome_portal_choices(self):
        conf = keys(LAYER / 'usr/share/luma/mods/gnome/xdg/xdg-desktop-portal/gnome-portals.conf')
        self.assertIn('default=gnome;gtk;', conf)
        # GNOME's own app chooser and screen sharing dialogs, not Luma's.
        self.assertNotIn('AppChooser', conf)
        self.assertNotIn('ScreenCast', conf)
        wrapper = (LAYER / 'usr/libexec/luma-mod-gnome/gnome-session-env').read_text()
        self.assertIn('export XDG_CONFIG_DIRS="$mod/xdg:', wrapper)

    def test_own_settings_database_without_prairie_defaults(self):
        profile = (LAYER / 'usr/share/dconf/profile/luma-gnome').read_text().split()
        # A dconf database name is a D-Bus object path element: letters, digits, underscores.
        self.assertRegex(profile[0], r'^user-db:[A-Za-z0-9_]+$')
        self.assertEqual(profile[0], 'user-db:gnome')
        self.assertIn('user-db:user', profile)
        self.assertNotIn('system-db:luma', profile)

    def test_luma_wallpaper_by_default(self):
        override = (LAYER / 'usr/share/luma/mods/gnome/schemas/zz-luma-mod-gnome.gschema.override').read_text()
        self.assertIn("picture-uri='file:///usr/share/backgrounds/luma/prism.png'", override)

    def test_health_provider(self):
        text = keys(LAYER / 'usr/lib/luma-os/session-shells.d/luma-gnome.conf') + '\n'
        self.assertIn('Desktops=luma-gnome\n', text)
        self.assertIn('BusName=org.gnome.Shell\n', text)
        self.assertNotIn('Executables=', text)

    def test_manifest(self):
        manifest = json.loads((MOD / 'manifest.json').read_text())
        self.assertEqual(manifest['id'], 'org.projectluma.mod.gnome')
        self.assertEqual(manifest['title'], 'GNOME')


if __name__ == '__main__':
    unittest.main()
