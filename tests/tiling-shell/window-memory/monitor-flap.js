// SPDX-License-Identifier: Apache-2.0
// A monitor whose link comes and goes, inside a headless Shell with an X11 and
// a Wayland window placed on it: run.sh with WM_SCRIPT=/wm/test/monitor-flap.js.
// The monitor is replaced in random order by itself, by another mode without an
// EDID ("Unknown Display") and by nothing, 100 ms to 3 s apart, and Xwayland is
// killed on the way (WM_USER_UNIT=1). FLAP_SEED and FLAP_CHANGES choose another run.

import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import MetaTest from 'gi://MetaTest';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const UUID = 'tilingshell@ferrarodomenico.com';
const OUT = GLib.getenv('WM_OUT') ?? '/wm/out';
const CHANGES = Number(GLib.getenv('FLAP_CHANGES') ?? 60);
const WIDE = '3440x1440';
const UNKNOWN = '1024x768';
const APP = 'org.projectluma.Viola';
const results = [];
const procs = [];
let seed = Number(GLib.getenv('FLAP_SEED') ?? 49);
let monitor = null;
let mem;

const log = msg => console.log(`[wmtest] ${msg}`);
const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));

function check(name, ok, detail = '') {
    results.push(!!ok);
    log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`);
}

async function until(fn, ms) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
        const v = fn();
        if (v)
            return v;
        await sleep(50);
    }
    return null;
}

// The same order for the same seed.
function random() {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed / 2147483648;
}

function plug(size) {
    monitor?.destroy();
    monitor = null;
    if (size)
        monitor = MetaTest.TestMonitor.new(global.context, ...size.split('x').map(Number), 60.0);
}

function spawn(argv) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    launcher.setenv('GDK_BACKEND', 'wayland', true);
    launcher.setenv('GSK_RENDERER', 'cairo', true);
    const proc = launcher.spawnv(argv);
    procs.push(proc);
    return proc;
}

const windows = () => global.display.list_all_windows().filter(w => w.get_window_type() === Meta.WindowType.NORMAL);
const isX11 = w => w.get_client_type() === Meta.WindowClientType.X11;
const x11 = () => windows().find(isX11);
const wayland = () => windows().find(w => !isX11(w));

async function work() {
    mem = await until(() => Main.extensionManager.lookup(UUID)?.stateObj?._lumaWindowMemory, 10000);
    check('Tiling Shell is running with window memory', !!mem);
    if (!mem)
        return;
    mem.constructor.testHooks = {
        monitorIdentity: (_m, g) => {
            if (g.width === 3440)
                return {vendor: 'TST', product: 'Wide', serial: '1'};
            return {vendor: '', product: '', serial: `${g.width}`};
        },
    };
    mem._monitorsCache = null;

    plug(WIDE);
    await sleep(500);
    await until(() => mem._stable && !mem._stableId, 10000);
    spawn(['python3', '/wm/test/app.py', APP, 'Viola', '#345']);
    spawn(['python3', '/wm/test/xclient.py', 'Xnotes', '100', '100', '640', '400']);
    check('an X11 and a Wayland window are open', await until(() => x11() && wayland(), 20000));

    await sleep(2000);

    // Tile both, as a person does.
    const Tile = (await import(`file://${Main.extensionManager.lookup(UUID).path}/components/layout/Tile.js`)).default;
    const wide = () => Main.layoutManager.monitors.findIndex(m => m.width === 3440);
    for (const [win, x] of [[wayland(), 0], [x11(), 0.5]]) {
        mem.touch(win, 'test-window-menu');
        win.move_to_monitor(wide());
        Main.extensionManager.lookup(UUID).stateObj._tilingManagers[wide()]
            .onTileFromWindowMenu(new Tile({x, y: 0, width: 0.5, height: 1, groups: []}), win);
        await sleep(2500);
    }
    const home = JSON.stringify(mem._placementOf(wayland(), mem._monitors()));
    check('the window is in its tile', JSON.parse(home)?.k === 'tile', home);

    // Every pass that puts a window somewhere, and the longest time the main
    // loop didn't come round.
    let passes = 0;
    const placeAll = mem._placeAll.bind(mem);
    mem._placeAll = (...args) => {
        const counts = placeAll(...args);
        if (counts.moved + counts.inside > 0)
            passes++;
        return counts;
    };
    let last = GLib.get_monotonic_time();
    let longest = 0;
    const beat = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 50, () => {
        const now = GLib.get_monotonic_time();
        longest = Math.max(longest, now - last);
        last = now;
        return GLib.SOURCE_CONTINUE;
    });

    const start = Date.now();
    let killed = false;
    for (let i = 0; i < CHANGES; i++) {
        plug([WIDE, UNKNOWN, UNKNOWN, null][Math.floor(random() * 4)]);
        if (i === Math.floor(CHANGES / 2)) {
            GLib.spawn_command_line_sync('pkill -KILL Xwayland');
            killed = true;
            wayland()?.activate(0);
        }
        await sleep(100 + random() * (i % 4 ? 900 : 2900));
    }
    const seconds = (Date.now() - start) / 1000;
    check('the X server was killed on the way', killed);
    check('windows are put back a few times, not with every change', passes <= 8, `${passes} passes in ${CHANGES} changes, ${seconds.toFixed(0)} s`);
    check('the main loop always came round', longest < 5e6, `${(longest / 1e3).toFixed(0)} ms at most`);

    plug(WIDE);
    await until(() => mem._stable && !mem._stableId, 15000);
    await sleep(1500);
    GLib.source_remove(beat);
    check('once the monitor stays, the window is back in its place',
        JSON.stringify(mem._placementOf(wayland(), mem._monitors())) === home,
        JSON.stringify(mem._placementOf(wayland(), mem._monitors())));

    spawn(['python3', '/wm/test/xclient.py', 'Xnotes', '100', '100', '640', '400']);
    check('X11 apps can be opened again', await until(x11, 20000));
}

export function init() {
    GLib.mkdir_with_parents(OUT, 0o755);
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 6000, () => {
        work().catch(e => check('scenario ran without errors', false, `${e}\n${e.stack}`)).finally(() => {
            log(`DONE ${results.filter(r => r).length}/${results.length} passed`);
            procs.forEach(p => p.send_signal(9));
            global.context.terminate();
        });
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
