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

  failed-units.py [--boots all|current|run|BOOT_ID] [--settle SECONDS] [--run FILE]
      On the machine, as root. Waits up to SECONDS for start jobs to end first;
      jobs that are still running then are a failure as well. BOOT_ID: that boot
      and every later one. run: the boots of this run of the gate, see --begin.
  failed-units.py --begin --run FILE --name NAME
      Before anything else in a run. A computer without FILE is fresh: all its
      boots belong to the run. One with FILE was kept from an earlier run: this
      one begins with the first boot after the last one judged there, so no boot
      falls between two runs, and a run cut off before it was judged goes on.
      What failed before is still named, with the run that was red for it (NAME
      of that run, from FILE.judged). A failure no run was red for counts here.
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
from pathlib import Path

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


def running_boot():
    return open('/proc/sys/kernel/random/boot_id').read().strip().replace('-', '')


def journal_boots():
    return [row['boot_id'] for row in json.loads(run('journalctl', '--list-boots', '--no-pager', '-o', 'json'))]


def begin(path, boots, name):
    """Note in PATH where run NAME begins on a computer with BOOTS; the boot that is noted."""
    first = boots[0]
    if path.exists():
        first, _name, *judged = path.read_text().split()
        if judged:
            at = boots.index(judged[0])
            first = (boots[at + 1:] or boots[at:])[0]
    path.write_text(f'{first} {name}\n')
    return first


def book(path):
    return path.with_name(path.name + '.judged')


def judged_before(path):
    """{(boot, unit): (reason, run)} for every failure an earlier run was red for."""
    if not book(path).exists():
        return {}
    return {(boot, unit): (why, entry['run']) for entry in map(json.loads, book(path).read_text().splitlines())
            for boot, units in entry['failed'].items() for unit, why in units.items()}


def split(boots, first):
    """(boots of earlier runs, boots of this one) for a run that begins with FIRST."""
    at = 0 if first == 'all' else boots.index(first.replace('-', ''))
    return boots[:at], boots[at:]


def machine(which, settle):
    """([(boot, its label, {unit: reason})] of this machine, [the same] of the boots of earlier runs)."""
    until = time.monotonic() + settle
    jobs = pending()
    while jobs and time.monotonic() < until:
        time.sleep(5)
        jobs = pending()
    boots = journal_boots()
    running = running_boot()
    if running not in boots:
        raise ValueError('the running boot is not in the journal')
    earlier, boots = split(boots, running if which == 'current' else which)
    before, result = [], []
    for number, boot in enumerate(earlier + boots, 1):
        messages = run('journalctl', '-b', boot, '_PID=1', '--no-pager', '-o', 'cat').splitlines()
        if boot not in earlier and not any(FINE.match(text) for text in messages):
            raise ValueError(f'the journal of boot {number} has no unit that started')
        bad = failures(messages)
        if boot == running:
            for unit, why in states(run('systemctl', 'list-units', '--all', '--plain', '--no-legend')).items():
                bad.setdefault(unit, why)
            for unit in jobs:
                bad.setdefault(unit, f'still starting after {settle} s')
        (before if boot in earlier else result).append((boot, f'{number} of {len(earlier + boots)}', bad))
    return result, before


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--boots', default='all')
    parser.add_argument('--settle', type=int, default=0)
    parser.add_argument('--journal')
    parser.add_argument('--run', type=Path)
    parser.add_argument('--begin', action='store_true')
    parser.add_argument('--name')
    args = parser.parse_args()
    old, unjudged = [], []
    try:
        if args.begin:
            if not re.fullmatch(r'\S+', args.name or ''):
                raise ValueError('a run needs a name')
            print(f'failed-units: run {args.name} begins with boot', begin(args.run, journal_boots(), args.name))
            return 0
        if args.journal:
            with open(args.journal, errors='replace') as source:
                result = [(boot, boot, failures(messages)) for boot, messages in saved(source)]
        elif args.boots == 'run':
            first, name = args.run.read_text().split()[:2]   # no note: can't tell
            result, before = machine(first, args.settle)
            known, own = judged_before(args.run), {boot for boot, _label, _bad in result}
            labels = {boot: label for boot, label, _bad in before}
            nobody = [(boot, label, {unit: why for unit, why in bad.items() if (boot, unit) not in known})
                      for boot, label, bad in before]
            unjudged = [f'{unit} ({why}, boot {label}, before this run, and no run was red for it)'
                        for _boot, label, bad in nobody for unit, why in sorted(bad.items())]
            old = [f'{unit} ({why}, boot {labels.get(boot, boot[:8])}) was red in run {judge}'
                   for (boot, unit), (why, judge) in known.items() if boot not in own]
            with book(args.run).open('a') as out:
                out.write(json.dumps({'run': name, 'failed': {boot: bad for boot, _label, bad in nobody + result if bad}}) + '\n')
            args.run.write_text(f'{first} {name}\n{running_boot()}\n')
        else:
            result, before = machine(args.boots, args.settle)
        if not result:
            raise ValueError('no boot in the journal')
    except (OSError, ValueError, KeyError, IndexError, AttributeError, subprocess.CalledProcessError) as error:
        print(f'failed-units: cannot tell: {error}')
        return 2
    rows = unjudged + [f'{unit} ({why}, boot {label})' for _boot, label, bad in result for unit, why in sorted(bad.items())]
    print('\n'.join(rows + old) if rows else
          '\n'.join([f'no failed system unit in {len(result)} boot(s)' + (f' of run {name}' if args.boots == 'run' and not args.journal else '')] + old))
    return 1 if rows else 0


if __name__ == '__main__':
    sys.exit(main())
