// SPDX-License-Identifier: GPL-2.0-or-later
// St box-shadow vs CSS: translucent, opaque and inset boxes with and without a
// box-shadow over a flat backdrop (cases.json, the same scene as spec.html),
// captured to SHADOW_OUT/shell.png. With SHADOW_PERF=1 it instead repaints 48
// shadowed translucent boxes for 240 frames and writes the stage update time.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
Gio._promisify(Shell.Screenshot, 'composite_to_stream');

const out = GLib.getenv('SHADOW_OUT');
const here = GLib.path_get_dirname(GLib.getenv('SHADOW_PROBE'));
const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => r() ?? GLib.SOURCE_REMOVE));
const write = (name, obj) => GLib.file_set_contents(`${out}/${name}`, JSON.stringify(obj, null, 1));

function style(c) {
    return `background-color: ${c.bg}; border-radius: ${c.radius}px;${c.shadow ? ` box-shadow: ${c.shadow};` : ''}`;
}

function scene(cases, [w, h], backdrop = '#b4b4b4') {
    const root = new St.Widget({x: 0, y: 0, width: w, height: h, style: `background-color: ${backdrop};`});
    for (const c of cases)
        root.add_child(new St.Widget({x: c.x, y: c.y, width: c.w, height: c.h, style: style(c)}));
    global.stage.add_child(root);
    return root;
}

async function shot(path, w, h) {
    const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
    const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
    await Shell.Screenshot.composite_to_stream(content.get_texture(), 0, 0, w * scale, h * scale, scale,
        null, 0, 0, 1, stream);
    stream.close(null);
}

async function perf(size) {
    const cases = [];
    for (let i = 0; i < 48; i++) {
        cases.push({x: 20 + (i % 8) * 116, y: 40 + Math.floor(i / 8) * 96, w: 84, h: 60, radius: 16,
            bg: 'rgba(32,33,36,0.78)', shadow: '0 8px 24px -4px rgba(0,0,0,0.24)'});
    }
    const root = scene(cases, size);
    await sleep(1500);
    const ms = [];
    let t0 = 0;
    const a = global.stage.connect('before-update', () => (t0 = GLib.get_monotonic_time()));
    const b = global.stage.connect('after-update', () => t0 && ms.push((GLib.get_monotonic_time() - t0) / 1000));
    for (let i = 0; i < 240; i++) {
        root.queue_redraw();
        await new Promise(r => {
            const id = global.stage.connect('after-update', () => { global.stage.disconnect(id); r(); });
        });
    }
    global.stage.disconnect(a);
    global.stage.disconnect(b);
    ms.sort((x, y) => x - y);
    const r = v => Math.round(v * 1000) / 1000;
    write('perf.json', {frames: ms.length, mean: r(ms.reduce((s, v) => s + v, 0) / ms.length),
        p50: r(ms[Math.floor(ms.length / 2)]), p95: r(ms[Math.floor(ms.length * 0.95)])});
}

async function main() {
    const spec = JSON.parse(new TextDecoder().decode(GLib.file_get_contents(`${here}/cases.json`)[1]));
    try {
        if (GLib.getenv('SHADOW_PERF') === '1') {
            await perf(spec.size);
        } else {
            scene(spec.cases, spec.size, spec.backdrop);
            await sleep(1500);
            await shot(`${out}/shell.png`, ...spec.size);
        }
        write('done.json', {ok: true});
    } catch (e) {
        write('done.json', {ok: false, error: `${e}`});
    }
    global.context.terminate();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 3000, () => {
        main();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
