# SPDX-License-Identifier: Apache-2.0
"""Fail-closed tests for the Reatoll firmware packaging builder.

All firmware inputs in these tests are synthetic dummy files created in
temporary directories. No real firmware blob, donor image or reference
directory is read.
"""
import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
SCRIPT = ROOT / "scripts/packages/build-luma-reatoll-firmware.sh"
SPEC = ROOT / "packaging/rpm/luma-reatoll-firmware.spec"
REAL_MANIFEST = DEVICE / "firmware.manifest"

EXPECTED = [
    "novatek_nt36672c_jdi_fw.bin",
    "qcom/a630_gmu.bin",
    "qcom/a630_sqe.fw",
    "qcom/sm7125/reatoll/goodixfp.b00",
    "qcom/sm7125/reatoll/goodixfp.b01",
    "qcom/sm7125/reatoll/goodixfp.b02",
    "qcom/sm7125/reatoll/goodixfp.b03",
    "qcom/sm7125/reatoll/goodixfp.b04",
    "qcom/sm7125/reatoll/goodixfp.b05",
    "qcom/sm7125/reatoll/goodixfp.b06",
    "qcom/sm7125/reatoll/goodixfp.b07",
    "qcom/sm7125/reatoll/goodixfp.mdt",
]


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def parse_env(path):
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


class FirmwareBuilderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "repo"
        self.script = self.root / "scripts/packages/build-luma-reatoll-firmware.sh"
        self.script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, self.script)
        spec_dir = self.root / "packaging/rpm"
        spec_dir.mkdir(parents=True)
        shutil.copy2(SPEC, spec_dir / SPEC.name)
        self.manifest = self.root / "devices/realme/reatoll/firmware.manifest"
        self.manifest.parent.mkdir(parents=True)
        self.inputs = self.base / "inputs"
        self.inputs.mkdir()
        self.digests = {}
        self.write_fixture()
        self.write_manifest()
        self.tmpdir = self.base / "tmp"
        self.tmpdir.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def write_fixture(self):
        for relative in EXPECTED:
            path = self.inputs / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            data = f"synthetic dummy firmware fixture for {relative}\n".encode()
            path.write_bytes(data)
            self.digests[relative] = sha256_bytes(data)

    def write_manifest(self):
        rows = {"qcom/unrelated-not-packaged.bin": "0" * 64}
        rows.update(self.digests)
        lines = [f"H\t{len(rows)}\t-\t-\t-"]
        for relative in sorted(rows):
            lines.append(f"F\t644\t{rows[relative]}\t{relative}\t-")
        self.manifest.write_text("\n".join(lines) + "\n")

    def env(self):
        env = dict(os.environ)
        env["TMPDIR"] = str(self.tmpdir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def run_builder(self, *args, env=None, executable=None):
        command = executable or shutil.which("bash")
        return subprocess.run(
            [command, str(self.script), *args],
            capture_output=True,
            text=True,
            env=env or self.env(),
        )

    def test_bash_syntax(self):
        result = subprocess.run(
            [shutil.which("bash"), "-n", str(SCRIPT)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_script_has_spdx_and_no_hardcoded_firmware_hashes(self):
        text = SCRIPT.read_text()
        self.assertTrue(text.splitlines()[1].startswith("# SPDX-License-Identifier: Apache-2.0"))
        manifest = REAL_MANIFEST.read_text()
        firmware_hashes = [
            line.split("\t")[2]
            for line in manifest.splitlines()[1:]
            if line.startswith("F\t")
        ]
        self.assertGreaterEqual(len(firmware_hashes), 12)
        for digest in firmware_hashes:
            self.assertNotIn(digest, text)

    def test_manifest_only_happy_path_and_honest_classification(self):
        output = self.base / "out-manifest"
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(output),
            "--manifest-only",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        env = parse_env(output / "manifest.env")
        self.assertEqual(env["SOURCE_BUILT_REPLACEMENTS_PACKAGED"], "false")
        self.assertEqual(env["FIRMWARE_CLASSIFICATION"], "stock_vendor_blob")
        self.assertEqual(env["STOCK_VENDOR_BLOB_COUNT"], "12")
        self.assertEqual(env["SOURCE_BUILT_FILE_COUNT"], "0")
        self.assertEqual(env["INPUT_FILE_COUNT"], "12")
        self.assertEqual(env["INPUT_FILE_SET_VERIFIED"], "true")
        self.assertEqual(env["RPMBUILD_PERFORMED"], "false")
        self.assertEqual(env["PHONE_ACCESSED"], "false")
        self.assertEqual(env["PACKAGE_INSTALLED"], "false")
        self.assertEqual(env["HARDWARE_GATE_PASSED"], "false")
        self.assertEqual(
            env["MANIFEST_SHA256"],
            sha256_bytes((self.root / "devices/realme/reatoll/firmware.manifest").read_bytes()),
        )
        self.assertEqual(
            env["SPEC_SHA256"],
            sha256_bytes((self.root / "packaging/rpm/luma-reatoll-firmware.spec").read_bytes()),
        )
        tar_path = output / "reatoll-firmware.tar"
        self.assertEqual(env["TARBALL_SHA256"], sha256_bytes(tar_path.read_bytes()))
        self.assertEqual(
            env["FIRMWARE_CLASSIFICATION_SHA256"],
            sha256_bytes((output / "firmware-classification.tsv").read_bytes()),
        )

        rows = [
            line.split("\t")
            for line in (output / "firmware-classification.tsv").read_text().splitlines()
        ]
        self.assertEqual(
            rows[0],
            ["path", "classification", "source_built", "sha256", "bytes", "reason"],
        )
        self.assertEqual(len(rows), 13)
        table = {row[0]: row for row in rows[1:]}
        self.assertEqual(set(table), set(EXPECTED))
        for relative, row in table.items():
            self.assertEqual(len(row), 6, row)
            self.assertEqual(row[1], "stock_vendor_blob", row)
            self.assertEqual(row[2], "false", row)
            self.assertEqual(row[3], self.digests[relative], row)
            self.assertEqual(row[4], str((self.inputs / relative).stat().st_size))
            self.assertIn("not source-built", row[5])
        for suffix in ("b00", "b01", "b02", "b03", "b04", "b05", "b06", "b07", "mdt"):
            reason = table[f"qcom/sm7125/reatoll/goodixfp.{suffix}"][5]
            self.assertIn("QSEE/TZ", reason)
        self.assertIn("proprietary Novatek NT36672C touch MCU", table["novatek_nt36672c_jdi_fw.bin"][5])
        for relative in ("qcom/a630_gmu.bin", "qcom/a630_sqe.fw"):
            reason = table[relative][5]
            self.assertIn("stock-identical", reason)
            self.assertIn("pending functional replacement hardware test", reason)
        self.assertNotIn("SOURCE_BUILT_REPLACEMENTS_PACKAGED=true", (output / "manifest.env").read_text())

        with tarfile.open(tar_path) as archive:
            members = archive.getmembers()
            files = sorted(m.name for m in members if m.isfile())
            self.assertEqual(files, sorted(f"usr/lib/firmware/{rel}" for rel in EXPECTED))
            self.assertFalse(any(m.issym() or m.islnk() for m in members))
            for member in members:
                self.assertEqual(member.mtime, 0)
                self.assertEqual(member.uid, 0)
                self.assertEqual(member.gid, 0)
            for relative in EXPECTED:
                member = archive.getmember(f"usr/lib/firmware/{relative}")
                data = archive.extractfile(member).read()
                self.assertEqual(sha256_bytes(data), self.digests[relative])

    def test_tarball_is_reproducible_for_the_same_inputs(self):
        first = self.base / "out-first"
        second = self.base / "out-second"
        for output in (first, second):
            result = self.run_builder(
                "--inputs", str(self.inputs),
                "--output", str(output),
                "--manifest-only",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (first / "reatoll-firmware.tar").read_bytes(),
            (second / "reatoll-firmware.tar").read_bytes(),
        )
        self.assertEqual(
            (first / "firmware-classification.tsv").read_bytes(),
            (second / "firmware-classification.tsv").read_bytes(),
        )

    def test_dry_run_writes_nothing_and_is_honest(self):
        result = self.run_builder("--inputs", str(self.inputs), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("SOURCE_BUILT_REPLACEMENTS_PACKAGED=false", result.stdout)
        self.assertIn("FIRMWARE_CLASSIFICATION=stock_vendor_blob", result.stdout)
        self.assertIn("INPUT_FILE_COUNT=12", result.stdout)
        self.assertFalse((self.root / "build/mobile/reatoll/firmware").exists())

    def test_real_manifest_is_parsed_dynamically(self):
        shutil.copy2(REAL_MANIFEST, self.manifest)
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(self.base / "out-real-manifest"),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 mismatch", result.stderr)
        for relative in EXPECTED:
            self.assertIn(relative, result.stderr)
        self.assertNotIn("missing required F row", result.stderr)
        self.assertFalse((self.base / "out-real-manifest").exists())

    def test_rejects_inputs_inside_reference_incoming(self):
        incoming = self.root / "reference/.incoming-donor/firmware"
        shutil.copytree(self.inputs, incoming)
        link = self.base / "incoming-link"
        link.symlink_to(incoming)
        for candidate in (incoming, link):
            with self.subTest(candidate=candidate):
                output = self.base / "out-incoming"
                result = self.run_builder(
                    "--inputs", str(candidate),
                    "--output", str(output),
                    "--manifest-only",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(".incoming-", result.stderr)
                self.assertFalse(output.exists())

    def test_rejects_sha256_mismatch(self):
        target = self.inputs / "qcom/a630_sqe.fw"
        target.write_bytes(b"tampered synthetic firmware payload\n")
        output = self.base / "out-mismatch"
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(output),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 mismatch", result.stderr)
        self.assertIn("qcom/a630_sqe.fw", result.stderr)
        self.assertFalse(output.exists())

    def test_rejects_missing_file(self):
        (self.inputs / "qcom/a630_gmu.bin").unlink()
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(self.base / "out-missing"),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing required firmware file", result.stderr)
        self.assertIn("qcom/a630_gmu.bin", result.stderr)

    def test_rejects_extra_unexpected_file(self):
        extra = self.inputs / "qcom/extra_unexpected.bin"
        extra.write_bytes(b"extra synthetic file\n")
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(self.base / "out-extra"),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected file", result.stderr)
        self.assertIn("qcom/extra_unexpected.bin", result.stderr)

    def test_rejects_symlink_escaping_inputs(self):
        outside = self.base / "outside"
        outside.mkdir()
        moved = outside / "a630_gmu.bin"
        shutil.move(self.inputs / "qcom/a630_gmu.bin", moved)
        (self.inputs / "qcom/a630_gmu.bin").symlink_to(moved)
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(self.base / "out-symlink"),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink escapes --inputs", result.stderr)
        self.assertIn("qcom/a630_gmu.bin", result.stderr)

    def test_rejects_symlinked_directory_escape(self):
        outside = self.base / "outside-dir"
        reatoll = self.inputs / "qcom/sm7125/reatoll"
        shutil.move(str(reatoll), str(outside))
        reatoll.symlink_to(outside)
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--output", str(self.base / "out-symlink-dir"),
            "--manifest-only",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink escapes --inputs", result.stderr)
        self.assertIn("qcom/sm7125/reatoll", result.stderr)

    def test_missing_required_tool_fails_closed(self):
        bindir = self.base / "bin"
        bindir.mkdir()
        for name in (
            "bash", "chmod", "cp", "diff", "dirname", "find", "install",
            "mktemp", "python3", "rm", "sort", "tar", "wc",
        ):
            src = shutil.which(name)
            self.assertIsNotNone(src, name)
            (bindir / name).symlink_to(src)
        env = self.env()
        env["PATH"] = str(bindir)
        result = self.run_builder(
            "--inputs", str(self.inputs),
            "--manifest-only",
            env=env,
            executable=shutil.which("bash"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing build command: sha256sum", result.stderr)

    def test_requires_inputs_argument(self):
        result = self.run_builder("--manifest-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--inputs is required", result.stderr)


if __name__ == "__main__":
    unittest.main()
