# SPDX-License-Identifier: Apache-2.0
"""session-shell: which session provider the shell health check asks."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
ROOTFS = ROOT / "image/luma-desktop/rootfs"
HELPER = ROOTFS / "usr/libexec/luma-os/session-shell"
SHELLS = ROOTFS / "usr/lib/luma-os/session-shells.d"
CHECK = ROOTFS / "usr/lib/greenboot/check/required.d/20-luma-shell-responsive.sh"


def keys(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


class SessionShellTest(unittest.TestCase):
    def run_helper(self, shells: Path, *args: str) -> str:
        env = dict(os.environ, LUMA_SESSION_SHELLS_DIR=str(shells))
        return subprocess.run(["bash", str(HELPER), *args], env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_default_session_still_asks_gnome_shell(self):
        gnome = keys(SHELLS / "gnome.conf")
        self.assertEqual(gnome["BusName"], "org.gnome.Shell")
        self.assertEqual(gnome["ObjectPath"], "/org/gnome/Shell")
        self.assertEqual(gnome["Interface"], "org.gnome.Shell")
        self.assertEqual(gnome["Property"], "ShellVersion")
        for desktop in ("gnome", "GNOME", "gdm", "", "unknown"):
            with self.subTest(desktop=desktop):
                self.assertEqual(self.run_helper(SHELLS, desktop), str(SHELLS / "gnome.conf"))

    def test_added_provider_answers_for_its_desktops_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            shells = Path(tmp)
            shutil.copy(SHELLS / "gnome.conf", shells)
            (shells / "plasma.conf").write_text(
                "Label=Plasma\nDesktops=KDE;plasma\nBusName=org.kde.plasmashell\nObjectPath=/PlasmaShell\n")
            self.assertEqual(self.run_helper(shells, "plasma"), str(shells / "plasma.conf"))
            self.assertEqual(self.run_helper(shells, "kde"), str(shells / "plasma.conf"))
            self.assertEqual(self.run_helper(shells, "gnome"), str(shells / "gnome.conf"))
            self.assertEqual(self.run_helper(shells, "plasmax"), str(shells / "gnome.conf"))
            # loginctl Desktop empty (GDM autologin), XDG_CURRENT_DESKTOP from the user manager
            self.assertEqual(self.run_helper(shells, "", "KDE"), str(shells / "plasma.conf"))
            self.assertEqual(self.run_helper(shells, "", "GNOME-Greeter:GNOME"), str(shells / "gnome.conf"))
            self.assertEqual(self.run_helper(shells, "", ""), str(shells / "gnome.conf"))

    def test_no_provider_can_take_over_the_default_desktops(self):
        with tempfile.TemporaryDirectory() as tmp:
            shells = Path(tmp)
            shutil.copy(SHELLS / "gnome.conf", shells)
            (shells / "a-other.conf").write_text("Desktops=gnome;other\nBusName=org.example.Shell\n")
            self.assertEqual(self.run_helper(shells, "gnome"), str(shells / "gnome.conf"))
            self.assertEqual(self.run_helper(shells, "other"), str(shells / "a-other.conf"))

    def test_provider_files_are_data_not_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            shells = Path(tmp)
            marker = shells / "ran"
            shutil.copy(SHELLS / "gnome.conf", shells)
            (shells / "evil.conf").write_text(f"Desktops=$(touch {marker});evil\n")
            self.run_helper(shells, "evil")
            self.assertFalse(marker.exists())

    def test_check_reads_the_provider_not_a_fixed_name(self):
        text = CHECK.read_text()
        self.assertIn("/usr/libexec/luma-os/session-shell", text)
        self.assertNotIn("get-property org.gnome.Shell", text)


if __name__ == "__main__":
    unittest.main()
