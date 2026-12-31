# SPDX-License-Identifier: Apache-2.0
"""Wi-Fi privacy defaults must come from NetworkManager, not a reatoll unit."""
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
DOCS = ROOT / "docs/devices/reatoll"


class WifiStableSsid(unittest.TestCase):
    def test_pinned_srpm_and_built_payload_guards(self):
        inputs = (ROOT / "config/desktop/inputs.env").read_text()
        self.assertIn("NETWORKMANAGER_SRPM=NetworkManager-1.56.1-2.fc44.src.rpm", inputs)
        self.assertIn(
            "NETWORKMANAGER_SRPM_SHA256=20a1677ae86ff0736221628c40483f642dbab737c5e9569d38493a4b81301da5",
            inputs,
        )
        self.assertIn("NETWORKMANAGER_LUMA_RELEASE=2.luma.2", inputs)
        builder = (ROOT / "scripts/packages/build-networkmanager.sh").read_text()
        for required in (
            "*/NetworkManager/conf.d/22-wifi-mac-addr.conf",
            "grep -qxF 'match-device=type:wifi' \"$wifi_conf\"",
            "grep -qxF 'wifi.cloned-mac-address=stable-ssid' \"$wifi_conf\"",
        ):
            self.assertIn(required, builder)
        spec_patch = (ROOT / "patches/NetworkManager/0000-luma-fedora-spec.patch").read_text()
        for removed in (
            "-Source6: 22-wifi-mac-addr.conf",
            "-cp %{SOURCE6}",
            "-%{nmlibdir}/conf.d/22-wifi-mac-addr.conf",
        ):
            self.assertNotIn(removed, spec_patch)

    def test_no_duplicate_reatoll_config_unit_or_fixed_address(self):
        for root in (
            ROOT / "src/luma-reatoll-platform",
            ROOT / "config/mobile",
        ):
            self.assertEqual(list(root.rglob("22-wifi-mac-addr.conf")), [])
        for root in (ROOT / "src", ROOT / "config", ROOT / "scripts"):
            self.assertEqual(list(root.rglob("luma-wifi-mac.service")), [])
        for root in (ROOT / "src/luma-reatoll-platform", DEVICE, DOCS):
            for path in root.rglob("*"):
                if path.is_file() and path.suffix in {".conf", ".service", ".sh", ".md", ""}:
                    try:
                        text = path.read_text()
                    except (UnicodeDecodeError, OSError):
                        continue
                    self.assertNotIn("wifi.cloned-mac-address=permanent", text, str(path))

    def test_documentation_records_package_evidence_and_hardware_boundary(self):
        fixes = (DOCS / "FIXES.md").read_text()
        for required in (
            "wifi.cloned-mac-address=stable-ssid",
            "NetworkManager-1.56.1-2.fc44.src.rpm",
            "two reboots and two networks",
            "No duplicate reatoll config or",
        ):
            self.assertIn(required, fixes)
        readme = (ROOT / "patches/NetworkManager/README.md").read_text()
        for required in (
            "20a1677ae86ff0736221628c40483f642dbab737c5e9569d38493a4b81301da5",
            "c67dd3db11fc736092ef83535e3f90109f29dcb7c4e0b161daca392ec949ca9c",
            "Applying `0000-luma-fedora-spec.patch` leaves all three",
            "not a\nhardware result",
        ):
            self.assertIn(required, readme)


if __name__ == "__main__":
    unittest.main()
