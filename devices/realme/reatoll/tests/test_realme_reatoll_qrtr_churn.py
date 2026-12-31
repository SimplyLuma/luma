# SPDX-License-Identifier: Apache-2.0
"""Synthetic H4/QRTR churn-remediation tests for the reatoll platform scripts.

Runs luma-uim-select.sh, luma-gps.sh and luma-modem-bringup.sh on the build
host with PATH-injected mock qmicli / qrtr-lookup / sleep / modprobe / lsmod
(no phone, no root, no network, no QRTR sockets) and asserts:

- no-SIM is a quiescent exit-0 outcome that luma-uim-select.service
  (Restart=on-failure) cannot restart-loop on, and the unit carries
  StartLimitIntervalSec/StartLimitBurst bounding genuine errors;
- SIM-present card-status parsing, slot/AID extraction and the
  --uim-change-provisioning-session commands are unchanged;
- every probe loop is bounded in attempt count, and the backoff is real
  (exponential sleeps, not a fixed 1 Hz / 0.5 Hz cadence);
- an absent LOC service makes luma-gps.sh exit 69, which qcom-gps.service
  lists in RestartPreventExitStatus= so Restart=always never restarts it,
  while the LOC-present path is unchanged;
- the markers packaging/rpm/luma-reatoll-platform.spec %check greps for
  still survive the edits.
"""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PLATFORM = ROOT / "src" / "luma-reatoll-platform" / "root"
UIM_SH = PLATFORM / "usr/sbin/luma-uim-select.sh"
UIM_UNIT = PLATFORM / "usr/lib/systemd/system/luma-uim-select.service"
GPS_SH = PLATFORM / "usr/sbin/luma-gps.sh"
GPS_UNIT = PLATFORM / "usr/lib/systemd/system/qcom-gps.service"
BRINGUP_SH = PLATFORM / "usr/sbin/luma-modem-bringup.sh"

AID = "A0000000871002FFFFFFFF89000001"

# qmicli --uim-get-card-status fixtures. The slot digit must sit at character
# 7 of the line preceding "Card state: 'present'" (the script cuts -c7-7),
# and the AID must be the first field of the 3rd line after "usim (2)".
CARD_PRESENT = f"""\
Card status:
\tCard 0:
\t\tCard state: 'absent'
\tCard 1:
\t\tCard state: 'present'
\t\tUPIN state: 'not initialized'
\t\tApplication state: 'ready'
\t\tPIN1 state: 'enabled'
\tPrimary GW: session doesn't exist
\tSecondary GW: session doesn't exist
\tusim (2):
\t\tAID: '{AID}'
\t\tlabel: 'USIM'
\t\t{AID}
"""

CARD_PRESENT_BUSY = CARD_PRESENT.replace(
    "Primary GW: session doesn't exist", "Primary GW: session exists"
)

CARD_ABSENT = """\
Card status:
\tCard 0:
\t\tCard state: 'absent'
\tCard 1:
\t\tCard state: 'absent'
\tPrimary GW: session doesn't exist
"""

CARD_UNPARSEABLE = """\
Card status:
\tCard 1:
\t\tCard state: 'present'
\t\tApplication state: 'ready'
\tPrimary GW: session doesn't exist
"""

MOCK_QMICLI = r"""#!/bin/sh
# PATH-injected mock qmicli (synthetic tests; no modem, no QRTR sockets).
# Logs "<unixts> qmicli <argv>" to $MOCK_LOG. Behavior via env:
#   MOCK_NOOP_FAILURES - leading --uim-noop calls that fail (default 0)
#   MOCK_CARD_FILE     - file printed for --uim-get-card-status (unset: rc 1)
#   MOCK_STATE         - directory holding the invocation counter
echo "$(date +%s.%N) qmicli $*" >> "$MOCK_LOG"
case " $* " in
  *" --uim-noop "*)
    n=0
    [ -f "$MOCK_STATE/noop" ] && n=$(cat "$MOCK_STATE/noop")
    n=$((n + 1))
    echo "$n" > "$MOCK_STATE/noop"
    [ "$n" -gt "${MOCK_NOOP_FAILURES:-0}" ] && exit 0
    exit 1
    ;;
  *" --uim-get-card-status "*)
    if [ -n "$MOCK_CARD_FILE" ]; then
      cat "$MOCK_CARD_FILE"
      exit 0
    fi
    exit 1
    ;;
  *"--uim-change-provisioning-session="*)
    exit 0
    ;;
esac
exit 1
"""

MOCK_QRTR_LOOKUP = r"""#!/bin/sh
# PATH-injected mock qrtr-lookup (synthetic tests; no QRTR sockets).
# Logs "<unixts> qrtr-lookup <argv>" to $MOCK_LOG. Prints $MOCK_LOOKUP_OUTPUT
# once the invocation count exceeds $MOCK_LOOKUP_FAILURES (default 0).
echo "$(date +%s.%N) qrtr-lookup $*" >> "$MOCK_LOG"
n=0
[ -f "$MOCK_STATE/lookup" ] && n=$(cat "$MOCK_STATE/lookup")
n=$((n + 1))
echo "$n" > "$MOCK_STATE/lookup"
if [ "$n" -gt "${MOCK_LOOKUP_FAILURES:-0}" ] && [ -n "$MOCK_LOOKUP_OUTPUT" ]; then
  printf '%s\n' "$MOCK_LOOKUP_OUTPUT"
fi
exit 0
"""

MOCK_SLEEP = "#!/bin/sh\n# PATH-injected mock sleep: returns immediately.\nexit 0\n"
MOCK_MODPROBE = "#!/bin/sh\n# PATH-injected mock modprobe: always succeeds.\nexit 0\n"
MOCK_LSMOD = (
    "#!/bin/sh\n# PATH-injected mock lsmod: qrtr_smd is loaded.\n"
    "echo 'qrtr_smd 16384 0 - Live 0xffffffff0000000'\n"
)


def unit_directives(text):
    """Parse a systemd unit into {section: {key: [values]}} (comments ignored)."""
    sections = {}
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            sections.setdefault(section, {})
        elif "=" in line and section is not None:
            key, _, value = line.partition("=")
            sections[section].setdefault(key.strip(), []).append(value.strip())
    return sections


class QrtrChurnRemediation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.state = base / "state"
        self.state.mkdir()
        self.mock_log = base / "mock.log"
        self.log_dir = base / "bringup-logs"
        self.log_dir.mkdir()
        # bin_fast mocks sleep (instant) so bounded-loop tests run in
        # milliseconds; bin_real keeps the real sleep for backoff-timing tests.
        self.bin_fast = base / "bin-fast"
        self.bin_real = base / "bin-real"
        for directory in (self.bin_fast, self.bin_real):
            directory.mkdir()
        for directory, with_sleep in ((self.bin_fast, True), (self.bin_real, False)):
            self._put(directory, "qmicli", MOCK_QMICLI)
            self._put(directory, "qrtr-lookup", MOCK_QRTR_LOOKUP)
            self._put(directory, "modprobe", MOCK_MODPROBE)
            self._put(directory, "lsmod", MOCK_LSMOD)
            if with_sleep:
                self._put(directory, "sleep", MOCK_SLEEP)

    @staticmethod
    def _put(directory, name, text):
        path = directory / name
        path.write_text(text)
        path.chmod(0o755)

    def run_script(self, script, bin_dir, extra_env=None, timeout=90):
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        env["MOCK_LOG"] = str(self.mock_log)
        env["MOCK_STATE"] = str(self.state)
        env["LUMA_BRINGUP_LOG_DIR"] = str(self.log_dir)
        if extra_env:
            env.update(extra_env)
        try:
            return subprocess.run(
                ["sh", str(script)],
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            self.fail(f"{script.name} did not terminate within {timeout}s (unbounded loop?): {exc}")

    def calls(self, tool):
        """Mock-log entries for one tool as (timestamp, argv) pairs."""
        out = []
        if not self.mock_log.exists():
            return out
        for line in self.mock_log.read_text().splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[1] == tool:
                out.append((float(parts[0]), parts[2]))
        return out

    def script_log(self, name):
        path = self.log_dir / name
        return path.read_text() if path.exists() else ""

    def write_card(self, name, text):
        path = Path(self.tmp.name) / name
        path.write_text(text)
        return str(path)

    # --- luma-uim-select.sh + luma-uim-select.service ---------------------

    def test_no_sim_is_quiescent_and_unit_cannot_restart_loop(self):
        result = self.run_script(
            UIM_SH, self.bin_fast, {"MOCK_CARD_FILE": self.write_card("absent.txt", CARD_ABSENT)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.script_log("uim-select.log")
        self.assertIn("QUIESCENT", log)
        self.assertIn("no SIM present", log)
        argv = [c[1] for c in self.calls("qmicli")]
        self.assertEqual(sum("--uim-noop" in a for a in argv), 1)
        self.assertEqual(
            sum("--uim-get-card-status" in a for a in argv), 5,
            "card wait must be bounded at 5 attempts",
        )
        self.assertFalse(any("change-provisioning-session" in a for a in argv))
        self.assertNotRegex(
            UIM_SH.read_text(),
            r"(?m)^\s*exit 2\s*$",
            "old crash-loop exit statement must be gone",
        )
        unit = unit_directives(UIM_UNIT.read_text())
        # exit 0 + Restart=on-failure => systemd never restarts the no-SIM
        # outcome; StartLimit* additionally bounds any genuine-error restarts.
        self.assertEqual(unit["Service"]["Restart"], ["on-failure"])
        self.assertEqual(unit["Service"]["RemainAfterExit"], ["yes"])
        self.assertIn("StartLimitIntervalSec", unit["Unit"])
        self.assertIn("StartLimitBurst", unit["Unit"])

    def test_sim_present_provisions_primary_gw_session_unchanged(self):
        result = self.run_script(
            UIM_SH, self.bin_fast, {"MOCK_CARD_FILE": self.write_card("present.txt", CARD_PRESENT)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = [c[1] for c in self.calls("qmicli")]
        activate = [a for a in argv if "activate=yes" in a]
        self.assertEqual(
            activate,
            [
                "-d qrtr://0 --uim-change-provisioning-session=slot=1,activate=yes,"
                f"session-type=primary-gw-provisioning,aid={AID}"
            ],
        )
        self.assertFalse(
            any("activate=no" in a for a in argv),
            "no deactivation when no session exists yet",
        )
        self.assertEqual(sum("--uim-noop" in a for a in argv), 1)
        self.assertEqual(sum("--uim-get-card-status" in a for a in argv), 2)
        log = self.script_log("uim-select.log")
        self.assertIn(f"selecting AID={AID} on slot=1", log)
        self.assertIn("provisioning done rc=0", log)

    def test_sim_present_deactivates_existing_session_first(self):
        result = self.run_script(
            UIM_SH, self.bin_fast,
            {"MOCK_CARD_FILE": self.write_card("busy.txt", CARD_PRESENT_BUSY)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = [c[1] for c in self.calls("qmicli") if "change-provisioning-session" in c[1]]
        self.assertEqual(len(argv), 2)
        self.assertIn("activate=no,session-type=primary-gw-provisioning", argv[0])
        self.assertIn("slot=1,activate=yes", argv[1])
        self.assertIn(f"aid={AID}", argv[1])

    def test_unparseable_card_status_still_exits_3(self):
        result = self.run_script(
            UIM_SH, self.bin_fast,
            {"MOCK_CARD_FILE": self.write_card("unparseable.txt", CARD_UNPARSEABLE)},
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("FAIL: could not parse slot/AID", self.script_log("uim-select.log"))
        self.assertFalse(
            any("change-provisioning-session" in c[1] for c in self.calls("qmicli"))
        )

    def test_modem_unreachable_is_bounded_and_restart_gated(self):
        result = self.run_script(UIM_SH, self.bin_fast, {"MOCK_NOOP_FAILURES": "999"})
        self.assertEqual(result.returncode, 1, result.stderr)
        argv = [c[1] for c in self.calls("qmicli")]
        self.assertEqual(
            sum("--uim-noop" in a for a in argv), 6,
            "modem wait must be bounded at 6 attempts (was 45 at 1 Hz)",
        )
        self.assertFalse(any("--uim-get-card-status" in a for a in argv))
        self.assertIn("no modem after bounded backoff", self.script_log("uim-select.log"))
        unit = unit_directives(UIM_UNIT.read_text())
        self.assertEqual(unit["Service"]["Restart"], ["on-failure"])
        interval = int(unit["Unit"]["StartLimitIntervalSec"][0].rstrip("s"))
        burst = int(unit["Unit"]["StartLimitBurst"][0])
        self.assertGreaterEqual(interval, 600)
        self.assertLessEqual(burst, 5)

    def test_modem_wait_backoff_is_exponential_not_1hz(self):
        started = time.monotonic()
        result = self.run_script(
            UIM_SH, self.bin_real,
            {
                "MOCK_NOOP_FAILURES": "2",
                "MOCK_CARD_FILE": self.write_card("present.txt", CARD_PRESENT),
            },
            timeout=120,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        noop = [c for c in self.calls("qmicli") if "--uim-noop" in c[1]]
        self.assertEqual(len(noop), 3)
        gaps = [noop[i + 1][0] - noop[i][0] for i in range(len(noop) - 1)]
        self.assertGreaterEqual(gaps[0], 1.5, f"first backoff sleep must be ~2s, gaps={gaps}")
        self.assertGreaterEqual(gaps[1], 3.0, f"second backoff sleep must be ~4s, gaps={gaps}")
        self.assertLess(elapsed, 60)

    def test_card_wait_bounded_when_modem_stops_answering(self):
        # --uim-noop succeeds but --uim-get-card-status returns nothing at
        # all: infrastructure failure, not "no SIM" -> exit 1 (restart-gated
        # by the unit's StartLimit*), and the wait stays bounded.
        result = self.run_script(UIM_SH, self.bin_fast)
        self.assertEqual(result.returncode, 1, result.stderr)
        argv = [c[1] for c in self.calls("qmicli")]
        self.assertEqual(
            sum("--uim-get-card-status" in a for a in argv), 5,
            "card wait must be bounded at 5 attempts",
        )
        self.assertIn("no card status", self.script_log("uim-select.log"))

    # --- luma-gps.sh + qcom-gps.service ------------------------------------

    def test_gps_no_loc_service_exits_69_quiescent_bounded(self):
        result = self.run_script(GPS_SH, self.bin_fast, {"MOCK_LOOKUP_FAILURES": "999"})
        self.assertEqual(result.returncode, 69, result.stderr)
        self.assertEqual(
            len(self.calls("qrtr-lookup")), 7,
            "LOC lookup must be bounded at 7 attempts (was 90 at 0.5 Hz)",
        )
        self.assertIn("LOC service not found", result.stderr)
        unit = unit_directives(GPS_UNIT.read_text())
        # exit 69 is listed in RestartPreventExitStatus, so Restart=always
        # never restarts the absent-LOC outcome; every other status still does.
        self.assertEqual(unit["Service"]["Restart"], ["always"])
        self.assertEqual(unit["Service"]["RestartSec"], ["5"])
        self.assertIn("69", unit["Service"]["RestartPreventExitStatus"][0].split())

    def test_gps_loc_present_keeps_normal_path(self):
        result = self.run_script(
            GPS_SH, self.bin_fast, {"MOCK_LOOKUP_OUTPUT": "16 0 5 1 4242"}
        )
        # On the build host /usr/sbin/gnssmon does not exist, so the final
        # exec fails; on the phone that exec is the normal path. What matters
        # here: the lookup succeeded on the first attempt, the port was
        # extracted, the engine unlock ran, and the exit is NOT the
        # quiescent 69.
        self.assertNotEqual(result.returncode, 69, result.stderr)
        self.assertIn("LOC service on qrtr port 4242", result.stdout)
        self.assertIn("engine unlock sent", result.stdout)
        self.assertEqual(len(self.calls("qrtr-lookup")), 1)

    def test_gps_lookup_backoff_is_exponential_not_fixed_cadence(self):
        started = time.monotonic()
        result = self.run_script(
            GPS_SH, self.bin_real,
            {"MOCK_LOOKUP_FAILURES": "2", "MOCK_LOOKUP_OUTPUT": "16 0 5 1 4242"},
            timeout=120,
        )
        elapsed = time.monotonic() - started
        self.assertNotEqual(result.returncode, 69, result.stderr)
        lookups = self.calls("qrtr-lookup")
        self.assertEqual(len(lookups), 3)
        gaps = [lookups[i + 1][0] - lookups[i][0] for i in range(len(lookups) - 1)]
        self.assertGreaterEqual(gaps[0], 1.5, f"first backoff sleep must be ~2s, gaps={gaps}")
        self.assertGreaterEqual(gaps[1], 3.0, f"second backoff sleep must be ~4s, gaps={gaps}")
        self.assertLess(elapsed, 60)
        self.assertIn("LOC service on qrtr port 4242", result.stdout)

    # --- luma-modem-bringup.sh ----------------------------------------------

    def _fake_remoteproc_sysfs(self, modem_state="offline"):
        sysfs = Path(self.tmp.name) / "remoteproc-sysfs"
        for entry, (name, state) in (
            ("remoteproc0", ("modem", modem_state)),
            ("remoteproc1", ("cdsp", "offline")),
        ):
            directory = sysfs / entry
            directory.mkdir(parents=True)
            (directory / "name").write_text(name + "\n")
            (directory / "state").write_text(state + "\n")
        return sysfs

    def test_bringup_qmi_waits_bounded_two_cycles(self):
        sysfs = self._fake_remoteproc_sysfs()
        started = time.monotonic()
        result = self.run_script(
            BRINGUP_SH, self.bin_fast,
            {"LUMA_REMOTEPROC_SYSFS": str(sysfs), "MOCK_NOOP_FAILURES": "999"},
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 3, result.stderr)
        noop = [c for c in self.calls("qmicli") if "--uim-noop" in c[1]]
        self.assertEqual(
            len(noop), 12, "two bounded waits of 6 attempts each (was 45 + 45 at 1 Hz)"
        )
        self.assertLess(elapsed, 60)
        log = self.script_log("modem-bringup.log")
        self.assertIn("modem-bringup v4", log)
        self.assertIn("cycling the modem once more", log)
        self.assertIn("modem QMI not reachable", log)
        self.assertEqual((sysfs / "remoteproc0" / "state").read_text().strip(), "start")

    def test_bringup_success_path_unchanged(self):
        sysfs = self._fake_remoteproc_sysfs()
        result = self.run_script(
            BRINGUP_SH, self.bin_fast,
            {"LUMA_REMOTEPROC_SYSFS": str(sysfs), "MOCK_NOOP_FAILURES": "2"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        noop = [c for c in self.calls("qmicli") if "--uim-noop" in c[1]]
        self.assertEqual(len(noop), 3)
        log = self.script_log("modem-bringup.log")
        self.assertIn("modem initial state: offline", log)
        self.assertIn("modem QMI reachable after 3 attempt(s)", log)
        self.assertNotIn("cycling the modem once more", log)
        self.assertIn("modem-bringup v4 end", log)

    def test_bringup_without_remoteproc_still_fails(self):
        empty = Path(self.tmp.name) / "empty-sysfs"
        empty.mkdir()
        started = time.monotonic()
        result = self.run_script(
            BRINGUP_SH, self.bin_fast, {"LUMA_REMOTEPROC_SYSFS": str(empty)}
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertLess(elapsed, 60)
        self.assertIn(
            "FAIL: no modem remoteproc after 60s", self.script_log("modem-bringup.log")
        )
        self.assertEqual(self.calls("qmicli"), [])

    # --- cross-cutting --------------------------------------------------------

    def test_spec_check_markers_survive(self):
        """Markers that packaging/rpm/luma-reatoll-platform.spec %check greps for."""
        self.assertIn("change-provisioning-session", UIM_SH.read_text())
        unit = UIM_UNIT.read_text()
        for marker in (
            "Before=ModemManager.service",
            "Requires=luma-modem-bringup.service",
            "Restart=on-failure",
        ):
            self.assertIn(marker, unit)
        self.assertRegex(unit, r"After=.*luma-modem-bringup\.service")
        bringup = BRINGUP_SH.read_text()
        for marker in (
            "modem-bringup v4",
            "registration wait",
            "no modem remoteproc after 60s",
            "offline",
            "modprobe qrtr_smd",
        ):
            self.assertIn(marker, bringup)
        self.assertNotIn("LogFilterPatterns", GPS_UNIT.read_text())

    def test_edited_scripts_parse_cleanly(self):
        for script in (UIM_SH, GPS_SH, BRINGUP_SH):
            for shell in ("sh", "bash"):
                result = subprocess.run(
                    [shell, "-n", str(script)],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(
                    result.returncode, 0, f"{shell} -n {script.name}: {result.stderr}"
                )

    def test_unit_files_carry_the_restart_gates(self):
        uim = unit_directives(UIM_UNIT.read_text())
        self.assertEqual(uim["Service"]["Type"], ["oneshot"])
        self.assertEqual(uim["Service"]["ExecStart"], ["/usr/sbin/luma-uim-select.sh"])
        self.assertEqual(uim["Service"]["Restart"], ["on-failure"])
        self.assertEqual(uim["Service"]["RestartSec"], ["15"])
        self.assertIn("StartLimitIntervalSec", uim["Unit"])
        self.assertIn("StartLimitBurst", uim["Unit"])
        gps = unit_directives(GPS_UNIT.read_text())
        self.assertEqual(gps["Service"]["Type"], ["simple"])
        self.assertEqual(gps["Service"]["ExecStart"], ["/usr/sbin/luma-gps.sh"])
        self.assertEqual(gps["Service"]["Restart"], ["always"])
        self.assertIn("69", gps["Service"]["RestartPreventExitStatus"][0].split())


if __name__ == "__main__":
    unittest.main()
