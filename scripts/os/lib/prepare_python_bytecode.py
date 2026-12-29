#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Prepare Python caches that are valid on an installed system.

OSTree gives every file of the system the change time 0. A cache made with its
package names the time its source had then, so Python takes it for stale, and
since it cannot write to /usr it compiles the source again at every start of
every program. Here each cache under /usr is made again for a source of time 0
and its size, which Python compares without reading the source. A source that a
development overlay changes has another time and is compiled as usual.

Run with the image's interpreter, before exporting the image. Never import
applications or execute their initialization.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import py_compile
import struct
import sysconfig

# Programs that import from a folder of their own, which their packages do not compile.
PROGRAMS = ('share/luma-*', 'libexec/luma*')


def _cache(source, optimization):
    return Path(importlib.util.cache_from_source(str(source), optimization=optimization))


def _valid(cache, size):
    """What Python checks at an import, for a source of time 0."""
    head = cache.read_bytes()[:16]
    return head[:4] == importlib.util.MAGIC_NUMBER and struct.unpack('<III', head[4:]) == (0, 0, size & 0xffffffff)


def prepare(roots, everything=(), top='/'):
    """Make the caches under ROOTS that exist again, and under EVERYTHING also the missing ones.

    TOP is the folder that becomes / (a Mod's layer directory)."""
    count = 0
    seen = set()
    for root, create in [(root, True) for root in everything] + [(root, False) for root in roots]:
        for source in sorted(Path(root).rglob('*.py')):
            if source in seen or source.is_symlink() or not source.is_file():
                continue
            seen.add(source)
            new = create and not {'test', 'tests', '__pycache__'}.intersection(source.parts)
            for optimization in ('', '1', '2'):
                cache = _cache(source, optimization)
                had = cache.exists()
                if not had and (optimization or not new):
                    continue
                before = source.stat()
                if before.st_mtime_ns:  # else a later step of the build would write the cache for this time again
                    os.utime(source, ns=(before.st_atime_ns, 0))
                try:
                    py_compile.compile(str(source), cfile=str(cache), dfile=f'/{source.absolute().relative_to(top)}',
                                       doraise=True, optimize=int(optimization or 0),
                                       invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
                except py_compile.PyCompileError:
                    if had:
                        raise
                    continue  # a template, or for another Python: its package has no cache either
                if not _valid(cache, before.st_size):
                    raise SystemExit(f'{cache}: not valid after the export')
                count += 1
    return count


def python_folders(prefix='/usr'):
    """The interpreter's own folders. Fedora's defaults for site-packages name /usr/local."""
    where = {'base': prefix, 'platbase': prefix, 'installed_base': prefix, 'installed_platbase': prefix}
    return list(dict.fromkeys(sysconfig.get_path(kind, scheme='posix_prefix', vars=where)
                              for kind in ('stdlib', 'platstdlib', 'purelib', 'platlib')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', nargs='*', help='compile everything here, instead of the system')
    args = parser.parse_args()
    if args.roots:
        count = prepare((), args.roots)
    else:
        folders = python_folders()
        # The packages' modules must be among them: a wrong folder would go unnoticed until every start is slow.
        site = Path(importlib.util.find_spec('luma_appkit').origin).parents[1]
        if str(site) not in folders:
            raise SystemExit(f'{site} is not one of {folders}')
        programs = [folder for pattern in PROGRAMS for folder in Path('/usr').glob(pattern) if folder.is_dir()]
        count = prepare(['/usr'], [*folders, *programs])
    print(f'Prepared {count} Python caches')
