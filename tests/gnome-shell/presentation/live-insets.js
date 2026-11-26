// SPDX-License-Identifier: Apache-2.0
// Live evidence for window insets with real applications: Luma's Flatpak
// apps (Filer, Tide, Notes, OpenLator) and third-party GTK 3, libadwaita and
// Qt apps, in Tablet and Mobile at monitor scales 1.5 and 2. Each window's
// frame, committed size and buffer are written to insets.json next to a
// screenshot. PRESENTATION_LIVE_FLATPAK_ARGS adds `flatpak run` arguments
// (the LumaUI under test); PRESENTATION_FLATPAK_DIR names the installation;
// PRESENTATION_LIVE_APPS picks apps by name.
// Run: rig.sh tests/gnome-shell/presentation/live-insets.js PRESENTATION_FRACTIONAL=1 \
//   PRESENTATION_MONITOR=2196x1464 PRESENTATION_TIMEOUT=900 RIG_X11=1
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {start} from '../../../src/luma-shell-presentation/preview-adapter.js';

const results = [], records = [];
const out = GLib.getenv('PRESENTATION_OUT');
const source = GLib.getenv('PRESENTATION_SOURCE');
const flatpakArgs = GLib.getenv('PRESENTATION_LIVE_FLATPAK_ARGS') ?? '';
const scales = (GLib.getenv('PRESENTATION_SCALES') ?? '1.5,2').split(',').map(Number);
const modes = (GLib.getenv('PRESENTATION_LIVE_MODES') ?? 'tablet,mobile').split(',');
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
async function setScale(wanted) {
    const [serial, monitors] = await displayCall('GetCurrentState');
    const [spec, modeList] = monitors[0];
    const mode = modeList.find(item => item[6]['is-current']?.deep_unpack());
    const scale = mode[5].reduce((best, value) => Math.abs(value - wanted) < Math.abs(best - wanted) ? value : best);
    await displayCall('ApplyMonitorsConfig', new GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
        [serial, 1, [[0, 0, scale, 0, true, [[spec[0], mode[0], {}]]]], {'layout-mode': new GLib.Variant('u', 1)}]));
    await sleep(900);
    return scale;
}

// lumaui: the app's windows inset themselves (LumaUI's handheld frame).
const apps = [
    {name: 'filer', exec: `env FLATPAK_SYSTEM_DIR=${GLib.getenv("PRESENTATION_FLATPAK_DIR") ?? "/var/lib/flatpak"} flatpak run ${flatpakArgs} org.gnome.Nautilus`, lumaui: true},
    {name: 'tide', exec: `env FLATPAK_SYSTEM_DIR=${GLib.getenv("PRESENTATION_FLATPAK_DIR") ?? "/var/lib/flatpak"} flatpak run ${flatpakArgs} org.projectluma.Tide`, lumaui: true},
    {name: 'notes', exec: `env FLATPAK_SYSTEM_DIR=${GLib.getenv("PRESENTATION_FLATPAK_DIR") ?? "/var/lib/flatpak"} flatpak run ${flatpakArgs} org.projectluma.Notes`, lumaui: true},
    {name: 'openlator', exec: `env FLATPAK_SYSTEM_DIR=${GLib.getenv("PRESENTATION_FLATPAK_DIR") ?? "/var/lib/flatpak"} flatpak run ${flatpakArgs} io.github.nmcmil.OpenLator`},
    {name: 'gtk3-demo', exec: 'gtk3-demo'},
    {name: 'adwaita-demo', exec: 'adwaita-1-demo'},
    {name: 'qt', exec: `env QT_QPA_PLATFORM=wayland python3 ${source}/tests/gnome-shell/presentation/inset-client.py --toolkit qt --app-id org.example.LiveQt`},
    {name: 'x11-gtk3', exec: 'env GDK_BACKEND=x11 gtk3-widget-factory'},
].filter(app => !GLib.getenv('PRESENTATION_LIVE_APPS') || GLib.getenv('PRESENTATION_LIVE_APPS').split(',').includes(app.name));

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
async function place(p, app, label) {
    const path = `${GLib.get_user_data_dir()}/applications/org.example.Live-${app.name}.desktop`;
    GLib.file_set_contents(path, `[Desktop Entry]\nType=Application\nName=${app.name}\nIcon=application-x-executable\nExec=${app.exec}\n`);
    const before = new Set(global.get_window_actors().map(actor => actor.meta_window));
    GioUnix.DesktopAppInfo.new_from_filename(path).launch([], global.create_app_launch_context(0, -1));
    let window = null;
    for (let n = 0; n < 300 && !window; n++) {
        window = global.get_window_actors().map(actor => actor.meta_window)
            .find(w => !before.has(w) && w.get_window_type() === Meta.WindowType.NORMAL);
        if (!window) await sleep(100);
    }
    if (!window) { check(`${label} ${app.name}: mapped`, false); return; }
    let last = '';
    for (let n = 0; n < 40; n++) {
        await sleep(250);
        const now = JSON.stringify([plain(window.get_frame_rect()), surfaceSize(window), window.get_insets_itself?.()]);
        if (now === last && n > 6) break;
        last = now;
    }
    const m = Main.layoutManager.primaryMonitor, f = window.get_frame_rect(), b = window.get_buffer_rect();
    const insets = p.windowInsets(window), surface = surfaceSize(window);
    const record = {label, app: app.name, title: window.get_title(), wmClass: window.get_wm_class(),
        x11: window.get_client_type() === Meta.WindowClientType.X11, monitor: plain(m), frame: plain(f),
        buffer: plain(b), surface, insets, insetsItself: window.get_insets_itself?.(), fullscreen: window.is_fullscreen(),
        clientFullscreen: window.get_client_fullscreen?.(), statusBottom: m.y + Math.round(p._status.height),
        gestureTop: Math.round(p._gestureBar.get_transformed_extents().get_y())};
    records.push(record);
    const detail = JSON.stringify(record);
    const top = insets.top, bottom = insets.bottom;
    check(`${label} ${app.name}: ${record.clientFullscreen ? 'fullscreen' : 'maximized'} frame is the screen less its insets`,
        (record.clientFullscreen ? window.is_fullscreen() : window.is_maximized() && !window.is_fullscreen()) &&
        f.x === m.x && f.y === m.y + top && f.width === m.width && f.height === m.height - top - bottom, detail);
    if (app.lumaui !== undefined)
        check(`${label} ${app.name}: ${app.lumaui ? 'insets itself' : 'does not inset itself'}`,
            Boolean(record.insetsItself) === app.lumaui, detail);
    if (!record.insetsItself && !record.clientFullscreen)
        check(`${label} ${app.name}: between the status bar and the gesture bar`,
            f.y === record.statusBottom && f.y + f.height === record.gestureTop, detail);
    check(`${label} ${app.name}: nothing cut off (committed size and buffer are the frame)`,
        surface[0] === f.width && surface[1] === f.height && b.y + b.height <= m.y + m.height - bottom, detail);
    await shot(`${label}-${app.name}`);
    const pid = window.get_pid();
    window.delete(global.get_current_time());
    for (let n = 0; n < 30 && window.get_compositor_private(); n++) await sleep(100);
    if (window.get_compositor_private() && pid > 0) GLib.spawn_command_line_sync(`kill ${pid}`);
    await sleep(300);
}

async function work() {
    const adapter = start(`${source}/src/luma-shell-presentation`, {widgets: []});
    const p = adapter.presentation;
    await sleep(1000);
    for (const wanted of scales) {
        await setScale(wanted);
        for (const mode of modes) {
            p._call('SetPresentation', new GLib.Variant('(s)', [mode]));
            await sleep(1800);
            for (const app of apps) await place(p, app, `${mode}@${wanted}`);
        }
    }
    adapter.stop();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 6000, () => {
        work().catch(error => check('scenario completed', false, `${error}\n${error.stack}`)).finally(() => {
            GLib.file_set_contents(`${out}/insets.json`, JSON.stringify(records, null, 2));
            GLib.file_set_contents(`${out}/results.json`, JSON.stringify(results, null, 2));
            global.context.terminate();
        });
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
