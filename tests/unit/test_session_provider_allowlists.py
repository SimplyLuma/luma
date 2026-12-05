# SPDX-License-Identifier: Apache-2.0
"""Shell-only callers come from the session providers (/usr/lib/luma-os/session-shells.d).

Every consumer that used to name GNOME Shell (Connect Sync, Background, Shell State, the Semantic Broker, agent
values; Nearby in Rust has its own tests) admits exactly what it did with GNOME's provider file, an added provider's
shell, and nothing else; only files root alone can write count."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GNOME_CONF = ROOT / "image/luma-desktop/rootfs/usr/lib/luma-os/session-shells.d/gnome.conf"
UID = os.getuid()
for source in ("src/luma-connect-sync", "src/luma-shell-state", "src/luma-background",
               "src/luma-platform/broker", "src/luma-platform/appkit"):
    sys.path.insert(0, str(ROOT / source))

from luma_connect_sync import callers  # noqa: E402
import luma_shell_state  # noqa: E402
from luma_background import identity as background  # noqa: E402
from luma_appkit import agent_readers  # noqa: E402
from luma_semantic_broker import identity as broker  # noqa: E402

# What each consumer admitted before the providers (executable -> bus name it must own).
TODAY = {
    "/usr/bin/gnome-shell": "org.gnome.Shell",
    "/usr/bin/phosh": "sm.puri.Phosh",
    "/usr/libexec/phosh": "sm.puri.Phosh",
    "/usr/bin/gnome-control-center": "org.gnome.Settings",
}
TODAY_BACKGROUND = {**TODAY, "/usr/bin/gnome-control-center": ""}
TODAY_LISTENERS = ("org.gnome.Shell", "sm.puri.Phosh", "org.gnome.Settings")
PLASMA = "Label=Plasma\nDesktops=KDE;plasma\nBusName=org.kde.plasmashell\nObjectPath=/PlasmaShell\n" \
         "Executables=/usr/bin/plasmashell\nPostureReporter=org.kde.plasmashell\n"
# MR 818's gnome.conf, from before Executables= and PostureReporter=.
OLD_GNOME = "".join(line + "\n" for line in GNOME_CONF.read_text().splitlines()
                    if not line.startswith(("Executables=", "PostureReporter=")))


def install_gnome(folder: Path) -> None:
    """gnome.conf as the image installs it (0644; a checkout or archive may leave it group-writable)."""
    shutil.copy(GNOME_CONF, folder / "gnome.conf")
    (folder / "gnome.conf").chmod(0o644)


def consumers(folder: Path) -> dict[str, object]:
    return {
        "connect-sync": callers.trusted_executables(folder, root_uid=UID),
        "shell-state": luma_shell_state.trusted_executables(folder, root_uid=UID),
        "background": background.trusted_hosts(folder, root_uid=UID),
        "background listeners": background.listener_names(folder, root_uid=UID),
        "background docks": background.dock_hosts(folder, root_uid=UID),
        "shell-state shells": luma_shell_state.shell_names(folder, root_uid=UID),
        "agent listeners": agent_readers.listener_names(folder, root_uid=UID),
        "broker": broker.session_shells(folder, root_uid=UID),
    }


EXPECTED_TODAY = {
    "connect-sync": TODAY,
    "shell-state": TODAY,
    "background": TODAY_BACKGROUND,
    "background listeners": TODAY_LISTENERS,
    "background docks": frozenset({"/usr/bin/gnome-shell", "/usr/bin/phosh", "/usr/libexec/phosh"}),
    "shell-state shells": ("org.gnome.Shell", "sm.puri.Phosh"),
    "agent listeners": TODAY_LISTENERS,
    "broker": {"/usr/bin/gnome-shell": "org.gnome.Shell"},
}


class Providers(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="session-shells-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.folder.chmod(0o755)

    def write(self, name: str, text: str, mode: int = 0o644) -> Path:
        file = self.folder / name
        file.write_text(text)
        file.chmod(mode)
        return file

    def test_gnome_conf_names_gnome_shell(self) -> None:
        keys = dict(line.split("=", 1) for line in GNOME_CONF.read_text().splitlines()
                    if line and not line.startswith("#"))
        self.assertEqual(keys["Executables"], "/usr/bin/gnome-shell")
        self.assertEqual(keys["BusName"], "org.gnome.Shell")
        self.assertEqual(keys["PostureReporter"], "org.gnome.Shell")

    def test_gnome_admits_exactly_what_it_did(self) -> None:
        install_gnome(self.folder)
        for label, folder in (("shipped gnome.conf", self.folder), ("no folder", self.folder / "missing")):
            with self.subTest(label):
                self.assertEqual(consumers(folder), EXPECTED_TODAY)
        self.write("gnome.conf", OLD_GNOME)
        with self.subTest("gnome.conf from before Executables="):
            self.assertEqual(consumers(self.folder), EXPECTED_TODAY)
        # The built-in tables the consumers keep equal today's, too.
        self.assertEqual(dict(callers.TRUSTED_EXECUTABLES), TODAY)
        self.assertEqual(dict(luma_shell_state.TRUSTED_EXECUTABLES), TODAY)
        self.assertEqual(dict(background.TRUSTED_HOSTS), TODAY_BACKGROUND)

    def test_an_added_provider_is_admitted(self) -> None:
        install_gnome(self.folder)
        self.write("plasma.conf", PLASMA)
        found = consumers(self.folder)
        for label in ("connect-sync", "shell-state"):
            self.assertEqual(found[label], {**TODAY, "/usr/bin/plasmashell": "org.kde.plasmashell"})
        self.assertEqual(found["background"], {**TODAY_BACKGROUND, "/usr/bin/plasmashell": "org.kde.plasmashell"})
        self.assertIn("/usr/bin/plasmashell", found["background docks"])
        for label in ("background listeners", "agent listeners"):
            self.assertEqual(found[label], ("org.gnome.Shell", "org.kde.plasmashell", "sm.puri.Phosh",
                                            "org.gnome.Settings"))
        self.assertEqual(found["shell-state shells"], ("org.gnome.Shell", "org.kde.plasmashell", "sm.puri.Phosh"))
        self.assertEqual(found["broker"], {"/usr/bin/gnome-shell": "org.gnome.Shell",
                                           "/usr/bin/plasmashell": "org.kde.plasmashell"})

    def test_no_provider_can_take_or_rename_the_default_programs(self) -> None:
        install_gnome(self.folder)
        self.write("a.conf", "BusName=org.example.Shell\n"
                   "Executables=/usr/bin/gnome-shell;/usr/bin/gnome-control-center;/usr/bin/phosh\n")
        self.assertEqual(consumers(self.folder)["connect-sync"], TODAY)
        self.assertEqual(consumers(self.folder)["background"], TODAY_BACKGROUND)

    def test_unknown_and_untrusted_entries_are_refused(self) -> None:
        install_gnome(self.folder)
        self.write("writable.conf", "BusName=org.example.A\nExecutables=/usr/bin/a\n", 0o664)
        self.write("noname.conf", "Executables=/usr/bin/b\n")
        self.write("unique.conf", "BusName=:1.42\nExecutables=/usr/bin/c\n")
        self.write("paths.conf", "BusName=org.example.D\nExecutables=bin/d;/usr/bin/../bin/sh;/usr/bin/x y;/usr/bin/d\n")
        self.write("other.txt", "BusName=org.example.E\nExecutables=/usr/bin/e\n")
        os.symlink(self.folder / "gnome.conf", self.folder / "link.conf")
        found = callers.trusted_executables(self.folder, root_uid=UID)
        self.assertEqual(found, {**TODAY, "/usr/bin/d": "org.example.D"})
        # Not root's file: nothing but the built-in default.
        self.assertEqual(callers.trusted_executables(self.folder, root_uid=UID + 1), TODAY)
        # A folder others can write: nothing from it.
        self.write("plasma.conf", PLASMA)
        self.folder.chmod(0o777)
        try:
            self.assertEqual(consumers(self.folder), EXPECTED_TODAY)
        finally:
            self.folder.chmod(0o755)

    def test_provider_files_are_data(self) -> None:
        marker = self.folder / "ran"
        self.write("gnome.conf", f"BusName=org.gnome.Shell\nExecutables=$(touch {marker})\n")
        self.assertEqual(callers.trusted_executables(self.folder, root_uid=UID), TODAY)
        self.assertFalse(marker.exists())


class PostureReporter(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="session-shells-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.folder.chmod(0o755)
        install_gnome(self.folder)

    def reporter(self, *desktops: str) -> str:
        return luma_shell_state.posture_reporter(desktops, self.folder, root_uid=UID)

    def test_gnome_and_unknown_sessions_ask_gnome_shell(self) -> None:
        (self.folder / "plasma.conf").write_text(PLASMA)
        for desktops in (("GNOME", "gnome"), ("",), ("Unity",), ("GNOME-Greeter", "GNOME")):
            with self.subTest(desktops=desktops):
                self.assertEqual(self.reporter(*desktops), "org.gnome.Shell")
        self.assertEqual(luma_shell_state.posture_reporter(["GNOME"], self.folder / "missing", root_uid=UID),
                         "org.gnome.Shell")
        (self.folder / "gnome.conf").write_text(OLD_GNOME)
        self.assertEqual(self.reporter("GNOME"), "org.gnome.Shell")

    def test_the_running_sessions_provider_names_its_reporter(self) -> None:
        (self.folder / "plasma.conf").write_text(PLASMA)
        self.assertEqual(self.reporter("KDE", "plasma"), "org.kde.plasmashell")
        # A provider that names none: nobody reports, never GNOME Shell's name.
        (self.folder / "plasma.conf").write_text(PLASMA.replace("PostureReporter=org.kde.plasmashell\n", ""))
        self.assertEqual(self.reporter("KDE"), "")
        # No other provider can claim the default session's desktops.
        (self.folder / "a.conf").write_text("Desktops=GNOME\nPostureReporter=org.example.Evil\n")
        self.assertEqual(self.reporter("GNOME"), "org.gnome.Shell")


if __name__ == "__main__":
    unittest.main()
