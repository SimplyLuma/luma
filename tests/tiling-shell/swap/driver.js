// SPDX-License-Identifier: GPL-2.0-or-later
// Hold Super while dragging: two windows swap places. Real windows, a real
// pointer and keyboard (Clutter virtual devices), two monitors of different
// scale. Run by run.sh inside gnome-shell --automation-script.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const UUID = 'tilingshell@ferrarodomenico.com';
const env = (k, d) => GLib.getenv(k) ?? d;
const out = env('LUMA_SWAP_OUT', '/tmp'), app = env('LUMA_SWAP_APP', 'app.py');
const only = env('LUMA_SWAP_ONLY', '').split(',').filter(Boolean);
const results = [];
const usec = () => GLib.get_monotonic_time();
const pause = ms => new Promise(done => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { done(); return GLib.SOURCE_REMOVE; }));
const r4 = r => r ? [r.x, r.y, r.width, r.height] : null;
const same = (a, b, slack = 0) => a && b && a.every((v, i) => Math.abs(v - b[i]) <= slack);
const text = v => JSON.stringify(v);
let caseName = '';
const check = (name, ok, detail = '') => {
    results.push({name: `${caseName}: ${name}`, ok: !!ok, detail: ok ? '' : String(detail)});
    print(`${ok ? 'PASS' : 'FAIL'} ${caseName}: ${name}${ok ? '' : ` -- ${detail}`}`);
    return !!ok;
};
const equal = (name, got, want) => check(name, text(got) === text(want), `${text(got)}, not ${text(want)}`);
async function until(what, ms = 6000) {
    for (const end = usec() + ms * 1000; usec() < end; await pause(20)) {
        const value = what();
        if (value)
            return value;
    }
    return null;
}

const seat = Clutter.get_default_backend().get_default_seat();
const keyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
const pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
const key = (symbol, down) => keyboard.notify_keyval(usec(), symbol, down ? Clutter.KeyState.PRESSED : Clutter.KeyState.RELEASED);
const superKey = down => key(Clutter.KEY_Super_L, down);
const tap = async symbol => { key(symbol, true); await pause(40); key(symbol, false); await pause(40); };
const button = (down, which = Clutter.BUTTON_PRIMARY) => pointer.notify_button(usec(), which, down ? Clutter.ButtonState.PRESSED : Clutter.ButtonState.RELEASED);
let at = {x: 0, y: 0};
async function moveTo(x, y, steps = 10, ms = 12) {
    const from = {...at};
    for (let i = 1; i <= steps; i++) {
        at = {x: from.x + (x - from.x) * i / steps, y: from.y + (y - from.y) * i / steps};
        pointer.notify_absolute_motion(usec(), at.x, at.y);
        await pause(ms);
    }
    await pause(60);
}

let ext, swap, Tile, side, main;
const managerOf = monitor => ext._tilingManagers[monitor];
const middle = w => { const r = w.get_frame_rect(); return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)}; };
// Everything a window's place is made of.
const placeOf = w => ({
    frame: r4(w.get_frame_rect()), monitor: w.get_monitor(), maximized: w.maximizedHorizontally && w.maximizedVertically,
    tile: w.assignedTile ? r4(w.assignedTile).map(v => Math.round(v * 1e4) / 1e4) : null,
    floating: w.originalSize ? [w.originalSize.width, w.originalSize.height] : null,
});
async function settled(...windows) {
    let last = '', since = usec();
    for (const end = usec() + 8e6; usec() < end; await pause(30)) {
        const now = text(windows.map(w => [r4(w.get_frame_rect()), !!w.get_compositor_private()?.__animationInfo]));
        const moving = windows.some(w => { const a = w.get_compositor_private(); return a && (a.__animationInfo || a.translation_x || a.translation_y || a.scale_x !== 1); });
        if (now !== last || moving) {
            last = now;
            since = usec();
        } else if (usec() - since > 450e3) {
            return;
        }
    }
    check('windows come to rest', false, last + text(windows.map(w => { const a = w.get_compositor_private(); return a && [a.translation_x, a.translation_y, a.scale_x, a.scale_y]; })));
}

const open = [];
async function launch(kind, name, args = [], variables = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDOUT_SILENCE});
    launcher.setenv('GTK_A11Y', 'none', true);
    launcher.setenv('NO_AT_BRIDGE', '1', true);
    launcher.setenv('WAYLAND_DISPLAY', 'swap-test', true);
    launcher.setenv('QT_QPA_PLATFORM', 'wayland', true);
    for (const [k, v] of Object.entries(variables))
        launcher.setenv(k, v, true);
    if (Object.values(variables).some(v => v === 'x11' || v === 'xcb'))
        launcher.setenv('DISPLAY', GLib.getenv('DISPLAY') ?? ':0', true);
    const known = new Set(global.display.list_all_windows());
    const process = launcher.spawnv(kind === 'terminal' ? ['luma-terminal'] : ['/usr/bin/python3', app, kind, name, ...args]);
    const window = await until(() => global.display.list_all_windows().find(w => !known.has(w) && w.get_window_type() === Meta.WindowType.NORMAL && !w.get_transient_for() &&
        w.get_compositor_private()?.visible && w.get_frame_rect().width > 50), 15000);
    if (!window)
        throw new Error(`${name} did not open`);
    window._process = process;
    open.push(window);
    await settled(window);
    return window;
}
const x11 = {GDK_BACKEND: 'x11'};
async function closeAll() {
    for (const w of open.splice(0)) {
        w._process?.force_exit();
        if (w.get_compositor_private())
            await until(() => !w.get_compositor_private(), 5000);
    }
    await pause(150);
}

const L = {small: [0, 0, .3, .5], under: [0, .5, .3, .5], big: [.3, 0, .7, 1], left: [0, 0, .5, 1], right: [.5, 0, .5, 1]};
async function tile(window, name, monitor = main) {
    const [x, y, width, height] = L[name];
    if (window.get_monitor() !== monitor) {
        window.move_to_monitor(monitor);
        await settled(window);
    }
    managerOf(monitor)._easeWindowRectFromTile(new Tile({x, y, width, height, groups: []}), window);
    await settled(window);
}
async function float(window, x, y, width, height) {
    window.assignedTile = void 0;
    window.originalSize = void 0;
    window.move_resize_frame(true, x, y, width, height);
    await settled(window);
}

// Take a window by its title row and pull it a little, so the drag has begun.
async function grab(window, {x = null, y = null, held = false} = {}) {
    window.activate(global.get_current_time());
    await pause(120);
    const r = window.get_frame_rect();
    at = {x: x ?? r.x + Math.min(200, Math.round(r.width / 3)), y: y ?? r.y + 18};
    pointer.notify_absolute_motion(usec(), at.x, at.y);
    await pause(80);
    let dragging = false;
    const id = global.display.connect('grab-op-begin', () => (dragging = true));
    button(true);
    await pause(60);
    await moveTo(at.x + 12, at.y + 12, 4);
    if (!await until(() => dragging, 700) && !held) {
        const sprite = global.stage.get_context().get_backend().get_pointer_sprite(global.stage);
        window.begin_grab_op(Meta.GrabOp.MOVING, sprite, global.get_current_time(), null);
        await pause(30);
    }
    global.display.disconnect(id);
    if (!dragging)
        throw new Error(`no drag of ${window.title} began`);
}
async function drop(...windows) {
    button(false);
    await pause(40);
    superKey(false);
    await settled(...windows.filter(w => w.get_compositor_private()));
}
// The whole gesture: `window` onto the middle of `other`.
async function swapByDrag(window, other, point = middle(other)) {
    await grab(window);
    await moveTo(point.x, point.y);
    superKey(true);
    await pause(60);
    const target = swap._drag?.target;
    await drop(window, other);
    return target;
}
const zonesShown = () => ext._tilingManagers.some(m => [...m._workspaceTilingLayout.values()].some(l => l.showing) || m._selectedTilesPreview.showing);

// Swapping twice puts everything back, to the pixel.
async function thereAndBack(name, a, b, {exact = true} = {}) {
    await settled(a, b);
    const before = [placeOf(a), placeOf(b)];
    const target = await swapByDrag(a, b);
    check(`${name}: finds the other window`, target === b, target?.title);
    const after = [placeOf(a), placeOf(b)];
    if (exact) {
        check(`${name}: they exchange`, same(after[0].frame, before[1].frame) && same(after[1].frame, before[0].frame) &&
            [[0, 1], [1, 0]].every(([i, j]) => after[i].maximized || text(after[i].tile) === text(before[j].tile)) &&
            after[0].maximized === before[1].maximized && after[1].maximized === before[0].maximized, `${text(before)} became ${text(after)}`);
    }
    check(`${name}: the dragged one keeps the focus`, global.display.focus_window === a, global.display.focus_window?.title);
    for (const [w, place] of [[a, after[0]], [b, after[1]]]) {
        const area = Main.layoutManager.getWorkAreaForMonitor(place.monitor), [x, y, width, height] = place.frame;
        check(`${name}: ${w.title} is on the screen`, x >= area.x && y >= area.y && (x + width <= area.x + area.width || width > area.width) &&
            (y + height <= area.y + area.height || height > area.height), `${text(place.frame)} in ${text(r4(area))}`);
    }
    await swapByDrag(a, b);
    equal(`${name}: twice is as before`, [placeOf(a), placeOf(b)], before);
    return [before, after];
}

const cases = {
    async tiles() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        await thereAndBack('small and big', a, b);
        await thereAndBack('big and small', b, a);
        await tile(a, 'left');
        await tile(b, 'right');
        await thereAndBack('halves', a, b);
    },

    async look() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        const old = r4(a.get_frame_rect());
        await grab(a);
        const {x, y} = middle(b);
        await moveTo(x, y);
        check('the zones show without Super', zonesShown());
        // Pictures from the moment the key arrives (it takes its way through
        // the input thread, as a real one).
        const frames = [];
        const id = global.stage.connect('after-paint', () => swap._drag?.key.held && frames.push([swap._drag?.outline?.visible ?? false, swap._drag?.outline?.opacity ?? 0, zonesShown()]));
        superKey(true);
        await pause(250);
        global.stage.disconnect(id);
        check('the outline is in the first picture after Super', frames[0]?.[0] && frames[0][1] === 255, text(frames.slice(0, 4)));
        check('the zones are gone in that picture', frames[0]?.[2] === false, text(frames.slice(0, 4)));
        const {outline, goes} = swap._drag;
        equal('it surrounds the target', r4(outline), r4(b.get_frame_rect()));
        await until(() => same(r4(goes), old), 2000);
        equal('the other shows where the target goes', r4(goes), old);
        const order = global.windowGroup.get_children(), actor = a.get_compositor_private();
        check('both lie under the dragged window', order.indexOf(outline) < order.indexOf(actor) && order.indexOf(goes) < order.indexOf(actor) &&
            order.indexOf(outline) > order.indexOf(b.get_compositor_private()));
        // The cost of one picture of the drag in the Shell's own thread.
        const n = 2000, start = usec();
        for (let i = 0; i < n; i++)
            swap._look();
        const each = (usec() - start) / n;
        print(`INFO look costs ${each.toFixed(1)} us per picture`);
        check('looking costs under a millisecond', each < 1000, `${each} us`);
        superKey(false);
        await pause(40);
        check('let go of Super: the zones are back', zonesShown() && !swap.showing);
        await pause(250);
        check('and the outlines are gone', !outline.visible && !goes.visible);
        await drop(a, b);
        check('and the drop is the normal one', !same(r4(a.get_frame_rect()), old) && a.assignedTile, text(placeOf(a)));
        check('nothing is left behind', !global.windowGroup.get_children().some(c => c.constructor.name.includes('Outline')));
    },

    async toolkits() {
        const partner = await launch('gtk4', 'partner');
        for (const [name, kind, args, variables] of [
            ['gtk3', 'gtk3', [], {}], ['gtk3x', 'gtk3', [], x11], ['gtk4x', 'gtk4', [], x11],
            ['qt', 'qt6', [], {}], ['qtx', 'qt6', [], {QT_QPA_PLATFORM: 'xcb'}],
        ]) {
            const w = await launch(kind, name, args, variables);
            await tile(partner, 'small');
            await tile(w, 'big');
            await thereAndBack(`${name} dragged`, w, partner);
            await thereAndBack(`${name} the target`, partner, w);
            w._process.force_exit();
            await until(() => !w.get_compositor_private());
        }
    },

    async terminals() {
        const partner = await launch('gtk4', 'partner');
        for (const [name, kind, args, variables] of [['steps', 'gtk3', ['steps'], x11], ['luma-terminal', 'terminal', [], {}]]) {
            const w = await launch(kind, name, args, variables);
            const {x, y} = Main.layoutManager.getWorkAreaForMonitor(main);
            await float(w, x + 40, y + 40, 613, 407);
            await tile(partner, 'big');
            await thereAndBack(`${name} floating`, w, partner, {exact: false});
            await tile(w, 'small');
            await thereAndBack(`${name} in a tile`, w, partner, {exact: false});
            w._process.force_exit();
            await until(() => !w.get_compositor_private());
        }
    },

    async sizes() {
        const partner = await launch('gtk4', 'partner');
        for (const [name, args, variables] of [['fixed', ['420', '300', 'fixed'], {}], ['least', ['1100', '700', 'min=1000x650'], {}], ['leastx', ['1100', '700', 'min=1000x650'], x11]]) {
            const w = await launch('gtk4', name, args, variables);
            await tile(partner, 'small');
            await float(w, 700, 200, w.get_frame_rect().width, w.get_frame_rect().height);
            const [before, after] = await thereAndBack(name, w, partner, {exact: false});
            equal(`${name}: the other gets all of its place`, after[1].frame, before[0].frame);
            const zone = before[1].frame, [x, , width, height] = after[0].frame;
            if (name === 'fixed') {
                equal('fixed keeps its size', [width, height], before[0].frame.slice(2));
                check('fixed is in the middle of the zone', Math.abs(x + width / 2 - zone[0] - zone[2] / 2) <= 1, `${text(after[0].frame)} in ${text(zone)}`);
            } else {
                check(`${name} has its minimum`, width >= 1000 && height >= 650, text(after[0].frame));
            }
            w._process.force_exit();
            await until(() => !w.get_compositor_private());
        }
    },

    async stacked() {
        const a = await launch('gtk4', 'browser'), behind = await launch('gtk4', 'behind'), top = await launch('gtk4', 'top');
        await tile(a, 'small');
        await tile(behind, 'big');
        await tile(top, 'big');
        const still = placeOf(behind);
        await thereAndBack('two in the target zone', a, top);
        equal('the one behind stays', placeOf(behind), still);
        // Two where the dragged one comes from: the other lies on them.
        await tile(behind, 'small');
        behind.raise();
        const there = placeOf(behind);
        await swapByDrag(a, top);
        const order = global.get_window_actors().map(actor => actor.metaWindow);
        check('it comes in front of what lies there', order.indexOf(top) > order.indexOf(behind), text(order.map(w => w.title)));
        equal('which stays too', placeOf(behind), there);
        // Over its own old place there is another window: nothing moves.
        await swapByDrag(a, top);
        const own = [placeOf(a), placeOf(behind)];
        await swapByDrag(a, behind);
        equal('dropped where it came from', [placeOf(a), placeOf(behind)], own);
    },

    async floating() {
        const a = await launch('gtk4', 'float'), b = await launch('gtk4', 'tiled'), c = await launch('gtk4', 'float2');
        await float(c, 900, 500, 640, 480);
        c.minimize();
        await float(a, 60, 640, 500, 380);
        await tile(b, 'big');
        const [, after] = await thereAndBack('floating onto tiled', a, b);
        equal('the floating size is kept in the tile', after[0].floating, [500, 380]);
        equal('the other floats', [after[1].tile, after[1].floating], [null, null]);
        await thereAndBack('tiled onto floating', b, a);
        // Tiled again by hand, it still knows how large it floats.
        const own = placeOf(b).floating;
        await swapByDrag(a, b);
        await tile(a, 'small');
        await swapByDrag(b, a);
        equal('its own floating size outlives the visit', placeOf(b).floating, own);
        await closeAll();
        const d = await launch('gtk4', 'one'), e = await launch('gtk4', 'two', [], x11);
        await float(d, 80, 120, 520, 400);
        await float(e, 900, 420, 700, 560);
        await thereAndBack('both floating', d, e);
    },

    async maximized() {
        for (const variables of [{}, x11]) {
            const name = variables === x11 ? 'x11' : 'wayland';
            const a = await launch('gtk4', `tiled-${name}`, [], variables), b = await launch('gtk4', `large-${name}`, [], variables);
            await tile(a, 'small');
            b.maximize();
            await settled(b);
            a.raise();
            await thereAndBack(`${name} tiled onto maximized`, a, b);
            // The large one in hand: it is not maximized while it is dragged.
            const before = [placeOf(a), placeOf(b)];
            b.lower();
            await grab(b);
            const {x, y} = middle(a);
            await moveTo(x, y);
            superKey(true);
            await pause(60);
            await drop(a, b);
            check(`${name} maximized onto tiled`, a.maximizedHorizontally && !b.maximizedHorizontally && same(r4(b.get_frame_rect()), before[0].frame),
                text([placeOf(a), placeOf(b)]));
            await swapByDrag(b, a);
            check(`${name} and back`, b.maximizedHorizontally && same(r4(a.get_frame_rect()), before[0].frame), text([placeOf(a), placeOf(b)]));
            await closeAll();
        }
    },

    async monitors() {
        for (const [name, kind, variables] of [['wayland', 'gtk4', {}], ['x11', 'gtk3', x11]]) {
            const a = await launch(kind, `here-${name}`, [], variables), b = await launch(kind, `there-${name}`, [], variables);
            await tile(a, 'small', main);
            await tile(b, 'big', side);
            await thereAndBack(`${name} across`, a, b);
            await thereAndBack(`${name} across, the other one`, b, a);
            await float(a, 100, 200, 600, 420);
            await thereAndBack(`${name} floating across`, a, b);
            await tile(a, 'small', main);
            b.maximize();
            await settled(b);
            await thereAndBack(`${name} maximized across`, a, b);
            await closeAll();
        }
    },

    async superFirst() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        const old = [placeOf(a), placeOf(b)], spot = middle(a), {x, y} = middle(b);
        superKey(true);
        await pause(60);
        await grab(a, {...spot, held: true});
        await moveTo(x, y);
        check('Super from the start is no wish to swap', !swap.showing);
        check('the zones show', zonesShown());
        await drop(a, b);
        equal('the other stays', placeOf(b), old[1]);
        await tile(a, 'small');
        superKey(true);
        await pause(60);
        await grab(a, {...spot, held: true});
        await moveTo(x, y);
        superKey(false);
        await pause(60);
        superKey(true);
        await pause(60);
        check('let go and pressed again it is', swap._drag?.target === b);
        await drop(a, b);
        check('and they swap', same(r4(a.get_frame_rect()), old[1].frame) && same(r4(b.get_frame_rect()), old[0].frame), text([placeOf(a), placeOf(b)]));
    },

    async keys() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        const old = [placeOf(a), placeOf(b)], {x, y} = middle(b);
        await grab(a);
        await moveTo(x, y);
        for (let i = 0; i < 5; i++)
            await tap(Clutter.KEY_Super_L);
        check('tapped, it is off again', !swap.showing && zonesShown());
        await drop(a, b);
        equal('no swap', placeOf(b), old[1]);
        await tile(a, 'small');

        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(50);
        await tap(Clutter.KEY_Control_L);
        check('Control changes nothing while Super is held', swap._drag?.target === b);
        superKey(false);
        await pause(60);
        check('Control has turned tiling off meanwhile', !zonesShown());
        await drop(a, b);
        check('so it is dropped freely', !a.assignedTile, text(placeOf(a)));
        await tile(a, 'small');

        await grab(a);
        await moveTo(x, y);
        key(Clutter.KEY_Alt_L, true);
        await pause(50);
        superKey(true);
        await pause(60);
        check('Super wins over Alt', swap._drag?.target === b && !zonesShown());
        superKey(false);
        await pause(60);
        check('Alt spreads again', zonesShown());
        superKey(true);
        await pause(60);
        button(false);
        await pause(60);
        superKey(false);
        key(Clutter.KEY_Alt_L, false);
        await settled(a, b);
        check('dropped with both it swaps', same(r4(a.get_frame_rect()), old[1].frame) && same(r4(b.get_frame_rect()), old[0].frame), text([placeOf(a), placeOf(b)]));
        await swapByDrag(a, b);

        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        await tap(Clutter.KEY_Escape);
        await pause(60);
        button(false);
        superKey(false);
        await settled(a, b);
        equal('Escape calls it off', [placeOf(a), placeOf(b)], old);
    },

    async noTarget() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(b, 'small');
        await tile(a, 'big');
        await grab(a);
        const r = b.get_frame_rect(), spot = {x: r.x + r.width / 2, y: r.y + r.height + 300};
        superKey(true);
        await moveTo(spot.x, spot.y);
        await pause(250);
        check('over an empty zone the zones show', zonesShown() && !swap.showing);
        await drop(a, b);
        check('and it is tiled there', same(placeOf(a).tile, L.under, .001), text(placeOf(a)));
        // From a window straight to an empty zone, dropped before they are back.
        await tile(a, 'big');
        await grab(a);
        superKey(true);
        await moveTo(r.x + r.width / 2, r.y + r.height / 2);
        check('over the other window they are away', swap.showing && !zonesShown());
        at = spot;
        pointer.notify_absolute_motion(usec(), at.x, at.y);
        await pause(20);
        await drop(a, b);
        check('a quick drop is the normal drop too', same(placeOf(a).tile, L.under, .001), text(placeOf(a)));
    },

    async changes() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor'), c = await launch('gtk4', 'behind');
        await tile(a, 'small');
        await tile(c, 'big');
        await tile(b, 'big');
        const {x, y} = middle(b), place = placeOf(b), old = placeOf(a);
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        b._process.force_exit();
        await until(() => !b.get_compositor_private());
        await pause(100);
        check('the target closed: the one behind is next', swap._drag?.target === c, swap._drag?.target?.title);
        c._process.force_exit();
        await until(() => !c.get_compositor_private());
        await pause(250);
        check('that closed too: normal zones', !swap.showing && zonesShown());
        await drop(a);
        check('and a normal drop', a.assignedTile, text(placeOf(a)));

        const d = await launch('gtk4', 'target');
        await tile(a, 'small');
        await tile(d, 'big');
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        const known = new Set(global.display.list_all_windows());
        const process = Gio.Subprocess.new(['/usr/bin/env', 'WAYLAND_DISPLAY=swap-test', 'GTK_A11Y=none', '/usr/bin/python3', app, 'gtk4', 'late', '900', '600'], 0);
        const late = await until(() => global.display.list_all_windows().find(w => !known.has(w) && w.get_compositor_private()?.visible && w.get_frame_rect().width > 50), 15000);
        late._process = process;
        open.push(late);
        await pause(700);
        check('a window that opened: still dragging', global.display.is_grabbed?.() ?? swap._drag !== null);
        const target = swap._drag?.target;
        check('one of the two is the target', target === d || target === late, target?.title);
        await drop(a, d, late);
        check('and that one has the old place', target && same(r4(target.get_frame_rect()), old.frame), `${text(placeOf(target))}, not ${text(old)}`);
        check('the dragged one is not lost', a.get_compositor_private()?.visible && same(r4(a.get_frame_rect()), r4(a.get_frame_rect())), text(placeOf(a)));
        await closeAll();

        // The dragged one closes.
        const e = await launch('gtk4', 'gone'), f = await launch('gtk4', 'stays');
        await tile(e, 'small');
        await tile(f, 'big');
        const kept = placeOf(f);
        await grab(e);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        e._process.force_exit();
        await until(() => !e.get_compositor_private());
        await pause(200);
        button(false);
        superKey(false);
        await settled(f);
        equal('the dragged one closed: the other stays', placeOf(f), kept);
        check('and nothing hangs', !swap._drag && !ext._tilingManagers.some(m => m._isGrabbingWindow), `${!!swap._drag} ${ext._tilingManagers.map(m => m._isGrabbingWindow)}`);
        void place;
    },

    async desktops() {
        const a = await launch('gtk4', 'carried'), b = await launch('gtk4', 'first'), c = await launch('gtk4', 'second');
        await tile(a, 'small');
        await tile(b, 'big');
        await tile(c, 'big');
        const manager = global.workspace_manager, first = manager.get_active_workspace();
        c.change_workspace_by_index(1, true);
        await pause(300);
        const old = [placeOf(a), placeOf(b), placeOf(c)], {x, y} = middle(b);
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        check('the target on this desktop', swap._drag?.target === b);
        // Super + Page Down takes the held window along (windowCarry.js).
        await tap(Clutter.KEY_Page_Down);
        await pause(700);
        if (check('the window came along', manager.get_active_workspace_index() === 1 && a.get_workspace().index() === 1)) {
            check('until the pointer moves nothing is meant', !swap.showing);
            await moveTo(x + 60, y + 40);
            check('then the target there', swap._drag?.target === c, swap._drag?.target?.title);
        }
        await drop(a, c);
        check('they swap there', same(r4(a.get_frame_rect()), old[2].frame) && same(r4(c.get_frame_rect()), old[0].frame), text([placeOf(a), placeOf(c)]));
        check('and stay on that desktop', a.get_workspace().index() === 1 && c.get_workspace().index() === 1);
        equal('the first desktop is as it was', placeOf(b), old[1]);
        first.activate(global.get_current_time());
        await pause(500);
    },

    async notTargets() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor'), above = await launch('gtk4', 'pip', ['400', '260']);
        await tile(a, 'small');
        await tile(b, 'big');
        const {x, y} = middle(b);
        await float(above, x - 200, y - 130, 400, 260);
        above.make_above();
        const still = placeOf(above);
        await swapByDrag(a, b, {x, y});
        equal('a window that stays on top is none', placeOf(above), still);
        await swapByDrag(a, b, {x, y});
        above._process.force_exit();
        await until(() => !above.get_compositor_private());

        const parent = await launch('gtk4', 'parent', ['900', '700', 'dialog']);
        const dialog = await until(() => global.display.list_all_windows().find(w => w.title === 'parent-dialog' && w.get_compositor_private()?.visible));
        check('a dialog is there', dialog);
        await tile(parent, 'big');
        dialog.move_frame(true, x - 130, y - 90);
        await settled(dialog);
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        check('over a dialog the window it belongs to', swap._drag?.target === parent, swap._drag?.target?.title);
        await tap(Clutter.KEY_Escape);
        button(false);
        superKey(false);
        await settled(a, parent);
        await grab(dialog);
        await moveTo(x + 40, y + 40);
        superKey(true);
        await pause(60);
        check('a dialog in hand never swaps', !swap.showing);
        await drop(dialog);
        parent._process.force_exit();
        await until(() => !parent.get_compositor_private());

        b.make_fullscreen();
        await settled(b);
        a.raise();
        const place = placeOf(a);
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        check('a full screen game is none', !swap.showing);
        await drop(a);
        check('and it stays full screen', b.is_fullscreen(), text(place));
        b.unmake_fullscreen();
    },

    async keyboardSwap() {
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor'), c = await launch('gtk4', 'chat');
        await tile(a, 'small');
        await tile(c, 'under');
        await tile(b, 'big');
        const old = [a, b, c].map(placeOf);
        a.activate(global.get_current_time());
        await pause(100);
        const press = async arrow => {
            superKey(true);
            key(Clutter.KEY_Control_L, true);
            await tap(arrow);
            key(Clutter.KEY_Control_L, false);
            superKey(false);
            await settled(a, b, c);
        };
        await press(Clutter.KEY_Right);
        check('Super+Ctrl+Right swaps with the window on the right', same(placeOf(a).frame, old[1].frame) && same(placeOf(b).frame, old[0].frame), text([a, b, c].map(placeOf)));
        equal('the third stays', placeOf(c), old[2]);
        check('the focus stays', global.display.focus_window === a);
        await press(Clutter.KEY_Left);
        equal('Left brings them back', [a, b, c].map(placeOf), old);
        await press(Clutter.KEY_Down);
        check('Down', same(placeOf(a).frame, old[2].frame) && same(placeOf(c).frame, old[0].frame), text([a, b, c].map(placeOf)));
        await press(Clutter.KEY_Up);
        equal('Up', [a, b, c].map(placeOf), old);
        await press(Clutter.KEY_Left);
        equal('nobody on that side: nothing happens', [a, b, c].map(placeOf), old);
    },

    async settings() {
        const settings = ext.getSettings();
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        settings.set_boolean('enable-autotiling', true);
        await thereAndBack('new windows tile themselves', a, b);
        b.maximize();
        await settled(b);
        a.raise();
        await thereAndBack('and one is maximized', a, b);
        b.unmaximize();
        await settled(b);
        settings.reset('enable-autotiling');
        await tile(b, 'big');

        settings.set_boolean('enable-tiling-system', false);
        await thereAndBack('zones switched off', a, b);
        settings.reset('enable-tiling-system');

        settings.set_strv('span-multiple-tiles-activation-key', ['2']);
        await grab(a);
        const {x, y} = middle(b), old = placeOf(b);
        await moveTo(x, y);
        superKey(true);
        await pause(80);
        check('Super has another job: no swap', !swap.showing && zonesShown());
        await drop(a, b);
        equal('the other stays', placeOf(b), old);
        settings.reset('span-multiple-tiles-activation-key');
        await tile(a, 'small');

        // Reduced motion: no travelling, a fade.
        const desktop = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
        desktop.set_boolean('enable-animations', false);
        await until(() => !St.Settings.get().enable_animations);
        const before = placeOf(a), seen = [], actor = a.get_compositor_private();
        await grab(a);
        await moveTo(x, y);
        superKey(true);
        await pause(60);
        const id = global.stage.connect('after-paint', () => seen.push([actor.translation_x, actor.scale_x, actor.opacity]));
        await drop(a, b);
        await pause(300);
        global.stage.disconnect(id);
        check('reduced motion: nothing travels', seen.every(s => s[0] === 0 && s[1] === 1), text(seen.slice(0, 5)));
        check('reduced motion: it fades in', seen.some(s => s[2] < 255) && actor.opacity === 255, text(seen.map(s => s[2])));
        check('reduced motion: they swapped', same(placeOf(b).frame, before.frame), text(placeOf(b)));
        desktop.reset('enable-animations');
    },

    async memory() {
        const memory = ext._lumaWindowMemory;
        const a = await launch('gtk4', 'browser'), b = await launch('gtk4', 'editor');
        await tile(a, 'small');
        await tile(b, 'big');
        await swapByDrag(a, b);
        await pause(300);
        check('both count as placed by the person', memory._placedByPerson(a) && memory._placedByPerson(b));
        const record = () => [a, b].map(w => memory._entry(memory._currentRecord(), w)?.last?.p?.r);
        const learned = () => same(record()[0], L.big, .001) && same(record()[1], L.small, .001);
        await until(learned, 6000);
        check('window memory learns the new places', learned(), text(record()));
        // Gaps that change move both within their new zones.
        const settings = ext.getSettings();
        settings.set_uint('inner-gaps', 32);
        await settled(a, b);
        const [fa, fb] = [r4(a.get_frame_rect()), r4(b.get_frame_rect())];
        equal('they follow the gaps in their new zones', fa[0] - fb[0] - fb[2], 32);
        await swapByDrag(a, b);
        check('and swap by the new gaps', r4(b.get_frame_rect())[0] - r4(a.get_frame_rect())[0] - r4(a.get_frame_rect())[2] === 32, text([placeOf(a), placeOf(b)]));
        settings.reset('inner-gaps');
        await settled(a, b);
    },
};

const call = (method, args) => new Promise((resolve, reject) => Gio.DBus.session.call(
    'org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig', 'org.gnome.Mutter.DisplayConfig',
    method, args, null, Gio.DBusCallFlags.NONE, 5000, null,
    (c, res) => { try { resolve(c.call_finish(res)); } catch (e) { reject(e); } }));

async function setup() {
    const [serial, outputs] = (await call('GetCurrentState', null)).deep_unpack();
    const wanted = Number(env('LUMA_SWAP_SIDE_SCALE', '1.25'));
    const mode = (output, scale) => {
        const [id, width, height, , , scales] = output[1][0];
        return {id, width, height, scale: scales.reduce((b, s) => Math.abs(s - scale) < Math.abs(b - scale) ? s : b, 1)};
    };
    const one = mode(outputs[0], 1), two = mode(outputs[1], wanted);
    await call('ApplyMonitorsConfig', new GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})', [serial, 1, [
        [0, 0, one.scale, 0, true, [[outputs[0][0][0], one.id, {}]]],
        [Math.round(one.width / one.scale), 0, two.scale, 0, false, [[outputs[1][0][0], two.id, {}]]],
    ], {'layout-mode': new GLib.Variant('u', Number(env('LUMA_SWAP_LAYOUT_MODE', '1')))}]));
    await pause(2000);
    main = Main.layoutManager.monitors.find(m => m.x === 0).index;
    side = Main.layoutManager.monitors.find(m => m.x !== 0).index;
    print(`INFO monitors ${text(Main.layoutManager.monitors.map(m => [m.index, m.x, m.y, m.width, m.height, global.display.get_monitor_scale(m.index)]))}`);
    // Without a GPU the Shell turns animations off; the glide is tested here.
    if (!St.Settings.get().enable_animations)
        St.Settings.get().uninhibit_animations();
    check('animations are on', St.Settings.get().enable_animations);
    ext = Main.extensionManager.lookup(UUID).stateObj;
    swap = ext._lumaDragSwap;
    const base = ext.dir?.get_path?.() ?? Main.extensionManager.lookup(UUID).path;
    Tile = (await import(`file://${base}/components/layout/Tile.js`)).default;
    // The zones every drop is measured in.
    const zones = ['small', 'under', 'big'].map(n => { const [x, y, width, height] = L[n]; return {x, y, width, height, groups: []}; });
    const settings = ext.getSettings();
    settings.set_string('layouts-json', JSON.stringify([{id: 'swap', tiles: zones}]));
    await pause(200);
    const n = global.workspace_manager.get_n_workspaces();
    settings.set_value('selected-layouts', new GLib.Variant('aas', Array.from({length: Math.max(3, n)}, () => ['swap', 'swap'])));
    await pause(500);
}

async function run() {
    let searches = 0;
    const id = global.display.connect('overlay-key', () => searches++);
    try {
        // With an automation script the Shell has started before main.js listens
        // for it, and stays in no mode, where no shortcut and no Super runs.
        await until(() => !Main.layoutManager._startingUp, 60000);
        // Ending an empty modal sets the mode that handler would.
        if (Main.actionMode === Shell.ActionMode.NONE) {
            const nothing = new St.Widget();
            Main.uiGroup.add_child(nothing);
            Main.popModal(Main.pushModal(nothing));
            nothing.destroy();
        }
        check('the Shell is ready', Main.actionMode === Shell.ActionMode.NORMAL, `action mode ${Main.actionMode}`);
        await setup();
        check('the extension knows the gesture', swap);
        for (const [name, body] of Object.entries(cases)) {
            if (only.length && !only.includes(name))
                continue;
            caseName = name;
            searches = 0;
            const start = usec();
            try {
                await body();
            } catch (e) {
                check('runs to its end', false, `${e}\n${e.stack}`);
                button(false);
                superKey(false);
                key(Clutter.KEY_Alt_L, false);
                key(Clutter.KEY_Control_L, false);
            }
            equal('Search never opened', searches, 0);
            await closeAll();
            print(`INFO ${name} took ${Math.round((usec() - start) / 1e6)} s`);
        }
        // The same detector does see Super by itself.
        caseName = 'search';
        searches = 0;
        print(`INFO action mode ${Main.actionMode}, modal ${Main.modalCount}, focus ${global.stage.key_focus}, session ${Main.sessionMode.currentMode}, modifiers ${global.get_pointer()[2]}`);
        await tap(Clutter.KEY_Super_L);
        await pause(200);
        equal('Super alone still opens it', searches, 1);
    } catch (e) {
        check('test ran', false, `${e}\n${e.stack}`);
    }
    global.display.disconnect(id);
    Gio.File.new_for_path(`${out}/result.json`).replace_contents(new TextEncoder().encode(JSON.stringify({results}, null, 1)), null, false, Gio.FileCreateFlags.NONE, null);
    print('SWAP-DONE');
    global.context.terminate();
}

export function init() {
    pause(3000).then(run);
}
