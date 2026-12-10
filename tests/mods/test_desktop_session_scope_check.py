#!/usr/bin/python3
"""check-session-scope.py: a desktop Mod's layer may act only in its own sessions."""
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/mods/desktop/check-session-scope.py'


class SessionScopeCheck(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.tree = pathlib.Path(self.directory.name)
        self.write('usr/share/wayland-sessions/foo.desktop',
                   '[Desktop Entry]\nExec=/usr/libexec/luma-mod-foo/session-bound start-foo\nDesktopNames=Foo;\n')

    def write(self, path, text):
        target = self.tree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def check(self, *extra):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.tree), '--mod', 'foo', '--desktop', 'FOO',
                               '--targets-re', r'foo-session\.target', '--session-exec', 'start-foo', *extra],
                              capture_output=True, text=True)

    def test_a_layer_that_stays_in_its_sessions_passes(self):
        self.write('usr/share/luma/mods/foo/xdg/autostart/panel.desktop', '[Desktop Entry]\nExec=panel\n')
        self.write('usr/share/gnome/autostart/foo-helper.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=Foo;\n')
        self.write('usr/lib/systemd/user/foo-panel.service', '[Unit]\nPartOf=foo-session.target\n'
                   '[Install]\nWantedBy=graphical-session.target\n')
        self.write('usr/lib/systemd/user/foo-idle.service', '[Install]\nWantedBy=graphical-session.target\n')
        (self.tree / 'usr/lib/systemd/user/foo-session.target.wants').mkdir()
        (self.tree / 'usr/lib/systemd/user/foo-session.target.wants/foo-idle.service').symlink_to('../foo-idle.service')
        self.write('usr/lib/systemd/user/foo-osk.service', '[Unit]\nConditionEnvironment=XDG_CURRENT_DESKTOP=Foo\n'
                   '[Install]\nWantedBy=default.target\n')
        self.write('usr/lib/systemd/user/foo-plain.service', '[Service]\nExecStart=/usr/bin/foo\n')
        self.write('usr/share/dbus-1/services/org.foo.Shell.service', '[D-BUS Service]\nName=org.foo.Shell\n')
        self.write('usr/share/dbus-1/services/org.freedesktop.impl.portal.desktop.foo.service',
                   '[D-BUS Service]\nName=org.freedesktop.impl.portal.desktop.foo\n')
        self.write('usr/share/xdg-desktop-portal/portals/foo.portal',
                   '[portal]\nDBusName=org.freedesktop.impl.portal.desktop.foo\nUseIn=Foo\n')
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_what_would_act_in_prairie_is_refused(self):
        self.write('usr/share/gnome/autostart/helper.desktop', '[Desktop Entry]\nExec=x\n')
        self.write('usr/share/gnome/autostart/both.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=Foo;GNOME;\n')
        self.write('usr/lib/systemd/user/foo-idle.service', '[Install]\nWantedBy=graphical-session.target\n')
        for name in ('org.freedesktop.Notifications', 'org.freedesktop.secrets', 'org.gnome.Shell.Screencast',
                     'org.projectluma.Keys1', 'org.freedesktop.impl.portal.desktop.foo'):
            self.write(f'usr/share/dbus-1/services/{name}.service', f'[D-BUS Service]\nName={name}\n')
        self.write('usr/share/wayland-sessions/phosh.desktop', '[Desktop Entry]\nExec=phosh-session\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        for path in ('helper.desktop', 'both.desktop', 'foo-idle.service', 'org.freedesktop.Notifications',
                     'org.freedesktop.secrets', 'org.gnome.Shell.Screencast', 'org.projectluma.Keys1',
                     'portal backend', 'phosh.desktop'):
            self.assertIn(path, result.stdout)

    def test_the_base_desktop_names_limit_nothing(self):
        # A Mod session named like Prairie's (DesktopNames=GNOME, or Phosh:GNOME): GNOME-only still runs in Prairie.
        self.write('usr/share/wayland-sessions/foo.desktop',
                   '[Desktop Entry]\nExec=/usr/libexec/luma-mod-foo/session-bound start-foo\nDesktopNames=Foo;GNOME;\n')
        self.write('usr/share/luma/mods/foo/xdg/autostart/own.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=GNOME;\n')
        self.write('usr/share/gnome/autostart/gnome-only.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=GNOME;\n')
        self.write('usr/share/gnome/autostart/greeter.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=GNOME-Greeter;\n')
        self.write('usr/share/gnome/autostart/foo-only.desktop', '[Desktop Entry]\nExec=x\nOnlyShowIn=Foo;\n')
        self.write('usr/lib/systemd/user/gnome-osk.service', '[Unit]\nConditionEnvironment=XDG_CURRENT_DESKTOP=GNOME\n'
                   '[Install]\nWantedBy=default.target\n')
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.tree), '--mod', 'foo', '--desktop', 'GNOME',
                                 '--targets-re', r'foo-session\.target', '--session-exec', 'start-foo'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        for path in ('gnome-only.desktop', 'greeter.desktop', 'gnome-osk.service'):
            self.assertIn(path, result.stdout)
        for path in ('own.desktop', 'foo-only.desktop'):
            self.assertNotIn(path, result.stdout)

    def test_an_allowance_names_one_path_and_stale_ones_are_shown(self):
        self.write('usr/share/dbus-1/services/org.gnome.Foo.service', '[D-BUS Service]\nName=org.gnome.Foo\n')
        result = self.check('--allow', '/usr/share/dbus-1/services/org.gnome.Foo.service', '--allow', '/usr/bin/gone')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('allowance /usr/bin/gone matches nothing', result.stdout)


if __name__ == '__main__':
    unittest.main()
