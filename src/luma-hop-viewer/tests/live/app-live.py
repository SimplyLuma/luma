#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Live run of the whole Hop viewer app against gnome-remote-desktop, in a Fedora container as root:
#   app-live.py <luma-hop-viewer> <out dir> --mode extend|mirror --scale 1|1.5|2 [--steps a,b,...] [--phone]
# The host is host-up.sh (grd on mutter --headless, own D-Bus). The client is a second mutter --headless with its own
# D-Bus and PipeWire; input goes in through mutter's RemoteDesktop API (keyboard, pointer, touchscreen) and
# screenshots come from its ScreenCast stream, so the app gets real compositor input. The app runs in client mode
# as luma-hop spawns it (FreeRDP-style args, password then status lines on stdin). Results: <out>/results.txt,
# screenshots <out>/*.png, app trace <out>/app.log (G_MESSAGES_DEBUG=luma-hop-remote-view).
# Needs (Fedora 44): gnome-remote-desktop, mutter, pipewire, wireplumber, gnome-keyring, socat, openssl, Xvfb, xprop,
# xwininfo, pipewire-gstreamer, gstreamer1-plugins-base, python3-gobject, python3-numpy; /dev/fuse for grd's file
# clipboard. Run from the build tree: app-live.py _b/luma-hop-viewer <out> --mode mirror --scale 2
import argparse, hashlib, os, re, shutil, signal, struct, subprocess, sys, tempfile, threading, time, zlib
import numpy as np
import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gio, GLib, Gst

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument('viewer'); ap.add_argument('out')
ap.add_argument('--mode', default='extend'); ap.add_argument('--scale', type=float, default=1.0)
ap.add_argument('--steps', default='all'); ap.add_argument('--phone', action='store_true')
ap.add_argument('--keep', action='store_true')
A = ap.parse_args()
OUT = os.path.abspath(A.out)
os.makedirs(OUT, exist_ok=True)
W = tempfile.mkdtemp(prefix='hop-live.')
procs = []
RESULTS = []

def note(name, ok, detail):
    ok = None if ok is None else bool(ok)
    detail = re.sub(r'np\.(int64|float64)\(([^)]*)\)', r'\2', str(detail))
    line = '%s %s %s' % ('PASS' if ok is True else 'FAIL' if ok is False else 'INFO', name, detail)
    RESULTS.append(line)
    print(line, flush=True)
    with open(os.path.join(OUT, 'results.txt'), 'a') as f:
        f.write(line + '\n')

def spawn(cmd, env, log, **kw):
    p = subprocess.Popen(cmd, env=env, stdout=open(os.path.join(W, log), 'w'), stderr=subprocess.STDOUT,
                         start_new_session=True, **kw)
    procs.append(p)
    return p

def cleanup(*a):
    for p in reversed(procs):
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except Exception:
            pass
    for f in ('pids',):
        try:
            for pid in open(os.path.join(W, f)).read().split():
                try: os.kill(int(pid), signal.SIGTERM)
                except Exception: pass
        except Exception:
            pass
    time.sleep(0.3)
    for log in ('grd.log', 'h-mutter.log', 'h-helper.log', 'c-mutter.log', 'c-helper.log'):
        if os.path.exists(os.path.join(W, log)):
            shutil.copy(os.path.join(W, log), OUT)
    if not A.keep:
        shutil.rmtree(W, ignore_errors=True)

def wait_for(cond, timeout, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = cond()
        if r:
            return r
        spin(step)
    return cond()

ctx = GLib.MainContext.default()
def spin(secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)

def read(path):
    try:
        return open(path).read()
    except OSError:
        return None

# ───────────────────────── host
def host_up():
    env = dict(os.environ)
    p = spawn(['dbus-run-session', '--', 'sh', os.path.join(HERE, 'host-up.sh'), W, A.mode], env, 'host-up.log')
    if not wait_for(lambda: os.path.exists(os.path.join(W, 'port')) or p.poll() is not None, 30):
        sys.exit('host did not come up')
    if p.poll() is not None or os.path.exists(os.path.join(W, 'host-failed')):
        print(read(os.path.join(W, 'host-up.log')), read(os.path.join(W, 'grd.log'))[-3000:])
        sys.exit('host failed')

# ───────────────────────── client compositor
CENV = {}
bus = None
def client_up():
    global bus, CENV
    run = os.path.join(W, 'crun'); home = os.path.join(W, 'chome')
    os.makedirs(run, mode=0o700); os.makedirs(home)
    env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=run, XDG_CONFIG_HOME=home + '/.config',
               XDG_DATA_HOME=home + '/.local/share', GSETTINGS_BACKEND='keyfile')
    d = subprocess.Popen(['dbus-daemon', '--session', '--nofork', '--print-address=1'], env=env,
                         stdout=subprocess.PIPE, start_new_session=True)
    procs.append(d)
    env['DBUS_SESSION_BUS_ADDRESS'] = d.stdout.readline().decode().strip()
    if A.scale != int(A.scale):
        subprocess.run(['gsettings', 'set', 'org.gnome.mutter', 'experimental-features',
                        "['scale-monitor-framebuffer']"], env=env, check=True)
    spawn(['pipewire'], env, 'c-pipewire.log')
    wait_for(lambda: os.path.exists(run + '/pipewire-0'), 5)
    spawn(['wireplumber'], env, 'c-wireplumber.log')
    size = '1600x1000' if A.scale == 1 else '2560x1600'
    spawn(['mutter', '--headless', '--no-x11', '--wayland-display=wl-client', '--virtual-monitor', size], env,
          'c-mutter.log')
    wait_for(lambda: os.path.exists(run + '/wl-client'), 10)
    CENV = env
    os.environ['XDG_RUNTIME_DIR'] = run  # pipewiresrc below talks to the client's PipeWire
    bus = Gio.DBusConnection.new_for_address_sync(
        env['DBUS_SESSION_BUS_ADDRESS'],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    wait_for(lambda: call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'NameHasOwner',
                          GLib.Variant('(s)', ('org.gnome.Mutter.RemoteDesktop',)))[0], 10)

def call(name, path, iface, method, args=None, timeout=10000):
    r = bus.call_sync(name, path, iface, method, args, None, Gio.DBusCallFlags.NONE, timeout, None)
    return r.unpack() if r is not None else None

def set_scale():
    serial, monitors, logical, props = call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
                                            'org.gnome.Mutter.DisplayConfig', 'GetCurrentState')
    (conn, vendor, product, ser), modes, mprops = monitors[0]
    mode = [m for m in modes if m[6].get('is-current')][0]
    scales = mode[5]
    scale = min(scales, key=lambda s: abs(s - A.scale))
    lm = [(0, 0, scale, 0, True, [(conn, mode[0], {})])]
    call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig', 'org.gnome.Mutter.DisplayConfig',
         'ApplyMonitorsConfig', GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})', (serial, 1, lm, {})))
    note('client-monitor', True, '%s %dx%d scale %.4f (layout %s)' % (conn, mode[1], mode[2], scale,
                                                                       props.get('layout-mode')))
    return conn, mode[1], mode[2], scale

# ───────────────────────── RemoteDesktop input + ScreenCast screenshots
RD = 'org.gnome.Mutter.RemoteDesktop'; SC = 'org.gnome.Mutter.ScreenCast'
rd_path = stream = None
frame_lock = threading.Lock()
last_frame = [None]
def rd_up(conn):
    global rd_path, stream
    rd_path = call(RD, '/org/gnome/Mutter/RemoteDesktop', RD, 'CreateSession')[0]
    sid = bus.call_sync(RD, rd_path, 'org.freedesktop.DBus.Properties', 'Get',
                        GLib.Variant('(ss)', (RD + '.Session', 'SessionId')), None, 0, -1, None).unpack()[0]
    sc_path = call(SC, '/org/gnome/Mutter/ScreenCast', SC, 'CreateSession',
                   GLib.Variant('(a{sv})', ({'remote-desktop-session-id': GLib.Variant('s', sid)},)))[0]
    stream = call(SC, sc_path, SC + '.Session', 'RecordMonitor',
                  GLib.Variant('(sa{sv})', (conn, {'cursor-mode': GLib.Variant('u', 1)})))[0]
    node = []
    bus.signal_subscribe(SC, SC + '.Stream', 'PipeWireStreamAdded', stream, None, 0,
                         lambda *a: node.append(a[5][0]))
    call(RD, rd_path, RD + '.Session', 'Start')
    wait_for(lambda: node, 10)
    Gst.init(None)
    pipe = Gst.parse_launch('pipewiresrc path=%d always-copy=true ! videoconvert ! video/x-raw,format=RGBA ! '
                            'appsink name=s emit-signals=true max-buffers=1 drop=true sync=false' % node[0])
    sink = pipe.get_by_name('s')
    def new_sample(s):
        smp = s.emit('pull-sample')
        with frame_lock:
            last_frame[0] = (smp, time.monotonic())
        return Gst.FlowReturn.OK
    sink.connect('new-sample', new_sample)
    pipe.set_state(Gst.State.PLAYING)
    procs.append(pipe)  # kept alive
    wait_for(lambda: last_frame[0], 10)
    # the client compositor gives its new virtual keyboard focus on that device's first key and drops the press:
    # spend it before the app runs
    key(42, True); key(42, False)
    # the same for the touchscreen (the seat gains touch with the first touch; that touch goes nowhere)
    touch('down', 0, 2, 2); spin(0.05); touch('up', 0); spin(0.3)
    # and the pointer: give the seat its pointer before the app maps (else the app's first pointer events go astray)
    move(4, 4); spin(0.2); move(6, 6); spin(0.2)

def shot(name=None, settle=0.4):
    spin(settle)
    with frame_lock:
        smp, t = last_frame[0]
    caps = smp.get_caps().get_structure(0)
    w, h = caps.get_value('width'), caps.get_value('height')
    buf = smp.get_buffer()
    ok, m = buf.map(Gst.MapFlags.READ)
    data = bytes(m.data); buf.unmap(m)
    stride = len(data) // h
    arr = np.frombuffer(data, np.uint8).reshape(h, stride)[:, :w * 4].reshape(h, w, 4).copy()
    if name:
        save_png(os.path.join(OUT, '%s-%s.png' % (TAG, name)), arr)
    return arr

def save_png(path, arr):
    # glycin's sandboxed loaders do not run in the container: a plain RGB PNG writer
    h, w = arr.shape[:2]
    raw = np.concatenate([np.zeros((h, 1), np.uint8), arr[..., :3].reshape(h, w * 3)], axis=1).tobytes()
    def chunk(t, b):
        return struct.pack('>I', len(b)) + t + b + struct.pack('>I', zlib.crc32(t + b) & 0xffffffff)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 3)) + chunk(b'IEND', b''))

def corners(arr):
    """Bounding box of the host's corner markers: (x0, y0, x1, y1, marker size) or None."""
    r, g, b = arr[..., 0].astype(int), arr[..., 1].astype(int), arr[..., 2].astype(int)
    hi, lo = 190, 80
    masks = [(r > hi) & (g < lo) & (b < lo), (r < lo) & (g > hi) & (b < lo), (r < lo) & (g < lo) & (b > hi),
             (r > hi) & (g > hi) & (b < lo)]
    boxes = []
    for m in masks:
        ys, xs = np.nonzero(m)
        if len(xs) < 4:
            boxes.append(None)
            continue
        boxes.append((xs.min(), ys.min(), xs.max(), ys.max()))
    if None in (boxes[0], boxes[3]):
        return boxes
    return boxes

def remote_box(arr):
    b = corners(arr)
    if b[0] is None or b[3] is None:  # top-left and bottom-right give the box (a drawer may cover another)
        return None, b
    return (b[0][0], b[0][1], b[3][2] + 1, b[3][3] + 1, b[0][2] - b[0][0] + 1), b

def magenta(arr):
    m = (arr[..., 0] > 240) & (arr[..., 1] < 20) & (arr[..., 2] > 240)
    ys, xs = np.nonzero(m)
    return (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else None

def key(code, down):
    call(RD, rd_path, RD + '.Session', 'NotifyKeyboardKeycode', GLib.Variant('(ub)', (code, down)))

def tap_key(code, hold=0.03):
    key(code, True); spin(hold); key(code, False); spin(0.03)

def move(x, y):
    call(RD, rd_path, RD + '.Session', 'NotifyPointerMotionAbsolute', GLib.Variant('(sdd)', (stream, x, y)))

def button(b, down):
    call(RD, rd_path, RD + '.Session', 'NotifyPointerButton', GLib.Variant('(ib)', (b, down)))

def click(x, y, b=272):
    move(x, y); spin(0.08); button(b, True); spin(0.05); button(b, False); spin(0.1)

def wheel(axis, steps):
    call(RD, rd_path, RD + '.Session', 'NotifyPointerAxisDiscrete', GLib.Variant('(ui)', (axis, steps)))

def touch(kind, slot, x=0, y=0):
    if kind == 'down':
        call(RD, rd_path, RD + '.Session', 'NotifyTouchDown', GLib.Variant('(sudd)', (stream, slot, x, y)))
    elif kind == 'move':
        call(RD, rd_path, RD + '.Session', 'NotifyTouchMotion', GLib.Variant('(sudd)', (stream, slot, x, y)))
    else:
        call(RD, rd_path, RD + '.Session', 'NotifyTouchUp', GLib.Variant('(u)', (slot,)))

KEYS = {c: (i, False) for i, c in zip(range(16, 26), 'qwertyuiop')}
KEYS.update({c: (i, False) for i, c in zip(range(30, 39), 'asdfghjkl')})
KEYS.update({c: (i, False) for i, c in zip(range(44, 51), 'zxcvbnm')})
KEYS.update({c: (i, False) for i, c in zip(range(2, 12), '1234567890')})
KEYS.update({'/': (53, False), '.': (52, False), '-': (12, False), '_': (12, True), ' ': (57, False)})
def type_text(s):
    for c in s:
        code, shift = (KEYS[c.lower()][0], True) if c.isupper() else KEYS[c]
        if shift: key(42, True)
        tap_key(code)
        if shift: key(42, False)

# ───────────────────────── the app
app = None
def app_trace():
    return read(os.path.join(OUT, TAG + '-app.log')) or ''

def events(kind):
    """(t_ms, i1, i2, detail) for each traced session event of @kind (lhrv-session.h order)."""
    out = []
    for m in re.finditer(r'event %d (-?\d+) (-?\d+) (.*?) at ([\d.]+) ms' % kind, app_trace()):
        out.append((float(m.group(4)), int(m.group(1)), int(m.group(2)), m.group(3)))
    return out

def app_start(cert=None, extra_env=None, args_extra=()):
    global app
    cert = cert or read(os.path.join(W, 'cert')).strip()
    env = dict(CENV, WAYLAND_DISPLAY='wl-client', GDK_BACKEND='wayland',
               G_MESSAGES_DEBUG='luma-hop-remote-view', PKG_CONFIG_PATH='',
               LD_LIBRARY_PATH='/opt/lumaui/lib64', LUMA_APPKIT_ICON_PATH='/w/c/icons/symbolic/actions',
               XDG_DATA_DIRS='/w/c/icons-share:/usr/share')
    env.update(extra_env or {})
    for kv in filter(None, os.environ.get('APP_EXTRA_ENV', '').split(',')):  # debugging: K=V,K=V
        env[kv.split('=', 1)[0]] = kv.split('=', 1)[1]
    if A.phone:
        env['LUMA_DEVICE_CLASS'] = 'mobile'
    cmd = [A.viewer, '/v:' + os.path.join(W, 'rdp.sock'), '/u:hopper', '/d:', '/from-stdin:force',
           '/cert:fingerprint:sha256:' + cert, '/title:Hop into Test host', '/network:lan', '/gfx:AVC444',
           '+clipboard', '/dynamic-resolution', '-wallpaper', '/audio-mode:0', *args_extra]
    app = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=open(os.path.join(OUT, TAG + '-app.log'), 'w'),
                           stderr=subprocess.STDOUT, start_new_session=True)
    procs.append(app)
    return app

def app_line(s):
    app.stdin.write((s + '\n').encode()); app.stdin.flush()

def app_stop():
    global app
    if app and app.poll() is None:
        try: app.stdin.close()
        except Exception: pass
        os.killpg(app.pid, signal.SIGTERM)
        app.wait(5)
    app = None
    spin(0.5)

def action(name, param=None):
    """Activates a window action of the Hop window over the app's exported org.gtk.Actions (window 1)."""
    p = [param] if param is not None else []
    for path in ('/org/projectluma/Hop/window/%d' % i for i in range(1, 6)):
        try:
            call('org.projectluma.Hop', path, 'org.gtk.Actions', 'Activate',
                 GLib.Variant('(sava{sv})', (name, p, {})))
            return True
        except GLib.Error as e:
            last = e
    note('action-' + name, False, str(last.message))
    return False

def action_state(name):
    for path in ('/org/projectluma/Hop/window/%d' % i for i in range(1, 6)):
        try:
            r = call('org.projectluma.Hop', path, 'org.gtk.Actions', 'Describe', GLib.Variant('(s)', (name,)))
            return r[0][2][0] if r[0][2] else None
        except GLib.Error:
            pass
    return None

HOST = lambda: os.path.join(W, 'host')
def host_file(n):
    return read(os.path.join(HOST(), n))

def host_events(since=0.0):
    out = []
    for l in (host_file('events.log') or '').splitlines():
        t, rest = l.split(' ', 1)
        if float(t) >= since:
            out.append((float(t), rest))
    return out

CDIR = None
def client_helper_up(height):
    global CDIR
    CDIR = os.path.join(W, 'client'); os.makedirs(CDIR)
    env = dict(CENV, WAYLAND_DISPLAY='wl-client', GDK_BACKEND='wayland')
    spawn(['python3', os.path.join(HERE, 'client-helper.py'), CDIR, str(height)], env, 'c-helper.log')
    wait_for(lambda: os.path.exists(os.path.join(CDIR, 'ready')), 10)

def cfile(n):
    return read(os.path.join(CDIR, n))

TAG = '%s-s%s%s' % (A.mode, ('%g' % A.scale).replace('.', '_'), '-phone' if A.phone else '')

def main():
    host_up()
    client_up()
    conn, mw, mh, scale = set_scale()
    rd_up(conn)
    client_helper_up(int(mh / scale) - 20)
    steps = [s for s in STEPS if A.steps == 'all' or s.__name__[5:] in A.steps.split(',')]
    for s in steps:
        try:
            s()
        except Exception as e:
            import traceback; traceback.print_exc()
            note(s.__name__[5:], False, 'exception %r' % e)

STEPS = []
def step(f):
    STEPS.append(f); return f

import glob
for f in sorted(glob.glob(os.path.join(HERE, 'app-live-steps*.py'))):
    exec(open(f).read())

if __name__ == '__main__':
    try:
        main()
    finally:
        cleanup()
