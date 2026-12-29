# SPDX-License-Identifier: Apache-2.0
"""tojpg.py DIR: every .ppm under DIR but the newest of each folder becomes a .jpg, until it is stopped."""
import os, sys, time
from PIL import Image
while True:
    for m in ("pc", "surface"):
        d = f"{sys.argv[1]}/{m}"
        for f in sorted(x for x in (os.listdir(d) if os.path.isdir(d) else []) if x.endswith(".ppm"))[:-1]:
            Image.open(f"{d}/{f}").save(f"{d}/{f[:-4]}.jpg", quality=94, subsampling=0); os.unlink(f"{d}/{f}")
    time.sleep(.05)
