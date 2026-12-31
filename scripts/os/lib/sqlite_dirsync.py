#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Refuse a copy of SQLite that never syncs the folder of its journal (patches/sqlite/README.md).

Built with SQLITE_DISABLE_DIRSYNC, a power cut on btrfs can bring a deleted
-wal or -journal back, and SQLite then writes old pages over newer ones. The
switch is a build option, so every program file and library that carries SQLite
is read, not only libsqlite3.

  sqlite_dirsync.py --root DIR               files below DIR (an image, an app, a runtime)
  sqlite_dirsync.py --repo REPO --ref REF    the files of an OSTree commit

Prints one line per copy: "safe" (its option list doesn't have the switch),
"unsafe" (it does), or "unlisted" (built without an option list, so the file
can't tell). Exits 1 when a copy is unsafe, when an unlisted one is not in
UNLISTED, or with --expect N when fewer than N copies were found.
"""
import argparse
import mmap
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

HEADER = b'SQLite format 3\0'
SWITCH = b'\0DISABLE_DIRSYNC'
LISTED = b'\0THREADSAFE='        # every build with an option list has this entry
SMALLEST = 300_000               # SQLite's own code is larger than this
# Copies without an option list whose build was read instead: {file name: where}.
UNLISTED = {
    'chrome': "Viola's engine: Chromium's third_party/sqlite does not set the switch (read at 151.0.7922.72)",
}


def judge(data):
    """None when data carries no SQLite, else safe, unsafe or unlisted."""
    if data[:4] != b'\x7fELF' or data.find(HEADER) < 0 or data.find(b'sqlite_master') < 0:
        return None
    if data.find(SWITCH) >= 0:
        return 'unsafe'
    return 'safe' if data.find(LISTED) >= 0 else 'unlisted'


def files_below(root):
    here = os.lstat(root).st_dev
    for folder, folders, names in os.walk(root):
        # An install root still has the builder's /proc, /sys and /dev bound into it: they are no files of its own.
        folders[:] = sorted(name for name in folders if os.lstat(os.path.join(folder, name)).st_dev == here)
        for name in sorted(names):
            path = os.path.join(folder, name)
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size < SMALLEST:
                continue
            with open(path, 'rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
                yield '/' + os.path.relpath(path, root), judge(data)


def files_in_commit(repo, ref):
    listing = subprocess.run(['ostree', f'--repo={repo}', 'ls', '-R', '-C', ref],
                             check=True, capture_output=True, text=True).stdout
    seen = {}
    for line in listing.splitlines():
        # -00755 0 0 1234567 <checksum> /files/lib/libsqlite3.so.0
        match = re.match(r'-\d+ +\d+ +\d+ +(\d+) +([0-9a-f]{64}) +(/.*)$', line)
        if not match or int(match[1]) < SMALLEST:
            continue
        if match[2] not in seen:
            seen[match[2]] = judge(subprocess.run(['ostree', f'--repo={repo}', 'cat', ref, match[3]],
                                                  check=True, capture_output=True).stdout)
        yield match[3], seen[match[2]]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path)
    parser.add_argument('--repo', type=Path)
    parser.add_argument('--ref')
    parser.add_argument('--expect', type=int, default=0, metavar='N')
    args = parser.parse_args()
    if (args.root is None) == (args.repo is None) or (args.repo is None) != (args.ref is None):
        parser.error('give --root, or --repo and --ref')
    if args.root and not args.root.is_dir():
        parser.error(f'{args.root} is no folder')
    copies = [(path, verdict) for path, verdict in
              (files_below(args.root) if args.root else files_in_commit(args.repo, args.ref)) if verdict]
    refused = 0
    for path, verdict in copies:
        known = UNLISTED.get(os.path.basename(path)) if verdict == 'unlisted' else None
        bad = verdict == 'unsafe' or (verdict == 'unlisted' and not known)
        refused += bad
        print(f'{verdict} {path}' + (f' ({known})' if known else ''), file=sys.stderr if bad else sys.stdout)
    if refused:
        print(f'error: {refused} of {len(copies)} copies of SQLite do not sync the folder of their journal, '
              'or cannot show that they do (patches/sqlite/README.md)', file=sys.stderr)
        return 1
    if len(copies) < args.expect:
        print(f'error: expected {args.expect} copies of SQLite, found {len(copies)}: the check read the wrong '
              'files', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
