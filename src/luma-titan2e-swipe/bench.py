# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
import math
import random
import statistics
import time

import glide
from glide import DEFAULT, KEYS, Decoder, fold

r = random.Random(190419)


def stroke(w, scale=1.0):
    centers = []
    for c in fold(w):
        if not centers or centers[-1] != KEYS[c]:
            centers.append(KEYS[c])
    bx, by = r.gauss(0, 0.085 * scale), r.gauss(0, 0.085 * scale)
    path = [
        (x + bx + r.gauss(0, 0.145 * scale), y + by + r.gauss(0, 0.145 * scale))
        for x, y in centers
    ]
    track = [path[0]]
    for a, b in zip(path, path[1:]):
        steps = max(3, int(math.dist(a, b) * r.uniform(1.3, 3.8)))
        for i in range(1, steps + 1):
            track.append(
                tuple(
                    x + (y - x) * i / steps + r.gauss(0, 0.032 * scale)
                    for x, y in zip(a, b)
                )
            )

    def sm(i):
        return tuple(
            (track[i - 1][z] + 2 * track[i][z] + track[i + 1][z]) / 4 for z in (0, 1)
        )

    if scale:
        track = [track[0]] + [sm(i) for i in range(1, len(track) - 1)] + [track[-1]]
    return [
        (
            round(min(1080, max(0, (x + 0.5) * 108))),
            round(min(600, max(0, (y + 0.5) * 150))),
        )
        for x, y in track
    ]


if __name__ == "__main__":
    # Keep benchmark samples reproducible and independent of any personal words.
    glide.personal_words = lambda lang: []
    for lang in ("en", "tr"):
        dec = Decoder(lang)
        pool = [w for w in dec.words[:12000] if len(w) > 1]
        words = r.sample(pool, 1000)
        for scale in (0, 1, 1.75):
            scores = []
            timings = []
            costs = []
            wrong = []
            for w in words:
                s = stroke(w, scale)
                t = time.perf_counter_ns()
                matches = dec.predict(s, DEFAULT, len(s) * 14 + 60)
                timings.append((time.perf_counter_ns() - t) / 1e6)
                cand = [p for p, v in matches]
                scores.append(cand.index(w) + 1 if w in cand else 9)
                if matches and cand[0] == w:
                    costs.append(matches[0][1])
                elif len(wrong) < 4:
                    wrong.append((w, cand[:2]))
            print(
                lang,
                len(dec.words),
                scale,
                len(words),
                sum(s == 1 for s in scores),
                sum(s <= 3 for s in scores),
                "ms p50/p95",
                round(statistics.median(timings), 3),
                round(sorted(timings)[949], 3),
                "distance P95",
                round(sorted(costs)[int(0.95 * len(costs))], 3),
                wrong,
                flush=True,
            )
