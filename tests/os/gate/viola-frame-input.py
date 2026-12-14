#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Viola's engine delivers every kind of input into frames from other sites.

Sign-in, payment, map and player frames come from another site and run in
their own process. The native host sends input over the engine's DevTools
protocol, with the window's scale as device emulation. This test sends the
same commands to the engine alone, into made-up nested frames on local
addresses, at every display scale, and reads what the frames received.

    viola-frame-input.py --engine /opt/viola/browser/chrome [--scales 1,1.5]

Needs mutter and dbus-broker; no display, network or account. Prints one JSON
line per check ({"check", "result", "detail"}) and exits 1 if any failed.
"""
import argparse
import base64
import fcntl
import http.server
import json
import os
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

WIDTH, HEIGHT = 720, 600
COMMON = r"""
const ROLE = document.documentElement.dataset.role, RUN = new URLSearchParams(location.search).get('run');
const post = (path, o) => fetch(path, {method: 'POST', body: JSON.stringify({run: RUN, role: ROLE, ...o})}).catch(() => {});
for (const t of ['pointerdown', 'pointerup', 'mousedown', 'click', 'touchstart', 'touchend', 'contextmenu',
                 'wheel', 'focusin', 'change', 'input', 'drop'])
  addEventListener(t, e => post('/event', {t, id: e.target.id || e.target.tagName, x: e.clientX, y: e.clientY,
    p: e.pointerType, v: e.target.type === 'checkbox' ? e.target.checked : e.target.value}), {capture: true, passive: true});
addEventListener('pointermove', e => { if (e.buttons) post('/event', {t: 'drag', id: e.target.id, x: e.clientX, y: e.clientY}); }, true);
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => e.preventDefault());
const kids = new Map();
addEventListener('message', e => {
  if (!e.data || !e.data.rects) return;
  for (const f of document.querySelectorAll('iframe')) if (f.contentWindow === e.source) {
    const r = f.getBoundingClientRect(), s = r.width / f.offsetWidth;
    kids.set(f, Object.fromEntries(Object.entries(e.data.rects).map(([k, v]) =>
      [k, [r.left + v[0] * s, r.top + v[1] * s, v[2] * s, v[3] * s]])));
  }
});
setInterval(() => {
  const rects = {};
  for (const el of document.querySelectorAll('input,button,select,#pad')) {
    const r = el.getBoundingClientRect(); rects[ROLE + '.' + el.id] = [r.left, r.top, r.width, r.height];
  }
  for (const v of kids.values()) Object.assign(rects, v);
  if (parent !== window) parent.postMessage({rects}, '*');
  else post('/rects', {rects, dpr: devicePixelRatio});
}, 150);
"""
INNER = """<body style="margin:0;font:14px sans-serif;background:#fafafa"><div style="padding:8px">
<input type=checkbox id=box style="width:24px;height:24px"> <button id=go>Press</button>
<select id=pick><option>one<option>two<option>three</select> <input id=text style="width:90px">
<div id=pad style="margin-top:8px;width:260px;height:40px;background:#cde;touch-action:none">drag here</div></div>"""
SANDBOX = ('allow-forms allow-popups allow-same-origin allow-scripts allow-modals '
           'allow-popups-to-escape-sandbox')


class Site(http.server.BaseHTTPRequestHandler):
    events, rects, lock, ports = [], {}, threading.Lock(), []

    def log_message(self, *_args):
        pass

    def reply(self, body, kind='text/html; charset=utf-8'):
        data = body.encode()
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        run = dict(urllib.parse.parse_qsl(url.query)).get('run', '')
        top, middle, other = (f'http://{name}.localhost:{port}' for name, port in
                              zip(('top', 'middle', 'other'), self.ports))
        # own: the page's own site inside another site's frame. wrap: another
        # site's frame inside one of the page's own site.
        inner = top if run.endswith('own') else other
        outer = top if run.endswith('wrap') else middle
        bodies = {
            '/page': ('top', '<body style="margin:20px"><input id=name> <button id=next>Next</button>'
                      f'<div style="margin:30px 0 0 40px"><iframe src="{outer}/middle?run={run}" sandbox="{SANDBOX}" '
                      'style="width:420px;height:200px;border:0"></iframe></div>'
                      f'<p><button id=open onclick="window.open(\'{top}/page?run={run}-popup\',\'w\','
                      "'width=720,height=600')\">Open</button>"),
            '/middle': ('middle', '<body style="margin:12px">'
                        f'<iframe src="{inner}/inner?run={run}" sandbox="{SANDBOX}" '
                        'style="width:380px;height:150px;border:0"></iframe>'),
            '/inner': ('inner', INNER)}
        if url.path not in bodies:
            self.send_error(404)
            return
        role, body = bodies[url.path]
        self.reply(f'<!doctype html><html data-role={role}><title>{run}</title>{body}<script>{COMMON}</script></html>')

    def do_POST(self):
        item = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        with self.lock:
            if self.path == '/event':
                self.events.append(item)
            else:
                self.rects[item['run']] = item
        self.reply('{}', 'application/json')


class DevTools:
    """The few WebSocket and protocol pieces this test needs."""
    def __init__(self, url):
        host, path = url.removeprefix('ws://').split('/', 1)
        name, port = host.split(':')
        self.socket = socket.create_connection((name, int(port)), timeout=20)
        self.buffer, self.next_id = b'', 0
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((f'GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n'
                             f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                             'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        while b'\r\n\r\n' not in self.buffer:
            self.buffer += self.socket.recv(4096)
        self.buffer = self.buffer.split(b'\r\n\r\n', 1)[1]

    def take(self, count):
        while len(self.buffer) < count:
            data = self.socket.recv(65536)
            if not data:
                raise ConnectionError('the engine closed its connection')
            self.buffer += data
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def receive(self):
        message = b''
        while True:
            first, size = self.take(2)
            size &= 127
            if size > 125:
                size = struct.unpack('!H' if size == 126 else '!Q', self.take(2 if size == 126 else 8))[0]
            message += self.take(size)
            if first & 128:
                return json.loads(message)

    def call(self, method, params=None, session=None):
        self.next_id += 1
        message = {'id': self.next_id, 'method': method, 'params': params or {}}
        if session:
            message['sessionId'] = session
        data, mask = json.dumps(message).encode(), os.urandom(4)
        size = (bytes([128 | len(data)]) if len(data) < 126 else b'\xfe' + struct.pack('!H', len(data)))
        self.socket.sendall(b'\x81' + size + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))
        while True:
            reply = self.receive()
            if reply.get('id') == self.next_id:
                if 'error' in reply:
                    raise RuntimeError(f"{method}: {reply['error']['message']}")
                return reply['result']


def until(ready, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = ready()
        if value:
            return value
        time.sleep(.05)
    return None


def start_bus(work, environment, processes, log):
    """A private session bus. The image has dbus-broker only, which takes a
    listening socket as systemd passes it: descriptor 3, and its own PID."""
    config = os.path.join(work, 'bus.conf')
    with open(config, 'w') as out:
        out.write('<busconfig><type>session</type><auth>EXTERNAL</auth><policy context="default">'
                  '<allow own="*"/><allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>')
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(os.path.join(work, 'bus'))
        listener.listen()
        descriptor = fcntl.fcntl(listener, fcntl.F_DUPFD, 10)
    try:
        processes.append(subprocess.Popen(
            ['bash', '-c', f'exec 3<&{descriptor} {descriptor}<&-; export LISTEN_PID=$$ LISTEN_FDS=1; exec "$@"', 'bus',
             'dbus-broker-launch', '--scope=user', '--config-file=' + config],
            env=environment, pass_fds=(descriptor,), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True))
    finally:
        os.close(descriptor)


class Page:
    """One page under the metrics Viola's host sets (page_input.py, flush_resize)."""
    def __init__(self, tools, target, run, scale, url=None):
        self.tools, self.run, self.target = tools, run, target
        self.session = tools.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
        self.call('Page.enable')
        self.call('Emulation.setFocusEmulationEnabled', {'enabled': True})   # the window has the focus
        self.emulate(scale)
        self.call('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 10})
        if url:
            self.call('Page.navigate', {'url': url})
        self.settle()

    def call(self, method, params=None):
        return self.tools.call(method, params, self.session)

    def emulate(self, scale):
        self.scale = scale
        self.call('Emulation.setDeviceMetricsOverride', {
            'width': WIDTH, 'height': HEIGHT, 'deviceScaleFactor': scale, 'scale': scale, 'mobile': False,
            'screenWidth': WIDTH, 'screenHeight': HEIGHT, 'dontSetVisibleSize': True})
        self.call('Emulation.setVisibleSize', {'width': round(WIDTH * scale), 'height': round(HEIGHT * scale)})

    def settle(self):
        if not until(lambda: 'inner.pad' in self.state()['rects'], 30):
            raise RuntimeError('the nested frames did not load')
        # The engine can leave a page that holds its own site inside another
        # site's frame at ratio 1; input must be right there too.
        if not until(lambda: abs(self.state()['dpr'] - self.scale) < .01, 8) and not self.run.endswith('own'):
            raise RuntimeError(f"the page stayed at scale {self.state()['dpr']:g}, not {self.scale:g}")
        time.sleep(.6)

    def set_scale(self, scale):
        self.emulate(scale)
        self.settle()

    def state(self):
        with Site.lock:
            return Site.rects.get(self.run, {'rects': {}})

    def point(self, name, along=.5):
        left, top, width, height = self.state()['rects'][name]
        return {'x': (left + width * along) * self.scale, 'y': (top + height / 2) * self.scale}

    def mouse(self, kind, name, button='left', held=True, along=.5, **more):
        self.call('Input.dispatchMouseEvent', {'type': kind, **self.point(name, along), 'clickCount': 1,
            'button': button, 'buttons': {'left': 1, 'right': 2, 'none': 0}[button] if held else 0, **more})

    def click(self, name, button='left', **more):
        self.mouse('mouseMoved', name, 'none', **more)
        self.mouse('mousePressed', name, button, **more)
        self.mouse('mouseReleased', name, button, held=False, **more)

    def tap(self, name):
        self.call('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'id': 1, **self.point(name)}]})
        self.call('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

    def key(self, key, code, modifiers=0):
        for kind in ('rawKeyDown', 'keyUp'):
            self.call('Input.dispatchKeyEvent', {'type': kind, 'key': key, 'code': key,
                                                 'windowsVirtualKeyCode': code, 'modifiers': modifiers})

    def seen(self, act, wanted):
        """Run act; '' if an event matching wanted arrives, else what did."""
        with Site.lock:
            start = len(Site.events)

        def arrived():
            with Site.lock:
                return [event for event in Site.events[start:] if event['run'] == self.run]
        act()
        if until(lambda: any(all(event.get(k) == v for k, v in wanted.items()) for event in arrived()), 3):
            return ''
        return 'got ' + (' '.join(f"{e['role']}:{e['t']}@{e['id']}" for e in arrived()[:8]) or 'nothing')


def drag(page):
    page.mouse('mouseMoved', 'inner.pad', 'none', along=.2)
    page.mouse('mousePressed', 'inner.pad', along=.2)
    for along in (.4, .6, .8):
        page.mouse('mouseMoved', 'inner.pad', along=along)
    page.mouse('mouseReleased', 'inner.pad', held=False, along=.8)


def drop(page, name):
    # What the host sends for a file dropped on the page.
    data = {'items': [{'mimeType': 'text/plain', 'data': 'ab'}], 'dragOperationsMask': 1}
    for kind in ('dragEnter', 'dragOver', 'drop'):
        page.call('Input.dispatchDragEvent', {'type': kind, **page.point(name), 'data': data})


def choose(page):
    # Closing the list with the keyboard works whoever draws it.
    page.key('ArrowDown', 40)
    page.key('Enter', 13)


def checks(page):
    frame = {'role': 'inner'}
    yield 'the page around it: mouse', page.seen(lambda: page.click('top.next'), {'role': 'top', 't': 'click', 'id': 'next'})
    yield 'the page around it: touch', page.seen(lambda: page.tap('top.next'), {'role': 'top', 't': 'click', 'id': 'next'})
    yield 'the page around it: drop', page.seen(lambda: drop(page, 'top.next'), {'role': 'top', 't': 'drop', 'id': 'next'})
    for name in ('box', 'go'):
        wanted = frame | {'t': 'click', 'id': name}
        yield f'mouse {name}', page.seen(lambda: page.click('inner.' + name), wanted)
        yield f'touch {name}', page.seen(lambda: page.tap('inner.' + name), wanted)
        yield f'pen {name}', page.seen(lambda: page.click('inner.' + name, pointerType='pen'), wanted | {'p': 'pen'})
    yield 'right click', page.seen(lambda: page.click('inner.pad', 'right'), frame | {'t': 'contextmenu', 'id': 'pad'})
    page.key('Escape', 27)
    yield 'wheel', page.seen(lambda: page.mouse('mouseWheel', 'inner.pad', 'none', deltaX=0, deltaY=30),
                             frame | {'t': 'wheel', 'id': 'pad'})
    yield 'drag', page.seen(lambda: drag(page), frame | {'t': 'drag', 'id': 'pad'})
    yield 'drop', page.seen(lambda: drop(page, 'inner.pad'), frame | {'t': 'drop', 'id': 'pad'})
    yield 'typed text', page.seen(lambda: (page.click('inner.text'), page.call('Input.insertText', {'text': 'ab'})),
                                  frame | {'t': 'input', 'id': 'text', 'v': 'ab'})
    page.click('top.name')
    page.key('Tab', 9)
    yield 'Tab into the frame', page.seen(lambda: page.key('Tab', 9), frame | {'t': 'focusin', 'id': 'box'})
    yield 'Tab within it', page.seen(lambda: page.key('Tab', 9), frame | {'t': 'focusin', 'id': 'go'})
    yield 'Shift+Tab', page.seen(lambda: page.key('Tab', 9, 8), frame | {'t': 'focusin', 'id': 'box'})
    yield 'Shift+Tab out of it', page.seen(lambda: page.key('Tab', 9, 8), {'role': 'top', 't': 'focusin', 'id': 'next'})
    yield 'Tab after a click in it', page.seen(lambda: (page.click('inner.box'), page.key('Tab', 9)),
                                               frame | {'t': 'focusin', 'id': 'go'})
    yield 'select', page.seen(lambda: page.click('inner.pick'), frame | {'t': 'mousedown', 'id': 'pick'})
    yield 'select a choice', page.seen(lambda: choose(page), frame | {'t': 'change', 'id': 'pick', 'v': 'two'})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--engine', required=True, help='the engine, or a command that starts it')
    parser.add_argument('--scales', default='1,1.25,1.5,2')
    args = parser.parse_args()
    scales = [float(value) for value in args.scales.split(',')]
    failed = []

    def emit(check, problem):
        print(json.dumps({'check': 'viola-frame-input: ' + check, 'result': 'fail' if problem else 'pass',
                          'detail': problem or 'reached the frame'}), flush=True)
        if problem:
            failed.append(check)

    for _ in range(3):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Site)
        Site.ports.append(server.server_port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    work = tempfile.mkdtemp(prefix='viola-frame-input-')
    runtime = os.environ.get('XDG_RUNTIME_DIR') or work
    environment = dict(os.environ, HOME=work, XDG_RUNTIME_DIR=runtime, GSETTINGS_BACKEND='memory',
                       WAYLAND_DISPLAY=f'viola-frame-input-{os.getpid()}',
                       DBUS_SESSION_BUS_ADDRESS=f'unix:path={work}/bus')
    environment.pop('DISPLAY', None)
    processes = []
    with open(os.path.join(work, 'log'), 'w+') as log:
        def start(*command):
            processes.append(subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=log,
                                              stderr=log, start_new_session=True))
        try:
            start_bus(work, environment, processes, log)
            start('mutter', '--headless', '--wayland', '--no-x11', '--virtual-monitor=1920x1200',
                  '--wayland-display=' + environment['WAYLAND_DISPLAY'])
            until(lambda: os.path.exists(os.path.join(runtime, environment['WAYLAND_DISPLAY'])), 60)
            # The engine names its DevTools port in the profile; the flags that
            # shape input and output are the host's (engine_pipe.py).
            start(*shlex.split(args.engine), '--remote-debugging-port=0', '--user-data-dir=' + work + '/profile',
                  '--ozone-platform=wayland', '--gtk-version=3', '--no-first-run', '--disable-default-apps',
                  '--use-angle=gl', '--force-device-scale-factor=1', '--password-store=basic',
                  '--disable-features=Vulkan,WaylandWpColorManagerV1', 'about:blank')
            port = until(lambda: os.path.exists(work + '/profile/DevToolsActivePort')
                         and open(work + '/profile/DevToolsActivePort').read().split('\n')[0], 90)
            if not port:
                raise RuntimeError('the engine did not start')
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/version', timeout=20) as answer:
                tools = DevTools(json.load(answer)['webSocketDebuggerUrl'])

            def open_page(run, scale, **more):
                target = tools.call('Target.createTarget', {'url': 'about:blank', 'newWindow': True, **more})
                return Page(tools, target['targetId'], run, scale,
                            f'http://top.localhost:{Site.ports[0]}/page?run={run}')

            def run_checks(where, page):
                for check, problem in checks(page):
                    emit(f'{where}: {check}', problem)

            def nested(scale):
                page = open_page(f's{scale}', scale)
                for check, problem in checks(page):
                    emit(f'scale {scale:g}: {check}', problem)

            def press(where, page):
                for name, act in (('mouse', page.click), ('touch', page.tap)):
                    emit(f'{where}: {name}', page.seen(lambda: act('inner.go'),
                                                       {'role': 'inner', 't': 'click', 'id': 'go'}))

            def own_site(scale):
                press(f"scale {scale:g}: the page's own site inside another site's frame",
                      open_page(f's{scale}-own', scale))
                press(f"scale {scale:g}: another site inside a frame of the page's own site",
                      open_page(f's{scale}-wrap', scale))

            def moved_and_popup():
                # A window moved to another monitor, or a changed display scale.
                page = open_page('moved', scales[0])
                for scale in scales[1:] + scales[:1]:
                    page.set_scale(scale)
                    press(f'changed to scale {scale:g}', page)
                page.click('top.open')
                popup = until(lambda: next((t['targetId'] for t in tools.call('Target.getTargets')['targetInfos']
                                            if 'moved-popup' in t['url']), None), 20)
                if not popup:
                    raise RuntimeError('the popup did not open')
                for check, problem in checks(Page(tools, popup, 'moved-popup', scales[-1])):
                    emit(f'popup window: {check}', problem)

            def private():
                context = tools.call('Target.createBrowserContext')['browserContextId']
                for check, problem in checks(open_page('private', scales[-1], browserContextId=context)):
                    emit(f'private window: {check}', problem)

            for scenario, *values in ([(nested, s) for s in scales] + [(own_site, s) for s in scales]
                                      + [(moved_and_popup,), (private,)]):
                try:
                    scenario(*values)
                except RuntimeError as error:
                    emit(' '.join([scenario.__name__, *map(str, values)]), str(error))
                for info in tools.call('Target.getTargets')['targetInfos']:
                    if 'run=' in info['url'] and info['type'] == 'page':
                        tools.call('Target.closeTarget', {'targetId': info['targetId']})
        except (RuntimeError, OSError) as error:
            emit('run', f'{type(error).__name__}: {error}')
            log.seek(0)
            sys.stderr.write(log.read()[-4000:])
        finally:
            for process in reversed(processes):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            shutil.rmtree(work, ignore_errors=True)
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
