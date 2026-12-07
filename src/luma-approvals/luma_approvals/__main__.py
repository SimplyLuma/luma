# SPDX-License-Identifier: Apache-2.0
"""luma-approvals [--check-session]

--check-session: exit 0 when this session needs the agent, 1 when it doesn't (the unit's ExecCondition, so in
the GNOME session the unit is skipped, not failed). Without it the agent checks the same and, outside such a
session, exits at once."""
from __future__ import annotations

import sys

from . import guard


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    run, why = guard.should_run()
    if "--check-session" in args:
        print(f"luma-approvals: {'runs' if run else 'not needed'}: {why}", file=sys.stderr)
        return 0 if run else 1
    if not run:
        print(f"luma-approvals: not needed: {why}", file=sys.stderr)
        return 0
    from .app import run as run_app
    return run_app()


if __name__ == "__main__":
    raise SystemExit(main())
