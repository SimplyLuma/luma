# SPDX-License-Identifier: Apache-2.0
"""The gate for app data sync: every profile of histories, changed accounts, and every stop, in one table.

    python tests/app_state_gate.py OUT NUMBER [PART ...] [accept=KIND,KIND] [group=I/N] [final]

PART is a profile of app_state_histories.py, "apart", "account", "stops", "suite" (every test file) or "mutants"; none means all
but the last two. "older@50" and "stops@50": the other device, or the one before its update, has the version in LUMA_OLD_TREES/50.
OUT holds one file per finished piece, so a run that was stopped, or one with a larger NUMBER, goes on from there. OUT/table.txt
is the result, OUT/shrunk has one short history per cause. ``group``: only every N-th piece; only=REGEX: those of that name. ``final``: what has no result counts
as a fault, and the last line is GATE-GREEN or GATE-RED with their number. STOPS_DONE=NAME|NAME: scenarios to leave out.
LUMA_OLD_SYNC as in app_state_histories.py. Exit 0: everything ran and nothing was found."""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PIECE, LONGEST = 20, 3600
MOST = 12         # pieces at once, fewer from each temperature of the warmest NVMe on
CORES = int(os.environ.get("CORES", MOST))        # fewer while others need the machine
FEWER = ((74_000, 2), (70_000, 6))
# Red in the released versions' own code, which these tests load.
KNOWN = ("test_late_device_syncs (test_review3.MoveFrom43", "test_late_device_syncs (test_review3.Move.", "test_database_grows_too_large_and_shrinks (test_review3.LeftOut")
VARIANTS = (["apps"], ["apps", "large"], ["apps", "absent"], [], ["large"], ["absent", "large"])      # of device_data_histories.py


def cause(profile: str, kind: str, text: str) -> str:
    """One word or line per cause, the same for every history that shows it."""
    if kind in ("error", "missing-piece") or kind.startswith("exception"):
        return f"{kind} " + re.sub(r"\d+|\b(Desk|Lap|Tab)\b", "", text.split(": ", 1)[-1].splitlines()[0])[:70].strip()
    return kind


# ---------------------------------------------------------------- one piece, in a process of its own

def histories(profile: str, first: int, last: int) -> list[dict]:
    import app_state_histories as h
    out = []
    for seed in range(first, last):
        if fault := h.trial(h.generate(seed, profile), "new"):
            out.append({"seed": seed, "kind": cause(profile, fault.kind, str(fault)), "text": str(fault)[:600]})
    return out


def apart(first: int, last: int) -> list[dict]:
    import app_state_apart
    return [{"seed": seed, "kind": cause("apart", fault.kind, str(fault)), "text": str(fault)[:1500]}
            for seed in range(first, last) if (fault := app_state_apart.trial(seed))]


def accounts(first: int, last: int) -> list[dict]:
    out = []
    for seed in range(first, last):
        run = subprocess.run([sys.executable, "-W", "ignore", "tests/device_data_histories.py", "two", str(seed), str(seed + 1), *VARIANTS[seed % len(VARIANTS)]],
                             capture_output=True, text=True)
        if run.returncode:
            lines = run.stdout.strip().splitlines() or [run.stderr.strip()[-600:] or f"exit {run.returncode}"]
            text = lines[0].split(" ", 2)[-1]
            out.append({"seed": seed, "kind": re.sub(r"'[^']*'|made-\S+|[\d{}\[\]]+|Lists differ.*|\.\.\..*", "", text)[:70].strip(), "text": "\n".join(lines)[:1500]})
    return out


def stops(name: str, fault: str, then: bool) -> tuple[int, list[dict]]:
    import app_state_every_step as steps
    found = steps.every(name, "", (fault,), (then,))
    runs = found.pop("runs")[0]
    return runs, [{"seed": re.search(r"profile=(\S+)", text)[1] + f" in {name}" + (", then used" if then else ""), "kind": kind.split(",")[0],
                   "text": text[:2500], "times": number} for kind, (number, text) in found.items()]


def suite(file: str) -> tuple[int, list[dict]]:
    env = {**os.environ, "PYTHONPATH": ""}
    try:
        run = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", "discover", "-v", "-s", "tests", "-p", file], capture_output=True, text=True, timeout=1800,
                             env=env, errors="replace")
        said, ended = run.stderr, re.search(r"^Ran (\d+) test", run.stderr, re.M)
    except subprocess.TimeoutExpired:
        said, ended = "", None
    red = dict.fromkeys(line for line in said.splitlines() if re.match(r"(FAIL|ERROR): ", line) and not any(known in line for known in KNOWN))
    faults = [{"seed": file, "kind": line.split(" (")[0], "text": line + "\n" + said.split(line, 1)[1][:1500]} for line in red]
    return int(ended[1]) if ended else 0, faults if ended else [{"seed": file, "kind": "no result", "text": said[-1500:]}]


def mutants(name: str) -> list[dict]:
    import app_state_mutants
    said = app_state_mutants.broken(name, 60)
    return [] if said.startswith("seen") else [{"seed": name, "kind": "not seen", "text": said}]


def piece(args: list[str]) -> None:
    import logging
    logging.disable(logging.CRITICAL)
    import app_state_histories as h
    path, accept, part, *rest = args
    whole, (part, _, older) = part, part.partition("@")
    if older:
        os.environ["LUMA_OLD_SYNC"] = str(Path(os.environ["LUMA_OLD_TREES"], older))
    h.ACCEPT.update(filter(None, accept.split(",")))
    started = time.time()
    if part == "shrink":
        profile, seed, word = rest
        profile, _, older = profile.partition("@")
        if older:
            os.environ["LUMA_OLD_SYNC"] = str(Path(os.environ["LUMA_OLD_TREES"], older))
        history = h.generate(int(seed), profile)
        if fault := h.trial(history, "new"):
            history, fault = h.shrink(history, "new", fault, 240)
            Path(path).with_suffix(".txt").write_text(h.report(history, fault) + "\n")
            Path(path).write_text(json.dumps(history))
        else:
            Path(path).with_suffix(".txt").write_text(f"seed {seed} profile={profile}: {word} did not show again\n")
        return
    if part == "stops":
        number, faults = stops(rest[0], rest[1], rest[2] == "then")
    elif part == "suite":
        number, faults = suite(rest[0])
    elif part == "mutants":
        number, faults = 1, mutants(rest[0])
    else:
        first, last = map(int, rest)
        number, faults = last - first, accounts(first, last) if part == "account" else apart(first, last) if part == "apart" else histories(part, first, last)
    done = Path(path)
    done.with_suffix(".new").write_text(json.dumps({"part": whole, "number": number, "faults": faults, "seconds": round(time.time() - started)}))
    done.with_suffix(".new").replace(done)


# ---------------------------------------------------------------- all of them

def at_once() -> int:
    warmest = 0
    for each in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (each / "name").read_text().strip() == "nvme":
                warmest = max(warmest, int((each / "temp1_input").read_text()))
        except (OSError, ValueError):
            continue
    return min(CORES, next((number for above, number in FEWER if warmest >= above), MOST))


class Gate:
    def __init__(self, out: Path, number: int, parts: list[str], accept: str, group: str = "0/1", final: bool = False, only: str = "") -> None:
        self.out, self.number, self.parts, self.accept, self.final = out, number, parts, accept, final
        self.only, self.group = only, tuple(map(int, group.split("/")))
        self.lock, self.running, self.broken = threading.Condition(), 0, []
        (out / "pieces").mkdir(parents=True, exist_ok=True)
        (out / "shrunk").mkdir(exist_ok=True)

    def wanted(self) -> list[tuple[str, list[str]]]:
        import app_state_every_step as steps
        rows = []
        for at in range(0, self.number, PIECE):             # a little of everything first
            for part in self.parts:
                if part.partition("@")[0] not in ("stops", "suite", "mutants"):
                    to = min(at + PIECE, self.number)
                    rows.append((f"{part}-{at:06}" + (f"-{to}" if to < at + PIECE else ""), [part, str(at), str(to)]))
        for part in (p for p in self.parts if p.startswith("stops")):
            rows += [(f"{part}-{i:02}-{fault}-{then}", [part, name, fault, then])
                     for i, (name, (old, _steps)) in enumerate(steps.SCENARIOS.items()) if (old if "@" in part else name not in os.environ.get("STOPS_DONE", "").split("|"))
                     for fault in ("crash", "full", "power", "dark") for then in ("alone", "then")]
        if "suite" in self.parts:
            rows += [(f"suite-{path.stem}", ["suite", path.name]) for path in sorted(Path(__file__).resolve().parent.glob("test_*.py"))]
        if "mutants" in self.parts:
            from app_state_mutants import MUTANTS
            rows += [(f"mutants-{i:02}", ["mutants", name]) for i, name in enumerate(MUTANTS)]
        return [row for row in rows if re.search(self.only, row[0])][self.group[0]::self.group[1]]

    def one(self, name: str, args: list[str], path: Path) -> None:
        with self.lock:
            while self.running >= at_once():
                self.lock.wait(10)
            self.running += 1
        try:
            run = subprocess.run([sys.executable, "-W", "ignore", __file__, "piece", str(path), self.accept, *args], capture_output=True, text=True,
                                 timeout=LONGEST)
            if run.returncode:
                self.broken.append(f"{name}: {run.stderr.strip().splitlines()[-1:] or run.returncode}")
        except subprocess.TimeoutExpired:
            self.broken.append(f"{name}: not through after {LONGEST} s")
        finally:
            with self.lock:
                self.running -= 1
                self.lock.notify_all()
            self.table(False)

    def all(self, rows) -> None:
        with concurrent.futures.ThreadPoolExecutor(MOST) as pool:
            for done in [pool.submit(self.one, *row) for row in rows]:
                done.result()

    def results(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {part: [] for part in self.parts}
        for name, _args in self.wanted():
            if (path := self.out / "pieces" / f"{name}.json").exists():
                row = json.loads(path.read_text())
                out[row["part"]].append(row)
        return out

    def table(self, finished: bool) -> int:
        lines, bad = [], 0
        for part, rows in self.results().items():
            causes: dict[str, list] = {}
            for fault in (f for row in rows for f in row["faults"]):
                entry = causes.setdefault(fault["kind"], [0, []])
                entry[0] += fault.get("times", 1)
                entry[1].append(str(fault["seed"]))
            faults = sum(n for n, _s in causes.values())
            bad += faults
            lines.append(f"{part} | {sum(r['number'] for r in rows)} | {faults} | " +
                         "; ".join(f"{kind} {n}: {', '.join(seeds[:6])}" for kind, (n, seeds) in sorted(causes.items(), key=lambda x: -x[1][0])))
        with self.lock:
            commit = (self.out / "commit").read_text().strip() if (self.out / "commit").exists() else "?"
            state = "finished" if finished else "running"
            text = "\n".join([f"{commit}" + (f", looking past {self.accept}" if self.accept else "") + f": {state} {time.strftime('%d %b %H:%MZ', time.gmtime())}",
                              "profile | histories | faults | seeds", *lines, *(f"not run: {b}" for b in self.broken),
                              *([f"GATE-RED {bad + len(self.broken)}" if bad or self.broken else "GATE-GREEN"] if finished and self.final else [])]) + "\n"
            (self.out / "table.new").write_text(text)
            (self.out / "table.new").replace(self.out / "table.txt")
        return bad + len(self.broken)

    def run(self) -> int:
        for _again in range(2):             # a piece can also fail because the machine stood still
            self.broken = []
            self.all([(name, args, path) for name, args in self.wanted() if not (path := self.out / "pieces" / f"{name}.json").exists()])
            if not self.broken:
                break
        short = []
        for part, rows in self.results().items():
            seen = set()
            for fault in (f for row in rows for f in row["faults"]):
                word = re.sub(r"\W+", "-", fault["kind"])[:60]
                if fault["kind"] in seen or (path := self.out / "shrunk" / f"{part}-{word}.json").with_suffix(".txt").exists():
                    continue
                seen.add(fault["kind"])
                if part.partition("@")[0] in ("stops", "account", "apart", "suite", "mutants"):
                    path.with_suffix(".txt").write_text(f"{fault['seed']}\n{fault['text']}\n")
                else:
                    short.append((path.stem, ["shrink", part, str(fault["seed"]), fault["kind"]], path))
        self.all(short)
        return self.table(True)


def main() -> int:
    if sys.argv[1] == "piece":
        piece(sys.argv[2:])
        return 0
    from app_state_histories import PROFILES
    out, number, *rest = sys.argv[1:]
    accept = next((r[7:] for r in rest if r.startswith("accept=")), "")
    group = next((r[6:] for r in rest if r.startswith("group=")), "0/1")
    only = next((r[5:] for r in rest if r.startswith("only=")), "")
    parts = [r for r in rest if "=" not in r and r != "final"] or [*PROFILES, "apart", "account", "stops"]
    if "profiles" in parts:
        parts[parts.index("profiles"):parts.index("profiles") + 1] = [*PROFILES, "apart"]
    return bool(Gate(Path(out), int(number), parts, accept, group, "final" in rest, only).run())


if __name__ == "__main__":
    sys.exit(main())
