#!/usr/bin/python3
"""hyprland Mod source: Luma's build of Hyprland and the Mod that carries it."""

import json
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MOD = ROOT / 'config/mods/hyprland'
LAYER = MOD / 'layer/sysext'
DEFAULTS = LAYER / 'usr/share/luma/mods/hyprland/defaults'
SOURCES = ROOT / 'config/desktop/hyprland-sources.txt'
BUILD = ROOT / 'scripts/packages/build-hyprland.sh'


def conf():
    out = subprocess.run(['bash', '-c', 'set -eu; . "$1"; declare -p DESKTOP SESSION_EXEC SESSION_WRAPPER '
                          'SESSION_TARGET SESSION_TARGETS_RE; echo "LUMA=${LUMA_BUILDS[*]}"; '
                          'echo "DROP=${DROP_PATHS[*]}"; echo "EXCLUDE=${EXCLUDE[*]}"',
                          'conf', str(MOD / 'desktop-mod.conf')], capture_output=True, text=True, check=True).stdout
    return out


def luma_builds():
    return re.search(r'^LUMA=(.*)$', conf(), re.M).group(1).split()


def sources():
    return [l.split() for l in SOURCES.read_text().splitlines() if l.strip() and not l.startswith('#')]


class Packages(unittest.TestCase):
    def test_sources_pinned(self):
        rows = sources()
        self.assertTrue(rows)
        for name, sha256, url in rows:
            self.assertRegex(sha256, r'^[0-9a-f]{64}$', name)
            self.assertTrue(url.startswith('https://') and url.endswith('.src.rpm'), name)
        self.assertEqual(len({r[0] for r in rows}), len(rows))

    def test_every_luma_build_is_built_and_pinned(self):
        built = [r[0] for r in sources()]
        pins = [l for l in (ROOT / 'config/desktop/repository-packages.txt').read_text().splitlines()
                if l and not l.startswith('#')]
        for name in luma_builds():
            self.assertIn(name, built)
            ours = [p for p in pins if re.fullmatch(rf'{re.escape(name)}-[^-]+-[^-]+\.(x86_64|aarch64|noarch)', p)]
            self.assertEqual(len(ours), 1, name)
            self.assertIn('.luma.', ours[0])

    def test_build_group(self):
        groups = json.loads((ROOT / 'config/os/desktop-build-groups.json').read_text())['groups']
        self.assertEqual(groups['hyprland']['recipe'], 'scripts/packages/build-hyprland.sh')
        self.assertIn('config/desktop/hyprland-sources.txt', groups['hyprland']['paths'])
        self.assertIn('patches/hyprlock/', groups['hyprland']['paths'])
        subprocess.run(['bash', '-n', str(BUILD)], check=True)

    def test_never_fedora_or_copr_binaries_of_the_stack(self):
        text = BUILD.read_text()
        self.assertIn('fedora.excludepkgs', text)
        self.assertIn('updates.excludepkgs', text)
        self.assertNotIn('copr enable', text)

    def test_lock_screen_sets_logind_locked_hint(self):
        patch = ROOT / 'patches/hyprlock/0001-core-set-logind-LockedHint-while-the-session-is-locked.patch'
        text = patch.read_text()
        self.assertIn('SetLockedHint', text)
        self.assertIn('/org/freedesktop/login1/session/auto', text)
        self.assertIn('+    setLogindLockedHint(true);', text)
        self.assertIn('+    setLogindLockedHint(false);', text)
        self.assertIn('hyprlock', luma_builds())
        self.assertIn('LockedHint set to {}', BUILD.read_text())


class Session(unittest.TestCase):
    def test_session(self):
        out = conf()
        self.assertIn('DESKTOP="Hyprland"', out)
        self.assertIn('SESSION_EXEC="start-hyprland"', out)
        self.assertIn('SESSION_TARGET="hyprland-session.target"', out)
        self.assertFalse((MOD / 'mod.json').exists())

    def test_person_config_first(self):
        wrapper = (LAYER / 'usr/libexec/luma-mod-hyprland/hyprland-session').read_text()
        self.assertIn('export XDG_CONFIG_DIRS="$mod/defaults:$mod/xdg:${XDG_CONFIG_DIRS:-/etc/xdg}"', wrapper)
        self.assertNotIn('XDG_CONFIG_HOME', wrapper)
        hook = (MOD / 'build-hook.sh').read_text()
        self.assertNotIn('$HOME', hook)
        waybar = (LAYER / 'usr/libexec/luma-mod-hyprland/waybar').read_text()
        self.assertIn('exec waybar "$@"', waybar)

    def test_hyprland_example_with_luma_programs(self):
        hook = (MOD / 'build-hook.sh').read_text()
        self.assertIn('/usr/share/hypr/hyprland.lua', hook)
        self.assertIn('gtk-launch org.projectluma.Terminal', hook)
        self.assertIn('gtk-launch org.gnome.Nautilus', hook)
        self.assertIn('loginctl lock-session', hook)
        for unit in ('hypridle.service', 'hyprpolkitagent.service', 'mako.service'):
            self.assertIn(unit, hook)

    def test_lock_follows_logind_both_ways(self):
        idle = (DEFAULTS / 'hypr/hypridle.conf').read_text()
        self.assertRegex(idle, r'(?m)^\s*lock_cmd = /usr/libexec/luma-mod-hyprland/lock\b')
        self.assertRegex(idle, r'(?m)^\s*inhibit_sleep = 3\b')
        self.assertRegex(idle, r'(?m)^\s*unlock_cmd = pkill -USR1 hyprlock')
        dropin = (LAYER / 'usr/lib/systemd/user/hypridle.service.d/luma-mod.conf').read_text()
        self.assertIn('XDG_CONFIG_DIRS=/usr/share/luma/mods/hyprland/defaults:', dropin)

    def test_luma_agents_autostart(self):
        dropin = (LAYER / 'usr/lib/systemd/user/hyprland-session.target.d/luma-mod.conf').read_text()
        self.assertIn('Wants=xdg-desktop-autostart.target', dropin)

    def test_session_target_where_the_user_manager_reads_it(self):
        # Hyprland's CMake puts it in /usr/lib64/systemd/user; the user manager only reads /usr/lib/systemd/user.
        hook = (MOD / 'build-hook.sh').read_text()
        self.assertIn('mv "$P/usr/lib64/systemd/user/hyprland-session.target" "$P/usr/lib/systemd/user/"', hook)
        self.assertIn('build-hook: no hyprland-session.target', hook)

    def test_notifications_never_activate_elsewhere(self):
        self.assertIn('/usr/share/dbus-1/services/fr.emersion.mako.service', re.search(r'^DROP=(.*)$', conf(), re.M).group(1))

    def test_portals(self):
        text = (LAYER / 'usr/share/xdg-desktop-portal/hyprland-portals.conf').read_text()
        self.assertIn('default=hyprland;gtk;', text)
        self.assertIn('org.freedesktop.impl.portal.Background=luma-background;', text)

    def test_health_provider(self):
        text = (LAYER / 'usr/lib/luma-os/session-shells.d/hyprland.conf').read_text()
        self.assertIn('Desktops=Hyprland', text)
        self.assertIn('BusName=org.freedesktop.ScreenSaver', text)
        self.assertNotRegex(text, r'(?m)^Executables=')

    def test_apps_stay_apps(self):
        wanted = [l.strip() for l in (MOD / 'packages.txt').read_text().splitlines() if l.strip() and not l.startswith('#')]
        for app in ('kitty', 'dolphin', 'wofi', 'uwsm', 'sddm', 'greetd'):
            self.assertNotIn(app, wanted)
        self.assertIn('kitty', conf())

    def test_no_etc_in_layer(self):
        self.assertFalse((LAYER / 'etc').exists())


if __name__ == '__main__':
    unittest.main()
