# SPDX-License-Identifier: MPL-2.0
"""The shell that may flip the switch comes from the session providers (/usr/lib/luma-os/session-shells.d):
GNOME's file admits what the built-in list always did, another provider's shell is admitted owning its name, and
any other program is refused."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gi.repository import GLib

from luma_background import identity as identity_module
from luma_background.identity import Caller, IdentityResolver

UID = os.getuid()
TODAY = {"/usr/bin/gnome-shell": "org.gnome.Shell", "/usr/bin/phosh": "sm.puri.Phosh",
         "/usr/libexec/phosh": "sm.puri.Phosh", "/usr/bin/gnome-control-center": ""}
GNOME = "Desktops=gnome;GNOME\nBusName=org.gnome.Shell\nExecutables=/usr/bin/gnome-shell\n"
PLASMA = "Desktops=KDE\nBusName=org.kde.plasmashell\nExecutables=/usr/bin/plasmashell\n"


class SessionProviders(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="background-shells-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.folder.chmod(0o755)
        (self.folder / "gnome.conf").write_text(GNOME)

    def shells(self):
        real = identity_module.session_shells
        return mock.patch.object(identity_module, "session_shells",
                                 lambda folder=None, root_uid=0: real(self.folder, root_uid=UID))

    def resolver(self, owners):
        connection = mock.Mock()

        def call_sync(_bus, _path, _iface, method, parameters, *_args):
            name = parameters.unpack()[0]
            if name not in owners:
                raise GLib.Error("no owner")
            return GLib.Variant("(s)", (owners[name],))
        connection.call_sync.side_effect = call_sync
        return IdentityResolver(connection)

    def test_gnome_is_unchanged(self):
        self.assertEqual(identity_module.TRUSTED_HOSTS, TODAY)
        self.assertEqual(identity_module.trusted_hosts(self.folder, root_uid=UID), TODAY)
        self.assertEqual(identity_module.trusted_hosts(self.folder / "missing", root_uid=UID), TODAY)
        with self.shells():
            resolver = self.resolver({"org.gnome.Shell": ":1.5"})
            self.assertEqual(resolver.trusted, TODAY)
            shell = Caller(":1.5", 10, UID, executable="/usr/bin/gnome-shell")
            self.assertTrue(resolver.is_trusted_host(shell))
            self.assertTrue(resolver.is_dock(shell))
            self.assertFalse(resolver.is_dock(Caller(":1.6", 11, UID, executable="/usr/bin/gnome-control-center")))

    def test_another_providers_shell_is_admitted_owning_its_name(self):
        (self.folder / "plasma.conf").write_text(PLASMA)
        with self.shells():
            plasma = Caller(":1.7", 12, UID, executable="/usr/bin/plasmashell")
            self.assertTrue(self.resolver({"org.kde.plasmashell": ":1.7"}).is_trusted_host(plasma))
            self.assertTrue(self.resolver({}).is_dock(plasma))
            self.assertFalse(self.resolver({"org.kde.plasmashell": ":1.8"}).is_trusted_host(plasma))
            self.assertFalse(self.resolver({"org.gnome.Shell": ":1.7"}).is_trusted_host(plasma))
            self.assertFalse(self.resolver({"org.kde.plasmashell": ":1.7"}).is_trusted_host(
                Caller(":1.7", 12, UID, app_id="org.kde.plasmashell", sandboxed=True, executable="/usr/bin/plasmashell")))

    def test_unknown_programs_are_refused(self):
        (self.folder / "plasma.conf").write_text(PLASMA)
        with self.shells():
            resolver = self.resolver({"org.kde.plasmashell": ":1.9"})
            for exe in ("/usr/bin/kwin_wayland", "/usr/bin/evil", ""):
                with self.subTest(exe=exe):
                    self.assertFalse(resolver.is_trusted_host(Caller(":1.9", 13, UID, executable=exe)))
        (self.folder / "plasma.conf").chmod(0o666)
        self.assertEqual(identity_module.trusted_hosts(self.folder, root_uid=UID), TODAY)


if __name__ == "__main__":
    unittest.main()
