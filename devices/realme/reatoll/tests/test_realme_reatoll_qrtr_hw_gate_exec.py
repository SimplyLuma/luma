# SPDX-License-Identifier: Apache-2.0
"""Execute the H4 gate against synthetic system/tracefs interfaces.

No test invokes the real systemctl, journalctl, AF_QIPCRTR socket, or
tracefs.  The shipped shell script is run unchanged; only its external
commands and tracing directory are replaced with temporary fakes.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
GATE = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-qrtr-hw-gate.sh"


class GateExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="luma-qrtr-gate-test-")
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.tracing = self.root / "tracing"
        self.event = self.tracing / "events/gate/qstate"
        self.event.mkdir(parents=True)
        self.kprobe = self.tracing / "kprobe_events"
        self.kprobe.write_text("")
        self.trace = self.tracing / "trace"
        self.trace.write_text("")
        self.enable = self.event / "enable"
        self.enable.write_text("0\n")
        self.counter = self.root / "counter-index"
        self._command("id", "#!/bin/sh\nprintf '%s\\n' \"${MOCK_UID:-0}\"\n")
        self._command("sleep", "#!/bin/sh\nexit \"${MOCK_SLEEP_FAIL:-0}\"\n")
        self._command(
            "journalctl",
            "#!/bin/sh\n"
            "if [ \"${MOCK_JOURNAL_FAIL:-0}\" = 1 ]; then\n"
            "  echo 'synthetic journal read failure' >&2\n"
            "  exit 1\n"
            "fi\n"
            "printf '%s' \"${MOCK_JOURNAL_OUTPUT:-}\"\n",
        )
        self._command("systemctl", self._systemctl_source())
        self._command("python3", self._python_source())

    def tearDown(self):
        # A negative test can deliberately remove read permission.
        for path in (self.trace, self.enable, self.kprobe):
            try:
                if path.is_symlink():
                    path.unlink()
                else:
                    path.chmod(0o600)
            except FileNotFoundError:
                pass
        self.temp.cleanup()

    def _command(self, name, source):
        path = self.bin / name
        path.write_text(source)
        path.chmod(0o755)

    @staticmethod
    def _systemctl_source():
        return f"#!{sys.executable}\n" + r'''
import os
import sys
from pathlib import Path

args = sys.argv[1:]
unit = next((a for a in args if a.endswith('.service')), '')
missing = set(filter(None, os.environ.get('MOCK_MISSING_UNITS', '').split(',')))
inactive = set(filter(None, os.environ.get('MOCK_INACTIVE_UNITS', '').split(',')))
if args and args[0] == 'cat':
    if unit in missing:
        sys.exit(1)
    print('[Unit]')
    print('Description=synthetic ' + unit)
    sys.exit(0)
if args and args[0] == 'is-active':
    sys.exit(3 if unit in inactive or unit in missing else 0)
if args and args[0] == 'show':
    if unit in missing or os.environ.get('MOCK_SHOW_FAIL') == '1':
        sys.exit(1)
    values = os.environ.get('MOCK_NRESTARTS', '0,0').split(',')
    index_path = Path(os.environ['MOCK_COUNTER_INDEX'])
    index = int(index_path.read_text()) if index_path.exists() else 0
    index_path.write_text(str(index + 1))
    value = values[min(index, len(values) - 1)]
    if value == 'ERROR':
        sys.exit(1)
    print(value)
    sys.exit(0)
sys.exit(2)
'''

    @staticmethod
    def _python_source():
        return f"#!{sys.executable}\n" + r'''
import os
import sys
from pathlib import Path

tracing = Path(os.environ['MOCK_TRACING_DIR'])
trace = tracing / 'trace'
mode = os.environ.get('MOCK_PYTHON_MODE', '')
events = os.environ.get('MOCK_TRACE_EVENTS')
if events is not None:
    trace.write_text(events)
if mode == 'unreadable-trace':
    trace.chmod(0)
elif mode == 'disable-fail':
    (tracing / 'events/gate/qstate/enable').chmod(0o444)
if mode == 'cleanup-fail':
    # Registration already succeeded; make the later unregister write fail
    # even when the test itself runs as root.
    kprobe = tracing / 'kprobe_events'
    kprobe.unlink()
    kprobe.symlink_to('/dev/full')
if mode == 'trigger-fail':
    print('synthetic socket setup failure', file=sys.stderr)
    sys.exit(1)
'''

    def run_gate(self, **environment):
        env = os.environ.copy()
        env.update(
            PATH=str(self.bin) + os.pathsep + env.get("PATH", ""),
            LUMA_QRTR_TRACING_DIR=str(self.tracing),
            MOCK_TRACING_DIR=str(self.tracing),
            MOCK_COUNTER_INDEX=str(self.counter),
            MOCK_UID="0",
            MOCK_NRESTARTS="0,0",
            MOCK_TRACE_EVENTS="gate:qstate rcvbuf=100 rmem=50\n",
        )
        env.update({key: str(value) for key, value in environment.items()})
        return subprocess.run(
            ["sh", str(GATE), "1"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def assertFail(self, result):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("VERDICT: FAIL", result.stdout + result.stderr)
        self.assertNotIn("VERDICT: PASS", result.stdout + result.stderr)

    def test_valid_prerequisites_and_samples_pass_and_clean_up(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)
        self.assertIn("G2 no full server queues observed", result.stdout)
        self.assertIn("-:gate/qstate", self.kprobe.read_text())
        self.assertEqual(self.enable.read_text().strip(), "0")

    def test_non_root_is_rejected(self):
        self.assertFail(self.run_gate(MOCK_UID="1000"))

    def test_missing_diag_router_unit_fails(self):
        self.assertFail(self.run_gate(MOCK_MISSING_UNITS="luma-diag-router.service"))

    def test_inactive_diag_router_unit_fails(self):
        self.assertFail(self.run_gate(MOCK_INACTIVE_UNITS="luma-diag-router.service"))

    def test_missing_uim_unit_fails(self):
        self.assertFail(self.run_gate(MOCK_MISSING_UNITS="luma-uim-select.service"))

    def test_inactive_uim_unit_fails(self):
        self.assertFail(self.run_gate(MOCK_INACTIVE_UNITS="luma-uim-select.service"))

    def test_empty_first_restart_counter_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS=",0"))

    def test_non_numeric_first_restart_counter_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS="abc,0"))

    def test_restart_counter_query_failure_fails(self):
        self.assertFail(self.run_gate(MOCK_SHOW_FAIL="1"))

    def test_empty_second_restart_counter_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS="0,"))

    def test_non_numeric_second_restart_counter_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS="0,abc"))

    def test_restart_counter_increase_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS="0,1"))

    def test_restart_counter_decrease_fails(self):
        self.assertFail(self.run_gate(MOCK_NRESTARTS="1,0"))

    def test_journal_read_failure_fails(self):
        self.assertFail(self.run_gate(MOCK_JOURNAL_FAIL="1"))

    def test_journal_h4_error_fails(self):
        self.assertFail(self.run_gate(MOCK_JOURNAL_OUTPUT="failed while handling packet\n"))

    def test_observation_sleep_failure_fails(self):
        self.assertFail(self.run_gate(MOCK_SLEEP_FAIL="1"))

    def test_missing_kprobe_events_fails(self):
        self.kprobe.unlink()
        self.assertFail(self.run_gate())

    def test_unwritable_kprobe_events_fails(self):
        self.kprobe.chmod(0o444)
        self.assertFail(self.run_gate())

    def test_kprobe_registration_write_failure_fails(self):
        self.kprobe.unlink()
        self.kprobe.symlink_to("/dev/full")
        self.assertFail(self.run_gate())

    def test_missing_kprobe_event_directory_fails(self):
        self.enable.unlink()
        self.event.rmdir()
        result = self.run_gate()
        self.assertFail(result)
        # Registration succeeded before event setup failed, so EXIT cleanup
        # must unregister that probe rather than leaving it behind.
        self.assertIn("-:gate/qstate", self.kprobe.read_text())

    def test_cleanup_write_failure_fails_and_exit_trap_retries(self):
        result = self.run_gate(MOCK_PYTHON_MODE="cleanup-fail")
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("G2 cleanup failed", output)
        self.assertIn("cannot unregister the temporary kprobe", output)
        self.assertTrue(self.kprobe.is_symlink())

    def test_unwritable_kprobe_enable_fails(self):
        self.enable.chmod(0o444)
        self.assertFail(self.run_gate())

    def test_trace_clear_failure_fails(self):
        self.trace.unlink()
        self.trace.symlink_to("/dev/full")
        self.assertFail(self.run_gate())

    def test_trace_read_failure_fails(self):
        self.assertFail(self.run_gate(MOCK_PYTHON_MODE="unreadable-trace"))

    def test_empty_trace_fails(self):
        self.assertFail(self.run_gate(MOCK_TRACE_EVENTS=""))

    def test_malformed_trace_fields_fail(self):
        self.assertFail(self.run_gate(MOCK_TRACE_EVENTS="gate:qstate rcvbuf=abc rmem=0\n"))

    def test_missing_trace_fields_fail(self):
        self.assertFail(self.run_gate(MOCK_TRACE_EVENTS="gate:qstate rcvbuf=100\n"))

    def test_full_queue_fails(self):
        self.assertFail(self.run_gate(MOCK_TRACE_EVENTS="gate:qstate rcvbuf=100 rmem=100\n"))

    def test_socket_trigger_failure_fails_even_with_valid_trace(self):
        self.assertFail(self.run_gate(MOCK_PYTHON_MODE="trigger-fail"))

    def test_kprobe_disable_failure_fails(self):
        self.assertFail(self.run_gate(MOCK_PYTHON_MODE="disable-fail"))

    # --- H1 false-PASS vector regression tests (critical-review-h4.md §5) ---

    def test_h1_missing_unit_error_names_the_unit(self):
        """H1 vector 1: when luma-uim-select.service is absent, the FAIL
        message must name the unit — not a generic error that could be
        mistaken for a transient condition."""
        result = self.run_gate(MOCK_MISSING_UNITS="luma-uim-select.service")
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("luma-uim-select.service", output)
        self.assertIn("absent", output)

    def test_h1_inactive_unit_error_names_the_unit(self):
        """H1 vector 1: when luma-uim-select.service exists but is inactive,
        the FAIL message must name the unit and the inactive state."""
        result = self.run_gate(MOCK_INACTIVE_UNITS="luma-uim-select.service")
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("luma-uim-select.service", output)
        self.assertIn("not active", output)

    def test_h1_missing_diag_router_error_names_the_unit(self):
        """H1 vector 3: when diag-router is absent, the FAIL must name it —
        G2 must never run without diag-router (vacuous queue-drain PASS)."""
        result = self.run_gate(MOCK_MISSING_UNITS="luma-diag-router.service")
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("luma-diag-router.service", output)

    def test_h1_kprobe_registration_failure_is_fail_not_skip(self):
        """H1 vector 2: kprobe registration failure must produce VERDICT: FAIL
        with a specific G2 registration error — never a SKIP that leaves
        FAIL=0 and allows VERDICT: PASS."""
        self.kprobe.unlink()
        self.kprobe.symlink_to("/dev/full")
        result = self.run_gate()
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("G2 kprobe registration failed", output)
        self.assertNotIn("SKIP", output)

    def test_h1_unwritable_kprobe_events_is_fail_not_skip(self):
        """H1 vector 2: unwritable kprobe_events must be caught up front
        (before any observation sleep) with a FAIL, not discovered later
        as a silent G2 skip."""
        self.kprobe.chmod(0o444)
        result = self.run_gate()
        self.assertFail(result)
        output = result.stdout + result.stderr
        self.assertIn("kprobe_events", output)
        self.assertIn("unwritable", output)

    def test_h1_verdict_pass_only_when_all_gates_executed(self):
        """H1 meta-vector: VERDICT: PASS must only appear when G1, G2, and
        G3 all executed. Any prerequisite failure must yield VERDICT: FAIL."""
        # Positive control: all prerequisites met => PASS is allowed.
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERDICT: PASS", result.stdout)
        self.assertIn("G1 kernel QRTR error lines", result.stdout)
        self.assertIn("G2 no full server queues observed", result.stdout)
        self.assertIn("G3 luma-uim-select NRestarts", result.stdout)
        # Negative: remove any one prerequisite => no PASS.
        for mock_env in (
            {"MOCK_MISSING_UNITS": "luma-diag-router.service"},
            {"MOCK_MISSING_UNITS": "luma-uim-select.service"},
            {"MOCK_INACTIVE_UNITS": "luma-diag-router.service"},
            {"MOCK_INACTIVE_UNITS": "luma-uim-select.service"},
            {"MOCK_JOURNAL_FAIL": "1"},
            {"MOCK_SHOW_FAIL": "1"},
        ):
            result = self.run_gate(**mock_env)
            self.assertFail(result)
            combined = result.stdout + result.stderr
            self.assertNotIn("VERDICT: PASS", combined,
                             f"VERDICT: PASS must not appear with {mock_env}")


if __name__ == "__main__":
    unittest.main()
