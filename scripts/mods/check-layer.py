#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
#
# check-layer.py TREE [--build-group GID] [--base LIST] [--manifest MANIFEST]
# check-layer.py --image IMAGE --base LIST [--manifest MANIFEST]
#
# --image: the packed image (EROFS, squashfs, GPT) as the Mods engine and Depot read it, checked with their guard
# (luma_mods.layer_guard.check) against LIST: directory metadata, special modes and file capabilities the
# manifest declares, ACLs, overlay markers, generated caches.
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
# metadata, special modes and caches too; this build-time check also refuses any shadowed base file. The
# extended attribute checks below are the guard's own (xattr_problems), so the build refuses what the engine
# and Depot would refuse.
# - Anything outside /usr and /opt (a Mod never writes /etc).
# - POSIX ACLs: a build host's default ACLs ride along with copied files and directories and, on a directory the
#   base also has, override the base's access while merged.
# - Overlay markers (trusted.overlay.* or user.overlay.*: an opaque directory, an xattr whiteout, a redirect) and
#   device nodes (a 0:0 character device is an overlay whiteout): merged, they hide or redirect base files.
# - File capabilities (security.capability) other than exactly what MANIFEST's "capabilities" declares for that
#   path ({"/usr/bin/kwin_wayland": "cap_sys_nice=ep"}). A package's %caps ride along with the files; the Mod
#   declares each one.
#
# Prints one line per problem; exit 1 when there is any.

import argparse
import fnmatch
import importlib.util
import json
import os
import pathlib
import stat
import sys


def _layer_guard():
    """The Mods engine's layer guard (src/luma-mods/luma_mods/layer_guard.py, standard library only)."""
    path = pathlib.Path(__file__).resolve().parents[2] / 'src/luma-mods/luma_mods/layer_guard.py'
    spec = importlib.util.spec_from_file_location('luma_mods_layer_guard', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


guard = _layer_guard()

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


def xattrs(path):
    """A layer path's extended attributes as (name, value). overlayfs shows a merged directory's ACLs from the
    top layer, and a file copied from a host checkout carries that checkout's (default) ACLs along. trusted.*
    names are listed for root only: the build container runs as root."""
    if not hasattr(os, 'listxattr'):  # not Linux: no extended attributes to read
        return []
    found = []
    try:
        for name in os.listxattr(path, follow_symlinks=False):
            found.append((name, os.getxattr(path, name, follow_symlinks=False)))
    except OSError:
        return []
    return found


def xattr_problems(path, rel, declared_caps):
    entry = guard.Entry('/' + rel, 'f', 0, 0, 0, tuple(sorted(xattrs(path))))
    return [problem[1:] for problem in guard.xattr_problems(entry, declared_caps)]


def problems(tree, build_group=None, base=None, declared_caps=None):
    """declared_caps: {"/usr/bin/x": "cap_net_raw=ep"}, a manifest's "capabilities" (guard.declared_capabilities)."""
    declared_caps = declared_caps or {}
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
            found += xattr_problems(path, rel, declared_caps)
            if stat.S_ISCHR(info.st_mode) or stat.S_ISBLK(info.st_mode):
                found.append(f'{rel}: device node (an overlay whiteout would delete the base\'s file)')
                continue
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


GUARD_KINDS = {'directory': 'd', 'file': 'f', 'symlink': 'l'}


def guard_base(base):
    """A base_listing as the guard's base; /usr/etc is also the base's /etc (layer_guard.ostree_listing)."""
    entries = []
    for rel, (kind, mode, uid, gid) in base.items():
        if kind not in GUARD_KINDS:
            continue
        entries.append(guard.Entry('/' + rel, GUARD_KINDS[kind], mode & 0o7777, uid, gid))
        if rel == 'usr/etc' or rel.startswith('usr/etc/'):
            entries.append(guard.Entry('/' + rel[4:], GUARD_KINDS[kind], mode & 0o7777, uid, gid))
    return guard.ListingBase(entries)


def image_problems(image, base, manifest):
    return guard.check(guard.read_layer(image), guard_base(base), guard.declared_modes(manifest),
                       guard.declared_capabilities(manifest))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tree', nargs='?')
    parser.add_argument('--image')
    parser.add_argument('--build-group', type=int)
    parser.add_argument('--base')
    parser.add_argument('--manifest')
    args = parser.parse_args(argv)
    if bool(args.tree) == bool(args.image) or (args.image and not args.base):
        parser.error('a TREE, or --image with --base')
    manifest = None
    if args.manifest:
        with open(args.manifest) as handle:
            manifest = json.load(handle)
    try:
        caps = guard.declared_capabilities(manifest)
        if args.image:
            base = base_listing(args.base)
            if not base:
                raise guard.LayerError(f'{args.base} lists nothing')
            found = image_problems(args.image, base, manifest)
        else:
            found = problems(args.tree, args.build_group, base_listing(args.base) if args.base else None, caps)
    except (guard.LayerError, ValueError, KeyError) as error:
        print(f'REFUSED: {error}')
        return 1
    for line in found:
        print(f'REFUSED: {line}')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
