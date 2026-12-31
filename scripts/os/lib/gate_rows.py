#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Count the results in the gate's row files.

  gate_rows.py [--expect NAME]... FILE...

A row is `RESULT NAME pass|fail|notrun [text]`; its third word is the result.
Whatever else stands in the file or in the text ("pass sign-in after a fail2ban
restart", an INFO line about what failed on purpose) is no result. Prints every
failed row and one line with the counts. Exit 0 only when there is a row, none
failed and every expected one is there.
"""
import argparse
import re
import sys

ROW = re.compile(r'^RESULT (?P<name>\S+) (?P<result>\S+)(?: |$)')


def count(lines, expected=()):
    """({result: [row]}, [what is wrong])."""
    rows, names, wrong = {'pass': [], 'fail': [], 'notrun': []}, set(), []
    for line in lines:
        if not line.endswith('\n'):
            wrong.append(f'cut off: {line}')
        line = line.rstrip('\n')
        if not line.startswith('RESULT'):
            if re.search(r'\bRESULT\b', line) or re.match(r'\S+ fail(?: |$)', line):
                wrong.append(f'not a result: {line}')
            continue
        row = ROW.match(line)
        if not row or row['result'] not in rows:
            wrong.append(f'not a result: {line}')
            continue
        rows[row['result']].append(line)
        if row['result'] != 'notrun':
            names.add(row['name'])
    wrong += rows['fail'] + [f'no row: {name}' for name in expected if name not in names]
    if not names:
        wrong.append('no rows')
    return rows, wrong


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--expect', action='append', default=[])
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    lines = []
    for name in args.files:
        with open(name, errors='replace') as source:
            lines += source.readlines()
    rows, wrong = count(lines, args.expect)
    print('\n'.join([*wrong, ', '.join(f'{len(rows[result])} {result}' for result in rows)]))
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
