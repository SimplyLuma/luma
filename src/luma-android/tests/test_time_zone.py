# SPDX-License-Identifier: Apache-2.0
import struct
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from luma_android import time_zone
from luma_android.time_zone import TimeZoneError, TimeZoneFollower


def tzdata(*names):
    index = b''.join(name.encode().ljust(40, b'\0') + bytes(12) for name in names)
    return b'tzdata2022a\0' + struct.pack('>III', 24, 24 + len(index), 24 + len(index)) + index


class HostZone(TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.zoneinfo = self.root / 'usr/share/zoneinfo'
        for name in ('America/Chicago', 'US/Central', 'Europe/Kyiv', 'Etc/GMT+5', 'UTC'):
            path = self.zoneinfo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'TZif2')
        (self.zoneinfo / 'tzdata.zi').write_text(
            '# version 2026a\nZ America/Chicago -5:50:36 - LMT 1883\n'
            'L America/Chicago US/Central\nL Europe/Kyiv Europe/Kiev\nL Europe/Kiev Old/Kiev\n')
        self.localtime = self.root / 'localtime'

    def zone(self, target):
        self.localtime.unlink(missing_ok=True)
        self.localtime.symlink_to(target)
        return time_zone.host_zone(self.localtime, self.zoneinfo)

    def test_the_name_is_where_localtime_points(self):
        self.assertEqual(self.zone('../usr/share/zoneinfo/America/Chicago'), 'America/Chicago')
        self.assertEqual(self.zone('/usr/share/zoneinfo/Etc/GMT+5'), 'Etc/GMT+5')

    def test_no_localtime_is_utc_as_in_systemd(self):
        self.assertEqual(time_zone.host_zone(self.root / 'none', self.zoneinfo), 'UTC')

    def test_anything_but_a_database_zone_is_refused(self):
        (self.root / 'secret').write_bytes(b'TZif2')
        for name in ('Mars/Base', 'tzdata.zi', 'America', '../../../secret', 'UTC;reboot',
                     '$(reboot)', '-UTC', 'America//Chicago', 'UTC\n', '', 'A' * 40):
            with self.subTest(name), self.assertRaises(TimeZoneError):
                self.zone('/usr/share/zoneinfo/' + name)
        with self.assertRaises(TimeZoneError):
            self.zone('/etc/adjtime')
        self.localtime.unlink()
        self.localtime.write_bytes(b'TZif2')
        with self.assertRaises(TimeZoneError):
            time_zone.host_zone(self.localtime, self.zoneinfo)

    def test_link_names_work_in_both_directions(self):
        def same(name):
            return time_zone.equivalent_zones(name, self.zoneinfo)
        self.assertEqual(same('US/Central'), ['US/Central', 'America/Chicago'])
        self.assertEqual(same('Europe/Kyiv'), ['Europe/Kyiv', 'Europe/Kiev', 'Old/Kiev'])
        self.assertEqual(same('UTC'), ['UTC'])
        self.assertEqual(time_zone.equivalent_zones('UTC', self.root), ['UTC'])

    def test_android_index(self):
        self.assertEqual(time_zone.android_zones(tzdata('UTC', 'Europe/Kiev')), {'UTC', 'Europe/Kiev'})
        for data in (b'', b'garbage' * 9, tzdata('UTC')[:40], b'tzdata2022a\0' + bytes(12)):
            with self.subTest(data), self.assertRaises(TimeZoneError):
                time_zone.android_zones(data)


class Android:
    """A container with Android's property, settings and alarm commands."""

    def __init__(self, zone='GMT', zones=('America/Chicago', 'Europe/Kiev', 'UTC')):
        self.state, self.zone, self.zones = 'RUNNING', zone, zones
        self.boot_polls = 0
        self.fail = 0
        self.commands = []

    def run(self, *command):
        self.commands.append(command)
        if command[-1] == 'sys.boot_completed':
            self.boot_polls -= 1
            return b'1\n' if self.boot_polls < 0 else b'\n'
        if command[-1] == 'persist.sys.timezone':
            return self.zone.encode() + b'\n'
        if command[0] == '/system/bin/sh':
            return tzdata(*self.zones)
        if command[:3] == ('/system/bin/cmd', 'alarm', 'set-timezone'):
            if self.fail:
                self.fail -= 1
                raise subprocess.TimeoutExpired(command, 20)
            self.zone = command[3]
        return b''

    def sets(self):
        return [c[3] for c in self.commands if c[1:3] == ('alarm', 'set-timezone')]


class Following(TestCase):
    def follower(self, android, zone='America/Chicago', links=()):
        self.host = zone
        self.sleeps = []
        return TimeZoneFollower(
            state=lambda: android.state, run=android.run, zone=lambda: self.host,
            equivalents=lambda name: [name, *links], sleep=self.sleeps.append,
            clock=lambda: sum(self.sleeps))

    def settle(self, follower):
        while (worker := follower.worker) is not None:
            worker.join(5)

    def test_start_waits_for_boot_and_then_sets_the_zone(self):
        android = Android()
        android.boot_polls = 3
        follower = self.follower(android)
        follower.android_started()
        self.settle(follower)
        self.assertEqual(android.zone, 'America/Chicago')
        self.assertEqual(self.sleeps, [1, 1, 1])
        self.assertIn(('/system/bin/cmd', 'settings', 'put', 'global', 'auto_time_zone', '0'),
                      android.commands)

    def test_a_right_zone_is_not_set_again(self):
        android = Android('America/Chicago')
        follower = self.follower(android)
        follower.android_started()
        self.settle(follower)
        self.assertEqual(android.sets(), [])
        # A thaw with nothing new asks Android nothing at all.
        asked = len(android.commands)
        follower.notify()
        self.settle(follower)
        self.assertEqual(len(android.commands), asked)

    def test_a_host_change_is_followed_and_a_new_start_checks_again(self):
        android = Android()
        follower = self.follower(android)
        follower.android_started()
        self.settle(follower)
        self.host = 'UTC'
        follower.notify()
        self.settle(follower)
        android.zone = 'GMT'
        follower.android_started()
        self.settle(follower)
        self.assertEqual(android.sets(), ['America/Chicago', 'UTC', 'UTC'])

    def test_stopped_or_frozen_android_is_left_alone_until_it_runs(self):
        android = Android()
        follower = self.follower(android)
        for state in ('STOPPED', 'FROZEN'):
            android.state = state
            follower.notify()
            self.settle(follower)
        self.assertEqual((android.commands, self.sleeps), ([], []))
        android.state = 'RUNNING'
        follower.notify()
        self.settle(follower)
        self.assertEqual(android.zone, 'America/Chicago')

    def test_names_android_does_not_know(self):
        android = Android()
        with mock.patch.object(time_zone, 'log') as log:
            follower = self.follower(android, 'Europe/Kyiv', ['Europe/Kiev'])
            follower.android_started()
            self.settle(follower)
            self.assertEqual(android.zone, 'Europe/Kiev')
            self.host, follower.equivalents = 'Mars/Base', lambda name: [name]
            follower.notify()
            self.settle(follower)
        self.assertEqual(android.sets(), ['Europe/Kiev'])
        self.assertIn('does not know Mars/Base', log.call_args.args[0])

    def test_unusable_host_zone_changes_nothing(self):
        android = Android()
        follower = self.follower(android)
        follower.zone = mock.Mock(side_effect=TimeZoneError('no zone'))
        with mock.patch.object(time_zone, 'log') as log:
            follower.android_started()
            self.settle(follower)
        self.assertEqual(android.commands, [])
        log.assert_called_once()

    def test_failures_are_retried_then_left_for_the_next_event(self):
        android = Android()
        android.fail = 1
        follower = self.follower(android)
        follower.android_started()
        self.settle(follower)
        self.assertEqual((android.zone, self.sleeps), ('America/Chicago', [2]))
        self.host, android.fail = 'UTC', 3
        with mock.patch.object(time_zone, 'log') as log:
            follower.notify()
            self.settle(follower)
            self.assertIn('not applied', log.call_args.args[0])
            self.assertEqual(android.zone, 'America/Chicago')
            follower.notify()
            self.settle(follower)
        self.assertEqual(android.zone, 'UTC')

    def test_a_container_that_does_not_answer_once_is_asked_again(self):
        android = Android()
        follower = self.follower(android)
        follower.state = mock.Mock(side_effect=[subprocess.TimeoutExpired('lxc-info', 20), 'RUNNING'])
        follower.android_started()
        self.settle(follower)
        self.assertEqual((android.zone, self.sleeps), ('America/Chicago', [2]))

    def test_android_restarting_meanwhile_is_settled_again(self):
        android = Android()
        follower = self.follower(android)
        run = android.run

        def restart_after_set(*command):
            result = run(*command)
            if 'set-timezone' in command and follower.boot == 1:
                follower.boot, android.zone = 2, 'GMT'
            return result
        follower.run = restart_after_set
        follower.android_started()
        self.settle(follower)
        self.assertEqual(android.sets(), ['America/Chicago'] * 2)
        self.assertEqual(android.zone, 'America/Chicago')

    def test_boot_wait_is_bounded(self):
        android = Android()
        android.boot_polls = 10 ** 6
        follower = self.follower(android)
        with mock.patch.object(time_zone, 'log'):
            follower.android_started()
            self.settle(follower)
        self.assertEqual(sum(self.sleeps), time_zone.BOOT_SECONDS)
        self.assertLess(len(self.sleeps), 240)
        self.assertEqual(android.sets(), [])

    def test_events_share_one_worker(self):
        android, entered, release = Android(), threading.Event(), threading.Event()
        follower = self.follower(android)

        def state():
            entered.set()
            release.wait(5)
            return android.state
        follower.state = state
        follower.notify()
        entered.wait(5)
        worker = follower.worker
        for _ in range(20):
            follower.notify()
        self.assertIs(follower.worker, worker)
        release.set()
        self.settle(follower)
        self.assertEqual(android.sets(), ['America/Chicago'])


class Provider(TestCase):
    def test_provider_start_and_thaw_are_followed_once(self):
        calls = []
        provider = SimpleNamespace(
            do_start=lambda args, session: calls.append(('start', session)),
            restart=lambda args: calls.append('restart'),
            unfreeze=lambda args: calls.append('thaw'))
        follower = SimpleNamespace(android_started=lambda: calls.append('started'),
                                   notify=lambda: calls.append('notify'))
        time_zone.install(provider, follower)
        time_zone.install(provider, follower)
        provider.do_start(None, 'session')
        provider.unfreeze(None)
        provider.restart(None)
        self.assertEqual(calls, [('start', 'session'), 'started', 'thaw', 'notify',
                                 'restart', 'started'])

    def test_a_failed_start_is_not_followed(self):
        follower = mock.Mock()
        provider = SimpleNamespace(do_start=mock.Mock(side_effect=OSError), restart=mock.Mock(),
                                   unfreeze=mock.Mock())
        time_zone.install(provider, follower)
        with self.assertRaises(OSError):
            provider.do_start()
        follower.android_started.assert_not_called()

    def test_android_commands_are_argument_lists(self):
        with mock.patch.object(time_zone.subprocess, 'run') as run:
            time_zone.in_android('/system/bin/cmd', 'alarm', 'set-timezone', 'UTC')
        command = run.call_args.args[0]
        self.assertEqual(command[-5:], ['--', '/system/bin/cmd', 'alarm', 'set-timezone', 'UTC'])
        self.assertNotIn('shell', run.call_args.kwargs)
