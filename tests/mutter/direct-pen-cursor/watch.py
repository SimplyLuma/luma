#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# watch.py KIND FX FY HOLD [busy]: inject a hovering pen (pen.py) and record each
# change of the KMS cursor plane's (plane-1) framebuffer, sampled every ~2 ms from
# debugfs, with the time since the pen came into range. With "busy", client.py is
# frozen first (SIGUSR1). Run as root in a Luma VM (virtio-gpu) with client.py's
# window under the pen; fb=0 means no cursor on the plane. A cursor drawn as a
# stage overlay instead is in the frame: compare a screenshot taken meanwhile.
#   before 0061: direct and indirect pens over "client.py default" show the
#                arrow framebuffer at the pen for the whole hover
#   after 0061:  the direct pen leaves the plane off; the indirect pen shows it
import glob, os, re, subprocess, sys, time
kind, fx, fy, hold = sys.argv[1:5]
busy = len(sys.argv) > 5
state = glob.glob('/sys/kernel/debug/dri/*/state')[0]
def plane():
    s = open(state).read()
    m = re.search(r'plane\[\d+\]: plane-1\n(.*?)color-pipeline', s, re.S)
    b = m.group(1)
    return re.search(r'fb=(\d+)', b).group(1), re.search(r'crtc-pos=(\S+)', b).group(1)
p = subprocess.Popen(['python3', '/root/pen.py', kind, fx, fy, hold], stdout=subprocess.PIPE, text=True)
time.sleep(3.8)
if busy:
    subprocess.run(['pkill', '-USR1', '-f', 'client.py'])
line = p.stdout.readline()           # "in <monotonic>"
t0 = float(line.split()[1])
last = None
print('t=-0.000s plane-1 fb=%s pos=%s (at proximity in)' % plane())
while p.poll() is None:
    cur = plane()
    if last is None or cur[0] != last[0]:
        print('t=%+.3fs plane-1 fb=%s pos=%s' % ((time.monotonic() - t0,) + cur))
        last = cur
    time.sleep(0.002)
