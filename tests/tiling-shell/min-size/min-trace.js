// SPDX-License-Identifier: Apache-2.0
// X11 windows whose minimum size is larger than their tile: a headless GNOME
// Shell trace.
//   gnome-shell --headless --virtual-monitor 1920x1200 --automation-script=min-trace.js
// Each client is opened MIN_TRACE_N times. Before each launch it is tiled
// while its minimum still fits (window memory learns the tile); then it opens
// with a minimum width larger than the tile, so placing it there would ask it
// for less than it can take. After each
// launch the window must not be left with Xwayland commits frozen
// (_XWAYLAND_ALLOW_COMMITS 0 on the window or its frame), must keep drawing
// (its actor is damaged while the pointer crosses it and while it animates
// itself), and Tiling Shell must not have asked it for less than its minimum.
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Clutter from 'gi://Clutter';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OUT = GLib.getenv('WM_OUT') ?? '/wm/out';
const HERE = GLib.getenv('MIN_TRACE_DIR') ?? '/wm/min';
const UUID = 'tilingshell@ferrarodomenico.com';
const ONLY = (GLib.getenv('MIN_TRACE_ONLY') ?? '').split(',').filter(Boolean);
const N = Number(GLib.getenv('MIN_TRACE_N') ?? '20');
// Larger than half of the 1920 px monitor, so the left half is too narrow.
const MIN_W = 1100, MIN_H = 500;

const results = [];
const summary = [];
let ext, mem, pointer;

const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
const log = msg => console.log(`[mintrace] ${msg}`);
function check(name, ok, detail = '') {
    results.push({name, ok: !!ok, detail});
    log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`);
}
async function until(fn, ms = 8000, label = 'condition') {
    const end = Date.now() + ms;
    while (Date.now() < end) {
        const v = fn();
        if (v)
            return v;
        await sleep(20);
    }
    log(`timeout waiting for ${label}`);
    return null;
}
const frameOf = w => { const r = w.get_frame_rect(); return [r.x, r.y, r.width, r.height]; };
const xidOf = w => (w.get_description().match(/0x[0-9a-f]+/i) ?? [null])[0];
const display = () => GLib.getenv('DISPLAY') ?? ':0';

function refresh() {
    ext = Main.extensionManager.lookup(UUID)?.stateObj;
    mem = ext?._lumaWindowMemory ?? mem;
    return mem;
}

function spawn(argv, env = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE});
    launcher.setenv('DISPLAY', display(), true);
    launcher.setenv('NO_AT_BRIDGE', '1', true);
    launcher.unsetenv('WAYLAND_DISPLAY');
    for (const [k, v] of Object.entries(env))
        launcher.setenv(k, v, true);
    return launcher.spawnv(argv);
}

function output(argv) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE});
    launcher.setenv('DISPLAY', display(), true);
    const proc = launcher.spawnv(argv);
    return new Promise(resolve => proc.communicate_utf8_async(null, null, (p, res) => {
        try {
            const [, out] = p.communicate_utf8_finish(res);
            resolve((out ?? '').trim());
        } catch (e) {
            resolve(`error ${e}`);
        }
    }));
}

// Every size Tiling Shell or window memory asks a window for, as seen by
// Mutter's move_resize_frame, with the window's width at that moment. A
// request narrower than the window's minimum is counted once Mutter knows the
// minimum (the window is at least that wide; every client opens narrower than
// its minimum before it has one). The frame's minimum is the client minimum
// plus its borders.
function watchRequests(win, record) {
    const orig = win.move_resize_frame;
    win.move_resize_frame = function (user, x, y, w, h) {
        record.push([x, y, w, h, this.get_frame_rect().width]);
        return orig.call(this, user, x, y, w, h);
    };
}

async function moveAcross(win) {
    const [x, y, w, h] = frameOf(win);
    for (let i = 0; i < 8; i++) {
        pointer.notify_absolute_motion(GLib.get_monotonic_time(), x + w * (0.2 + 0.08 * i), y + h * (0.3 + 0.05 * (i % 3)));
        await sleep(120);
    }
}

async function measure(win) {
    const actor = win.get_compositor_private();
    let damaged = 0;
    const id = actor.connect('damaged', () => damaged++);
    await moveAcross(win);
    await sleep(600);
    actor.disconnect(id);
    const allow = await output(['python3', `${HERE}/minclient.py`, '--allow', xidOf(win)]);
    const frozen = /=0\b/.test(allow);
    const shellFrozen = !!actor.__animationInfo?.frozen;
    let afterShellThaw = null;
    // Evidence: a window left frozen by the Shell's size change animation
    // draws again once that freeze is released.
    if (frozen && shellFrozen) {
        Main.wm._clearAnimationInfo(actor);
        await sleep(300);
        afterShellThaw = await output(['python3', `${HERE}/minclient.py`, '--allow', xidOf(win)]);
    }
    return {damaged, allow, frozen, shellFrozen, afterShellThaw, frame: frameOf(win)};
}

function findWindow(client) {
    return global.display.list_all_windows().find(w => client.match(w) &&
        w.get_window_type() === Meta.WindowType.NORMAL && !w.get_transient_for());
}

async function closeWindow(proc, win) {
    proc.send_signal(15);
    await until(() => !win || !global.display.list_all_windows().includes(win), 8000, 'window closed');
    await sleep(300);
}

// The person tiles the window into its tile while it still fits: its
// minimum is small then, as when an app later grows its minimum (a new
// version, a larger font, a scale change). Window memory learns the tile.
async function learn(client, Tile, manager, setLearning) {
    setLearning(true);
    const proc = spawn(client.argv(400, 300), client.env);
    const win = await until(() => findWindow(client), 30000, `${client.label} learning window`);
    if (!win) {
        proc.force_exit();
        setLearning(false);
        return false;
    }
    await until(() => mem._windows.get(win)?.mapped, 15000, `${client.label} mapped`);
    await sleep(600);
    mem.touch(win, 'test-window-menu');
    manager.onTileFromWindowMenu(new Tile({...client.tile, groups: []}), win);
    await sleep(mem.timing.dwell + mem.timing.settle + 800);
    await closeWindow(proc, win);
    setLearning(false);
    return true;
}

async function runClient(client, Tile) {
    const manager = ext._tilingManagers[0];
    // Clients without a minimum of their own get one the moment Mutter
    // manages them; Mutter learns it a moment later.
    let learning = false;
    const created = global.display.connect('window-created', (_d, w) => {
        if (client.setMin && !learning && client.match(w))
            GLib.spawn_command_line_sync(`env DISPLAY=${display()} python3 ${HERE}/minclient.py --set-min ${xidOf(w)} ${MIN_W} ${MIN_H}`);
    });
    try {
        let frozen = 0, still = 0, asksBelow = 0, refused = 0;
        const runs = [];
        for (let i = 0; i < N; i++) {
            if (!await learn(client, Tile, manager, v => (learning = v))) {
                check(`${client.label}: learning run ${i} opened`, false);
                continue;
            }
            const asks = [];
            const ready = global.display.connect('window-created', (_d, w) => {
                if (client.match(w))
                    watchRequests(w, asks);
            });
            const proc = spawn(client.argv(MIN_W, MIN_H), client.env);
            const win = await until(() => findWindow(client), 30000, `${client.label} window ${i}`);
            global.display.disconnect(ready);
            if (!win) {
                check(`${client.label}: launch ${i} opened`, false);
                proc.force_exit();
                continue;
            }
            await until(() => mem._windows.get(win)?.mapped && win.get_compositor_private()?.opacity === 255, 8000, `${client.label} shown ${i}`);
            // The tile hold checks and re-asks for up to ~1 s after it is shown.
            await sleep(1800);
            const m = await measure(win);
            const minW = client.minFrameW(win);
            const below = asks.filter(r => r[2] < minW && r[4] >= minW).length;
            if (m.frozen)
                frozen++;
            if (m.damaged === 0)
                still++;
            asksBelow += below;
            if (below)
                refused++;
            runs.push({...m, asks, below});
            log(`${client.label} #${i}: ${m.frame} ${m.allow} damage=${m.damaged} shellFrozen=${m.shellFrozen}${m.afterShellThaw ? ` (after the Shell's thaw: ${m.afterShellThaw})` : ''} asks=${asks.map(r => `${r[2]}x${r[3]}`).join(',') || '-'}`);
            await closeWindow(proc, win);
        }
        summary.push({client: client.key, label: client.label, n: N, frozen, still, asksBelow, launchesAskedBelow: refused, runs});
        log(`${client.label}: ${frozen}/${N} frozen, ${still}/${N} not drawing, ${asksBelow} asks below the minimum in ${refused} launches`);
        check(`${client.label}: no window left with commits frozen`, frozen === 0, `${frozen}/${N}`);
        check(`${client.label}: every window keeps drawing`, still === 0, `${still}/${N}`);
        check(`${client.label}: never asked for less than its minimum`, asksBelow === 0, `${asksBelow} asks in ${refused}/${N} launches`);
    } finally {
        global.display.disconnect(created);
    }
}

async function main() {
    await until(() => refresh() && mem._stable, 20000, 'window memory ready');
    if (!mem) {
        check('window memory is running', false);
        return;
    }
    mem.constructor.testHooks = {timing: {settle: 300, stable: 800, quiet: 300, dwell: 800, save: 5000}};
    Object.assign(mem.timing, mem.constructor.testHooks.timing);
    pointer = Clutter.get_default_backend().get_default_seat().create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
    const Tile = (await import(`file://${ext.path}/components/layout/Tile.js`)).default;
    // Frame minimum: the client minimum plus what the frame adds around it.
    const fromHints = w => {
        const f = w.get_frame_rect();
        const client = w.frame_rect_to_client_rect(f);
        return MIN_W + (f.width - client.width);
    };
    const LEFT = {x: 0, y: 0, width: 0.5, height: 1}, RIGHT = {x: 0.5, y: 0, width: 0.5, height: 1};
    const x11 = w => w.get_client_type() === Meta.WindowClientType.X11;
    const clients = [
        {key: 'xlib', label: 'Xlib client with a minimum size',
            argv: (mw, mh) => ['python3', `${HERE}/minclient.py`, 'XMinSize', '1200', '800', `${mw}`, `${mh}`],
            match: w => x11(w) && w.get_wm_class() === 'XMinSize', minFrameW: fromHints, tile: LEFT},
        {key: 'xlib-right', label: 'Xlib client with a minimum size, right tile',
            argv: (mw, mh) => ['python3', `${HERE}/minclient.py`, 'XMinRight', '1200', '800', `${mw}`, `${mh}`],
            match: w => x11(w) && w.get_wm_class() === 'XMinRight', minFrameW: fromHints, tile: RIGHT},
        {key: 'gtk3', label: 'GTK 3 (X11) with a size request',
            argv: (mw, mh) => ['python3', `${HERE}/gtk3app.py`, 'GtkMinSize', `${mw}`, `${mh}`], env: {GDK_BACKEND: 'x11'},
            match: w => x11(w) && /gtkminsize/i.test(`${w.get_wm_class()} ${w.get_wm_class_instance()}`),
            // GTK's own minimum includes its client-side shadows.
            minFrameW: () => MIN_W, tile: LEFT},
        {key: 'xterm', label: 'xterm with a minimum size', setMin: true,
            argv: () => ['xterm', '-class', 'XTermMin', '-geometry', '100x40', '-e', 'sh', '-c', 'i=0; while :; do i=$((i+1)); echo tick $i; sleep 0.3; done'],
            match: w => x11(w) && w.get_wm_class() === 'XTermMin', minFrameW: fromHints, tile: LEFT},
        {key: 'xeyes', label: 'xeyes with a minimum size', setMin: true,
            argv: () => ['xeyes', '-geometry', '800x600'],
            match: w => x11(w) && /xeyes/i.test(`${w.get_wm_class()}`), minFrameW: fromHints, tile: LEFT},
    ];
    for (const client of clients) {
        if (ONLY.length && !ONLY.includes(client.key))
            continue;
        try {
            await runClient(client, Tile);
        } catch (e) {
            check(`${client.label}: ran`, false, `${e}\n${e.stack}`);
        }
    }
}

function finish() {
    const failed = results.filter(r => !r.ok);
    try {
        GLib.file_set_contents(`${OUT}/min-trace.json`, JSON.stringify({summary, results}, null, 1));
    } catch (e) {
        log(`could not write results: ${e}`);
    }
    if (!results.length)
        log('FAIL nothing was checked');
    log(`DONE ${results.length - failed.length}/${results.length} passed`);
    global.context.terminate();
}

export function init() {
    GLib.mkdir_with_parents(OUT, 0o755);
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 6000, () => {
        main().catch(e => check('trace ran', false, `${e}\n${e.stack}`)).finally(finish);
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
