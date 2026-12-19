# SPDX-License-Identifier: Apache-2.0
"""Drives the sessions for run.sh."""
import os
import signal
import subprocess
import sys
import time

from gi.repository import Gio, GLib

OUT = sys.argv[1]
MONITORS = os.path.join(os.environ['XDG_CONFIG_HOME'], 'monitors.xml')
PANEL, OTHER = (2880, 1800), (1920, 1080)
VERIFY, TEMPORARY, PERSISTENT = 0, 1, 2
DISPLAY_CONFIG = ('org.gnome.Mutter.DisplayConfig',
                  '/org/gnome/Mutter/DisplayConfig',
                  'org.gnome.Mutter.DisplayConfig')
CAST = 'org.gnome.Mutter.ScreenCast'

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
failures = 0


def call(name, path, interface, method, args=None):
    return bus.call_sync(name, path, interface, method, args, None,
                         Gio.DBusCallFlags.NONE, 30000, None).unpack()


def run_loop(seconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(int(seconds * 1000), loop.quit)
    loop.run()


def wait_for(condition, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if condition():
                return True
        except GLib.Error:
            pass
        run_loop(0.2)
    return False


def check(name, actual, expected):
    global failures
    ok = actual == expected
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'} {name}" + ('' if ok else f': {actual}, not {expected}'),
          flush=True)


def state():
    """Every display: its current mode's size, position and scale."""
    _serial, monitors, logical, _properties = call(*DISPLAY_CONFIG, 'GetCurrentState')
    sizes = {m[0][0]: next(((x[1], x[2]) for x in m[1] if x[6].get('is-current')), None)
             for m in monitors}
    return sorted((x, y, round(scale, 2), sizes[specs[0][0]])
                  for x, y, scale, _transform, _primary, specs, _props in logical)


def apply_panel_scale(method, scale):
    serial, monitors, _logical, _properties = call(*DISPLAY_CONFIG, 'GetCurrentState')
    (connector, *_spec), modes, _props = monitors[0]
    mode = next(m for m in modes if m[6].get('is-current'))
    scale = min(mode[5], key=lambda s: abs(s - scale))
    call(*DISPLAY_CONFIG, 'ApplyMonitorsConfig',
         GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
                      (serial, method, [(0, 0, scale, 0, True, [(connector, mode[0], {})])], {})))


def primary():
    """The connector of the primary display."""
    _serial, _monitors, logical, _properties = call(*DISPLAY_CONFIG, 'GetCurrentState')
    return next(specs[0][0] for _x, _y, _s, _t, is_primary, specs, _p in logical if is_primary)


def make_primary(connector):
    """Keep the displays as they are, with another primary one, as Settings does."""
    serial, monitors, logical, _properties = call(*DISPLAY_CONFIG, 'GetCurrentState')
    modes = {m[0][0]: next(x[0] for x in m[1] if x[6].get('is-current')) for m in monitors}
    call(*DISPLAY_CONFIG, 'ApplyMonitorsConfig',
         GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
                      (serial, PERSISTENT,
                       [(x, y, scale, transform, specs[0][0] == connector,
                         [(specs[0][0], modes[specs[0][0]], {})])
                        for x, y, scale, transform, _p, specs, _props in logical], {})))
    subprocess.run(['gdbus', 'call', '--session', '-d', 'org.gnome.Shell',
                    '-o', '/org/gnome/Shell', '-m', 'org.gnome.Shell.Eval',
                    'global.window_manager.complete_display_change(true)'],
                   stdout=subprocess.DEVNULL, check=True)


class Session:
    def __init__(self, name, *sizes):
        args = [a for w, h in sizes for a in ('--virtual-monitor', f'{w}x{h}')]
        self.log = open(f'{OUT}/{name}.log', 'w')
        self.shell = subprocess.Popen(['gnome-shell', '--headless', '--unsafe-mode', *args],
                                      stdout=self.log, stderr=self.log)
        assert wait_for(lambda: call('org.gnome.Shell', '/org/gnome/Shell',
                                     'org.freedesktop.DBus.Properties', 'Get',
                                     GLib.Variant('(ss)', ('org.gnome.Shell', 'ShellVersion')))), name
        run_loop(4)

    def screenshot(self, name):
        call('org.gnome.Shell.Screenshot', '/org/gnome/Shell/Screenshot',
             'org.gnome.Shell.Screenshot', 'Screenshot',
             GLib.Variant('(bbs)', (False, False, f'{OUT}/{name}.png')))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.shell.send_signal(signal.SIGTERM)
        try:
            self.shell.wait(10)
        except subprocess.TimeoutExpired:
            self.shell.kill()
            self.shell.wait()
        self.log.close()


class PluggedDisplay:
    """A virtual monitor for as long as someone records it."""

    def __init__(self, width, height):
        self.session, = call(CAST, '/org/gnome/Mutter/ScreenCast', CAST, 'CreateSession',
                             GLib.Variant('(a{sv})', ({},)))
        stream, = call(CAST, self.session, f'{CAST}.Session', 'RecordVirtual',
                       GLib.Variant('(a{sv})', ({},)))
        nodes = []
        bus.signal_subscribe(CAST, f'{CAST}.Stream', 'PipeWireStreamAdded', stream, None,
                             Gio.DBusSignalFlags.NONE,
                             lambda *args: nodes.append(args[5].unpack()[0]))
        call(CAST, self.session, f'{CAST}.Session', 'Start')
        assert wait_for(lambda: nodes), 'no stream'
        self.viewer = subprocess.Popen(
            ['gst-launch-1.0', '-q', 'pipewiresrc', f'path={nodes[0]}', '!',
             f'video/x-raw,width={width},height={height},max-framerate=30/1', '!', 'fakesink'],
            stdout=open(f'{OUT}/viewer.log', 'w'), stderr=subprocess.STDOUT)

    def unplug(self):
        call(CAST, self.session, f'{CAST}.Session', 'Stop')
        self.viewer.terminate()
        self.viewer.wait()


def main():
    services = [subprocess.Popen([name], stdout=open(f'{OUT}/{name}.log', 'w'),
                                 stderr=subprocess.STDOUT)
                for name in ('pipewire', 'wireplumber')]
    time.sleep(1)

    # What Settings does for Apply and Keep, with no window of it focused.
    with Session('keep', PANEL) as session:
        check('first start', state(), [(0, 0, 1.0, PANEL)])
        apply_panel_scale(TEMPORARY, 1.5)
        run_loop(1)
        apply_panel_scale(PERSISTENT, 1.5)
        run_loop(2)
        session.screenshot('1-after-keep')
        run_loop(24)
        check('kept without an answer', state(), [(0, 0, 1.5, PANEL)])
    saved = os.path.exists(MONITORS)
    check('monitors.xml written', saved, True)
    if not saved:
        # Go on with what should have been there.
        with Session('seed', PANEL):
            apply_panel_scale(PERSISTENT, 1.5)
            subprocess.run(['gdbus', 'call', '--session', '-d', 'org.gnome.Shell',
                            '-o', '/org/gnome/Shell', '-m', 'org.gnome.Shell.Eval',
                            'global.window_manager.complete_display_change(true)'],
                           stdout=subprocess.DEVNULL, check=True)
            assert wait_for(lambda: os.path.exists(MONITORS)), 'could not save'

    with Session('plug', PANEL) as session:
        check('next start', state(), [(0, 0, 1.5, PANEL)])
        display = PluggedDisplay(*OTHER)
        wait_for(lambda: len(state()) == 2)
        run_loop(3)
        check('unknown display plugged in', state(),
              [(0, 0, 1.5, PANEL), (1920, 0, 1.0, OTHER)])
        session.screenshot('2-plugged')
        display.unplug()
        wait_for(lambda: len(state()) == 1)
        check('unplugged', state(), [(0, 0, 1.5, PANEL)])

    with Session('start-with-both', PANEL, OTHER) as session:
        check('start with another display', state(),
              [(0, 0, 1.5, PANEL), (1920, 0, 1.0, OTHER)])
        session.screenshot('3-start-with-both')

    # The other display made the primary one, then unplugged and plugged in again.
    with Session('primary', PANEL, OTHER) as session:
        check('panel primary at first', primary(), 'Meta-0')
        make_primary('Meta-1')
        run_loop(2)
        check('other display made primary', primary(), 'Meta-1')
    with Session('primary-unplugged', PANEL):
        check('panel primary alone', primary(), 'Meta-0')
    with Session('primary-replugged', PANEL, OTHER) as session:
        check('primary after plugging in again', primary(), 'Meta-1')
        session.screenshot('4-primary-replugged')

    for service in services:
        service.terminate()
    print(f'{failures} failed')
    return failures


sys.exit(main())
