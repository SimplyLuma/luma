// SPDX-License-Identifier: Apache-2.0
// Tablet and Mobile: the Shell maximizes every window (ADR-058). One that
// does not say it insets itself sits below the status bar and above the home
// gesture bar (Mutter 0050 insets, 0053 maximized); a window that does
// (MetaWindow insets-itself, set by LumaUI) covers the screen maximized, and a
// window whose client asked for fullscreen covers it fullscreen. Frames,
// committed client sizes and buffers are measured after configure and commit
// at monitor scales 1, 1.5 and 2. Split pairs keep the bars clear too; the
// Desktop is unchanged.
// Run: rig.sh tests/gnome-shell/presentation/window-insets.js PRESENTATION_FRACTIONAL=1 \
//   PRESENTATION_MONITOR=2196x1464 PRESENTATION_TIMEOUT=3000 [RIG_X11=1 for X11 clients]
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {start} from '../../../src/luma-shell-presentation/preview-adapter.js';

const results = [];
const out = GLib.getenv('PRESENTATION_OUT');
const source = GLib.getenv('PRESENTATION_SOURCE');
const platform = GLib.getenv('PRESENTATION_PLATFORM');
const x11 = GLib.getenv('RIG_X11') === '1';
const scales = (GLib.getenv('PRESENTATION_SCALES') ?? '1,1.5,2').split(',').map(Number);
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT,
    ms, () => { resolve(); return GLib.SOURCE_REMOVE; }));
function check(name, condition, detail = '') {
    results.push({name, ok: Boolean(condition), detail: condition ? '' : detail});
    console.log(`[presentation] ${condition ? 'PASS' : 'FAIL'} ${name} ${detail}`);
}
async function shot(name) {
    Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
    Gio._promisify(Shell.Screenshot, 'composite_to_stream');
    const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
    const stream = Gio.File.new_for_path(`${out}/${name}.png`).replace(null, false, Gio.FileCreateFlags.NONE, null);
    await Shell.Screenshot.composite_to_stream(content.get_texture(), 0, 0,
        global.stage.width, global.stage.height, scale, null, 0, 0, 1, stream);
    stream.close(null);
}
const displayCall = (method, parameters = null) => new Promise((resolve, reject) => {
    Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
        'org.gnome.Mutter.DisplayConfig', method, parameters, null, Gio.DBusCallFlags.NONE, 5000, null,
        (bus, result) => { try { resolve(bus.call_finish(result).deep_unpack()); } catch (error) { reject(error); } });
});
// The primary monitor at the supported scale nearest to `wanted`, logical layout.
async function setScale(wanted) {
    const [serial, monitors] = await displayCall('GetCurrentState');
    const [spec, modes] = monitors[0];
    const mode = modes.find(item => item[6]['is-current']?.deep_unpack());
    const scale = mode[5].reduce((best, value) => Math.abs(value - wanted) < Math.abs(best - wanted) ? value : best);
    await displayCall('ApplyMonitorsConfig', new GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
        [serial, 1, [[0, 0, scale, 0, true, [[spec[0], mode[0], {}]]]],
            {'layout-mode': new GLib.Variant('u', 1)}]));
    await sleep(900);
    return scale;
}

// Fixture clients (inset-client.py), launched like apps.
const only = GLib.getenv('PRESENTATION_CLIENTS')?.split(',');
const modes = (GLib.getenv('PRESENTATION_MODES') ?? 'tablet,mobile').split(',');
const allClients = [
    {name: 'gtk4', args: '--toolkit gtk4'},
    {name: 'gtk3', args: '--toolkit gtk3'},
    {name: 'adw', args: '--toolkit adw'},
    {name: 'qt', args: '--toolkit qt', env: 'QT_QPA_PLATFORM=wayland'},
    {name: 'marked', args: '--toolkit gtk4 --mark', itself: true},
    {name: 'lumaui', args: '--toolkit lumaui', itself: true},
    {name: 'tall', args: '--toolkit gtk4 --min-height 640'},
    {name: 'fullscreen', args: '--toolkit gtk4 --fullscreen', whole: true},
    ...x11 ? [
        {name: 'x11gtk3', args: '--toolkit gtk3', env: 'GDK_BACKEND=x11'},
        {name: 'x11marked', args: '--toolkit gtk4 --mark', env: 'GDK_BACKEND=x11', itself: true},
    ] : [],
];
const clients = allClients.filter(client => !only || only.includes(client.name));
const infos = new Map();
function install() {
    const env = `env GSK_RENDERER=cairo GI_TYPELIB_PATH=${platform}/ui:${platform}/semantics:${platform}/appearance ` +
        `LD_LIBRARY_PATH=${platform}/ui:${platform}/semantics:${platform}/appearance`;
    for (const client of clients) {
        const id = `org.example.Inset${client.name[0].toUpperCase()}${client.name.slice(1)}`;
        const path = `${GLib.get_user_data_dir()}/applications/${id}.desktop`;
        GLib.file_set_contents(path, `[Desktop Entry]\nType=Application\nName=${client.name}\nIcon=application-x-executable\n` +
            `Exec=${env} ${client.env ?? ''} python3 ${source}/tests/gnome-shell/presentation/inset-client.py ${client.args} --app-id ${id}\n`);
        infos.set(client.name, {id, info: GioUnix.DesktopAppInfo.new_from_filename(path)});
    }
}
async function launch(name, {started = false} = {}) {
    const {id, info} = infos.get(name);
    const before = new Set(started ? [] : global.get_window_actors().map(actor => actor.meta_window));
    if (!started) info.launch([], global.create_app_launch_context(0, -1));
    for (let n = 0; n < 150; n++) {
        const window = global.get_window_actors().map(actor => actor.meta_window).find(w => !before.has(w) &&
            w.get_window_type() === Meta.WindowType.NORMAL &&
            (w.get_gtk_application_id() === id || w.get_wm_class() === id || w.get_wm_class()?.toLowerCase() === id.toLowerCase() ||
             w.get_title() === name));
        if (window) return window;
        await sleep(100);
    }
    throw new Error(`${name} did not map`);
}
async function close(window) {
    const pid = window.get_pid();
    window.delete(global.get_current_time());
    for (let n = 0; n < 30 && window.get_compositor_private(); n++) await sleep(100);
    if (window.get_compositor_private() && pid > 0) GLib.spawn_command_line_sync(`kill ${pid}`);
    await sleep(150);
}

// What the client committed: the logical size of its main surface.
function surfaceSize(window) {
    const stack = [window.get_compositor_private()];
    while (stack.length) {
        const actor = stack.shift();
        if (actor.constructor.$gtype.name.startsWith('MetaSurfaceActor')) return [Math.round(actor.width), Math.round(actor.height)];
        stack.push(...actor.get_children());
    }
    return [0, 0];
}
const plain = r => ({x: r.x, y: r.y, width: r.width, height: r.height});
// meta_window_get_min_size(): [has, width, height], in frame pixels for
// these client-side decorated and Qt clients.
function minHeight(window) {
    const [has, , height] = window.get_min_size?.() ?? [false];
    return has ? height : 0;
}
function measure(p, window) {
    const m = Main.layoutManager.primaryMonitor;
    const actor = window.get_compositor_private();
    const [ax, ay] = actor.get_transformed_position(), [aw, ah] = actor.get_transformed_size();
    return {monitor: plain(m), frame: plain(window.get_frame_rect()), buffer: plain(window.get_buffer_rect()),
        surface: surfaceSize(window), actor: [ax, ay, aw, ah].map(v => Math.round(v)),
        insets: p.windowInsets(window), itself: window.get_insets_itself?.(), fullscreen: window.is_fullscreen(), maximized: window.is_maximized(),
        clientFullscreen: window.get_client_fullscreen?.(), minHeight: minHeight(window),
        status: p._status.visible ? Math.round(p._status.get_transformed_extents().get_height()) : 0,
        gesture: p._gestureBar.visible ? Math.round(p._gestureBar.get_transformed_extents().get_y()) : -1};
}
const same = (a, b) => a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;

async function placed(p, client, label) {
    const window = await launch(client.name);
    // Configure, commit, and any re-configure from the marker arriving late:
    // until the client drew the place it is given (or 30 s).
    const expected = () => {
        const r = measure(p, window), m = r.monitor;
        const whole = client.itself || client.whole;
        const spare = Math.max(m.height - r.minHeight, 0);
        const top = whole ? 0 : Math.min(r.insets.top, spare), bottom = whole ? 0 : Math.min(r.insets.bottom, spare - top);
        return r.frame.y === m.y + top && r.frame.height === m.height - top - bottom &&
            r.surface[1] === r.frame.height && same(r.buffer, r.frame);
    };
    for (let n = 0; n < 150 && !expected(); n++) await sleep(200);
    await sleep(300);
    const r = measure(p, window), m = r.monitor;
    const detail = JSON.stringify(r);
    const whole = client.itself || client.whole;
    // Insets yield to a window that cannot shrink between the bars: the
    // top (the clock) last.
    const spare = Math.max(m.height - r.minHeight, 0);
    const top = whole ? 0 : Math.min(r.insets.top, spare);
    const bottom = whole ? 0 : Math.min(r.insets.bottom, spare - top);
    check(`${label} ${client.name}: ${whole ? 'covers the screen' : 'sits between the bars'}`,
        (client.whole ? r.fullscreen : r.maximized && !r.fullscreen) && (whole ? r.insets.top === 0 && r.insets.bottom === 0 : r.insets.top > 0 && r.insets.bottom > 0) &&
        !r.clientFullscreen === !client.whole &&
        same(r.frame, {x: m.x, y: m.y + top, width: m.width, height: m.height - top - bottom}), detail);
    if (!whole && top === r.insets.top && bottom === r.insets.bottom) {
        check(`${label} ${client.name}: top meets the status bar, bottom meets the gesture bar`,
            r.frame.y === m.y + r.status && r.frame.y + r.frame.height === r.gesture, detail);
    }
    if (client.itself)
        check(`${label} ${client.name}: insets-itself`, r.itself === true, detail);
    else
        check(`${label} ${client.name}: not insets-itself`, r.itself === false, detail);
    // The bottom-cut bug: the client's committed size, its buffer and its
    // actor are exactly the frame, nothing hangs below it.
    check(`${label} ${client.name}: committed size is the frame`,
        r.surface[0] === r.frame.width && r.surface[1] === r.frame.height, detail);
    check(`${label} ${client.name}: buffer and actor are the frame`, same(r.buffer, r.frame) &&
        r.actor[0] === r.frame.x && r.actor[1] === r.frame.y && r.actor[2] === r.frame.width && r.actor[3] === r.frame.height, detail);
    return window;
}

// The insets of a mapped window change (its marker or the mode changed):
// the client is configured again and commits the new size, and the frame
// never runs ahead of what it drew.
async function reinset(p, window, label) {
    const m = Main.layoutManager.primaryMonitor, insets = p.windowInsets(window);
    const settle = async height => {
        const started = Date.now();
        let ahead = false;
        while (Date.now() - started < 30000) {
            const f = window.get_frame_rect(), [, sh] = surfaceSize(window);
            ahead ||= f.height !== sh;
            if (f.height === height && sh === height) return {ms: Date.now() - started, ahead};
            await sleep(20);
        }
        return {ms: -1, ahead, frame: plain(window.get_frame_rect()), surface: surfaceSize(window)};
    };
    window.set_fullscreen_insets(0, 0);
    const grown = await settle(m.height);
    check(`${label}: insets removed: configured and committed at the whole height, frame never ahead`,
        grown.ms >= 0 && !grown.ahead, JSON.stringify(grown));
    window.set_fullscreen_insets(insets.top, insets.bottom);
    const shrunk = await settle(m.height - insets.top - insets.bottom);
    check(`${label}: insets back: configured and committed between the bars, frame never ahead`,
        shrunk.ms >= 0 && !shrunk.ahead, JSON.stringify(shrunk));
}

async function work() {
    install();
    const adapter = start(`${source}/src/luma-shell-presentation`, {widgets: []});
    const p = adapter.presentation;
    const mode = async value => {
        p._call('SetPresentation', new GLib.Variant('(s)', [value]));
        await sleep(1800);
    };
    await sleep(1000);
    for (const wanted of scales) {
        const scale = await setScale(wanted);
        check(`scale ${wanted} applied`, Math.abs(scale - wanted) < 0.01, `${scale}`);
        for (const value of modes) {
            await mode(value);
            const label = `${value}@${wanted}`;
            for (const client of clients) {
                const window = await placed(p, client, label);
                if (['gtk4', 'lumaui', 'tall', 'qt'].includes(client.name)) await shot(`${label}-${client.name}`);
                if (client.name === 'gtk4' || client.name === 'gtk3') await reinset(p, window, `${label} ${client.name}`);
                await close(window);
            }
        }
        if (only) continue;
        // A side-by-side pair: an unmarked window and one that insets itself.
        await mode('tablet');
        const left = await placed(p, allClients[0], `split@${wanted}`);
        p._tasks.launchAt(infos.get('marked').info, 'right', left);
        const right = await launch('marked', {started: true});
        let pair = '';
        const fits = () => {
            const m = Main.layoutManager.primaryMonitor, l = left.get_frame_rect(), r = right.get_frame_rect();
            const li = p.windowInsets(left), ri = p.windowInsets(right), h = p._tasks._laidOutHeight;
            pair = JSON.stringify({m: plain(m), l: plain(l), r: plain(r), li, ri, h});
            return p._tasks.active?.left === left && p._tasks.active?.right === right && li.top > 0 &&
                ri.top === 0 && ri.bottom === 0 && l.y === m.y + li.top && l.height === Math.min(h, m.height - li.bottom) - li.top &&
                r.y === m.y && r.height === h && l.x === m.x && r.x + r.width === m.x + m.width;
        };
        for (let n = 0; n < 150 && !fits(); n++) await sleep(200);
        check(`split@${wanted}: the unmarked half keeps the bars clear, the marked half has the height`, fits(), pair);
        await shot(`split@${wanted}`);
        await close(left); await close(right);
    }
    // Desktop: unchanged, no insets.
    if (only) { adapter.stop(); return; }
    await setScale(1);
    await mode('desktop');
    const window = await launch('gtk4');
    await sleep(800);
    const r = measure(p, window);
    check('desktop: no insets, the window floats', !r.fullscreen && r.insets.top === 0 && r.insets.bottom === 0,
        JSON.stringify(r));
    await close(window);
    adapter.stop();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 6000, () => {
        work().catch(error => check('scenario completed', false, `${error}\n${error.stack}`)).finally(() => {
            GLib.file_set_contents(`${out}/results.json`, JSON.stringify(results, null, 2));
            global.context.terminate();
        });
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
