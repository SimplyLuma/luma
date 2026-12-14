# SPDX-License-Identifier: Apache-2.0
"""This tree killed at each of its writes while it moves an app from the old place. python move_every_step.py [43|97|safe ...]

What is in use and what is kept afterwards is what it is without a stop; nothing is in neither."""
import collections
import sys

from app_state_files import Faults
from app_state_histories import Killed
from review3_rig import TREES, World, package


def first(w, lib):                          # the first device moves, with an evening that wasn't sent
    w.use("Desk", lib("a", "unsent")); w.start("Desk", "new")
    return "Desk"


def sent(w, lib):                           # another one only moved before; this one's evening is in the old place
    w.start("Desk", "new"); w.sync("Desk"); w.use("Lap", lib("a", "lap")); w.sync("Lap"); w.start("Lap", "new")
    return "Lap"


def both(w, lib):                           # both worked, one in each place
    w.start("Desk", "new"); w.use("Desk", lib("a", "desk")); w.sync("Desk")
    w.use("Lap", lib("a", "lap")); w.sync("Lap"); w.start("Lap", "new")
    return "Lap"


def side(w, lib):                           # the moved device sees what an older Luma sent since
    w.start("Desk", "new"); w.sync("Desk"); w.use("Lap", lib("a", "lap")); w.sync("Lap")
    return "Desk"


def loses(w, lib):
    w.start("Desk", "new"); w.use("Desk", lib("a", "desk")); w.sync("Desk"); w.use("Lap", lib("a", "lap")); w.sync("Lap")
    return "Desk"


def run(old, kind, scenario, at):
    lib = (lambda *words: {"lib.db": set(words)}) if kind == "db" else (lambda *words: {"library.json": " ".join(words)})
    w, through = World(Desk=old, Lap=old), False
    try:
        w.use("Desk", lib("a")); w.round()
        who = scenario(w, lib)
        if at is not None:
            with Faults(package(""), "crash", at).on():
                try:
                    w.sync(who); through = True
                except Killed:
                    pass
            w.start(who)
        for _ in range(2):
            w.round(*(d for d in w.version if w.version[d] == "new" and d != "Watch"))
        for d in ("Desk", "Lap"):
            w.start(d, "new")
        w.round(times=4)
        return through, [w.now("Desk"), w.now("Lap"), sorted(map(repr, w.kept("Desk")))]
    finally:
        w.close()


if __name__ == "__main__":
    found, first_seen = collections.Counter(), {}
    for old in sys.argv[1:] or [name for name in TREES if name != "new"]:
        for kind in ("db", "file"):
            for scenario in (first, sent, both, side, loses):
                _through, wanted = run(old, kind, scenario, None)
                for at in range(400):
                    try:
                        through, got = run(old, kind, scenario, at)
                        fault = "" if got == wanted else f"differs: {got} instead of {wanted}"
                    except Exception as error:  # noqa: BLE001
                        through, fault = False, f"error: {type(error).__name__} {error}"
                    name = f"{old} {kind} {scenario.__name__}: {fault.split(':')[0] or 'ok'}"
                    found[name] += 1
                    first_seen.setdefault(name, (at, fault[:500]))
                    if through:
                        break
    for name, count in sorted(found.items()):
        print(count, name, "" if name.endswith("ok") else first_seen[name])
