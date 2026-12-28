#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Start, idle and memory of a nightly, measured the same way every time; a figure over its budget is a failure.

    lean-gate.py measure --ssh "ssh -i KEY -p PORT root@127.0.0.1" [--starts 5] [--settle 240] [--idle 300] --out RESULT.json
    lean-gate.py check RESULT.json [--base LAST.json] [--budget config/os/lean-budget.json]

The machine is part of the measurement: 4 GB, 2 processors, a drive held to eMMC speed, no GPU, no network, one person
signed in automatically, nothing opened. tools/lean-gate/README.md has the qemu line. Each start is a restart of the
guest; the median counts. `check` prints every figure with its budget, its goal and the last nightly's, and ends 1 when
one is over budget, or worse than the last nightly's by more than its margin.
"""
import argparse
import json
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUDGET = HERE.parents[1] / "config" / "os" / "lean-budget.json"


def guest(ssh, *arguments, timeout):
    ran = subprocess.run([*ssh, "python3", "-", *arguments], stdin=open(HERE / "guest.py"), capture_output=True, text=True, timeout=timeout)
    if ran.returncode:
        raise SystemExit(f"lean-gate: the guest said: {ran.stderr.strip()[-400:]}")
    return json.loads(ran.stdout)


def boot_id(ssh):
    try:
        ran = subprocess.run([*ssh, "cat", "/proc/sys/kernel/random/boot_id"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return ""
    return ran.stdout.strip() if ran.returncode == 0 else ""


def measure(ssh, starts, settle, idle):
    seen = []
    for _ in range(starts):
        before = boot_id(ssh)
        if not before:
            raise SystemExit("lean-gate: the guest does not answer")
        subprocess.run([*ssh, "systemctl", "--no-block", "reboot"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        deadline = time.monotonic() + 300
        while boot_id(ssh) in ("", before):
            if time.monotonic() > deadline:
                raise SystemExit("lean-gate: the guest did not come back within 300 s")
            time.sleep(5)
        time.sleep(settle)
        seen.append(guest(ssh, "start", timeout=60))
    rest = guest(ssh, "idle", str(idle), timeout=idle + 120)
    if any(value is None for one in seen for value in one.values()):
        raise SystemExit(f"lean-gate: a start has no login, desktop or end: {seen}")
    result = {f"{name}_s": round(statistics.median(one[name] for one in seen), 2) for name in seen[0]}
    return {**result, **{name: value for name, value in rest.items() if name != "processes"}, "starts": seen, "processes": rest["processes"]}


def check(result, budgets, base):
    """Rows (name, value, budget, goal, last, verdict)."""
    rows = []
    for name, entry in budgets.items():
        value, last = result.get(name), (base or {}).get(name)
        if value is None:
            verdict = "FAIL: not measured"
        elif value > entry["budget"]:
            verdict = "FAIL: over budget"
        elif last is not None and value > last + entry["margin"]:
            verdict = "FAIL: worse than the last nightly"
        else:
            verdict = "goal met" if value <= entry["goal"] else "ok"
        rows.append((name, value, entry["budget"], entry["goal"], last, verdict))
    return rows


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("measure")
    one.add_argument("--ssh", required=True), one.add_argument("--out", type=Path, required=True)
    one.add_argument("--starts", type=int, default=5), one.add_argument("--settle", type=int, default=240), one.add_argument("--idle", type=int, default=300)
    two = commands.add_parser("check")
    two.add_argument("result", type=Path), two.add_argument("--base", type=Path), two.add_argument("--budget", type=Path, default=BUDGET)
    given = parser.parse_args(arguments)
    if given.command == "measure":
        given.out.write_text(json.dumps(measure(shlex.split(given.ssh), given.starts, given.settle, given.idle), indent=1) + "\n")
        return 0
    result = json.loads(given.result.read_text())
    rows = check(result, json.loads(given.budget.read_text())["figures"], json.loads(given.base.read_text()) if given.base else None)
    print(f"{'':30}{'now':>9}{'budget':>9}{'goal':>9}{'last':>9}")
    for name, *numbers, verdict in rows:
        print(f"{name:30}" + "".join(f"{'-' if n is None else n:>9}" for n in numbers) + f"  {verdict}")
    failed = [row for row in rows if row[-1].startswith("FAIL")]
    if failed:
        print("heaviest:", *(f"{row['pss_kb'] // 1024} MB {row['command'][:60]}" for row in result.get("processes", [])[:12]), sep="\n  ")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
