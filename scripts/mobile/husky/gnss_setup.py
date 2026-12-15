#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the BCM47765 receiver setup (brcm/gnss/onchip-setup.txt) from gpsd.

The setup that luma-husky-gnssd sends after the receiver patch is ours
(scripts/mobile/husky/gnss-setup.template), except for the receiver's ESW
firmware, which Google ships only inside its vendor gpsd binary. The template
holds every firmware byte as {segment:offset:length}, offsets into the segment
as sent (MEIF-escaped), and this fills them in from
the three segments of the gpsd build below. Nothing of gpsd is kept.

Each template row: time, reliable, RPC payload (hex with references), and the
receiver progress (loader bytes, control replies) to wait for before sending.
The receiver settings strings in the template (MEIF 0010/0017: RF front end,
satellite signal tables, reference GPS week) belong to this gpsd build too:
a different gpsd is refused until they have been checked against it.
"""

import hashlib
import re
import sys
from pathlib import Path

GPSD = "bin/hw/gpsd"
GPSD_SHA256 = "155066e854b715b2f506dba2de56221aa93bd3c3b390d11b16eb33104447ce8c"
# (file offset, size): the 4776_A0 table entries at 0x8df9d8/0x8df9f0 (loaded
# at 0x5fdf0 and 0x68000) and the final literal at 0x5fff0.
SEGMENTS = ((0xAB7B7, 528), (0xAB9C7, 58616), (0x93597, 12))
TEMPLATE = Path(__file__).resolve().parents[3] / "scripts/mobile/husky/gnss-setup.template"
REFERENCE = re.compile(r"\{(\d):(\d+):(\d+)\}")


def generate(gpsd, template=None):
    """Return the setup text for the pinned gpsd (bytes)."""
    if hashlib.sha256(gpsd).hexdigest() != GPSD_SHA256:
        raise SystemExit("error: gpsd is not the build the GNSS setup was checked against; "
                         "recheck scripts/mobile/husky/gnss-setup.template for it")
    # As sent: MEIF escapes c0 as c0 c0, and the template's offsets count escaped bytes.
    segments = [gpsd[offset:offset + size].replace(b"\xc0", b"\xc0\xc0") for offset, size in SEGMENTS]
    covered = [set() for _ in segments]

    def fill(match):
        segment, offset, size = (int(g) for g in match.groups())
        data = segments[segment][offset:offset + size]
        if len(data) != size:
            raise SystemExit("error: GNSS setup reference outside its segment")
        covered[segment].update(range(offset, offset + size))
        return data.hex()

    text = (template or TEMPLATE.read_text()).splitlines()
    out = []
    for line in text:
        stamp, reliable, payload, bri, ctl = line.split()
        payload = REFERENCE.sub(fill, payload)
        bytes.fromhex(payload)
        out.append(f"{stamp} {reliable} {payload} {bri} {ctl}\n")
    if [len(c) for c in covered] != [len(s) for s in segments]:
        raise SystemExit("error: the GNSS setup template does not send the whole firmware")
    return "".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: gnss_setup.py GPSD OUT")
    Path(sys.argv[2]).write_text(generate(Path(sys.argv[1]).read_bytes()))
