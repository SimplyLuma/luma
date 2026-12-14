# SPDX-License-Identifier: Apache-2.0
"""Ends the process, or fills the disk, at every single write of every operation of AppData, and checks what follows.

    PYTHONPATH=.:tests python tests/app_state_every_step.py [SCENARIO ...] [part=N/M] [only=crash@25]

A scenario is a short history; the step marked ``*`` is run again and again, stopped one write later each time, until it gets
through. Each is run with nothing after the stop, and with the person using the app before Sync runs again."""
from __future__ import annotations

import logging
import sys
import time

import app_state_files
from app_state_histories import Fault, World, report

COMMON = [["edit", "Desk", "add", 1, 1], ["edit", "Desk", "set", 1, 2], ["sync", "Desk"], ["sync", "Lap"]]
BOTH = COMMON + [["edit", "Lap", "add", 1, 3], ["edit", "Desk", "add", 1, 4]]
KEPT = BOTH + [["sync", "Lap"], ["sync", "Desk"], ["sync", "Lap"]]
OLDER = [["edit", "Desk", "add", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Desk", "add", 1, 2], ["edit", "Lap", "add", 1, 3]]


class Swept(World):
    """After the end: another 100 days with a change and a sync every few of them, then no piece is left that no state names."""

    def sync(self, d, where, fault="", *rest):
        out = super().sync(d, where, fault, *rest)
        if fault and self.adapter.account():
            self.joined.add(d)                  # stopped or not, it may have been sent
        return out

    def finish(self) -> None:
        super().finish()
        here = [d for d in self.devices if d not in self.old]
        for turn in range(4):
            self.now += 25 * 24 * 3_600_000
            self.step(["edit", here[0], "set", 1, 900 + turn], "the weeks after")
            for d in here:
                self.sync(d, "the weeks after")
                self.check("the weeks after")
        if left := self.adapter.unneeded():
            raise Fault("grows", f"{left} pieces in the account belong to no state, 100 days later")


SCENARIOS = {       # name: (devices with an older Luma, steps)
    "send first": ([], COMMON[:2] + [["*sync", "Desk"]]),
    "send": ([], COMMON + [["edit", "Desk", "play", 1, 3], ["*sync", "Desk"]]),
    "take first": ([], COMMON[:3] + [["*sync", "Lap"]]),
    "take first over its own": ([], COMMON[:3] + [["edit", "Lap", "first", 1, 3], ["*sync", "Lap"]]),
    "take": ([], COMMON + [["edit", "Desk", "play", 1, 3], ["sync", "Desk"], ["*sync", "Lap"]]),
    "keep here, take": ([], BOTH + [["sync", "Desk"], ["*sync", "Lap"]]),
    "keep there, send": ([], BOTH + [["sync", "Lap"], ["*sync", "Desk"]]),
    "combine": ([], [["edit", "Desk", "doc", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Desk", "doc", 2, 2], ["sync", "Desk"],
                     ["edit", "Lap", "doc", 3, 3], ["*sync", "Lap"]]),
    "combine, settings on both": ([], [["edit", "Desk", "set", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Desk", "set", 1, 2],
                                       ["edit", "Desk", "doc", 2, 4], ["sync", "Desk"], ["edit", "Lap", "set", 1, 3], ["*sync", "Lap"]]),
    "take a deletion": ([], [["edit", "Desk", "doc", 1, 1], ["edit", "Desk", "doc", 2, 2], ["sync", "Desk"], ["sync", "Lap"],
                             ["edit", "Desk", "del-doc", 1, 3], ["sync", "Desk"], ["*sync", "Lap"]]),
    "take an emptied app": ([], COMMON + [["edit", "Desk", "clear", 0, 3], ["sync", "Desk"], ["*sync", "Lap"]]),
    "large on both": ([], COMMON + [["edit", "Lap", "big", 1, 3], ["edit", "Desk", "big", 1, 4], ["sync", "Desk"], ["*sync", "Lap"]]),
    "large on one": ([], COMMON + [["edit", "Lap", "big", 1, 3], ["sync", "Lap"], ["edit", "Desk", "add", 1, 4], ["sync", "Desk"], ["*sync", "Lap"]]),
    "use a version": ([], KEPT + [["*pick", "Desk", 0]]),
    "send a chosen version": ([], KEPT + [["pick", "Desk", 0], ["*sync", "Desk"]]),
    "delete a version": ([], KEPT + [["*drop", "Desk", 0]]),
    "sweep after a deletion": ([], KEPT + [["drop", "Lap", 0], ["edit", "Desk", "play", 1, 5], ["*sync", "Desk"]]),
    "sweep past the time": ([], KEPT + [["seen", "Lap"], ["wait", 24 * 91], ["*sync", "Desk"]]),
    "see a notice": ([], KEPT + [["*seen", "Desk", 0]]),
    "intake: first after the update": (["Desk", "Lap"], OLDER[:3] + [["update", "Desk"], ["*sync", "Desk"]]),
    "intake: own changes at the update": (["Desk", "Lap"], OLDER[:4] + [["update", "Desk"], ["*sync", "Desk"]]),
    "intake: an older device's later change": (["Desk", "Lap"], OLDER[:3] + [["update", "Desk"], ["sync", "Desk"], ["edit", "Lap", "add", 1, 3],
                                                                              ["sync", "Lap"], ["*sync", "Desk"]]),
    "intake: both changed": (["Desk", "Lap"], OLDER[:3] + [["update", "Desk"], ["sync", "Desk"], ["edit", "Desk", "add", 1, 2],
                                                            ["edit", "Lap", "add", 1, 3], ["sync", "Lap"], ["*sync", "Desk"]]),
    "empty the old place": (["Desk"], OLDER[:1] + [["sync", "Desk"], ["update", "Desk"], ["sync", "Desk"], ["wait", 24 * 91], ["*sync", "Desk"]]),
}


def history(name: str, fault: str, at: int, then: bool) -> dict:
    old, steps = SCENARIOS[name]
    out = []
    for step in steps:
        if step[0][0] == "*":
            step = [step[0][1:], *step[1:], *([0] if step[0] == "*seen" and len(step) < 3 else []), fault, at]
            out.append(step)
            if then:
                out.append(["edit", step[1], "play" if name != "combine" else "doc", 1, 99])
        else:
            out.append(step)
    return {"seed": name, "profile": f"{fault}@{at}", "app": "", "devices": ["Desk", "Lap"], "old": list(old), "steps": out}


def every(name: str, only: str = "", faults: tuple = ("crash", "full", "power", "dark"), thens: tuple = (False, True)) -> dict[str, tuple[int, str]]:
    """Causes: (how often, the shortest history)."""
    found: dict[str, tuple[int, str]] = {}
    runs = 0
    for fault in faults:
        for then in thens:
            for at in range(1000):
                if only and only != f"{fault}@{at}":
                    if at > int(only.split("@")[1]) or not only.startswith(fault):
                        break
                    continue
                made, told = app_state_files.Files("new"), history(name, fault, at, then)
                fired = []
                guarded = made.guarded

                def call(d, faults, what, guarded=guarded, made=made, fired=fired):
                    try:
                        return guarded(d, faults, what)
                    finally:
                        if faults.kind:
                            fired.append(made.fired)
                made.guarded = call
                wrong = None
                try:
                    Swept(told, made).run()
                except Fault as error:
                    wrong = error
                except Exception as error:      # noqa: BLE001
                    import traceback
                    at_ = traceback.extract_tb(error.__traceback__)[-1]
                    wrong = Fault(f"exception-{type(error).__name__}", f"{error} at {at_.filename.rsplit('/', 1)[-1]}:{at_.lineno}")
                finally:
                    made.close()
                runs += 1
                if wrong:
                    cause = f"{wrong.kind}, {fault}{', then used' if then else ''}"
                    number, text = found.get(cause, (0, ""))
                    found[cause] = number + 1, text or report(told, wrong)
                if not any(fired):
                    break
    found["runs"] = runs, ""
    return found


def main() -> int:
    part = next((a[5:].split("/") for a in sys.argv[1:] if a.startswith("part=")), ("0", "1"))
    only = next((a[5:] for a in sys.argv[1:] if a.startswith("only=")), "")
    names = [a for a in sys.argv[1:] if not a.startswith(("part=", "only="))] or list(SCENARIOS)
    bad = 0
    for name in names[int(part[0])::int(part[1])]:
        started, found = time.time(), every(name, only)
        runs = found.pop("runs")[0]
        print(f"{name}: {runs} stops, {sum(n for n, _t in found.values())} bad, {time.time() - started:.0f} s", flush=True)
        for cause, (number, text) in found.items():
            bad += number
            print(f" * {cause}: {number} times, first:\n{text}", flush=True)
    return bool(bad)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    sys.exit(main())
