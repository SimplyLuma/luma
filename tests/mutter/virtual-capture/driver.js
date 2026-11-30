// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for the virtual-capture test (run.sh).
// A window hidden from capture (LumaUI luma_window_set_hidden_from_capture())
// and a control window that never hides, painted one solid colour each, are
// moved onto a virtual monitor added by a RecordVirtual screen cast, as
// Beam's Extend and Stage add one. The stream is read as shared memory and as
// DMA-bufs and its pixels counted (capture.c); a paint probe on each window
// actor counts the view paints that drew it per view and the capture paints
// it was in.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Mtk from 'gi://Mtk';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const out = GLib.getenv('LUMA_CAPTURE_OUT');
const captureBin = GLib.getenv('LUMA_CAPTURE_BIN');
const clientBin = GLib.getenv('LUMA_CAPTURE_CLIENT');
const fixed = GLib.getenv('LUMA_CAPTURE_EXPECT') !== 'stock';
const results = [];
const records = [];

const HIDDEN = 'ff00ff';
const CONTROL = '00a0ff';
const COLOURS = [HIDDEN, CONTROL];
const SIZE = [400, 300];
const AREA = SIZE[0] * SIZE[1];
const VIRTUAL = '1280x720';

const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
const trace = text => {
    const stream = Gio.File.new_for_path(`${out}/driver-trace.txt`)
        .append_to(Gio.FileCreateFlags.NONE, null);
    stream.write_all(new TextEncoder().encode(`${GLib.get_monotonic_time()} ${text}\n`), null);
    stream.close(null);
};
const check = (name, ok, detail = '') => {
    results.push({name, ok: !!ok, detail: String(detail)});
    trace(`${ok ? 'PASS' : 'FAIL'} ${name} ${detail}`);
};

function spawn(argv, logName, env = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDERR_MERGE});
    for (const [k, v] of Object.entries(env))
        launcher.setenv(k, v, true);
    launcher.set_stdout_file_path(`${out}/${logName}.log`);
    return launcher.spawnv(argv);
}

const wait = proc => new Promise(resolve => proc.wait_async(null, (p, res) => {
    p.wait_finish(res);
    resolve();
}));

const readLines = name => {
    const [, bytes] = GLib.file_get_contents(`${out}/${name}.log`);
    return new TextDecoder().decode(bytes).split('\n').filter(l => l.startsWith('{'))
        .map(l => JSON.parse(l));
};

// Counts the paints that reach a window actor: view paints per view (by its
// layout's x, y) and capture paints (streams, screenshots). A hidden actor skips capture paints with its effects, so
// this probe never sees one for the hidden window.
const PaintProbe = GObject.registerClass(class PaintProbe extends Clutter.Effect {
    _init() {
        super._init();
        this.reset();
    }

    reset() {
        this.views = {};
        this.captures = 0;
        this.framebuffers = {};
    }

    vfunc_paint(node, paintContext, flags) {
        // A view paint draws into its view's framebuffer; a capture paint
        // (clutter_stage_paint_to_framebuffer()/_to_buffer()) into an
        // offscreen of its own. GJS has no ClutterPaintContext
        // get_stage_view() or get_paint_flags(), so the framebuffer tells.
        try {
            const fb = paintContext.get_framebuffer();
            const kind = `${fb.constructor.name} ${fb.get_width()}x${fb.get_height()}`;
            this.framebuffers[kind] = (this.framebuffers[kind] ?? 0) + 1;
            const view = global.stage.peek_stage_views().find(v => v.get_framebuffer() === fb);
            if (view) {
                const layout = view.layout;
                const key = `${layout.x},${layout.y}`;
                this.views[key] = (this.views[key] ?? 0) + 1;
            } else {
                this.captures++;
            }
        } catch (e) {
            this.error = String(e);
        }
        super.vfunc_paint(node, paintContext, flags);
    }
});

async function findWindow(title) {
    for (let i = 0; i < 300; i++) {
        const actor = global.get_window_actors().find(a => a.meta_window.get_title() === title &&
            a.meta_window.get_frame_rect().width > 0);
        if (actor)
            return actor;
        await sleep(100);
    }
    return null;
}

async function openClient(title, rgb, hidden) {
    const argv = [clientBin, '--title', title, '--rgb', rgb, '--size', `${SIZE[0]}x${SIZE[1]}`];
    if (hidden)
        argv.push('--hidden');
    const proc = spawn(argv, `client-${title}`);
    const actor = await findWindow(title);
    const probe = new PaintProbe();
    // The probe goes first in the effect chain: Luma's WindowCornerMask is an
    // offscreen effect, and an effect after it sees only its offscreen.
    const others = actor?.get_effects() ?? [];
    others.forEach(e => actor.remove_effect(e));
    actor?.add_effect(probe);
    others.forEach(e => actor.add_effect(e));
    trace(`${title} effects: ${actor?.get_effects().map(e => e.constructor.name).join(' ')}`);
    await sleep(500);
    return {w: actor?.meta_window, actor, probe, proc, title};
}

async function place(win, x, y) {
    win.w.move_resize_frame(false, x, y, SIZE[0], SIZE[1]);
    win.w.raise();
    await sleep(400);
}

const monitorRects = () => {
    const rects = [];
    for (let i = 0; i < global.display.get_n_monitors(); i++)
        rects.push(global.display.get_monitor_geometry(i));
    return rects;
};

async function waitMonitors(n) {
    for (let i = 0; i < 100 && global.display.get_n_monitors() !== n; i++)
        await sleep(100);
    return global.display.get_n_monitors() === n;
}

// The stream's first frame: the consumer has negotiated and takes frames.
async function firstFrame(name) {
    for (let i = 0; i < 300; i++) {
        try {
            if (readLines(name).some(l => 'frame' in l || l.error))
                return true;
        } catch {}
        await sleep(100);
    }
    return false;
}

// Damage both windows every 100 ms so the views repaint and the stream
// records frames while the probes count.
async function repaint(windows, ms) {
    for (let t = 0; t < ms; t += 100) {
        windows.forEach(w => w.actor.queue_redraw());
        await sleep(100);
    }
}

const hiddenIn = r => global.display.get_compositor().is_capture_hidden_in(
    new Mtk.Rectangle({x: r.x, y: r.y, width: r.width, height: r.height}));

// One RecordVirtual stream: once its monitor is up, put the windows where
// arrange() says, then count for 1.5 s.
let serial = 0;
async function record(label, dmabuf, arrange, windows) {
    const name = `rec${++serial}-${label.replace(/[^a-z0-9]+/gi, '-')}`;
    const stop = `${out}/${name}.stop`;
    GLib.unlink(stop);
    const local = monitorRects()[0];
    const proc = spawn([captureBin, 'virtual', VIRTUAL, `${out}/${name}`, stop, ...COLOURS], name,
        dmabuf ? {CAPTURE_DMABUF: '1'} : {});
    const up = await waitMonitors(2);
    const virt = monitorRects().find(r => r.x !== local.x || r.y !== local.y);
    let hiddenOnVirtual = null, streaming = false;
    if (up && virt) {
        streaming = await firstFrame(name);
        await arrange(local, virt);
        await repaint(windows, 600);
        windows.forEach(w => w.probe.reset());
        trace(`views: ${global.stage.peek_stage_views().map(v => {
            const fb = v.get_framebuffer(), l = v.layout;
            return `${l.x},${l.y} ${fb.constructor.name} ${fb.get_width()}x${fb.get_height()}`;
        }).join('; ')}`);
        hiddenOnVirtual = hiddenIn(virt);
        await repaint(windows, 1500);
    }
    const probes = Object.fromEntries(windows.map(w => [w.title,
        {views: {...w.probe.views}, captures: w.probe.captures,
            framebuffers: {...w.probe.framebuffers}, error: w.probe.error}]));
    GLib.file_set_contents(stop, '');
    await wait(proc);
    await waitMonitors(1);
    const lines = readLines(name);
    const frames = lines.filter(l => 'frame' in l);
    const error = lines.find(l => l.error);
    const most = COLOURS.map((_, c) => Math.max(0, ...frames.map(f => f.counts[c])));
    const last = frames[frames.length - 1]?.counts ?? COLOURS.map(() => -1);
    const entry = {label, dmabuf, up, streaming, local: {x: local.x, y: local.y}, virt: virt ? {x: virt.x, y: virt.y, width: virt.width, height: virt.height} : null,
        frames: frames.length, format: frames[0]?.format, most, last, error: error?.error,
        hiddenOnVirtual, probes};
    records.push(entry);
    trace(`record ${label}: ${JSON.stringify(entry)}`);
    return entry;
}

const ci = colour => COLOURS.indexOf(colour);
const full = n => n >= AREA * 0.95;
const viewKey = r => `${r.x},${r.y}`;

async function scenario() {
    const hidden = await openClient('hidden', HIDDEN, true);
    const control = await openClient('control', CONTROL, false);
    check('windows open', hidden.w && control.w);
    if (!hidden.w || !control.w)
        return;
    check('hidden window hidden from capture', hidden.w.hidden_from_capture === true &&
        control.w.hidden_from_capture === false,
        `${hidden.w.hidden_from_capture} ${control.w.hidden_from_capture}`);

    const bothOnVirtual = async (local, virt) => {
        await place(control, virt.x + 40, virt.y + 40);
        await place(hidden, virt.x + 600, virt.y + 300);
    };
    const hiddenStaysLocal = async (local, virt) => {
        await place(control, virt.x + 40, virt.y + 40);
        await place(hidden, local.x + 600, local.y + 300);
    };

    for (const dmabuf of [false, true]) {
        const kind = dmabuf ? 'DMA-buf' : 'shared memory';
        const r = await record(`both on virtual, ${kind}`, dmabuf, bothOnVirtual, [hidden, control]);
        check(`${kind}: virtual monitor added`, r.up && r.virt, JSON.stringify(r.virt));
        if (!r.virt)
            continue;
        const v = viewKey(r.virt);
        check(`${kind}: stream format`, dmabuf ? r.format?.startsWith('DMABuf') : r.format && !r.format.startsWith('DMABuf'),
            `${r.format} ${r.error ?? ''}`);
        check(`${kind}: control window in the virtual stream`, full(r.last[ci(CONTROL)]),
            `last ${r.last[ci(CONTROL)]} of ${AREA}`);
        // The hidden window is on screen: the virtual monitor's own view
        // paints it, as it would paint it on a real screen.
        check(`${kind}: hidden window painted by the virtual monitor's view`,
            (r.probes.hidden.views[v] ?? 0) > 0, JSON.stringify(r.probes.hidden));
        check(`${kind}: hidden window in no capture paint`, r.probes.hidden.captures === 0,
            JSON.stringify(r.probes.hidden));
        check(`${kind}: compositor says the virtual monitor holds a hidden window`, r.hiddenOnVirtual === true,
            String(r.hiddenOnVirtual));
        const leaked = r.most[ci(HIDDEN)];
        if (fixed || !dmabuf)
            check(`${kind}: hidden window not in the virtual stream`, leaked === 0, `most ${leaked}`);
        else
            check(`${kind}: stock Mutter copies the view, hidden window in the stream`, full(leaked),
                `most ${leaked}`);
    }

    // The hidden window on the local screen only: it stays visible there,
    // and the virtual stream goes back to copying its view (the control
    // window is in no capture paint).
    const r = await record('hidden on local screen, DMA-buf', true, hiddenStaysLocal, [hidden, control]);
    if (r.virt) {
        const v = viewKey(r.virt), l = viewKey(r.local);
        check('local: hidden window painted by the local view', (r.probes.hidden.views[l] ?? 0) > 0,
            JSON.stringify(r.probes.hidden));
        check('local: hidden window not painted by the virtual view', !(v in r.probes.hidden.views),
            JSON.stringify(r.probes.hidden));
        check('local: control window in the virtual stream', full(r.last[ci(CONTROL)]),
            `last ${r.last[ci(CONTROL)]}`);
        check('local: hidden window not in the virtual stream', r.most[ci(HIDDEN)] === 0,
            `most ${r.most[ci(HIDDEN)]}`);
        check('local: compositor says the virtual monitor holds no hidden window', r.hiddenOnVirtual === false,
            String(r.hiddenOnVirtual));
        if (fixed && r.format?.startsWith('DMABuf'))
            check('local: virtual stream copies its view (no capture paint)', r.probes.control.captures === 0,
                JSON.stringify(r.probes.control));
    }
    hidden.proc.force_exit();
    control.proc.force_exit();
}

async function main() {
    for (let i = 0; i < 20 && (Main.overview.visible || Main.overview.animationInProgress); i++) {
        Main.overview.hide();
        await sleep(300);
    }
    try {
        await scenario();
    } catch (e) {
        check('driver', false, `${e}\n${e.stack}`);
    }
    GLib.file_set_contents(`${out}/result.json`, JSON.stringify({results, records}, null, 1));
    global.context.terminate();
}

// The automation runner calls run() only once org.gnome.Shell.PerfHelper is
// on the bus, which needs a session manager; a container has none. The
// checks start from init() instead and end the Shell themselves.
export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 6000, () => {
        main();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
