# SPDX-License-Identifier: Apache-2.0
# Phone posture (--phone): the view as a touchpad (exec'd into app-live.py).

def touch_events(t0):
    return ' '.join(e for t, e in host_events(t0))

def tp_tap(x, y, fingers=1):
    for i in range(fingers):
        touch('down', i, x + 40 * i, y); spin(0.01)
    spin(0.06)
    for i in range(fingers):
        touch('up', i)
    spin(0.5)

@step
def step_touchpad():
    if not A.phone:
        return
    b = view_box('phone')
    cx, cy = center(b)
    # as it opens: the drawer's input switch shows Pointer (the view as a touchpad)
    t0 = time.monotonic()
    tp_tap(cx - 200, cy - 100)
    note('phone-initial-input', None, 'one tap at %d,%d (remote %.0f,%.0f): host saw %s' % (
        cx - 200, cy - 100, *to_remote(b, cx - 200, cy - 100), touch_events(t0)))
    # open the drawer (handle) for a picture of the input switch
    action('bar'); spin(1.0); shot('phone-drawer')
    action('bar'); spin(0.6)

@step
def step_touchpad_gestures():
    if not A.phone:
        return
    b = view_box()
    cx, cy = center(b)
    p0 = host_file('pointer')
    t0 = time.monotonic()
    tp_tap(cx, cy)
    one = touch_events(t0)
    t1 = time.monotonic()
    tp_tap(cx, cy, 2)
    two = touch_events(t1)
    tap_key(1)  # Escape, in case a context menu opened on the host
    s0 = host_file('scroll')
    t2 = time.monotonic()
    touch('down', 0, cx, cy); touch('down', 1, cx + 60, cy); spin(0.05)
    for i in range(1, 11):
        touch('move', 0, cx, cy - 15 * i); touch('move', 1, cx + 60, cy - 15 * i); spin(0.03)
    touch('up', 0); touch('up', 1); spin(0.6)
    s1 = host_file('scroll')
    t3 = time.monotonic()
    # drag: tap, touch again at once and move, lift
    tp_tap(cx, cy)
    touch('down', 0, cx, cy); spin(0.05)
    for i in range(1, 11):
        touch('move', 0, cx + 12 * i, cy + 6 * i); spin(0.03)
    touch('up', 0); spin(0.6)
    drag = touch_events(t3)
    note('touchpad', 'bp 1' in one and 'bp 3' in two and s1 != s0 and 'bp 1' in drag,
         'pointer before %s; tap: %s | two-finger tap: %s | two-finger scroll: %s -> %s | drag: %s' % (
             p0, one, two, s0, s1, drag))
