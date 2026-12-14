# SPDX-License-Identifier: Apache-2.0
"""Random histories in which 0.2.1-43, 9723d6d8 and this tree sync one account. python review3_histories.py FROM TO [db|file] [raw] [blind]

Each use adds one new word to the library (a database, or a plain file) and a save named by it, so a whole state's saves are
exactly its library's words, and a state that goes on from another has all its words. Judged:
  mix      a folder after this tree synced it, or a kept version, that no device ever had on a screen (what old code merged counts as had)
  lost     a word that is, at the end, in no folder, no version and no file copy of an older Luma, the lost device's own apart
  apart    devices that don't agree in the end; stuck: one that isn't synced; error: this tree raised
raw: without the mend for finding 1 (an updated device looks at the old place before another one updates).
blind: versions aren't kept; the judge has to see it."""
import collections, random, sys
from unittest import mock
from review3_rig import APP, DAY, TREES, World, package


OLDER = ("43", "97", "safe", "safe") if "safe" in TREES else ("43", "97", "97")


def trial(seed, kind, raw, blind):
    rng = random.Random(f"{seed}{kind}")
    names = ["Desk", "Lap", "Tab"][:rng.choice((2, 2, 3))]
    w, log = World(**{d: rng.choice(OLDER) for d in names}), []
    lib, had, words, n = "lib.db" if kind == "db" else "library.json", set(), {}, 0
    key = lambda tree: repr(sorted(tree.items()))
    patches = [mock.patch.object(package("").appdata.AppData, "_keep_state", lambda *_a, **_k: None)] if blind else []
    real, combined = package("").appdata.decide, []

    def decide(*a, **k):
        choice = real(*a, **k)
        if choice.act.name == "COMBINE":
            combined.append(1)
        return choice
    patches.append(mock.patch.object(package("").appdata, "decide", decide))
    if "samefix" in sys.argv:         # finding 3 mended: what kind of file it is isn't compared
        patches.append(mock.patch("luma_connect_sync.appstate._same", lambda a, b: a is b if a is None or b is None else (a.digest, a.mode) == (b.digest, b.mode)))
    [p.start() for p in patches]
    try:
        def rows(tree):
            value = tree.get(lib) or (() if kind == "db" else "")
            return set(value) if kind == "db" else set(value.split())

        def use(d):
            nonlocal n
            n += 1; word = f"w{n:03}"; have = rows(w.now(d)) | {word}
            drop = rng.choice(sorted(have)) if len(have) > 3 and rng.random() < .15 else None       # a game and its save deleted
            if drop and drop != word:
                have.discard(drop); dropped.add(drop)
            w.use(d, {lib: have if kind == "db" else " ".join(sorted(have)), f"saves/{word}": word, **({f"saves/{drop}": None} if drop and drop != word else {})},
                  seconds=rng.choice((600, 7200, 3 * DAY)))
            words[word] = d; had.add(key(w.now(d))); log.append(f"{d} uses +{word}" + (f" -{drop}" if drop else ""))

        def sync(d):
            try:
                state = w.sync(d)
            except Exception as error:
                if w.version[d] != "new":
                    log.append(f"{d}({w.version[d]}) {type(error).__name__}"); return ""
                return f"error {type(error).__name__}: {d} {error}"
            now = w.now(d)
            if combined:                    # plain files only: what the rule may combine (no database, different files)
                had.add(key(now)); combined.clear()
            log.append(f"{d}({w.version[d]}) {state} {' '.join(sorted(rows(now)))}")
            if w.version[d] != "new":
                had.add(key(now))
            elif now and key(now) not in had:
                return f"mix: {d} {now}"
            return ""
        dropped, lost = set(), rng.choice(names[1:]) if len(names) == 3 and rng.random() < .3 else None
        use("Desk")
        for d in names * 2:
            sync(d)
        for step in range(rng.randrange(10, 24)):
            alive = [d for d in names if d != lost or step < 8]
            d, what = rng.choice(alive), rng.random()
            if what < .38:
                use(d)
            elif what < .82:
                if fault := sync(d):
                    return fault, log
            elif what < .95 and w.version[d] != "new" or what < .83:
                if not raw:
                    for other in [o for o in alive if w.version[o] == "new" and o != d]:
                        if fault := sync(other):
                            return fault, log
                to = "new" if w.version[d] != "new" else OLDER[-1]
                w.start(d, to); log.append(f"{d} -> {to}")
            else:
                w.t += (days := rng.choice((1, 10, 40))) * DAY; log.append(f"{days} days")
        left = [d for d in names if d != lost]
        for d in left:
            if w.version[d] != "new":
                if not raw:
                    [sync(o) for o in left if w.version[o] == "new"]
                w.start(d, "new"); log.append(f"{d} -> new")
        for d in left * 4:
            if fault := sync(d):
                return fault, log
        kept = w.kept(left[0])
        if len({key(w.now(d)) for d in left}) > 1:
            return f"apart: {[w.now(d) for d in left]}", log
        if any(w.dev[d].data.info(APP).get("state") != "synced" for d in left):
            return f"stuck: {[w.dev[d].data.info(APP).get('reason') for d in left]}", log
        if bad := [v for v in kept if key(v) not in had]:
            return f"mix: kept {bad[0]}", log
        text = " ".join(map(key, [w.now(left[0]), *kept]))
        copies = b"".join(p.read_bytes() for d in left for p in (w.root / d / "versions").rglob("*") if p.is_file())
        gone = [x for x, d in words.items() if x not in text and x.encode() not in copies and x not in dropped and d != lost]
        return (f"lost: {gone}" if gone else ""), log
    finally:
        [p.stop() for p in patches]
        w.close()


if __name__ == "__main__":
    kind = "file" if "file" in sys.argv else "db"
    found, first = collections.Counter(), {}
    for seed in range(int(sys.argv[1]), int(sys.argv[2])):
        fault, log = trial(seed, kind, "raw" in sys.argv, "blind" in sys.argv)
        name = fault.split(":")[0]; found[name or "ok"] += 1
        if name and (name not in first or len(log) < len(first[name][2])):
            first[name] = (seed, fault, log)
    print(sys.argv[1:], dict(found))
    for seed, fault, log in first.values():
        print("  seed", seed, fault[:300], "\n     ", " | ".join(log)[:1300])
