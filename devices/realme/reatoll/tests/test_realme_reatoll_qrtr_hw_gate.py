# SPDX-License-Identifier: Apache-2.0
"""Static regression tests for the H4/QRTR post-flash hardware gate.

The gate itself (luma-qrtr-hw-gate.sh) only ever runs manually as root on
the phone after a build/flash; these tests pin its packaging and its
structural contract without touching any hardware.
"""
import os
import stat
import subprocess
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
GATE = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-qrtr-hw-gate.sh"
SPEC = ROOT / "packaging/rpm/luma-reatoll-platform.spec"
UNITDIR = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system"

H4_ERROR_PATTERN = (
    "failed to send del client cmd|failed while handling packet"
    "|failed to send bye cmd"
)


class QrtrHwGateTests(unittest.TestCase):
    def test_gate_script_exists_and_is_executable(self):
        self.assertTrue(GATE.is_file(), f"missing gate script: {GATE}")
        mode = stat.S_IMODE(GATE.stat().st_mode)
        self.assertTrue(mode & stat.S_IXUSR, "gate script must be executable")

    def test_gate_script_shell_syntax(self):
        result = subprocess.run(
            ["sh", "-n", str(GATE)], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_gate_script_structure(self):
        text = GATE.read_text()
        # Root-only manual gate.
        self.assertIn('id -u', text)
        self.assertIn("must run as root", text)
        # G1: the exact proven H4 kernel error signatures.
        self.assertIn(H4_ERROR_PATTERN, text)
        # G2: temporary kprobe on qrtr_local_enqueue with rmem/rcvbuf fetch.
        self.assertIn("qrtr_local_enqueue", text)
        self.assertIn("rmem=", text)
        self.assertIn("rcvbuf=", text)
        # G3: uim-select restart-counter stability.
        self.assertIn("NRestarts", text)
        self.assertIn("luma-uim-select.service", text)
        # Diagnostic restoration: trap-based kprobe cleanup on any exit, with
        # the verdict emitted only after cleanup has succeeded or failed.
        self.assertIn("trap finish EXIT", text)
        self.assertIn("trap 'exit 1' HUP INT TERM", text)
        self.assertIn("STATUS=$?", text)
        self.assertIn("-:gate/qstate", text)
        # Verdict contract.
        self.assertIn("VERDICT: PASS", text)
        self.assertIn("VERDICT: FAIL", text)

    def test_gate_not_referenced_by_any_unit(self):
        # The gate is a manual post-flash diagnostic; no systemd unit in the
        # platform tree may reference it (it must never run automatically).
        for unit in UNITDIR.rglob("*"):
            if unit.is_file():
                self.assertNotIn(
                    "luma-qrtr-hw-gate",
                    unit.read_text(),
                    f"{unit} must not reference the manual hardware gate",
                )

    def test_spec_files_lists_gate(self):
        spec = SPEC.read_text()
        files_section = spec.split("%files", 1)[1]
        self.assertIn("/usr/sbin/luma-qrtr-hw-gate.sh", files_section)

    def test_spec_check_pins_gate(self):
        spec = SPEC.read_text()
        check_section = spec.split("%check", 1)[1].split("%post", 1)[0]
        self.assertIn("test -x %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh", check_section)
        self.assertIn("failed to send del client cmd", check_section)
        self.assertIn("qrtr_local_enqueue", check_section)
        self.assertIn("NRestarts", check_section)
        self.assertIn("-:gate/qstate", check_section)
        # Negative pin: no unit may reference the gate (if/exit form).
        self.assertIn("luma-qrtr-hw-gate must not be referenced by any systemd unit", check_section)

    def test_spec_changelog_documents_gate(self):
        spec = SPEC.read_text()
        changelog = spec.split("%changelog", 1)[1].lstrip()
        # The gate entry must exist and stay explicitly Pending; it is not
        # required to be the newest changelog entry (later work, e.g. the
        # s5k3m5 lineage revert, may land on top of it).
        entries = changelog.split("\n* ")
        gate_entries = [e for e in entries if "luma-qrtr-hw-gate.sh" in e]
        self.assertTrue(gate_entries)
        self.assertIn("Pending", gate_entries[0])

    # --- H1 false-PASS vector pins (critical-review-h4.md §5) ---
    # These structural pins complement the exec tests in
    # test_realme_reatoll_qrtr_hw_gate_exec.py: they ensure the fail-closed
    # prerequisite checks cannot be silently removed by a future edit.

    def test_h1_units_asserted_exist_and_active(self):
        """H1 vector 1+3: both required units must be asserted to exist AND
        be active before any observation — otherwise a missing/inactive unit
        yields a vacuous G3 PASS (NRestarts 0 == 0) or a vacuous G2 PASS
        (no diag-router => no queues => nothing to observe)."""
        text = GATE.read_text()
        # Both units appear in the prerequisite loop.
        self.assertIn("luma-diag-router.service", text)
        self.assertIn("luma-uim-select.service", text)
        # Existence check (systemctl cat) with die on failure.
        self.assertIn("systemctl cat", text)
        self.assertIn("required unit is absent", text)
        # Active check (is-active) with die on failure.
        self.assertIn("is-active", text)
        self.assertIn("required unit is not active", text)
        # The die() helper must exit non-zero (FAIL), never fall through.
        self.assertIn("die()", text)
        self.assertIn("exit 1", text)

    def test_h1_g2_skip_is_non_pass(self):
        """H1 vector 2: G2 kprobe registration failure and unwritable
        kprobe_events must be FAIL (die), never a SKIP that leaves FAIL=0
        and allows VERDICT: PASS with G2 never executed."""
        text = GATE.read_text()
        # kprobe_events writability is checked up front with die.
        self.assertIn("kprobe_events is absent or unwritable", text)
        # Registration failure is a die (not a skip/continue).
        self.assertIn("G2 kprobe registration failed", text)
        # There must be NO 'SKIP' verb in the code (non-comment lines) — a
        # skip path is the original false-PASS vector. (The word may appear
        # in comments documenting that SKIP is not allowed.)
        code_lines = [ln for ln in text.splitlines()
                      if not ln.strip().startswith("#")]
        code_text = "\n".join(code_lines)
        self.assertNotIn("SKIP", code_text)
        # The event directory / enable file checks also die.
        self.assertIn("G2 kprobe event directory/enable is absent or unwritable", text)

    def test_h1_diag_router_verified_before_g2(self):
        """H1 vector 3: diag-router must be verified active before G2 runs —
        with diag-router absent there are no dci_cmd_fd sockets and the
        queue-drain check passes vacuously."""
        text = GATE.read_text()
        # Find the unit prerequisite loop and the G2 section.
        unit_loop_pos = text.find("for unit in luma-diag-router.service")
        g2_pos = text.find("G2: register")
        self.assertGreater(unit_loop_pos, 0, "unit prerequisite loop not found")
        self.assertGreater(g2_pos, 0, "G2 section not found")
        # The unit checks must come BEFORE G2 in the script.
        self.assertLess(unit_loop_pos, g2_pos,
                        "unit prerequisite checks must precede G2")

    def test_h1_restarts_counter_validated(self):
        """H1 vector 1 (G3): NRestarts samples must be validated as numeric
        and non-empty — two empty/invalid samples must not compare equal and
        produce a vacuous PASS."""
        text = GATE.read_text()
        self.assertIn("read_restarts", text)
        # Non-numeric / empty detection.
        self.assertIn("''|*[!0-9]*", text)
        self.assertIn("missing or non-numeric", text)
        # Both samples go through read_restarts.
        self.assertGreaterEqual(text.count("read_restarts"), 3,
                                "read_restarts must be defined and called 2+ times")

    def test_h1_no_vacuous_pass_verdict_path(self):
        """The verdict logic must not have a path where FAIL=0 but a gate
        was skipped. VERDICT: PASS requires STATUS=0 AND FAIL=0 after
        cleanup — any die() exits 1 before reaching the verdict."""
        text = GATE.read_text()
        self.assertIn("VERDICT: PASS", text)
        self.assertIn("VERDICT: FAIL", text)
        # PASS requires both STATUS=0 and FAIL=0.
        self.assertIn('"$STATUS" -eq 0', text)
        self.assertIn('"$FAIL" -eq 0', text)


if __name__ == "__main__":
    unittest.main()
