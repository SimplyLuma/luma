#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The gate's unit check, on what systemd logged in real gate machines."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'tests/os/gate/failed-units.py'
spec = importlib.util.spec_from_file_location('failed_units', SCRIPT)
failed_units = importlib.util.module_from_spec(spec)
spec.loader.exec_module(failed_units)

# x86 nightly gate, no-account install: `systemctl --failed` was empty two minutes later.
DEPENDENCY = '''\
Dec 13 15:37:36 luma-gate systemd[1]: Starting luma-mod-data.service - Data for enabled built-in Mods...
Dec 13 15:37:37 luma-gate luma-mod-data[989]: luma-mod-data: android: pull: error: No such branch
Dec 13 15:37:37 luma-gate systemd[1]: luma-mod-data.service: Main process exited, code=exited, status=1/FAILURE
Dec 13 15:37:37 luma-gate systemd[1]: luma-mod-data.service: Failed with result 'exit-code'.
Dec 13 15:37:37 luma-gate systemd[1]: Failed to start luma-mod-data.service - Data for enabled built-in Mods.
Dec 13 15:37:37 luma-gate systemd[1]: Dependency failed for luma-android-initialize.service - Prepare the packaged Luma Android support images.
Dec 13 15:37:37 luma-gate systemd[1]: luma-android-initialize.service: Job luma-android-initialize.service/start failed with result 'dependency'.
Dec 13 15:41:18 luma-gate systemd[2946]: gate-runaway.service: Failed with result 'oom-kill'.
'''
# ARM no-account install: the data arrived, the unit after it failed.
EXIT_CODE = '''\
[   62.129078] luma systemd[1]: Starting luma-mod-data.service - Data for enabled built-in Mods...
[  125.214902] luma systemd[1]: Finished luma-mod-data.service - Data for enabled built-in Mods.
[  125.348035] luma systemd[1]: luma-android-initialize.service: Main process exited, code=exited, status=1/FAILURE
[  125.348183] luma systemd[1]: luma-android-initialize.service: Failed with result 'exit-code'.
[  125.348557] luma systemd[1]: Failed to start luma-android-initialize.service - Prepare the packaged Luma Android support images.
'''
# ARM update machine: a slow first try that came up on the second.
RECOVERED = '''\
tuned.service: Failed with result 'timeout'.
Failed to start tuned.service - Dynamic System Tuning Daemon.
Dependency failed for tuned-ppd.service - PPD-to-TuneD API Translation Daemon.
tuned-ppd.service: Job tuned-ppd.service/start failed with result 'dependency'.
Started tuned.service - Dynamic System Tuning Daemon.
Started tuned-ppd.service - PPD-to-TuneD API Translation Daemon.
'''
# The same machine while it shuts down, and restarted before its health check ended.
SHUTDOWN = '''\
Finished systemd-zram-setup@zram0.service - Create swap on /dev/zram0.
Stopped target graphical.target - Graphical Interface.
greenboot-healthcheck.service: Main process exited, code=killed, status=15/TERM
greenboot-healthcheck.service: Failed with result 'signal'.
Stopped greenboot-healthcheck.service - Greenboot Health Checks Runner.
systemd-zram-setup@zram0.service: Failed with result 'exit-code'.
Stopped systemd-zram-setup@zram0.service - Create swap on /dev/zram0.
'''


class FailedUnits(unittest.TestCase):
    def check(self, text):
        with tempfile.NamedTemporaryFile('w', suffix='.log') as log:
            log.write(text)
            log.flush()
            done = subprocess.run([sys.executable, '-B', str(SCRIPT), '--journal', log.name],
                                  capture_output=True, text=True)
        return done.returncode, done.stdout.splitlines()

    def test_failed_dependency_counts(self):
        self.assertEqual(self.check(DEPENDENCY), (1, [
            'luma-android-initialize.service (dependency, boot saved)',
            'luma-mod-data.service (exit-code, boot saved)']))

    def test_unit_after_a_good_dependency(self):
        self.assertEqual(self.check(EXIT_CODE), (1, ['luma-android-initialize.service (exit-code, boot saved)']))

    def test_last_word_about_a_unit_decides(self):
        self.assertEqual(self.check(RECOVERED)[0], 0)
        self.assertEqual(self.check(SHUTDOWN)[0], 0)
        self.assertEqual(self.check(RECOVERED + "tuned.service: Failed with result 'exit-code'.\n"),
                         (1, ['tuned.service (exit-code, boot saved)']))

    def test_every_boot_counts_and_a_later_one_clears_nothing(self):
        good = '-- Boot b2 --\nFinished luma-android-initialize.service - Prepare images.\n'
        self.assertEqual(self.check('-- Boot b1 --\n' + EXIT_CODE + good),
                         (1, ['luma-android-initialize.service (exit-code, boot b1)']))

    def test_nothing_to_read_is_no_pass(self):
        self.assertEqual(self.check('')[0], 2)

    def kept(self, first, broken, silent=None, after=None):
        """The program on a computer with three boots b1 b2 b3; BROKEN one has the failure, the run began with FIRST."""
        def run(*command):
            if command[:2] == ('journalctl', '--list-boots'):
                return json.dumps([{'boot_id': b} for b in ('b1', 'b2', 'b3')])
            if command[0] != 'journalctl' or command[2] == silent:
                return ''
            return UP + (EXIT if command[2] == broken else '')
        UP = 'Started gdm.service - GNOME Display Manager.\n'
        EXIT = "luma-mod-builtin.service: Failed with result 'exit-code'.\n"
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder, 'run')
            if first:
                note.write_text(first)
            out = io.StringIO()
            with mock.patch.object(failed_units, 'run', run), mock.patch.object(failed_units, 'running_boot', lambda: 'b3'), \
                    mock.patch.object(sys, 'argv', ['x', '--boots', 'run', '--run', str(note)]), contextlib.redirect_stdout(out):
                code = failed_units.main()
            if after is not None:
                self.assertEqual(note.read_text().split(), after)
        return code, out.getvalue().splitlines()

    def test_a_failure_of_this_run_is_red(self):
        self.assertEqual(self.kept('all', 'b1'), (1, ['luma-mod-builtin.service (exit-code, boot 1 of 3)']))
        self.assertEqual(self.kept('b2', 'b2'), (1, ['luma-mod-builtin.service (exit-code, boot 2 of 3)']))
        self.assertEqual(self.kept('b2', 'b3'), (1, ['luma-mod-builtin.service (exit-code, boot 3 of 3)']))

    def test_an_earlier_run_was_judged_there_and_is_still_named(self):
        self.assertEqual(self.kept('b2', 'b1'), (0, [
            'earlier run, judged there: luma-mod-builtin.service (exit-code, boot 1 of 3)',
            'no failed system unit in 2 boot(s), 1 of an earlier run not counted']))

    def test_a_run_nobody_began_is_no_pass(self):
        self.assertEqual(self.kept(None, 'b1')[0], 2)
        self.assertEqual(self.kept('gone', 'b1')[0], 2)

    def test_a_fresh_computer_is_judged_from_its_first_boot(self):
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder, 'run')
            self.assertEqual(failed_units.begin(note, ['b1']), 'b1')
            self.assertEqual(failed_units.begin(note, ['b1', 'b2']), 'b1')          # cut off before it was judged: goes on
            note.write_text('b1\nb2\n')                                             # judged up to b2, kept and used again
            self.assertEqual(failed_units.begin(note, ['b1', 'b2', 'b3', 'b4']), 'b3')     # b3 failed and restarted by itself
            note.write_text('b1\nb2\n')
            self.assertEqual(failed_units.begin(note, ['b1', 'b2']), 'b2')          # not restarted since

    def test_a_judged_run_says_how_far(self):
        self.kept('b2', 'b2', after=['b2', 'b3'])

    def test_a_start_without_a_journal_is_no_pass(self):
        self.assertEqual(self.kept('b2', None, silent='b2', after=['b2'])[0], 2)
        self.assertEqual(self.kept('b2', None, silent='b1')[0], 0)                  # an earlier run's

    def test_states_the_failed_list_leaves_out(self):
        listing = ('luma-probe.service loaded activating auto-restart [systemd-run] /usr/bin/false\n'
                   'user@1002.service loaded failed failed User Manager for UID 1002\n'
                   'gone.service not-found inactive dead gone.service\n'
                   'sshd.service loaded active running OpenSSH server daemon\n')
        self.assertEqual(failed_units.states(listing), {
            'luma-probe.service': 'waits for an automatic restart', 'user@1002.service': 'failed'})

    def test_gate_reads_every_boot_and_serves_the_build_data(self):
        gate = (ROOT / 'scripts/os/gate.sh').read_text()
        self.assertIn('gate_units "$na" no-account all || no_account_result=fail', gate)
        self.assertIn('gate_units "$domain" "$stage" "$boots" || failures=$((failures + 1))', gate)
        # an update machine ran the previous release before: only the candidate's boots count there
        self.assertIn('evaluate "$upd" update "$candidate" "${first_boot_id:-unknown}"', gate)
        self.assertIn('"${LUMA_EXPORT_MOD_DATA:-}"', gate)


if __name__ == '__main__':
    unittest.main()
