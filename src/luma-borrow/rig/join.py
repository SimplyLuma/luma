# SPDX-License-Identifier: Apache-2.0
"""join.py: the pictures of film.py by their times, gaps between two calls cut, four times as fast, 30 a second, both screens
side by side, as JPEGs in /dev/shm/borrow-film/out."""
import os, sys
from PIL import Image, ImageDraw
D, SPEED, FPS = "/dev/shm/borrow-film", 4.0, 30
def rows(m): return [(float(a), f"{D}/{m}/{os.path.basename(b)[:-4]}.jpg") for a, b in (l.split() for l in open(f"{D}/{m}/times")) if os.path.exists(f"{D}/{m}/{os.path.basename(b)[:-4]}.jpg")]
S, P = rows("surface"), rows("pc"); line, shift, now, t0 = [], 0.0, None, S[0][0]
for t, f in S:
    if now is not None and t - now > .6: shift += t - now - .1
    line.append((t - shift - t0, f, t)); now = t
total = line[-1][0]; n = int(total / SPEED * FPS); i = j = 0; last = None; os.makedirs(f"{D}/out", exist_ok=True)
w, h, r = 940, 588, 14; mask = Image.new("L", (w * 2, h * 2), 0); ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), r * 2, fill=255); mask = mask.resize((w, h), Image.LANCZOS)
for k in range(n):
    q = k / FPS * SPEED
    while i + 1 < len(line) and line[i + 1][0] <= q: i += 1
    real = line[i][2] + q - line[i][0]
    while j + 1 < len(P) and P[j + 1][0] <= real: j += 1
    if (i, j) != last:
        c = Image.new("RGB", (1920, 640), (14, 15, 17))
        for x, f in ((13, line[i][1]), (967, P[j][1])): c.paste(Image.open(f).resize((w, h), Image.LANCZOS), (x, 26), mask)
        last = (i, j)
    c.save(f"{D}/out/{k:05d}.jpg", quality=92, subsampling=0)
print(f"{n / FPS:.1f} s, {len(S) / total * SPEED:.0f} new pictures a second on the left")
