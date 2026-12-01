# SPDX-License-Identifier: Apache-2.0
# Window size, full screen, 1:1 and touch checks (exec'd into app-live.py).

def fit_report(name):
    spin(2.0)  # DISP is debounced 300 ms, then the host resizes
    arr = shot(name)
    b, parts = remote_box(arr)
    dw, dh = desktop_size()
    if not b or None in parts:
        return False, 'corners %s (desktop %dx%d): not all visible' % (parts, dw, dh)
    x0, y0, x1, y1, m = b
    fx, fy = (x1 - x0) / dw, (y1 - y0) / dh
    inside = x0 >= 0 and y0 >= 0 and x1 <= arr.shape[1] and y1 <= arr.shape[0]
    return abs(fx - fy) < 0.01 and inside, 'desktop %dx%d at %d,%d %dx%d (factor %.3f/%.3f)' % (
        dw, dh, x0, y0, x1 - x0, y1 - y0, fx, fy)

def super_key(code):
    key(125, True); tap_key(code); key(125, False)

@step
def step_resize():
    focus_view()
    out = []
    ok_all = True
    for name, keys in (('default', None), ('maximized', 103), ('tiled-left', 105), ('restored', 108)):
        if keys == 108:
            super_key(105); spin(0.5); super_key(108)  # untile (back to maximized), then unmaximize
        elif keys:
            super_key(keys)
        ok, d = fit_report('size-' + name)
        ok_all = ok_all and ok
        out.append('%s %s %s' % (name, 'ok' if ok else 'BAD', d))
    note('resize-fit', ok_all, '; '.join(out))

@step
def step_fullscreen():
    focus_view()
    action('fullscreen')
    ok, d = fit_report('fullscreen')
    b = view_box()
    note('fullscreen', ok, d)
    if b:
        x0, y0, x1, y1, m = b
        move((x0 + x1) / 2, 1); spin(0.8); shot('fullscreen-bar')
    action('fullscreen')
    ok, d = fit_report('fullscreen-left')
    note('fullscreen-leave', ok, d)

@step
def step_actual():
    focus_view()
    s0 = action_state('actual')
    action('actual')
    spin(2.0)
    arr = shot('actual')
    parts = corners(arr)
    sizes = [None if p is None else (p[2] - p[0] + 1, p[3] - p[1] + 1) for p in parts]
    dw, dh = desktop_size()
    # 1:1 = one remote pixel per device pixel: the 24 px markers are 24 device px (clipped ones are smaller)
    full = [s for s in sizes if s is not None and min(s) >= 20]
    want = STATE.get('marker', 24)
    one = full and all(abs(max(s) - want) <= 1.5 for s in full)
    note('actual-size', one, 'state %s -> %s, desktop %dx%d, markers seen (r,g,b,y) %s, %.1f px each at 1:1' % (
        s0, action_state('actual'), dw, dh, sizes, want))
    action('actual'); spin(1.0)

@step
def step_touch():
    b = focus_view()
    cx, cy = center(b)
    t0 = time.monotonic()
    touch('down', 0, cx, cy); spin(0.05)
    for i in range(1, 7):
        touch('move', 0, cx + 10 * i, cy + 5 * i); spin(0.03)
    touch('up', 0); spin(0.6)
    ev = [e for t, e in host_events(t0) if e[:3] in ('tb ', 'tu ', 'te ', 'tc ')]
    rdpei = [e for e in events(7)]
    pts = [(e[:2], *map(float, e.split()[1:3])) for e in ev]
    ex, ey = to_remote(b, cx + 60, cy + 30)
    moved = {(round(x), round(y)) for k, x, y in pts if k == 'tu'}
    # the host must see the drag move, not only its ends: updates on the way and the lift where the finger left
    note('direct-touch', [p[0] for p in pts[:1]] == ['tb'] and [p[0] for p in pts[-1:]] == ['te']
         and len(moved) >= 3 and abs(pts[-1][1] - ex) <= 2 and abs(pts[-1][2] - ey) <= 2,
         'host offers RDPEI %s; touch at %d,%d (remote %.0f,%.0f) moved +60,+30 (remote end %.0f,%.0f); '
         'host saw %d events, %d distinct update points, %s' % (
             rdpei[-1][1] if rdpei else 'no event', cx, cy, *to_remote(b, cx, cy), ex, ey, len(ev), len(moved),
             ' | '.join(ev[:1] + ev[-1:])))
    shot('touch')
