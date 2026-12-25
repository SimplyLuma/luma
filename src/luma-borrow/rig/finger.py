#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""In a VM, as root: a touchscreen of 1280 x 800 and one finger on it: finger.py X Y [X2 Y2].
Or a mouse with a wheel, where the pointer is: finger.py wheel STEPS (negative: towards the person)"""
import fcntl, os, struct, sys, time
f = os.open("/dev/uinput", os.O_WRONLY)
if sys.argv[1] == "wheel":
    for request, values in ((0x40045564, (0, 1, 2)), (0x40045565, (0x110,)), (0x40045566, (0, 1, 8, 11))):
        for v in values: fcntl.ioctl(f, request, v)
    fcntl.ioctl(f, 0x405c5503, struct.pack("<4H80sI", 3, 0x1d6b, 0x7778, 1, b"Rig mouse", 0)); fcntl.ioctl(f, 0x5501); time.sleep(1.5)
    n = int(sys.argv[2]); one = 1 if n > 0 else -1
    for _ in range(abs(n)): os.write(f, b"".join(struct.pack("<qqHHi", 0, 0, *x) for x in ((2, 8, one), (2, 11, 120 * one), (0, 0, 0)))); time.sleep(.03)
    time.sleep(.5); sys.exit()
for request, values in ((0x40045564, (0, 1, 3)), (0x40045565, (330,)), (0x40045567, (0, 1, 0x2f, 0x35, 0x36, 0x39)), (0x4004556e, (1,))):
    for v in values: fcntl.ioctl(f, request, v)
for axis, top in ((0, 1279), (1, 799), (0x2f, 9), (0x35, 1279), (0x36, 799), (0x39, 65535)):
    fcntl.ioctl(f, 0x401c5504, struct.pack("<HxxiiiiiI", axis, 0, 0, top, 0, 0, 10 if axis in (0, 1, 0x35, 0x36) else 0)[:28])
fcntl.ioctl(f, 0x405c5503, struct.pack("<4H80sI", 3, 0x1d6b, 0x7777, 1, b"Rig touchscreen", 0)); fcntl.ioctl(f, 0x5501); time.sleep(1.5)
def say(*e): os.write(f, b"".join(struct.pack("<qqHHi", 0, 0, *x) for x in (*e, (0, 0, 0))))
def at(x, y): return (3, 0x35, x), (3, 0x36, y), (3, 0, x), (3, 1, y)
p = [int(float(v)) for v in sys.argv[1:]]
say((3, 0x2f, 0), (3, 0x39, 5), *at(*p[:2]), (1, 330, 1)); time.sleep(.08)
if len(p) == 4:
    for i in range(1, 21): say(*at(p[0] + (p[2] - p[0]) * i // 20, p[1] + (p[3] - p[1]) * i // 20)); time.sleep(.016)
say((3, 0x39, -1), (1, 330, 0)); time.sleep(.5); fcntl.ioctl(f, 0x5502)
