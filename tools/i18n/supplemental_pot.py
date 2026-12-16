#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Write the template of strings Luma's patches add to an upstream component.

    supplemental_pot.py UPSTREAM_TREE PATCHED_TREE OUT.pot [--domain NAME]

Both trees are unpacked sources of the component: UPSTREAM_TREE as released,
PATCHED_TREE with Luma's patches applied and %prep's copied sources in place
(for example rpmbuild -bp). Strings are extracted from the same kinds of files
in both (.js, .c, .ui); the template keeps the ones only the patched tree has
and no upstream catalog (UPSTREAM_TREE/po/*.po) knows.
Upstream catalogs never carry those, so the component's supplemental catalogs
(patches/<component>/po/<lang>.po) translate them and the spec merges them into
po/<lang>.po before the build.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

KINDS = {
    ".js": ["-L", "JavaScript", "--keyword=_", "--keyword=N_", "--keyword=C_:1c,2", "--keyword=NC_:1c,2",
            "--keyword=ngettext:1,2", "--keyword=pgettext:1c,2"],
    ".c": ["-L", "C", "--keyword=_", "--keyword=N_", "--keyword=C_:1c,2", "--keyword=NC_:1c,2",
           "--keyword=Q_:1g", "--keyword=g_dngettext:2,3"],
    ".ui": ["-L", "Glade"],
}
SKIP = {"subprojects", "tests", "build", ".git"}


def extract(tree: Path, out: Path) -> None:
    parts = []
    for suffix, options in KINDS.items():
        files = sorted(str(p.relative_to(tree)) for p in tree.rglob(f"*{suffix}")
                       if not SKIP & set(p.relative_to(tree).parts))
        if not files:
            continue
        listing = out.with_suffix(f"{suffix}.files")
        listing.write_text("\n".join(files) + "\n", encoding="utf-8")
        part = out.with_suffix(f"{suffix}.pot")
        subprocess.run(["xgettext", "--from-code=UTF-8", "--add-comments=Translators", "--force-po",
                        "--sort-by-file", *options, "-D", str(tree), "-f", str(listing), "-o", str(part)],
                       check=True, stderr=subprocess.DEVNULL)
        parts.append(str(part))
    subprocess.run(["msgcat", "--use-first", "--sort-by-file", "-o", str(out), *parts], check=True)


def entries(path: Path) -> list[tuple[str, str]]:
    text = subprocess.run(["msgcat", "--no-wrap", "--force-po", str(path)],
                          capture_output=True, text=True, check=True).stdout
    found = []
    for block in text.split("\n\n"):
        context = msgid = None
        for line in block.splitlines():
            if line.startswith("msgctxt "):
                context = line[8:]
            elif line.startswith("msgid "):
                msgid = line[6:]
        found.append(((context or "") + "\x04" + (msgid or '""'), block.strip("\n")))
    return found


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("upstream", type=Path)
    parser.add_argument("patched", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--domain", default=None, help="Project-Id-Version (default: OUT's stem)")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as work:
        upstream, patched = Path(work, "upstream.pot"), Path(work, "patched.pot")
        extract(args.upstream, upstream)
        extract(args.patched, patched)
        known = {key for key, _ in entries(upstream)}
        # Upstream catalogs also know strings from sources this does not read (.desktop, schemas).
        for catalog in sorted(args.upstream.glob("po/*.po")):
            known |= {key for key, _ in entries(catalog)}
        rows = entries(patched)
    header = rows[0][1].replace("PACKAGE VERSION", args.domain or args.out.stem)
    added = [block for key, block in rows[1:] if key not in known]
    args.out.write_text(header + "\n\n" + "\n\n".join(added) + "\n", encoding="utf-8")
    print(f"{args.out}: {len(added)} strings")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
