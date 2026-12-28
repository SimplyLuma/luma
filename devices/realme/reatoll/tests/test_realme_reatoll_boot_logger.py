# SPDX-License-Identifier: Apache-2.0
"""Regressions for boot-logger heredoc, systemd and inner-shell parsing."""
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
UNIT = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system/luma-boot-logger.service"
SPEC = ROOT / "packaging/rpm/luma-reatoll-platform.spec"
LEGACY_EXEC = "ExecStart=/bin/sh -c \"dmesg > /var/boot-dmesg-\\$(date +%%s).log 2>&1; journalctl --no-pager -b > /var/boot-journal-\\$(date +%%s).log 2>&1; systemctl list-units --failed --no-pager > /var/boot-failed-\\$(date +%%s).log 2>&1\""


def materialize_through_quoted_heredoc(unit_text, directory, name):
    """Reproduce the initramfs cat <<'LOGEOF' layer without expanding it."""
    directory = Path(directory)
    generator = directory / (name + "-generator.sh")
    output = directory / (name + ".service")
    generator.write_text(
        "#!/bin/sh\ncat > \"$1\" <<'LOGEOF'\n" + unit_text + "LOGEOF\n"
    )
    result = subprocess.run(
        ["/bin/sh", str(generator), str(output)], capture_output=True, text=True
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    if output.read_text() != unit_text:
        raise AssertionError("quoted heredoc changed the unit payload")
    return output


def with_legacy_exec(unit_text):
    lines = unit_text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("ExecStart="):
            lines[index] = LEGACY_EXEC + "\n"
            break
    else:
        raise AssertionError("ExecStart missing")
    return "".join(lines)


def parsed_command(unit_text):
    line = next(line for line in unit_text.splitlines() if line.startswith("ExecStart="))
    # systemd percent expansion turns %% into a literal percent before exec.
    return shlex.split(line.removeprefix("ExecStart=").replace("%%", "%"))


class BootLoggerParsing(unittest.TestCase):
    def setUp(self):
        self.unit_text = UNIT.read_text()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_hardened_single_quote_format_and_package_enablement(self):
        self.assertIn("UMask=0077", self.unit_text)
        self.assertIn("-mtime +7 -delete", self.unit_text)
        self.assertIn("WantedBy=multi-user.target", self.unit_text)
        exec_line = next(line for line in self.unit_text.splitlines() if line.startswith("ExecStart="))
        self.assertTrue(exec_line.startswith("ExecStart=/bin/sh -c '"))
        self.assertTrue(exec_line.endswith("'"))
        self.assertEqual(exec_line.count("$(date +%%s)"), 3)
        self.assertNotIn("\\$", exec_line)
        spec = SPEC.read_text()
        install = spec.split("%install", 1)[1].split("%check", 1)[0]
        self.assertRegex(install, r"for unit in [^\n]*\bluma-boot-logger\b")
        check = spec.split("%check", 1)[1].split("%files", 1)[0]
        self.assertIn("multi-user.target.wants/luma-boot-logger.service", check)
        files = spec.split("%files", 1)[1].split("%changelog", 1)[0]
        self.assertIn("%{_unitdir}/multi-user.target.wants/luma-boot-logger.service", files)

    def test_heredoc_and_inner_shell_positive_control(self):
        current = materialize_through_quoted_heredoc(
            self.unit_text, self.root, "current"
        ).read_text()
        legacy = materialize_through_quoted_heredoc(
            with_legacy_exec(self.unit_text), self.root, "legacy"
        ).read_text()
        mock_bin = self.root / "bin"
        mock_bin.mkdir()
        for tool in ("dmesg", "journalctl", "systemctl"):
            path = mock_bin / tool
            path.write_text("#!/bin/sh\necho mock\n")
            path.chmod(0o755)
        date = mock_bin / "date"
        date.write_text("#!/bin/sh\n[ \"$1\" = \"+%s\" ] || exit 64\necho 1700000000\n")
        date.chmod(0o755)

        results = {}
        for name, text in (("current", current), ("legacy", legacy)):
            argv = parsed_command(text)
            self.assertEqual(argv[:2], ["/bin/sh", "-c"])
            output_dir = self.root / name
            output_dir.mkdir()
            argv[2] = argv[2].replace("/var/", str(output_dir) + "/")
            results[name] = subprocess.run(
                argv,
                env={"PATH": str(mock_bin)},
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertNotEqual(results["legacy"].returncode, 0)
        self.assertEqual(results["current"].returncode, 0, results["current"].stderr)
        self.assertEqual(
            sorted(path.name for path in (self.root / "current").glob("boot-*.log")),
            [
                "boot-dmesg-1700000000.log",
                "boot-failed-1700000000.log",
                "boot-journal-1700000000.log",
            ],
        )

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze unavailable")
    def test_systemd_parser_positive_control(self):
        current = materialize_through_quoted_heredoc(
            self.unit_text, self.root, "systemd-current"
        )
        legacy = materialize_through_quoted_heredoc(
            with_legacy_exec(self.unit_text), self.root, "systemd-legacy"
        )
        outputs = {}
        for name, path in (("current", current), ("legacy", legacy)):
            env = os.environ.copy()
            env["SYSTEMD_LOG_LEVEL"] = "debug"
            result = subprocess.run(
                ["systemd-analyze", "verify", str(path)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            outputs[name] = result.stdout + result.stderr
        self.assertIn("Ignoring unknown escape sequences", outputs["legacy"])
        for diagnostic in (
            "Ignoring unknown escape sequences",
            "Unbalanced quoting",
            "Unit configuration has fatal error",
            "Exec format error",
        ):
            self.assertNotIn(diagnostic, outputs["current"])


if __name__ == "__main__":
    unittest.main()
