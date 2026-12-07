#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
#
# check-layer.py TREE [--build-group GID] [--base LIST] [--manifest MANIFEST]
#
# LIST: the base OS commit's /usr (and /opt), as `ostree ls -R COMMIT /usr` prints it ("d00755 0 0 0 /usr/bin",
# "-00644 0 0 817 /usr/lib/os-release", "l00777 0 0 0 /usr/sbin -> bin"). With it, a directory the base has
# must keep the base's mode and owner, and the Mod's own directories may have their own (e.g. a 0710
# root:utempter helper dir); without it every directory must be root-owned and world-readable.
#
# Refuses a Mod system-extension tree that would change the base while merged:
#
# - Shadowed base files. Any layer path that is not a directory, or a directory where the base has a file or a
#   symlink, hides the base's own copy while merged (a newer library build, a settings file). A Mod only adds.
# - Directory metadata. overlayfs gives a merged directory the owner, group and mode of the TOP layer, so one
#   Mod directory that is 0700, setgid or owned by the build host's group changes that directory for the
#   whole system (a 0700 /usr/share/mime once hid the MIME database from every session).
# - Generated caches. A cache the Mod regenerates (MIME database, compiled GSettings schemas, icon, desktop,
#   GIO, pixbuf, GTK and fontconfig caches) shadows the base's copy while merged and goes stale with the next
#   OS update, wherever it sits. A Mod ships the inputs (MIME package XML, schema XML); Luma regenerates.
#
# Overlap: src/luma-mods luma_mods/layer_guard.py (the Mods engine's and Depot's guard) checks directory
# metadata, special modes and caches too; this build-time check also refuses any shadowed base file.
# - Anything outside /usr and /opt (a Mod never writes /etc).
# - POSIX ACLs: a build host's default ACLs ride along with copied files and directories and, on a directory the
#   base also has, override the base's access while merged.
# - File capabilities (security.capability) on a path MANIFEST's "capabilities" does not declare. A package's
#   %caps ride along with the files; the Mod declares each one (luma_mods/layer_guard.py checks the exact text).
#
# Prints one line per problem; exit 1 when there is any.

import argparse
import fnmatch
import json
import os
import stat
import sys

CACHES = (
    'usr/share/glib-2.0/schemas/gschemas.compiled',
    'usr/share/icons/*/icon-theme.cache',
    'usr/share/applications/mimeinfo.cache',
    'usr/lib*/gio/modules/giomodule.cache',
    'usr/lib*/gdk-pixbuf-2.0/*/loaders.cache',
    'usr/lib*/gtk-*/*/immodules.cache',
    'usr/lib/fontconfig/cache/*',
)


KINDS = {'d': 'directory', '-': 'file', 'l': 'symlink'}


def base_listing(path):
    """{relative path: (kind, mode, uid, gid)} from an `ostree ls -R` listing."""
    entries = {}
    with open(path) as handle:
        for line in handle:
            fields = line.rstrip('\n').split(None, 4)
            if len(fields) < 5 or len(fields[0]) != 6:
                continue
            name = fields[4]
            if fields[0][0] == 'l':
                name = name.split(' -> ', 1)[0]
            kind = KINDS.get(fields[0][0], 'special file')
            entries[name.lstrip('/')] = (kind, int(fields[0][1:], 8), int(fields[1]), int(fields[2]))
    return entries


def generated(rel):
    """True for a generated cache: a share/mime database file (anything but packages/*.xml) or a cache in CACHES."""
    parts = rel.split('/')
    for i in range(1, len(parts) - 1):
        if parts[i - 1:i + 1] == ['share', 'mime']:
            under = parts[i + 1:]
            return under[0] != 'packages' or len(under) != 2 or not under[1].endswith('.xml')
    return parts[-1] in ('gschemas.compiled', 'mime.cache') or any(fnmatch.fnmatch(rel, p) for p in CACHES)


def acls(path):
    """POSIX ACLs on a layer path. overlayfs shows a merged directory's ACLs from the top layer too, and a
    file copied with its mode from a host checkout carries that checkout's (default) ACLs along."""
    if not hasattr(os, 'listxattr'):  # not Linux: no POSIX ACLs to read
        return []
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except OSError:
        return []
    return sorted(n for n in names if n in ('system.posix_acl_access', 'system.posix_acl_default'))


def capabilities(path):
    """Whether a layer path carries file capabilities."""
    if not hasattr(os, 'listxattr'):
        return False
    try:
        return 'security.capability' in os.listxattr(path, follow_symlinks=False)
    except OSError:
        return False


def problems(tree, build_group=None, base=None, declared_caps=()):
    found = []
    for top in sorted(os.listdir(tree)):
        if top not in ('usr', 'opt'):
            found.append(f'{top}: outside /usr and /opt')
    for root, dirs, files in os.walk(tree):
        dirs.sort()
        for name in sorted(dirs) + sorted(files):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, tree)
            info = os.lstat(path)
            acl = acls(path)
            if acl:
                found.append(f'{rel}: POSIX ACL ({", ".join(acl)}), from the build host')
            if capabilities(path) and '/' + rel not in declared_caps:
                found.append(f'{rel}: file capabilities the Mod\'s manifest does not declare ("capabilities")')
            if build_group is not None and info.st_gid == build_group:
                found.append(f'{rel}: group {build_group} is the build host\'s')
            if base is not None and rel in base and (base[rel][0] != 'directory' or not stat.S_ISDIR(info.st_mode)):
                what = 'directory' if stat.S_ISDIR(info.st_mode) else 'path'
                found.append(f'{rel}: {what} over the base\'s {base[rel][0]} (a Mod only adds)')
            elif stat.S_ISDIR(info.st_mode) and base is not None and rel in base:
                _, mode, uid, gid = base[rel]
                if stat.S_IMODE(info.st_mode) != mode:
                    found.append(f'{rel}: directory mode {stat.S_IMODE(info.st_mode):04o}, the base has {mode:04o}')
                if (info.st_uid, info.st_gid) != (uid, gid):
                    found.append(f'{rel}: directory owner {info.st_uid}:{info.st_gid}, the base has {uid}:{gid}')
            elif stat.S_ISDIR(info.st_mode):
                if info.st_mode & stat.S_ISGID:
                    found.append(f'{rel}: setgid directory')
                if base is None and info.st_mode & 0o005 != 0o005:
                    found.append(f'{rel}: directory mode {stat.S_IMODE(info.st_mode):04o} is not world-readable')
                if base is None and (info.st_uid != 0 or info.st_gid != 0):
                    found.append(f'{rel}: directory owner {info.st_uid}:{info.st_gid}, not root')
            elif generated(rel):
                found.append(f'{rel}: generated cache (ship its inputs; Luma regenerates)')
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tree')
    parser.add_argument('--build-group', type=int)
    parser.add_argument('--base')
    parser.add_argument('--manifest')
    args = parser.parse_args(argv)
    caps = ()
    if args.manifest:
        with open(args.manifest) as handle:
            caps = set(json.load(handle).get('capabilities') or {})
    found = problems(args.tree, args.build_group, base_listing(args.base) if args.base else None, caps)
    for line in found:
        print(f'REFUSED: {line}')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
