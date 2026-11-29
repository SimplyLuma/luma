// SPDX-License-Identifier: Apache-2.0
// Monitor hotplug: the real Luma Shell loses every monitor and gets one back, CYCLES times, with windows open and the
// session snapshot running while no monitor exists. Logs HOTPROBE lines; the run is judged from the Shell log.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OUT = GLib.getenv('OUT') ?? '/out';
const DIR = GLib.getenv('PROBE_DIR') ?? '/h';
const TAG = GLib.getenv('TAG') ?? 'run';
const POSTURE = GLib.getenv('POSTURE') ?? 'desktop';
const CYCLES = Number(GLib.getenv('CYCLES') ?? 4);
const SIZES = (GLib.getenv('SIZES') ?? '1920x1080,1280x720,2560x1440:1.5').split(',');
const wait = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
const lines = [];
const log = s => { lines.push(s); console.log(`HOTPROBE ${s}`); };
async function until(pred, ms = 8000, step = 50) {
    const end = GLib.get_monotonic_time() + ms * 1000;
    while (GLib.get_monotonic_time() < end) {
        try { if (pred()) return true; } catch {}
        await wait(step);
    }
    return false;
}
function sh(cmd) {
    return new Promise(resolve => {
        try {
            const p = Gio.Subprocess.new(['bash', '-c', cmd], Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE);
            p.communicate_utf8_async(null, null, (proc, res) => {
                let out = '';
                try { [, out] = proc.communicate_utf8_finish(res); } catch (e) { out = String(e); }
                resolve((out ?? '').trim());
            });
        } catch (e) { resolve(String(e)); }
    });
}
const spawn = argv => Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE);
let vmon = null;
function addMonitor(spec) {
    const [size, scale = '1'] = spec.split(':');
    vmon = spawn(['python3', `${DIR}/vmon.py`, size, scale]);
}
function removeMonitor() {
    vmon = null;
    return sh('kill -TERM $(cat /tmp/vmon.pid) && rm -f /tmp/vmon.pid; true');
}
async function shot(name) {
    if (!Main.layoutManager.primaryMonitor) return;
    try {
        const shooter = new Shell.Screenshot();
        const [content] = await shooter.screenshot_stage_to_content();
        const texture = content.get_texture();
        const file = Gio.File.new_for_path(`${OUT}/${TAG}-${name}.png`);
        const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
        await Shell.Screenshot.composite_to_stream(texture, 0, 0, texture.get_width(), texture.get_height(), 1, null, 0, 0, 1, stream);
        stream.close(null);
    } catch (err) {
        log(`shot ${name} failed: ${err}`);
    }
}
const nMon = () => Main.layoutManager.monitors.length;
function state(label) {
    const m = Main.layoutManager.primaryMonitor;
    const p = Main.presentation;
    const wins = global.display.list_all_windows().filter(w => w.get_window_type() === 0);
    const ws = wins.map(w => {
        const f = w.get_frame_rect();
        return `${w.get_title()}@${w.get_monitor()}:${f.x},${f.y},${f.width}x${f.height}${w.is_maximized?.() ? ':max' : ''}`;
    }).join(' ');
    const inside = m ? wins.every(w => {
        const f = w.get_frame_rect();
        return w.get_monitor() === 0 && f.x < m.x + m.width && f.y < m.y + m.height && f.x + f.width > m.x && f.y + f.height > m.y;
    }) : null;
    log(`${label}: monitors=${nMon()} primary=${m ? `${m.width}x${m.height}@${m.geometry_scale}` : 'none'} ` +
        `mode=${p?.mode ?? '-'} tv=${p?._tv?.active ?? '-'} home=${p?._home?.visible ?? '-'} ` +
        `stage=${global.stage.width}x${global.stage.height} windowsInside=${inside} ${ws}`);
    return {m, inside};
}
async function setPosture() {
    if (POSTURE === 'desktop') return;
    if (!Main.presentation) {
        try {
            const Presentation = await import('resource:///org/gnome/shell/ui/lumaPresentation/presentation.js');
            new Presentation.Presentation({stylesheet: Gio.File.new_for_uri('resource:///org/gnome/shell/theme/luma-presentation.css')});
        } catch (e) { log(`presentation: ${e}\n${e.stack}`); }
    }
    const p = Main.presentation;
    if (!p) return;
    await until(() => p._proxy?.g_name_owner, 15000, 100);
    if (p._proxy?.g_name_owner) {
        if (POSTURE === 'tv') p._call('SetPosture', new GLib.Variant('(s)', ['tv']), () => p._refresh(), e => log(`SetPosture: ${e}`));
        else p._call('SetPresentation', new GLib.Variant('(s)', [POSTURE === 'phone' ? 'mobile' : 'tablet']), () => p._refresh(), e => log(`SetPresentation: ${e}`));
        const ok = await until(() => POSTURE === 'tv' ? p._tv?.active : p.mode !== 'desktop', 8000, 100);
        log(`posture ${POSTURE} (service): ${ok} mode=${p.mode} tv=${p._tv?.active}`);
        return;
    }
    const snap = JSON.parse(JSON.stringify(p._state ?? {}));
    if (POSTURE === 'tv') snap.posture = {effective: 'tv', selected: 'tv'};
    else { snap.presentation = {effective: POSTURE === 'phone' ? 'mobile' : 'tablet', selected: POSTURE === 'phone' ? 'mobile' : 'tablet'}; snap.posture = {effective: 'handheld', selected: 'automatic'}; }
    snap.favorites ??= []; snap.home_layouts ??= {};
    try { p._snapshot(snap); } catch (e) { log(`posture failed: ${e}\n${e.stack}`); }
    const ok = await until(() => POSTURE === 'tv' ? p._tv?.active : p.mode !== 'desktop', 8000, 100);
    log(`posture ${POSTURE}: ${ok} mode=${p.mode} tv=${p._tv?.active} state=${JSON.stringify(p._state?.posture)}`);
}
async function snapshotNow(label) {
    if (!Main.lumaSession) { log(`${label}: no lumaSession`); return; }
    try {
        Main.lumaSession._frozen = false;
        const s = await Main.lumaSession.snapshot('rig');
        log(`${label}: snapshot ${s ? `${s.windows.length} windows, ${s.monitors?.length} monitors` : 'skipped'}`);
    } catch (e) { log(`${label}: snapshot threw ${e}`); }
}
async function work() {
    log(`start posture=${POSTURE} monitors=${nMon()} initial=${GLib.getenv('INITIAL') ?? '0'}`);
    if (nMon() === 0) {
        state('boot without monitor');
        addMonitor(SIZES[0]);
        log(`first monitor: ${await until(() => nMon() === 1, 10000)}`);
        await wait(1500);
    }
    await setPosture();
    const w = spawn(['python3', `${DIR}/win.py`, '3']);
    await until(() => global.display.list_all_windows().filter(x => x.get_window_type() === 0).length >= 3, 15000);
    await wait(2000);
    state('before');
    await shot('0-before');
    let ok = 0;
    const fatal = () => GLib.log_set_always_fatal(GLib.LogLevelFlags.LEVEL_CRITICAL | GLib.LogLevelFlags.LEVEL_ERROR | GLib.LogLevelFlags.FLAG_FATAL);
    if (GLib.getenv('FATAL') === '1') {
        log('criticals fatal from here');
        GLib.log_set_always_fatal(GLib.LogLevelFlags.LEVEL_CRITICAL | GLib.LogLevelFlags.LEVEL_ERROR | GLib.LogLevelFlags.FLAG_FATAL);
    }
    for (let i = 1; i <= CYCLES; i++) {
        await removeMonitor();
        const gone = await until(() => nMon() === 0, 8000);
        await wait(300);
        state(`cycle ${i} unplugged (${gone})`);
        if (GLib.getenv('FATAL') === 'late') { await wait(1500); log('criticals fatal from here'); fatal(); }
        await snapshotNow(`cycle ${i} unplugged`);
        global.display.list_all_windows().forEach(x => x.get_window_type() === 0 && x.activate(global.get_current_time()));
        await wait(3800); // past SETTLE_MS: the periodic snapshot runs by itself
        addMonitor(SIZES[i % SIZES.length]);
        const back = await until(() => nMon() === 1, 10000);
        await wait(2500);
        const {m, inside} = state(`cycle ${i} replugged (${back})`);
        await snapshotNow(`cycle ${i} replugged`);
        await shot(`${i}-replugged`);
        if (back && m && inside) ok++;
    }
    log(`RESULT cycles=${CYCLES} restored=${ok}`);
    w.force_exit();
}
let started = false;
export function init() {
    GLib.mkdir_with_parents(OUT, 0o755);
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, Number(GLib.getenv('SETTLE') ?? 8000), () => {
        if (!started) {
            started = true;
            work().catch(e => log(`ERROR ${e}\n${e.stack}`)).finally(() => {
                GLib.file_set_contents(`${OUT}/${TAG}.txt`, lines.join('\n') + '\n');
                global.context.terminate();
            });
        }
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
