# SPDX-License-Identifier: Apache-2.0
"""At a cold start, read the app's files all at once instead of one by one.

After the computer started, none of an app's libraries is in memory. The app
then stops a thousand times to wait for the next 128 KB of one of them, while the
drive could deliver all of it in a fraction of the time. So an app notes once
per version which parts of its files a start uses, and at the next cold start a
few threads ask the system for them before Python has loaded the toolkit.

The note is in the app's own cache and names files below /usr and /app only,
which are read-only and the same for a given version of app and runtime. A
wrong or old one costs a little reading. Nothing happens when the files are in
memory already.
"""
from __future__ import annotations

import os
import sys
import threading

NOTE = 'luma/start-files'
INFO = '/.flatpak-info'
ROOTS = ('/usr/', '/app/')
PAGE = os.sysconf('SC_PAGE_SIZE')
NEAR = 16        # pages: a smaller hole is read along
SMALL = 8        # pages: not worth a request of its own
AFTER = 8.0      # seconds: by then the window is there and has loaded what it needs
THREADS = 4


def _version() -> str | None:
    """The commits of the app and its runtime, from the sandbox's own description."""
    try:
        with open(INFO, encoding='utf-8') as stream:
            found = dict(line.rstrip('\n').split('=', 1) for line in stream if '-commit=' in line)
        return f"{found['app-commit']} {found['runtime-commit']}"
    except (OSError, KeyError, ValueError):
        return None


def _note() -> str | None:
    cache = os.environ.get('XDG_CACHE_HOME', '')
    return os.path.join(cache, NOTE) if cache.startswith('/') else None


def start() -> None:
    """Read ahead, or see to it that the next cold start can."""
    note, version = _note(), _version()
    if note is None or version is None:
        return
    try:
        with open(note, encoding='utf-8') as stream:
            known, *files = stream.read().splitlines()
    except (OSError, ValueError):
        known, files = '', []
    if known != version:
        timer = threading.Timer(AFTER, _keep, (note, version))
        timer.daemon = True
        timer.start()
        return
    try:
        if _in_memory(files):
            return
    except (OSError, ValueError):
        return
    waiting = iter(files)
    for _ in range(THREADS):
        threading.Thread(target=_ask, args=(waiting,), daemon=True, name='read-ahead').start()


def _in_memory(files: list[str]) -> bool:
    """Look at a page of the largest ones without reading it."""
    for line in files[:3]:
        path, first, *_rest = line.split('\t')
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.preadv(descriptor, [bytearray(1)], int(first.split()[0]) * PAGE, os.RWF_NOWAIT)
        except BlockingIOError:
            return False
        finally:
            os.close(descriptor)
    return True


def _ask(waiting) -> None:
    for line in waiting:
        path, *ranges = line.split('\t')
        if not path.startswith(ROOTS):
            continue
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            for each in ranges:
                first, count = map(int, each.split())
                os.posix_fadvise(descriptor, first * PAGE, count * PAGE, os.POSIX_FADV_WILLNEED)
        except (OSError, ValueError):
            pass
        finally:
            os.close(descriptor)


def _used() -> dict[str, list[list[int]]]:
    """path -> [first page, pages] of what this process has used of its files so far."""
    pages: dict[str, set[int]] = {}
    with open('/proc/self/maps', encoding='utf-8') as maps, open('/proc/self/pagemap', 'rb', buffering=0) as table:
        for line in maps:
            fields = line.rstrip('\n').split(None, 5)
            if len(fields) < 6 or not fields[5].startswith(ROOTS):
                continue
            begin, end = (int(part, 16) // PAGE for part in fields[0].split('-'))
            offset = int(fields[2], 16) // PAGE
            # A page's entry has its top bits set when the page was read (or since swapped out).
            top = os.pread(table.fileno(), (end - begin) * 8, begin * 8)[7::8]
            pages.setdefault(fields[5], set()).update(offset + n for n, byte in enumerate(top) if byte & 0xC0)
    # Python's own files are read, not mapped.
    for module in list(sys.modules.values()):
        path = getattr(module, '__cached__', None)
        if isinstance(path, str) and path.startswith(ROOTS):
            try:
                pages.setdefault(path, set()).update(range(os.stat(path).st_size // PAGE + 1))
            except OSError:
                pass
    result = {}
    for path, numbers in pages.items():
        ranges: list[list[int]] = []
        for number in sorted(numbers):
            if ranges and number - (ranges[-1][0] + ranges[-1][1]) <= NEAR:
                ranges[-1][1] = number - ranges[-1][0] + 1
            else:
                ranges.append([number, 1])
        result[path] = [each for each in ranges if each[1] >= SMALL or len(ranges) == 1]
    return {path: ranges for path, ranges in result.items() if ranges}


def _keep(note: str, version: str) -> None:
    temporary = f'{note}.{os.getpid()}'
    try:
        used = sorted(_used().items(), key=lambda item: -sum(count for _first, count in item[1]))
        os.makedirs(os.path.dirname(note), exist_ok=True)
        with open(temporary, 'w', encoding='utf-8') as stream:
            stream.write(version + '\n')
            for path, ranges in used:
                stream.write('\t'.join((path, *(f'{first} {count}' for first, count in ranges))) + '\n')
        os.replace(temporary, note)
    except (OSError, ValueError):
        try:
            os.unlink(temporary)
        except OSError:
            pass
