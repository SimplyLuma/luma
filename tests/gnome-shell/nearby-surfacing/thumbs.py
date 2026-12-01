#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
#
# thumbs.py PHOTOS OUT W H: the offer thumbnails for run.sh THUMBS, at the
# receive card's display size (84 64 desktop, 96 72 phone) so the Shell draws
# them 1:1: a centred cover crop of the reference's photos (Design Center
# social-luma/photos/<name>.webp), Hamming filter.
import sys
from PIL import Image
src, out, w, h = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
for n in ('life-hero-writing', 'life-sync-terrace', 'life-ari-street'):
    im = Image.open(f'{src}/{n}.webp').convert('RGB'); W, H = im.size; s = max(w / W, h / H); cw, ch = w / s, h / s
    box = (max(0, (W - cw) / 2), max(0, (H - ch) / 2), min(W, (W + cw) / 2), min(H, (H + ch) / 2))
    im.resize((w, h), Image.HAMMING, box=box).save(f'{out}/{n}.jpg', quality=98, subsampling=0)
