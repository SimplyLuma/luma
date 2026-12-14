#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""System units that did not come up, in every boot of the machine under test.

`systemctl --failed` only knows the running boot and only the state "failed". It
misses a unit whose dependency failed (it stays inactive), one that waits for its
next automatic restart, and everything that failed in an earlier boot, the first
one after an install included.

This reads what systemd itself logged (PID 1) per boot and judges the last word
about each unit: a unit that failed and later started, finished or was stopped is
fine, every other failure counts. For the running boot the unit states count too.

  failed-units.py [--boots all|current|BOOT_ID] [--settle SECONDS]
      On the machine, as root. Waits up to SECONDS for start jobs to end first;
      jobs that are still running then are a failure as well. BOOT_ID: that boot
      and every later one.
  failed-units.py --journal FILE
      A saved journal (journalctl's short formats or cat); no unit states.

One line per unit; exit 0 without any, 1 with some, 2 when it can't tell.
"""
import argparse
import json
import re
import subprocess
import sys
import time

UNIT = r'(?P<unit>\S+\.(?:service|socket|mount|automount|swap|target|path|timer|device))'
FAILED = tuple(re.compile(p) for p in (
    rf"^{UNIT}: Failed with result '(?P<why>[^']+)'\.",
    rf"^{UNIT}: Job \S+ failed with result '(?P<why>[^']+)'\.",
    rf'^Dependency failed for {UNIT} - ',
    rf'^Failed to [a-z ]+ {UNIT} - ',
))
FINE = re.compile(rf'^(?:Started|Finished|Stopped|Reached target|Stopped target|Mounted|Unmounted|Listening on|'
                  rf'Activated swap|Deactivated swap|Set up automount|Closed) {UNIT} - ')
PID1 = re.compile(r'^.*? systemd\[1\]: ')
BOOT = re.compile(r'^-- Boot (\S+) --$')


def failures(messages):
    """{unit: reason} from one boot's PID 1 messages, in order."""
    bad = {}
    for text in messages:
        fine = FINE.match(text)
        if fine:
            bad.pop(fine['unit'], None)
            continue
        for number, pattern in enumerate(FAILED):
            found = pattern.match(text)
            if found:
                why = found['why'] if 'why' in pattern.groupindex else ('dependency' if number == 2 else 'failed')
                # the first reason is the cause; "Failed to start" after it says no more
                if why != 'failed' or found['unit'] not in bad:
                    bad[found['unit']] = why
                break
    return bad


def saved(lines):
    """[(boot, messages)] of a saved journal; without boot lines it is one boot."""
    boots = [('saved', [])]
    for line in lines:
        line = line.rstrip('\n')
        mark = BOOT.match(line)
        if mark:
            boots.append((mark[1], []))
            continue
        prefix = PID1.match(line)
        if prefix:
            line = line[prefix.end():]
        elif re.match(r'^\S+ +\S+ +\S+ +\S+\[\d+\]: |^\[ *\d+\.\d+\] ', line):
            continue  # another process
        boots[-1][1].append(line)
    return [boot for boot in boots if boot[1]]


def states(listing):
    """{unit: reason} from `systemctl list-units --all --plain --no-legend`."""
    bad = {}
    for line in listing.splitlines():
        row = line.split(None, 4)
        if len(row) < 4 or row[0].endswith('.scope'):
            continue
        if row[2] == 'failed':
            bad[row[0]] = 'failed'
        elif row[3].startswith('auto-restart'):
            bad[row[0]] = 'waits for an automatic restart'
    return bad


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True, errors='replace').stdout


def pending():
    return [line.split()[1] for line in run('systemctl', 'list-jobs', '--plain', '--no-legend').splitlines()
            if len(line.split()) >= 4 and line.split()[2] in ('start', 'restart', 'verify-active')]


def machine(which, settle):
    """[(boot label, {unit: reason})] of this machine."""
    until = time.monotonic() + settle
    jobs = pending()
    while jobs and time.monotonic() < until:
        time.sleep(5)
        jobs = pending()
    boots = [row['boot_id'] for row in json.loads(run('journalctl', '--list-boots', '--no-pager', '-o', 'json'))]
    running = open('/proc/sys/kernel/random/boot_id').read().strip().replace('-', '')
    if running not in boots:
        raise ValueError('the running boot is not in the journal')
    if which == 'current':
        boots = [running]
    elif which != 'all':
        boots = boots[boots.index(which.replace('-', '')):]
    result = []
    for number, boot in enumerate(boots, 1):
        bad = failures(run('journalctl', '-b', boot, '_PID=1', '--no-pager', '-o', 'cat').splitlines())
        if boot == running:
            for unit, why in states(run('systemctl', 'list-units', '--all', '--plain', '--no-legend')).items():
                bad.setdefault(unit, why)
            for unit in jobs:
                bad.setdefault(unit, f'still starting after {settle} s')
        result.append((f'{number} of {len(boots)}', bad))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--boots', default='all')
    parser.add_argument('--settle', type=int, default=0)
    parser.add_argument('--journal')
    args = parser.parse_args()
    try:
        if args.journal:
            with open(args.journal, errors='replace') as source:
                result = [(boot, failures(messages)) for boot, messages in saved(source)]
        else:
            result = machine(args.boots, args.settle)
        if not result:
            raise ValueError('no boot in the journal')
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f'failed-units: cannot tell: {error}')
        return 2
    rows = [f'{unit} ({why}, boot {boot})' for boot, bad in result for unit, why in sorted(bad.items())]
    print('\n'.join(rows) if rows else f'no failed system unit in {len(result)} boot(s)')
    return 1 if rows else 0


if __name__ == '__main__':
    sys.exit(main())
