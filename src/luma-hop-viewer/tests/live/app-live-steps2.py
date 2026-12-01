# SPDX-License-Identifier: Apache-2.0
# Clipboard and file checks (exec'd into app-live.py after app-live-steps.py).

def png_file(path, w, h):
    arr = np.zeros((h, w, 4), np.uint8)
    arr[..., 0] = 200; arr[: h // 2, :, 1] = 120; arr[..., 3] = 255
    save_png(path, arr)
    return path

def here_to_host(kind, data, host_name, want, timeout=4):
    """Sets the client clipboard through the client helper, focuses Hop, waits for the host to see @want."""
    for n in ('clip-out', 'clip-out-html', 'clip-out-image', 'clip-formats'):
        try: os.unlink(os.path.join(HOST(), n))
        except OSError: pass
    with open(os.path.join(CDIR, 'set-' + kind), 'wb') as f:
        f.write(data)
    try: os.unlink(os.path.join(CDIR, 'set-done'))
    except OSError: pass
    focus_view()  # the helper acts when it becomes active: make sure it is not already
    focus_helper()
    wait_for(lambda: cfile('set-done'), 3)
    t0 = time.monotonic()
    focus_view()
    got = wait_for(lambda: (host_file(host_name) or '') if want((host_file(host_name) or '')) else None, timeout)
    return got, time.monotonic() - t0

def host_to_here(host_name, data, timeout=4):
    for n in ('got-text', 'got-html', 'got-image', 'got-formats'):
        try: os.unlink(os.path.join(CDIR, n))
        except OSError: pass
    focus_view()
    with open(os.path.join(HOST(), host_name), 'wb') as f:
        f.write(data)
    spin(1.2)
    focus_helper()
    wait_for(lambda: cfile('got-formats'), 3)
    spin(0.8)
    return {n: cfile(n) for n in ('got-formats', 'got-text', 'got-html', 'got-image', 'got-text-error',
                                  'got-html-error', 'got-image-error') if cfile(n) is not None}

@step
def step_clipboard():
    tag = '%x' % int(time.time() * 1000)
    got, t = here_to_host('text', ('here text ' + tag).encode(), 'clip-out', lambda s: tag in s)
    note('clip-text-here-to-host', got, '%r in %.2f s' % (got, t))
    html = '<p><b>bold</b> here %s</p>' % tag
    got, t = here_to_host('html', html.encode(), 'clip-out-html', lambda s: tag in s)
    note('clip-html-here-to-host', got, '%r in %.2f s, host formats %s' % (got, t, host_file('clip-formats')))
    png = png_file(os.path.join(W, 'c.png'), 64, 48)
    got, t = here_to_host('png', open(png, 'rb').read(), 'clip-out-image', lambda s: s == '64x48')
    note('clip-image-here-to-host', got, '%r in %.2f s, host formats %s' % (got, t, host_file('clip-formats')))

    r = host_to_here('clip-in', ('host text ' + tag).encode())
    note('clip-text-host-to-here', tag in (r.get('got-text') or ''), str(r))
    r = host_to_here('clip-in-html', ('<i>host html</i> %s' % tag).encode())
    note('clip-html-host-to-here', tag in (r.get('got-html') or ''), str(r))
    png2 = png_file(os.path.join(W, 'h.png'), 40, 30)
    r = host_to_here('clip-in-png', open(png2, 'rb').read())
    note('clip-image-host-to-here', r.get('got-image') == '40x30', str(r))
    focus_view()

    # off: nothing crosses either way, then on again
    s0 = action_state('clipboard')
    action('clipboard'); spin(0.5)
    s1 = action_state('clipboard')
    got, t = here_to_host('text', ('off ' + tag).encode(), 'clip-out', lambda s: ('off ' + tag) in s, timeout=3)
    r = host_to_here('clip-in', ('hostoff ' + tag).encode())
    leaked = got or ('hostoff ' + tag) in (r.get('got-text') or '')
    note('clip-off', s0 is not None and s1 != s0 and not leaked,
         'state %s -> %s, here->host %r, host->here %r' % (s0, s1, got, r.get('got-text')))
    action('clipboard'); spin(0.5)
    got, t = here_to_host('text', ('on ' + tag).encode(), 'clip-out', lambda s: ('on ' + tag) in s)
    note('clip-on-again', got, 'state %s, %r in %.2f s (host clip-out %r)' % (action_state('clipboard'), got, t,
                                                                         host_file('clip-out')))

def make_file(name, size):
    p = os.path.join(W, 'files', name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    blob = os.urandom(size)
    open(p, 'wb').write(blob)
    return p, '%s %d %s' % (name, size, hashlib.sha256(blob).hexdigest())

def wait_host_files(want, timeout=15):
    return wait_for(lambda: want in (host_file('clip-out-files') or ''), timeout)

@step
def step_files():
    for n in ('clip-out-files', 'clip-out-files-error'):
        try: os.unlink(os.path.join(HOST(), n))
        except OSError: pass
    p, want = make_file('alpha-%d.txt' % os.getpid(), 150000)
    focus_view()
    action('send-files'); spin(1.5)
    shot('files-dialog')
    key(29, True); tap_key(38); key(29, False)  # Ctrl+L: location
    spin(0.3)
    type_text(p); spin(0.3)
    tap_key(28)  # Return
    t0 = time.monotonic()
    ok = wait_host_files(want)
    note('files-button', ok, '%s on the host (paste) in %.2f s; host: %r %r' % (
        want.split()[0], time.monotonic() - t0, (host_file('clip-out-files') or '')[:120],
        host_file('clip-out-files-error')))
    shot('files-sent')

    p2, want2 = make_file('beta-%d.bin' % os.getpid(), 70000)
    open(os.path.join(CDIR, 'drag-files'), 'w').write(p2 + '\n')
    m = helper_box()
    b = view_box()
    if not m or not b:
        note('files-drop', False, 'helper %s view %s not both visible' % (m, b)); return
    sx, sy = (m[0] + m[2]) / 2, m[1] + 10
    tx, ty = b[0] + (b[2] - b[0]) * 0.15, (b[1] + b[3]) / 2  # left of the raised helper
    move(sx, sy); spin(0.2); button(272, True); spin(0.2)
    for i in range(1, 21):
        move(sx + (tx - sx) * i / 20, sy + (ty - sy) * i / 20); spin(0.05)
    spin(0.4); shot('files-dragging', settle=0.1)
    button(272, False)
    t0 = time.monotonic()
    ok = wait_host_files(want2)
    note('files-drop', ok, 'drag started %s ended %s; %s on the host in %.2f s; host: %r' % (
        cfile('drag-started'), cfile('drag-end'), want2.split()[0], time.monotonic() - t0,
        (host_file('clip-out-files') or '')[:120]))
