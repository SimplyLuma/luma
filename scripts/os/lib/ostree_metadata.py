#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""OSTree metadata helpers for the Luma OS pipeline.

  pkglist INVENTORY [MODS]     print rpmostree.rpmdb.pkglist as GVariant text
  rpmdb-check INVENTORY DBPATH [MODS]
                               exit 0 when that list is exactly the rpm
                               database at DBPATH (the tree's /usr/share/rpm)
  root-dirtree REPO COMMIT     print the commit's root dirtree and dirmeta
  same-tree REPO A B           exit 0 when two commits carry the same tree
  copy-args REPO COMMIT KEY... print --add-metadata arguments copying KEYs
  version REPO COMMIT          print the commit's version metadata
  parents REPO COMMIT N        print up to N ancestors (nearest first)
  timestamp REPO COMMIT        print the commit's timestamp (UTC, ISO 8601)
"""

import json
from pathlib import Path
import subprocess
import sys


def ostree(repo, *args):
    return subprocess.check_output(["ostree", f"--repo={repo}", *args], text=True).rstrip("\n")


def gvariant_string(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def mod_packages(manifests):
    """Names of the packages built-in Mods carry, from their manifests' text
    (/usr/share/luma/mods/builtin/*.json in the tree). build-mod-layers.py
    takes those packages out of the tree's rpm database: the manifest is their
    record, and they are not in the tree's package list."""
    names = set()
    for text in manifests:
        names.update(package["name"] for package in json.loads(text)["packages"])
    return names


def mod_packages_dir(directory):
    if not directory:
        return set()
    return mod_packages(path.read_text() for path in sorted(Path(directory).glob("*.json")))


def inventory_rows(inventory, exclude=frozenset()):
    """(name, epoch, version, release, arch) rows of a NAME<TAB>EPOCH... inventory
    (packages-installed.tsv), minus the packages named in EXCLUDE, sorted the
    way rpm-ostree writes rpmostree.rpmdb.pkglist."""
    rows = []
    with open(inventory, encoding="utf-8") as stream:
        for line in stream:
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 5 or fields[0] == "gpg-pubkey" or fields[0] in exclude:
                continue
            name, epoch, version, release, arch = fields[:5]
            rows.append((name, str(int(epoch or 0)), version, release, arch))
    # rpm-ostree reads rpmostree.rpmdb.pkglist only as a(sssss), the epoch a
    # decimal string, sorted by name (rpmostree_variant_pkgs_from_sack). Any
    # other type is ignored: rpm-ostree then looks for the rpmdb in the tree,
    # which a commit fetched metadata-only does not have, and rpmostreed crashes
    # computing the update diff (`rpm-ostree upgrade --check`).
    rows.sort(key=lambda row: (row[0].encode(), row[4].encode(), int(row[1]), row[2], row[3]))
    return rows


def pkglist(inventory, mods_dir=None):
    # The list is the tree's rpm database, nothing else: rpm-ostree diffs it
    # against the rpm database of every deployment it builds on this commit
    # (package layering), and refuses to apply a layered install live when
    # packages seem to disappear ("packages would be removed"). A built-in
    # Mod's packages are not in that database, so they are not listed here.
    rows = inventory_rows(inventory, mod_packages_dir(mods_dir))
    if not rows:
        raise SystemExit("error: empty package inventory")
    items = ", ".join(
        f"({gvariant_string(n)}, {gvariant_string(e)}, {gvariant_string(v)}, {gvariant_string(r)}, {gvariant_string(a)})"
        for n, e, v, r, a in rows
    )
    return f"@a(sssss) [{items}]"


def rpmdb_rows(dbpath):
    output = subprocess.check_output(
        ["rpm", f"--dbpath={Path(dbpath).resolve()}", "-qa",
         "--qf", "%{NAME}\t%{EPOCHNUM}\t%{VERSION}\t%{RELEASE}\t%{ARCH}\n"], text=True)
    rows = [tuple(line.split("\t")) for line in output.splitlines() if line]
    rows = [row for row in rows if row[0] != "gpg-pubkey"]
    rows.sort(key=lambda row: (row[0].encode(), row[4].encode(), int(row[1]), row[2], row[3]))
    return rows


def rpmdb_check(inventory, dbpath, mods_dir=None):
    listed = inventory_rows(inventory, mod_packages_dir(mods_dir))
    actual = rpmdb_rows(dbpath)
    if not actual:
        print(f"error: no packages in the rpm database at {dbpath}", file=sys.stderr)
        return 1
    if listed == actual:
        return 0
    def nevra(row):
        name, epoch, version, release, arch = row
        return f"{name}-{'' if epoch == '0' else epoch + ':'}{version}-{release}.{arch}"
    print("error: the package list differs from the tree's rpm database", file=sys.stderr)
    for row in sorted(set(listed) - set(actual)):
        print(f"  listed, not in the rpm database: {nevra(row)}", file=sys.stderr)
    for row in sorted(set(actual) - set(listed)):
        print(f"  in the rpm database, not listed: {nevra(row)}", file=sys.stderr)
    return 1


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    command = argv[1]
    if command == "pkglist" and len(argv) in (3, 4):
        print(pkglist(argv[2], argv[3] if len(argv) == 4 else None))
    elif command == "rpmdb-check" and len(argv) in (4, 5):
        return rpmdb_check(argv[2], argv[3], argv[4] if len(argv) == 5 else None)
    elif command == "root-dirtree" and len(argv) == 4:
        line = ostree(argv[2], "ls", "--checksum", "--dironly", argv[3], "/")
        print(line.split()[4])
    elif command == "same-tree" and len(argv) == 5:
        a = ostree(argv[2], "ls", "--checksum", "--dironly", argv[3], "/")
        b = ostree(argv[2], "ls", "--checksum", "--dironly", argv[4], "/")
        if a != b:
            print(f"error: trees differ:\n  {a}\n  {b}", file=sys.stderr)
            return 1
    elif command == "copy-args" and len(argv) >= 5:
        present = set(ostree(argv[2], "show", "--list-metadata-keys", argv[3]).splitlines())
        for key in argv[4:]:
            if key in present:
                value = ostree(argv[2], "show", f"--print-metadata-key={key}", argv[3])
                print(f"--add-metadata={key}={value}")
    elif command == "version" and len(argv) == 4:
        keys = set(ostree(argv[2], "show", "--list-metadata-keys", argv[3]).splitlines())
        if "version" in keys:
            value = ostree(argv[2], "show", "--print-metadata-key=version", argv[3])
            print(value.strip("'"))
    elif command == "timestamp" and len(argv) == 4:
        import datetime
        import gi
        gi.require_version("OSTree", "1.0")
        from gi.repository import Gio, OSTree
        repo = OSTree.Repo.new(Gio.File.new_for_path(argv[2]))
        repo.open(None)
        _, variant = repo.load_variant(OSTree.ObjectType.COMMIT, argv[3])
        seconds = OSTree.commit_get_timestamp(variant)
        print(datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    elif command == "parents" and len(argv) == 5:
        commit, remaining = argv[3], int(argv[4])
        while remaining > 0:
            try:
                parent = ostree(argv[2], "rev-parse", f"{commit}^")
            except subprocess.CalledProcessError:
                break
            print(parent)
            commit = parent
            remaining -= 1
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
