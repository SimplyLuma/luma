# SPDX-License-Identifier: Apache-2.0
# Link silence, session ends and identity checks (exec'd into app-live.py; these restart the app).

def socat_children(sig):
    subprocess.run(['pkill', '-' + sig, '-P', read(os.path.join(W, 'socat.pid')).strip()])

@step
def step_stall():
    focus_view()
    n = len(events(0))
    t0 = time.monotonic()
    socat_children('STOP')
    st = wait_for(lambda: [e for e in events(0)[n:] if e[1] == 3], 8)
    t_st = (st[0][0] - t0 * 1000) if st else -1
    spin(0.8); shot('reconnecting')
    spin(max(0, 5 - (time.monotonic() - t0)))
    t1 = time.monotonic()
    socat_children('CONT')
    back = wait_for(lambda: [e for e in events(0)[n:] if e[1] == 2], 10)
    t_back = (back[0][0] - t1 * 1000) if back else -1
    spin(1.0); shot('recovered')
    alive = app.poll() is None
    note('stalled-reconnecting', st and back and alive, 'STALLED %.0f ms after the link went silent, CONNECTED %.0f ms '
         'after it came back (5 s silence), app alive %s' % (t_st, t_back, alive))

def ended_shot(name, reason_line=None, act=None, timeout=10):
    n = len(events(1))
    t0 = time.monotonic()
    if reason_line:
        app_line(reason_line)
    if act:
        act()
    e = wait_for(lambda: events(1)[n:], timeout)
    spin(1.0); shot(name)
    return (e[0][1], e[0][3], e[0][0] - t0 * 1000) if e else None

def fresh_app(**kw):
    app_stop()
    app_start(**kw)
    app_line('s3cret pass')
    return wait_for(lambda: events(2), 20)

@step
def step_ends():
    # luma-hop's end line: stopped on the other device
    e = ended_shot('end-stopped-there', 'end reason=stopped', timeout=4)
    note('end-line-stopped', True, 'view end %s; app shows ENDED_THERE (screenshot), process alive %s' % (
        e, app.poll() is None))
    fresh_app()
    e = ended_shot('end-local', act=lambda: action('disconnect'))
    spin(1.0)
    note('end-local', e and e[0] == 3, 'view end (reason, detail, ms) %s; process exited %s' % (e, app.poll()))
    wrong = hashlib.sha256(b'other').hexdigest()
    app_stop(); app_start(cert=wrong); app_line('s3cret pass')
    e = ended_shot('end-wrong-cert', timeout=15)
    note('end-wrong-cert', e and e[0] == 2, 'view end %s' % (e,))
    app_stop(); app_start(); app_line('wrong password')
    e = ended_shot('end-wrong-password', timeout=15)
    note('end-wrong-password', e and e[0] == 2, 'view end %s' % (e,))

@step
def step_identity():
    app_stop()
    app_start(extra_env={'WAYLAND_DEBUG': 'client'})
    app_line('s3cret pass')
    spin(3)
    ids = sorted(set(re.findall(r'xdg_toplevel#\d+\.set_app_id\("([^"]*)"\)', app_trace())))
    note('wayland-app-id', ids == ['org.projectluma.Hop'], 'set_app_id %s' % ids)
    app_stop()
    disp = ':%d' % (40 + os.getpid() % 20)
    x = spawn(['Xvfb', disp, '-screen', '0', '1600x1000x24', '-nolisten', 'tcp'], dict(os.environ), 'xvfb.log')
    spin(1.0)
    app_start(extra_env={'GDK_BACKEND': 'x11', 'DISPLAY': disp})
    app_line('s3cret pass')
    spin(4)
    r = subprocess.run(['sh', '-c', 'for w in $(xprop -display %s -root _NET_CLIENT_LIST 2>/dev/null | '
                        'grep -o "0x[0-9a-f]*"); do :; done; xwininfo -display %s -root -tree 2>/dev/null | '
                        'grep -o "^ *0x[0-9a-f]*" | while read w; do xprop -display %s -id $w WM_CLASS 2>/dev/null; '
                        'done | grep -v "not found" | sort -u' % (disp, disp, disp)],
                       capture_output=True, text=True)
    note('x11-wm-class', 'org.projectluma.Hop' in r.stdout, r.stdout.strip().replace('\n', ' | ') or r.stderr[-200:])
    app_stop()

@step
def step_host_gone():
    if not fresh_app():
        note('host-gone', False, 'no reconnect for the last check'); return
    n = len(events(1)); n0 = len(events(0))
    t0 = time.monotonic()
    os.kill(int(read(os.path.join(W, 'grd.pid')).strip()), signal.SIGKILL)
    e = wait_for(lambda: events(1)[n:], 20)
    st = [x for x in events(0)[n0:] if x[1] == 3]
    spin(1.0); shot('host-gone')
    note('host-gone', e, 'view end %s after %.0f ms (STALLED first: %s)' % (
        (e[0][1], e[0][3]) if e else None, (e[0][0] - t0 * 1000) if e else -1, bool(st)))
