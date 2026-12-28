# SPDX-License-Identifier: Apache-2.0
"""Static and synthetic regressions for the reatoll missing-package builders.

Covers the three Wave-2 package builders (qcom-efsd, make-dynpart-mappings,
hexagonrpcd): bash syntax, fail-closed SHA-256 verification, missing-input
rejection, --dry-run/--stage-only modes, hexagonrpcd.conf sysusers syntax
(positive and negative), spec/source completeness, and the
%{_unitdir}/udev/rules.d -> %{_udevrulesdir} spec fix.
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]

BUILD_EFSD = ROOT / "scripts/packages/build-qcom-efsd.sh"
BUILD_DYNPART = ROOT / "scripts/packages/build-make-dynpart-mappings.sh"
BUILD_HEXAGON = ROOT / "scripts/packages/build-hexagonrpcd.sh"

SPEC_EFSD = ROOT / "packaging/rpm/qcom-efsd.spec"
SPEC_DYNPART = ROOT / "packaging/rpm/make-dynpart-mappings.spec"
SPEC_HEXAGON = ROOT / "packaging/rpm/hexagonrpcd.spec"

EFSD_SRC = ROOT / "src/qcom-efsd"
HEXAGON_SRC = ROOT / "src/hexagonrpcd"
HEXAGON_PATCHES = ROOT / "patches/hexagonrpc"

DYNPART_SHA256 = "efda3dfc781cc3582e218a7b7d9618be599eb3b484c167e17873255ddf9ae527"
DYNPART_URL = "https://gitlab.com/flamingradian/make-dynpart-mappings/-/archive/10.2.4/make-dynpart-mappings-10.2.4.tar.gz"
HEXAGON_SHA256 = "05181d130f1e3a3f4c368be606a627562f7abd972c5efff92a21d66d35a2fe51"
HEXAGON_COMMIT = "598b591ae9da6a6cfe2ca5ea78998019ca6395ea"

HEXAGON_SOURCES = [
    "hexagonrpcd-adsp-rootpd.service",
    "hexagonrpcd-adsp-sensorspd.service",
    "hexagonrpcd-sdsp.service",
    "10-fastrpc.rules",
    "hexagonrpcd.conf",
]
HEXAGON_PATCH_NAMES = [
    "0001-hexagonfs-add-create-write-truncate-unlink-and-renam.patch",
    "0002-apps_std-serve-fopen-fwrite-fsync-fremove-ftrunc-and.patch",
    "0003-listener-answer-unsupported-requests-and-fetch-input.patch",
    "0004-rpcd_builder-map-the-registry-s-parent-directory-whe.patch",
    "0005-hexagonrpcd-fix-descriptor-lifetimes-and-the-write-p.patch",
]


def run_builder(script, *args, env=None):
    """Run a builder script and return (returncode, stdout, stderr)."""
    import os
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    result = subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env=full_env,
        timeout=120,
    )
    return result.returncode, result.stdout, result.stderr


class BuilderScriptConventions(unittest.TestCase):
    """Every builder must follow the repo shell-script conventions."""

    def test_scripts_exist_and_are_executable(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                self.assertTrue(script.is_file(), f"missing: {script}")
                self.assertTrue(script.stat().st_mode & 0o111, f"not executable: {script}")

    def test_spdx_and_shebang_headers(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                lines = text.splitlines()
                self.assertEqual(lines[0], "#!/usr/bin/env bash")
                self.assertEqual(lines[1], "# SPDX-License-Identifier: Apache-2.0")

    def test_strict_mode_and_umask(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                self.assertIn("set -euo pipefail", text)
                self.assertIn("umask 077", text)

    def test_bash_syntax(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                result = subprocess.run(
                    ["bash", "-n", str(script)], capture_output=True, text=True
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_phone_access_or_install(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                self.assertIn("PHONE_ACCESSED=false", text)
                self.assertIn("PACKAGE_INSTALLED=false", text)
                self.assertNotIn("fastboot", text.lower())
                self.assertNotIn("ssh ", text.lower())

    def test_dry_run_and_stage_only_flags_present(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                self.assertIn("--dry-run", text)
                self.assertIn("--stage-only", text)

    def test_manifest_env_written(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                self.assertIn("manifest.env", text)

    def test_staging_id_compatibility(self):
        for script in (BUILD_EFSD, BUILD_DYNPART, BUILD_HEXAGON):
            with self.subTest(script=script.name):
                text = script.read_text()
                self.assertIn("LUMA_STAGING_ID", text)


class QcomEfsdBuilder(unittest.TestCase):
    def test_spec_and_source_exist(self):
        self.assertTrue(SPEC_EFSD.is_file())
        self.assertTrue(EFSD_SRC.is_dir())
        self.assertTrue((EFSD_SRC / "src/main.c").is_file())
        self.assertTrue((EFSD_SRC / "LICENSE").is_file())

    def test_spec_source0_matches_staged_tar_name(self):
        spec = SPEC_EFSD.read_text()
        self.assertIn("Source0:        qcom-efsd.tar", spec)
        build = BUILD_EFSD.read_text()
        self.assertIn("qcom-efsd.tar", build)

    def test_dry_run_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "out")
            rc, stdout, stderr = run_builder(BUILD_EFSD, "--dry-run", out)
            self.assertEqual(rc, 0, f"stdout={stdout} stderr={stderr}")
            self.assertTrue((Path(out) / "manifest.env").is_file())
            self.assertTrue((Path(out) / "rpmbuild/SOURCES/qcom-efsd.tar").is_file())

    def test_stage_only_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "out")
            rc, stdout, stderr = run_builder(BUILD_EFSD, "--stage-only", out)
            self.assertEqual(rc, 0, f"stdout={stdout} stderr={stderr}")
            self.assertTrue((Path(out) / "rpmbuild/SPECS/qcom-efsd.spec").is_file())

    def test_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "out")
            rc, _, _ = run_builder(BUILD_EFSD, "--dry-run", out)
            self.assertEqual(rc, 0)
            # Second run into the same directory must fail.
            rc, _, stderr = run_builder(BUILD_EFSD, "--dry-run", out)
            self.assertNotEqual(rc, 0)
            self.assertIn("refusing to replace", stderr)

    def test_staged_tar_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            out1 = str(Path(tmp1) / "out")
            out2 = str(Path(tmp2) / "out")
            run_builder(BUILD_EFSD, "--dry-run", out1)
            run_builder(BUILD_EFSD, "--dry-run", out2)
            import hashlib
            h1 = hashlib.sha256((Path(out1) / "rpmbuild/SOURCES/qcom-efsd.tar").read_bytes()).hexdigest()
            h2 = hashlib.sha256((Path(out2) / "rpmbuild/SOURCES/qcom-efsd.tar").read_bytes()).hexdigest()
            self.assertEqual(h1, h2, "staged tar is not deterministic")


class MakeDynpartMappingsBuilder(unittest.TestCase):
    def test_spec_exists(self):
        self.assertTrue(SPEC_DYNPART.is_file())

    def test_pinned_sha256_and_url_in_builder(self):
        build = BUILD_DYNPART.read_text()
        self.assertIn(DYNPART_SHA256, build)
        self.assertIn(DYNPART_URL, build)
        self.assertIn("8fe492945e3a91d5585b3917a0a7e46bbad66498", build)

    def test_spec_source0_matches_staged_tar_name(self):
        spec = SPEC_DYNPART.read_text()
        self.assertIn("Source0:        make-dynpart-mappings.tar", spec)
        build = BUILD_DYNPART.read_text()
        self.assertIn("make-dynpart-mappings.tar", build)

    def test_fail_closed_sha256_mismatch(self):
        """A corrupted archive must be rejected before rpmbuild runs."""
        with tempfile.TemporaryDirectory() as tmp:
            bad_archive = Path(tmp) / "bad.tar.gz"
            bad_archive.write_bytes(b"not a valid gzip archive")
            out = str(Path(tmp) / "out")
            rc, _, stderr = run_builder(
                BUILD_DYNPART, "--dry-run", "--source-archive", str(bad_archive), out
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("checksum mismatch", stderr)

    def test_missing_source_archive_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "out")
            rc, _, stderr = run_builder(
                BUILD_DYNPART, "--dry-run",
                "--source-archive", str(Path(tmp) / "nonexistent.tar.gz"),
                out,
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("missing supplied source archive", stderr)

    def test_missing_spec_rejected(self):
        """If the spec is missing the builder must fail before doing anything."""
        build = BUILD_DYNPART.read_text()
        self.assertIn("missing package spec", build)

    def test_source_archive_env_var(self):
        build = BUILD_DYNPART.read_text()
        self.assertIn("MAKE_DYNPART_MAPPINGS_ARCHIVE", build)


class HexagonrpcdBuilder(unittest.TestCase):
    def test_spec_exists(self):
        self.assertTrue(SPEC_HEXAGON.is_file())

    def test_all_five_source_files_exist(self):
        for name in HEXAGON_SOURCES:
            with self.subTest(source=name):
                path = HEXAGON_SRC / name
                self.assertTrue(path.is_file(), f"missing: {path}")

    def test_all_five_patches_exist(self):
        for name in HEXAGON_PATCH_NAMES:
            with self.subTest(patch=name):
                path = HEXAGON_PATCHES / name
                self.assertTrue(path.is_file(), f"missing: {path}")

    def test_patches_readme_exists(self):
        self.assertTrue((HEXAGON_PATCHES / "README.md").is_file())

    def test_pinned_commit_and_sha256_in_builder(self):
        build = BUILD_HEXAGON.read_text()
        self.assertIn(HEXAGON_COMMIT, build)
        self.assertIn(HEXAGON_SHA256, build)

    def test_source_files_have_spdx_tags(self):
        for name in HEXAGON_SOURCES:
            with self.subTest(source=name):
                text = (HEXAGON_SRC / name).read_text()
                self.assertIn("SPDX-License-Identifier", text)

    def test_spec_references_all_sources_and_patches(self):
        spec = SPEC_HEXAGON.read_text()
        for name in HEXAGON_SOURCES:
            with self.subTest(source=name):
                self.assertIn(name, spec)
        for name in HEXAGON_PATCH_NAMES:
            with self.subTest(patch=name):
                self.assertIn(name, spec)

    def test_spec_udev_rules_path_uses_udevrulesdir(self):
        """The %{_unitdir}/udev/rules.d bug must be fixed to %{_udevrulesdir}."""
        spec = SPEC_HEXAGON.read_text()
        self.assertNotIn("%{_unitdir}/udev/rules.d", spec)
        self.assertIn("%{_udevrulesdir}/10-fastrpc.rules", spec)
        # Both the install line and the %files line must be fixed.
        install_lines = [l for l in spec.splitlines() if "SOURCE4" in l and "install" in l]
        self.assertEqual(len(install_lines), 1)
        self.assertIn("%{_udevrulesdir}", install_lines[0])

    def test_spec_release_field_unchanged(self):
        """ADR-056: the Release: field must not be bumped by this change."""
        spec = SPEC_HEXAGON.read_text()
        self.assertIn("Release:        0.1.20261206git598b591%{?dist}", spec)

    def test_hexagonrpcd_conf_fixed_sysusers_syntax(self):
        """The shipped hexagonrpcd.conf must use 'u fastrpc -' not 'u fastrpc -:-'."""
        conf = (HEXAGON_SRC / "hexagonrpcd.conf").read_text()
        # The active (non-comment) line must be exactly 'u fastrpc -'.
        active = [l for l in conf.splitlines() if l.strip() and not l.startswith("#")]
        self.assertEqual(active, ["u fastrpc -"])
        # No active line may carry the invalid '-:-' ID field.
        for line in active:
            self.assertNotIn("-:-", line)

    def test_hexagonrpcd_conf_rejects_bad_syntax(self):
        """Negative control: 'u fastrpc -:-' must fail systemd-sysusers."""
        import shutil
        if not shutil.which("systemd-sysusers"):
            self.skipTest("systemd-sysusers not available")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.conf"
            bad.write_text("u fastrpc -:-\n")
            result = subprocess.run(
                ["systemd-sysusers", "--dry-run", str(bad)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Failed to parse GID", result.stderr)

    def test_hexagonrpcd_conf_accepts_fixed_syntax(self):
        """Positive control: 'u fastrpc -' must pass systemd-sysusers."""
        import shutil
        if not shutil.which("systemd-sysusers"):
            self.skipTest("systemd-sysusers not available")
        result = subprocess.run(
            ["systemd-sysusers", "--dry-run", str(HEXAGON_SRC / "hexagonrpcd.conf")],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_builder_rejects_bad_sysusers(self):
        """The builder itself must fail-closed on the '-:-' syntax."""
        build = BUILD_HEXAGON.read_text()
        self.assertIn("u fastrpc -:-", build)
        self.assertIn("systemd-sysusers", build)

    def test_builder_verifies_patch_series(self):
        build = BUILD_HEXAGON.read_text()
        # The builder must apply the patch series sequentially to verify
        # it (patch 0005 depends on 0001-0004).
        self.assertIn("patch -p1", build)
        self.assertIn("apply cleanly in series", build)
        for name in HEXAGON_PATCH_NAMES:
            self.assertIn(name, build)

    def test_builder_source_archive_env_var(self):
        build = BUILD_HEXAGON.read_text()
        self.assertIn("HEXAGONRPC_SOURCE_ARCHIVE", build)

    def test_fail_closed_sha256_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_archive = Path(tmp) / "bad.tar.gz"
            bad_archive.write_bytes(b"not a valid gzip archive")
            out = str(Path(tmp) / "out")
            rc, _, stderr = run_builder(
                BUILD_HEXAGON, "--dry-run", "--source-archive", str(bad_archive), out
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("checksum mismatch", stderr)

    def test_missing_source_file_rejected(self):
        """If any of the 5 source files is missing the builder must fail."""
        build = BUILD_HEXAGON.read_text()
        self.assertIn("missing source file", build)

    def test_missing_patch_rejected(self):
        build = BUILD_HEXAGON.read_text()
        self.assertIn("missing patch", build)

    def test_10_fastrpc_rules_content(self):
        rules = (HEXAGON_SRC / "10-fastrpc.rules").read_text()
        self.assertIn('SUBSYSTEM=="misc"', rules)
        self.assertIn('KERNEL=="fastrpc-*"', rules)
        self.assertIn('OWNER="fastrpc"', rules)
        self.assertIn('GROUP="fastrpc"', rules)
        self.assertIn('MODE="600"', rules)

    def test_service_units_reference_fastrpc_user(self):
        for name in ("hexagonrpcd-adsp-rootpd.service",
                      "hexagonrpcd-adsp-sensorspd.service",
                      "hexagonrpcd-sdsp.service"):
            with self.subTest(unit=name):
                text = (HEXAGON_SRC / name).read_text()
                self.assertIn("User=fastrpc", text)
                self.assertIn("Group=fastrpc", text)
                self.assertIn("ExecStart=/usr/bin/hexagonrpcd", text)


class SpecSourceCompleteness(unittest.TestCase):
    """Cross-check that every spec Source/Patch has a corresponding file."""

    def test_qcom_efsd_spec_sources_resolvable(self):
        spec = SPEC_EFSD.read_text()
        self.assertIn("Source0:        qcom-efsd.tar", spec)
        # qcom-efsd.tar is generated from src/qcom-efsd/ by the builder.
        self.assertTrue(EFSD_SRC.is_dir())

    def test_make_dynpart_spec_sources_resolvable(self):
        spec = SPEC_DYNPART.read_text()
        self.assertIn("Source0:        make-dynpart-mappings.tar", spec)
        # make-dynpart-mappings.tar is generated from the pinned upstream
        # tarball by the builder; no in-repo source tree is expected.
        build = BUILD_DYNPART.read_text()
        self.assertIn(DYNPART_SHA256, build)

    def test_hexagonrpcd_spec_sources_resolvable(self):
        spec = SPEC_HEXAGON.read_text()
        for name in HEXAGON_SOURCES:
            with self.subTest(source=name):
                self.assertIn(name, spec)
                self.assertTrue((HEXAGON_SRC / name).is_file())
        for name in HEXAGON_PATCH_NAMES:
            with self.subTest(patch=name):
                self.assertIn(name, spec)
                self.assertTrue((HEXAGON_PATCHES / name).is_file())

    def test_no_binary_archives_committed(self):
        """docs/devices.md law: source and RPM specs only, no tarballs/RPMs."""
        for dirpath in (HEXAGON_SRC, HEXAGON_PATCHES):
            for path in dirpath.rglob("*"):
                if path.is_file():
                    with self.subTest(path=path.name):
                        self.assertNotIn(path.suffix, (".rpm", ".tar", ".tar.gz", ".tar.xz", ".tar.zst"))


if __name__ == "__main__":
    unittest.main()
