#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# pen.py direct|indirect X Y HOLD: a uinput pen (INPUT_PROP_DIRECT or not) comes into
# range at (X, Y) (0..1 of the tablet), hovers there for HOLD seconds, then leaves.
# Run as root in a Luma VM or on a test device; see watch.py.
import fcntl, os, struct, sys, time
kind, fx, fy, hold = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS = 0x140, 0x141, 0x14a, 0x14b
ABS_X, ABS_Y, ABS_PRESSURE = 0, 1, 0x18
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_ABSBIT, UI_SET_PROPBIT = 0x40045564, 0x40045565, 0x40045567, 0x4004556e
UI_DEV_SETUP, UI_ABS_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405c5503, 0x401c5504, 0x5501, 0x5502
MAXX, MAXY = 25600, 14400
fd = os.open('/dev/uinput', os.O_WRONLY | os.O_NONBLOCK)
for ev in (EV_SYN, EV_KEY, EV_ABS):
    fcntl.ioctl(fd, UI_SET_EVBIT, ev)
for k in (BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS):
    fcntl.ioctl(fd, UI_SET_KEYBIT, k)
for a, mx, res in ((ABS_X, MAXX, 100), (ABS_Y, MAXY, 100), (ABS_PRESSURE, 4095, 0)):
    fcntl.ioctl(fd, UI_SET_ABSBIT, a)
    fcntl.ioctl(fd, UI_ABS_SETUP, struct.pack('HxxiiiiiI', a, 0, 0, mx, 0, 0, res)[:28])
if kind == 'direct':
    fcntl.ioctl(fd, UI_SET_PROPBIT, 1)  # INPUT_PROP_DIRECT
name = ('Luma Test Pen %s' % kind).encode()
fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack('HHHH80sI', 0x03, 0x1234, 0x5678 if kind == 'direct' else 0x5679, 1, name, 0))
fcntl.ioctl(fd, UI_DEV_CREATE)
def emit(t, c, v):
    os.write(fd, struct.pack('llHHi', 0, 0, t, c, v))
def syn():
    emit(EV_SYN, 0, 0)
time.sleep(4.0)  # let udev, libinput and the compositor add it
x, y = int(fx * MAXX), int(fy * MAXY)
print('in', time.monotonic(), flush=True)
emit(EV_KEY, BTN_TOOL_PEN, 1); emit(EV_ABS, ABS_X, x); emit(EV_ABS, ABS_Y, y); emit(EV_ABS, ABS_PRESSURE, 0); syn()
# A hovering pen reports continuously; libinput ends proximity after a
# pause in events from a pen that is not a Wacom one.
end, i = time.monotonic() + hold, 0
while time.monotonic() < end:
    time.sleep(0.010)
    i += 1
    emit(EV_ABS, ABS_X, x + (i % 2) * 8); syn()
emit(EV_KEY, BTN_TOOL_PEN, 0); syn()
print('out', time.monotonic(), flush=True)
time.sleep(0.5)
fcntl.ioctl(fd, UI_DEV_DESTROY)
