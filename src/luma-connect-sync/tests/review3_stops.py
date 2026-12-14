# SPDX-License-Identifier: Apache-2.0
"""The older Luma is killed at its n-th write while it sends, takes or merges, and the next start is this tree (an update at a reboot)."""
import collections, sys
from app_state_files import Faults
from app_state_histories import Killed
from review3_rig import World, package, TREES

found, first = collections.Counter(), {}
for old in sys.argv[1:] or ("97", "43"):
    for kind in ("db", "file"):
        lib = "lib.db" if kind == "db" else "library.json"
        val = lambda *words: set(words) if kind == "db" else " ".join(words)
        for what in ("send", "take", "both"):
            for at in range(0, 400, 1):
                w = World(Desk=old, Lap=old)
                try:
                    w.use("Desk", {lib: val("a"), "saves/a": "a"}); w.round()
                    had = [w.now("Desk")]
                    if what in ("take", "both"):
                        w.use("Desk", {lib: val("a", "d"), "saves/d": "d"}); w.sync("Desk"); had.append(w.now("Desk"))
                    if what in ("send", "both"):
                        w.use("Lap", {lib: val("a", "l"), "saves/l": "l"}); had.append(w.now("Lap"))
                    done = False
                    with Faults(package(TREES[old]), "crash", at).on():
                        try:
                            w.sync("Lap"); done = True
                        except Killed:
                            pass
                    if done:
                        break
                    seen = w.now("Lap")
                    if what == "both" and len(seen) >= 3 and seen not in had:
                        had.append(seen)        # what the old code had merged is what a person has on the screen
                    w.start("Lap", "new"); w.start("Desk", "new")
                    w.round(times=4)
                    end = [w.now("Lap"), w.now("Desk"), *w.kept("Desk")]
                    fault = ""
                    if end[0] != end[1]:
                        fault = f"apart {end}"
                    elif any(e not in had for e in end) and not (what == "both" and kind == "file"):
                        fault = f"mix {[e for e in end if e not in had]}"
                    elif what == "both" and not all(any(f"saves/{x}" in e for e in end) for x in "dl") and b"l" not in b"".join(p.read_bytes() for p in (w.root / "Lap/versions").rglob("*") if p.is_file()):
                        fault = f"lost {end}"
                    elif what in ("send", "take") and end[0] != had[-1]:
                        fault = f"not the newest {end}"
                except Exception as error:
                    fault = f"error {type(error).__name__} {error}"
                finally:
                    w.close()
                name = f"{old} {kind} {what}: {fault.split(' ')[0] or 'ok'}"
                found[name] += 1; first.setdefault(name, (at, fault[:400]))
for name, count in sorted(found.items()):
    print(count, name, first[name] if not name.endswith("ok") else "")
