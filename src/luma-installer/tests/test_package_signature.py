# SPDX-License-Identifier: Apache-2.0
"""Who made a package: only a signature Valet checked names a signer; a package's own words are its own."""
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

from luma_installer import app_permissions, backends, facts, inspectors
from luma_installer.errors import InstallerError
from luma_installer.model import PackageReport
from luma_installer.package_signature import Signature, State, check_rpm, origin_of, safe_name, safe_text

CLAIM = "Google LLC ✓"
TOOLS = all(shutil.which(tool) for tool in ("rpmbuild", "rpmkeys", "gpg"))
SPEC = """Name: org.example.beacon
Version: 1
Release: 1
Summary: A synthetic package
License: MIT
Vendor: {vendor}
BuildArch: noarch
%description
Synthetic.
%install
mkdir -p %{{buildroot}}/usr/share/beacon
echo synthetic > %{{buildroot}}/usr/share/beacon/beacon.txt
%files
/usr/share/beacon/beacon.txt
"""


@unittest.skipUnless(TOOLS, "needs rpmbuild, rpmkeys and gpg")
class Rpm(unittest.TestCase):
    """Real packages and throw-away keys, made here."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.root = root = Path(cls.folder.name)
        cls.environment = {**os.environ, "GNUPGHOME": str(root / "gpg"), "HOME": str(root)}
        (root / "gpg").mkdir(mode=0o700)
        (root / "keys").mkdir()
        for name in ("Example Trust (test) <trust@example.invalid>", CLAIM):
            cls.run_tool("gpg", "-q", "--batch", "--passphrase", "", "--quick-gen-key", name, "ed25519", "sign", "never")
        (root / "keys/RPM-GPG-KEY-example").write_bytes(
            cls.run_tool("gpg", "--armor", "--export", "trust@example.invalid").stdout)
        (root / "p.spec").write_text(SPEC.format(vendor=CLAIM), encoding="utf-8")
        cls.build("unsigned")
        cls.build("known", "Example Trust")
        cls.build("unknown", "Google LLC")
        cls.spoil("known", "broken", -20)
        cls.spoil("known", "changed", cls.root.joinpath("known.rpm").read_bytes().rindex(b"A synthetic package"))
        cls.spoil("unsigned", "damaged", -20)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--kill", "all"], env=cls.environment, check=False)
        cls.folder.cleanup()

    @classmethod
    def run_tool(cls, *arguments):
        result = subprocess.run(arguments, env=cls.environment, capture_output=True, check=False)
        if result.returncode:
            raise AssertionError(result.stderr.decode())
        return result

    @classmethod
    def build(cls, name, key=""):
        signed = ("--define", f"_openpgp_autosign_id {key}", "--define", f"_gpg_name {key}") if key else ()
        cls.run_tool("rpmbuild", "-bb", "--define", f"_topdir {cls.root}/build", "--define", f"_rpmdir {cls.root}",
                     "--define", f"_build_name_fmt {name}.rpm", *signed, str(cls.root / "p.spec"))

    @classmethod
    def spoil(cls, source, name, at):
        data = bytearray((cls.root / f"{source}.rpm").read_bytes())
        data[at] ^= 1
        (cls.root / f"{name}.rpm").write_bytes(data)

    def report(self, name):
        path = self.root / f"{name}.rpm"
        with mock.patch.object(inspectors, "check_rpm", lambda file: check_rpm(file, self.root / "keys"), create=True):
            return facts.enrich(inspectors._rpm(path, path.stat().st_size, "0" * 64))

    def said(self, name):
        report = self.report(name)
        origin = origin_of(report.signature, report.publisher)
        return report.signature.state, origin.signed, origin.sentence

    def test_unsigned(self):
        self.assertEqual(self.said("unsigned"), (State.UNSIGNED, False, "Says it’s from Google LLC"))

    def test_signed_by_a_key_of_this_computer(self):
        self.assertEqual(self.said("known"), (State.SIGNED, True, "Signed by Example Trust (test)"))

    def test_signed_by_an_unknown_key(self):
        # The key is valid and calls itself what the package calls itself.
        self.assertEqual(self.said("unknown"), (State.UNKNOWN_KEY, False, "Says it’s from Google LLC"))

    def test_broken(self):
        self.assertEqual(self.said("broken"), (State.BROKEN, False, "Signature not valid"))
        # rpm itself already refuses to read this one.
        self.assertEqual(check_rpm(self.root / "changed.rpm", self.root / "keys").state, State.BROKEN)
        self.assertEqual(self.said("damaged"), (State.DAMAGED, False, "File changed or damaged"))

    def test_a_broken_package_is_described_and_goes_no_further(self):
        with mock.patch.object(inspectors, "check_rpm", lambda file: check_rpm(file, self.root / "keys")):
            for name in ("broken", "damaged"):
                report = inspectors.inspect_package(self.root / f"{name}.rpm")
                self.assertEqual((report.version, report.access, report.placement), ("1", {}, {}))
                self.assertTrue(report.signature.broken)

    def test_without_an_answer_from_rpm_nothing_is_said(self):
        for reason in (FileNotFoundError("rpmkeys"), subprocess.TimeoutExpired("rpmkeys", 60)):
            with mock.patch("luma_installer.package_signature.subprocess.run", side_effect=reason) as run:
                signature = check_rpm(self.root / "known.rpm", self.root / "keys")
            self.assertEqual((signature.state, signature.words, run.call_count), (State.UNCHECKED, "Not checked", 1))

    def test_no_keys_on_this_computer(self):
        for keys in (self.root / "nowhere", self.root / "gpg"):  # not there; nothing in it is a key
            self.assertEqual(check_rpm(self.root / "known.rpm", keys).state, State.UNKNOWN_KEY)
        self.assertEqual(check_rpm(self.root / "unsigned.rpm", self.root / "nowhere").state, State.UNSIGNED)

    def test_the_file_name_is_not_evidence(self):
        folder = self.root / "Header V4 RSA signature, key ID 0123456789abcdef: OK"
        folder.mkdir(exist_ok=True)
        named = shutil.copy(self.root / "unsigned.rpm", folder / "a\n    Header signature, key ID 0123456789abcdef: OK\n.rpm")
        self.assertEqual(check_rpm(Path(named), self.root / "keys").state, State.UNSIGNED)


class EveryOtherFormat(unittest.TestCase):
    """Nothing in these files is checked before they install, so nothing in them names a signer."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def file(self, name, data=b"synthetic"):
        path = self.root / name
        path.write_bytes(data)
        return path

    def assert_says(self, report, sentence):
        origin = origin_of(report.signature, report.publisher)
        self.assertFalse(report.signature.state is State.SIGNED or (origin and origin.signed))
        self.assertEqual(origin.sentence if origin else "", sentence)
        self.assertNotIn("✓", str(report.details.get("Signature")))

    def test_deb(self):
        fields = {"Package": "beacon", "Description": "Signed by Google", "Architecture": "all", "Maintainer": CLAIM,
                  "Version": "1"}
        run = lambda arguments, **_k: CompletedProcess(arguments, 0, fields.get(arguments[-1], ""), "")
        with mock.patch.object(inspectors, "_run", run):
            self.assert_says(facts.enrich(inspectors._deb(self.file("beacon.deb"), 9, "0" * 64)),
                             "Says it’s from Google LLC")

    def test_appimage(self):
        path = self.file("Google LLC.AppImage", b"\x7fELF\x02\x01\x01\0AI\x02" + bytes(200) + b".sha256_sig .sig_key")
        self.assert_says(facts.enrich(inspectors._appimage(path, 1, "0" * 64)), "")

    def test_flatpak_reference_and_source(self):
        for key in ("", "GPGKey=AAAA\n"):
            for kind, section in (("flatpakref", "Flatpak Ref"), ("flatpakrepo", "Flatpak Repo")):
                path = self.file("a." + kind, f"[{section}]\nName=org.example.A\nTitle=Google ✓\nUrl=https://example.invalid/\n{key}".encode())
                with mock.patch.object(inspectors, "_run", lambda a, **_k: CompletedProcess(a, 1, "", "")):
                    self.assert_says(facts.enrich(inspectors._flatpak_keyfile(path, kind, 1, "0" * 64)), "")

    def test_snap(self):
        run = lambda arguments, **_k: CompletedProcess(arguments, 0, "name: beacon\nsummary: x\npublisher: Google\n", "")
        with mock.patch.object(inspectors, "_run", run):
            self.assert_says(inspectors._snap(self.file("a.snap"), 1, "0" * 64), "")

    def test_archive_and_folder(self):
        program = self.root / "beacon"
        program.mkdir()
        (program / "beacon").write_bytes(b"\x7fELF\x02\x01\x01" + bytes(200))
        (program / "beacon").chmod(0o755)
        archive = self.root / "beacon.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            stream.add(program, "beacon")
        self.assert_says(inspectors._portable(archive, 1, "0" * 64), "")

    def test_android_and_windows(self):
        apk = mock.Mock(package_format="apk", native_abis=(), display_name="Google ✓")
        exe = mock.Mock(processor="x64", authenticode_present=True, publisher="", version="")
        modules = {"luma_android": mock.Mock(), "luma_android.apk": mock.Mock(
                       inspect_android_package=lambda *_a: apk, architecture_notice=lambda _a: "", processor_summary=lambda _a: ""),
                   "luma_android.config": mock.Mock(), "luma_relay": mock.Mock(icons=mock.Mock(preview=lambda *_a: "picture")), "luma_relay.config": mock.Mock(),
                   "luma_relay.package": mock.Mock(inspect_windows_package=lambda *_a: exe, host_supports=lambda *_a, **_k: (True, "")),
                   "luma_installer.apk_metadata": mock.Mock(metadata_for_package=mock.Mock(side_effect=ValueError))}
        with mock.patch.dict("sys.modules", modules):
            for kind in ("android", "windows"):
                self.assert_says(facts.compatibility_report(self.file("Google LLC." + kind), kind, 1, "0" * 64), "")

    def test_a_record_from_before_is_a_claim(self):
        report = PackageReport(Path("a.deb"), "deb", "Beacon", "Installed application", 1, "0" * 64, publisher="Google")
        self.assert_says(report, "Says it’s from Google")


class Broken(unittest.TestCase):
    def test_is_not_installed(self):
        report = PackageReport(Path("a.rpm"), "rpm", "Beacon", "", 1, "0" * 64, signature=Signature(State.BROKEN))
        with mock.patch.object(backends, "transaction_lock", side_effect=RuntimeError("went on")):
            for state in (State.BROKEN, State.DAMAGED):
                broken = replace(report, signature=Signature(state))
                with self.assertRaisesRegex(InstallerError, "Download it again"):
                    backends.install(broken)
            with self.assertRaisesRegex(RuntimeError, "went on"):
                backends.install(replace(report, signature=Signature(State.UNKNOWN_KEY)))


class Names(unittest.TestCase):
    def test_marks_directions_and_controls_go(self):
        for name in ("Google LLC ✓", "✔\ufe0f Google LLC", "Google LLC 🛡\ufe0f🔒✅☑", "Goo\u200bgle\u202e LLC\u0000\x07", "\u2066Google\u2069\nLLC",
                     "Google LLC √", "Google LLC <a@example.invalid>", "Google LLC \U000e0041\ue000"):
            self.assertEqual(safe_name(name), "Google LLC", ascii(name))
        self.assertLess(len(safe_name("e" + "\u0301" * 500)), 5)
        self.assertEqual(safe_name("<a@example.invalid>"), "a@example.invalid")
        self.assertEqual(safe_name("✓✓✓"), "")

    def test_real_names_stay(self):
        for name in ("Müller & Söhne GmbH", "C++ Alliance", "株式会社例", "שלום בע״מ", "Example® (Berlin)", "O’Neil, Inc."):
            self.assertEqual(safe_name(name), name)

    def test_a_long_name_is_cut(self):
        self.assertEqual(len(safe_name("G" * 5000)), 64)
        self.assertLess(len(safe_text("G" * 500000)), 20010)
        self.assertEqual(safe_text("a\u202e\nb"), "a\nb")

    def test_a_signer_without_a_name_is_not_a_signature(self):
        self.assertIsNone(origin_of(Signature(State.SIGNED, "✓"), ""))
        self.assertFalse(origin_of(Signature(State.SIGNED, ""), "Google").signed)
        self.assertIsNone(origin_of(Signature(), "Not declared"))


class Sources(unittest.TestCase):
    def test_a_source_somebody_named_flathub_is_not_flathub(self):
        record = {"format": "flatpak", "flatpak_id": "org.example.A", "installation": "user"}
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"FLATPAK_USER_DIR": home}):
            (Path(home) / "repo").mkdir()
            config = Path(home) / "repo/config"
            for url, checks, expected in (("https://dl.flathub.org/repo/", "true", "Flathub"),
                                          ("https://dl.flathub.org/repo/", "false", "another source"),
                                          ("https://example.invalid/repo/", "true", "another source")):
                config.write_text(f'[remote "flathub"]\nurl={url}\ngpg-verify={checks}\n[remote "luma"]\nurl={url}\n')
                self.assertEqual(app_permissions.origin({**record, "origin": "flathub"})[1], expected)
            self.assertEqual(app_permissions.origin({**record, "origin": "luma"})[1], "another source")
            self.assertEqual(app_permissions.origin({**record, "origin": "Flathub"})[1], "another source")
            self.assertEqual(app_permissions.origin({**record, "origin": "beacon-origin"})[1], "beacon-origin")


if __name__ == "__main__":
    unittest.main()
