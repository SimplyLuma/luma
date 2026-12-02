# SPDX-License-Identifier: Apache-2.0
# The checks app-live.py runs, in order (exec'd into app-live.py; each step notes PASS/FAIL/INFO lines).

STATE = {}

def desktop_size():
    d = events(3)
    return (d[-1][1], d[-1][2]) if d else (0, 0)

def view_box(name=None, timeout=5):
    box = [None]
    def look():
        box[0], parts = remote_box(shot(name, settle=0.1))
        return box[0]
    wait_for(look, timeout, 0.2)
    if name and box[0]:
        shot(name)
    return box[0]

@step
def step_connect():
    t0 = time.monotonic()
    app_start()
    app_line('s3cret pass')
    ok = wait_for(lambda: events(2), 20)
    if not ok:
        note('first-frame', False, 'no frame in 20 s; app log tail: %s' % app_trace()[-600:].replace('\n', ' | '))
        raise SystemExit(1)
    ff = events(2)[0][0] - t0 * 1000
    conn = [e for e in events(0) if e[1] == 2]
    note('first-frame', ff < 2000, '%.0f ms from spawn (connected at %.0f ms)' % (ff, conn[0][0] - t0 * 1000))
    app_line('route=local rtt_ms=2.4')
    if A.mode == 'extend':
        open(os.path.join(W, 'start-helper'), 'w').close()
    wait_for(lambda: host_file('ready'), 15)
    b = view_box('connected', 10)
    STATE['box'] = b
    note('helper-visible', b is not None, 'remote box %s desktop %s' % (b, desktop_size()))

@step
def step_fit():
    b = view_box('fit')
    dw, dh = desktop_size()
    if not b:
        note('fit', False, 'corner markers not all visible (crop?)'); return
    x0, y0, x1, y1, m = b
    f = (x1 - x0) / dw
    fy = (y1 - y0) / dh
    STATE['marker'] = m / f  # the host's 24 logical px markers in remote pixels (host scale x 24)
    note('fit', abs(f - fy) < 0.01 and x0 >= 0 and y0 >= 0,
         'desktop %dx%d shown at %d,%d %dx%d device px, factor x %.3f y %.3f, marker %d px' %
         (dw, dh, x0, y0, x1 - x0, y1 - y0, f, fy, m))

@step
def step_bar():
    b = view_box()
    if not b: note('bar', False, 'no view'); return
    x0, y0, x1, y1, m = b
    cx = (x0 + x1) / 2
    move(cx, (y0 + y1) / 2); spin(2.6)
    before = shot('bar-hidden')[y0:y0 + 80, x0:x1].astype(int)
    move(cx, y0 + 2)
    t0 = time.monotonic()
    shown = wait_for(lambda: np.abs(shot(settle=0.05)[y0:y0 + 80, x0:x1].astype(int) - before).mean() > 3, 3, 0.05)
    t_show = time.monotonic() - t0
    shot('bar-shown')
    move(cx, (y0 + y1) / 2)
    t1 = time.monotonic()
    hidden = wait_for(lambda: np.abs(shot(settle=0.05)[y0:y0 + 80, x0:x1].astype(int) - before).mean() < 1.5, 5, 0.1)
    note('hover-bar', bool(shown) and bool(hidden), 'shown in %.2f s at the top edge, hidden %.2f s after leaving' %
         (t_show, time.monotonic() - t1))

def center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

def to_remote(b, x, y):
    dw, dh = desktop_size()
    return (x - b[0]) * dw / (b[2] - b[0]), (y - b[1]) * dh / (b[3] - b[1])

def focus_view():
    # left of the centre: the client helper, once raised, covers the middle of the screen
    b = view_box()
    click(b[0] + (b[2] - b[0]) * 0.15, (b[1] + b[3]) / 2)
    return b

def helper_box():
    return magenta(shot(settle=0.2))

def focus_helper():
    m = helper_box()
    if not m:
        return None
    click((m[0] + m[2]) / 2, m[1] + 8)
    return m

@step
def step_keys():
    b = focus_view()
    t0 = time.monotonic()
    base = host_file('typed') or ''
    type_text('hop')
    key(42, True); tap_key(30); key(42, False)  # Shift+a
    spin(0.5); type_text('hop')
    ok = wait_for(lambda: (host_file('typed') or '').endswith('hopAhop'), 3)
    note('keys-text', ok, 'host typed %r' % (host_file('typed') or '')[len(base):])
    key(29, True); tap_key(30); key(29, False)  # Ctrl+a
    key(56, True); tap_key(45); key(56, False)  # Alt+x
    key(125, True); tap_key(48); key(125, False)  # Super+b
    spin(0.6)
    ev = [e for t, e in host_events(t0)]
    ctrl = any(e.startswith('kp a ') and int(e.split()[2]) & 4 for e in ev)
    alt = any(e.startswith('kp x ') and int(e.split()[2]) & 8 for e in ev)
    sup = any(e.startswith('kp b ') and int(e.split()[2]) & 0x4000000 for e in ev)
    note('keys-modifiers', ctrl and alt, 'Ctrl+a %s, Alt+x %s, Super+b %s (Super without Send shortcuts: compositor may '
         'keep it)' % (ctrl, alt, sup))
    t1 = time.monotonic()
    tap_key(119)  # Pause
    spin(0.6)
    ev = [e for t, e in host_events(t1)]
    note('pause-key', any(e.startswith('kp Pause') for e in ev), 'host saw %s' % ev[:6])
    # repeat: hold k 1.5 s (client repeat delay/rate from the client compositor)
    t2 = time.monotonic()
    key(37, True); spin(1.5); key(37, False); t3 = time.monotonic(); spin(1.0)
    ks = [t for t, e in host_events(t2) if e.startswith('kp k ')]
    after = [t for t in ks if t > t3 + 0.1]
    rate = (len(ks) - 1) / (ks[-1] - ks[1]) if len(ks) > 2 else 0
    note('key-repeat', 10 < len(ks) < 60 and not after,
         '%d presses of k on the host for a 1.5 s hold (%.1f/s after the first), %d after release' %
         (len(ks), rate, len(after)))
    # focus loss: hold Shift and j, click the other app, then let go
    t4 = time.monotonic()
    key(42, True); key(36, True); spin(0.8)
    m = focus_helper(); tf = time.monotonic()
    spin(1.0); key(36, False); key(42, False); tr = time.monotonic(); spin(0.3)
    ev = host_events(t4)
    rel = [t for t, e in ev if e.startswith('kr Shift_L')]
    jrel = [t for t, e in ev if e.startswith('kr j')]
    late_j = [t for t, e in ev if e.startswith('kp j') and t > tf + 0.3]
    note('focus-loss-release', m is not None and rel and rel[0] < tr and jrel and jrel[0] < tr and not late_j,
         'Shift released on host %.0f ms after focus left (keys still down here), j %.0f ms, j repeats after: %d' %
         (((rel[0] - tf) * 1000) if rel else -1, ((jrel[0] - tf) * 1000) if jrel else -1, len(late_j)))
    focus_view()

@step
def step_pointer():
    b = focus_view()
    x, y = b[0] + 101, b[1] + 57
    move(x, y); spin(0.4)
    rx, ry = to_remote(b, x, y)
    p = host_file('pointer')
    hx, hy = map(float, p.split()) if p else (-1, -1)
    note('pointer', abs(hx - rx) <= 1.5 and abs(hy - ry) <= 1.5, 'here %d,%d -> expected remote %.1f,%.1f, host %s' %
         (x, y, rx, ry, p))
    got = []
    for btn, want in ((272, '1'), (274, '2'), (273, '3')):
        button(btn, True); spin(0.05); button(btn, False); spin(0.3)
        got.append(host_file('button'))
        if btn == 273:
            tap_key(1)  # Escape closes a context menu, if any
    note('buttons', got == ['1', '2', '3'], 'host buttons %s' % got)
    s0 = host_file('scroll')
    wheel(0, 1); spin(0.4); s1 = host_file('scroll')
    wheel(1, 1); spin(0.4); s2 = host_file('scroll')
    note('wheel', s1 != s0 and s2 != s1, 'host scroll after v %s, after h %s' % (s1, s2))

@step
def step_cursor():
    b = focus_view()
    cx, cy = center(b)
    cur = lambda: re.findall(r'cursor (\d+)x(\d+) hot (\d+),(\d+) image (\w+)', app_trace())
    n0 = len(cur())
    move(cx, cy); spin(0.6); shot('cursor-text')
    move(b[0] + 60, b[3] - 60); spin(0.6); shot('cursor-crosshair')
    move(cx, cy); spin(0.6)
    ev = cur()[n0:]
    sizes = sorted(set(ev))
    note('remote-cursor', len(sizes) >= 2, '%d cursor updates over text / crosshair / text, images %s' % (len(ev), sizes))
