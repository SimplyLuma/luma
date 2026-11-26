#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Check a kernel .config against the config fragments merged into it.

usage: check-config-fragments.py CONFIG FRAGMENT...

FRAGMENTs are given in merge order (merge_config.sh -m, later ones win).
Every option's effective value, the last fragment's assignment, must hold in
CONFIG after olddefconfig: a line that does not has an unmet dependency.

For a Luma kernel release (docs/kernel.md, "Release build") the last
fragment is luma/config/release.fragment. Then two earlier fragments may set
an option differently only when release.fragment settles it, so the release
config does not depend on fragment order.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

LINE = re.compile(r"^(?:(CONFIG_\w+)=(.*)|# (CONFIG_\w+) is not set)$")


def assignments(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        m = LINE.match(line.strip())
        if m:
            values[m.group(1) or m.group(3)] = "n" if m.group(3) else m.group(2)
    return values


def problems(config: str, fragments: list[tuple[str, str]]) -> list[str]:
    parsed = [(name, assignments(text)) for name, text in fragments]
    errors = []
    if parsed and Path(parsed[-1][0]).name == "release.fragment":
        settled = parsed[-1][1]
        seen: dict[str, tuple[str, str]] = {}
        for name, values in parsed[:-1]:
            for option, value in values.items():
                first = seen.setdefault(option, (name, value))
                if first[1] != value and option not in settled:
                    errors.append(f"{option}: {first[0]} sets {first[1]}, {name} sets {value}; "
                                  f"settle it in {parsed[-1][0]}")
    effective: dict[str, tuple[str, str]] = {}
    for name, values in parsed:
        for option, value in values.items():
            effective[option] = (name, value)
    built = assignments(config)
    for option, (name, value) in sorted(effective.items()):
        if built.get(option, "n") != value:
            errors.append(f"{name}: {option}={value} did not survive olddefconfig "
                          f"(got {built.get(option, 'n')})")
    return errors


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        sys.stderr.write(__doc__.split("\n\n")[1] + "\n")
        return 2
    errors = problems(Path(argv[0]).read_text(), [(f, Path(f).read_text()) for f in argv[1:]])
    for error in errors:
        print(f"check-config-fragments: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
