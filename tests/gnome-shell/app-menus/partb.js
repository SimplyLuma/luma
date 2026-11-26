// SPDX-License-Identifier: Apache-2.0
// ADR-058 Part B: window decorations of handheld maximized windows. Starts in
// Tablet (PRESENTATION_INITIAL_MODE=tablet) with Xwayland (RIG_X11=1).
// - Qt over Wayland (Tessera) draws no title bar while handheld (Mutter 0055,
//   xdg-decoration server-side, nothing drawn) and gets it back live on the
//   desktop; its frame margins come from the fixture's own log.
// - libadwaita (PRESENTATION_ADW: a build with Luma's patches, 0044) is square
//   when maximized while handheld (the presentation portal's mode), round on
//   the desktop (0034), and shows no window buttons while handheld
//   (button-layout ':' through the Settings portal, ADR-058 rule 1).
// - Qt over X11 (Mutter's frame) shows no title bar while handheld.
// Writes partb-*.png and results.json to PRESENTATION_OUT.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GdkPixbuf from 'gi://GdkPixbuf';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const results = [];
const out = GLib.getenv('PRESENTATION_OUT');
const source = GLib.getenv('PRESENTATION_SOURCE');
const adw = GLib.getenv('PRESENTATION_ADW');
const log = `${out}/appmenu.log`;
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { resolve(); return GLib.SOURCE_REMOVE; }));
function check(name, ok, detail = '') {
    results.push({name, ok: Boolean(ok), detail: String(detail)});
    console.log(`[partb] ${ok ? 'PASS' : 'FAIL'} ${name} ${detail}`);
    return ok;
}
async function until(fn, ms = 10000) {
    const end = GLib.get_monotonic_time() + ms * 1000;
    let value;
    while (!(value = fn()) && GLib.get_monotonic_time() < end) await sleep(50);
    return value;
}
async function shot(name) {
    Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
    Gio._promisify(Shell.Screenshot, 'composite_to_stream');
    const [content] = await new Shell.Screenshot().screenshot_stage_to_content();
    const path = `${out}/${name}.png`;
    const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
    const texture = content.get_texture();
    await Shell.Screenshot.composite_to_stream(texture, 0, 0,
        texture.get_width(), texture.get_height(), 1, null, 0, 0, 1, stream);
    stream.close(null);
    return GdkPixbuf.Pixbuf.new_from_file(path);
}
// The pixel at stage (x, y) of a screenshot, as [r, g, b]. The screenshot is
// in device pixels and the stage in logical ones (1280 wide on the 2560 rig
// monitor, St scale 1), so the ratio comes from the image.
function pixel(pixbuf, x, y) {
    const k = pixbuf.get_width() / global.stage.width;
    const px = Math.round(x * k), py = Math.round(y * k);
    const data = pixbuf.get_pixels(), o = py * pixbuf.get_rowstride() + px * pixbuf.get_n_channels();
    return [data[o], data[o + 1], data[o + 2]];
}
const same = (a, b) => a.every((v, i) => Math.abs(v - b[i]) <= 8);
// A window's corners: the pixel 1 px in from each corner against one 40 px
// further in along the same edge row (logical px). Square corners match;
// 15 px round corners show what lies behind the window.
function corners(pixbuf, window) {
    const s = St.ThemeContext.get_for_stage(global.stage).scale_factor, f = window.get_frame_rect();
    const x0 = f.x, y0 = f.y, x1 = f.x + f.width, y1 = f.y + f.height;
    const rows = {'top-left': [x0 + s, y0 + s, x0 + 40 * s], 'top-right': [x1 - 2 * s, y0 + s, x1 - 41 * s],
        'bottom-left': [x0 + s, y1 - 2 * s, x0 + 40 * s], 'bottom-right': [x1 - 2 * s, y1 - 2 * s, x1 - 41 * s]};
    return Object.fromEntries(Object.entries(rows).map(([name, [x, y, inner]]) =>
        [name, {corner: pixel(pixbuf, x, y), inner: pixel(pixbuf, inner, y)}]));
}
const squareCount = c => Object.values(c).filter(v => same(v.corner, v.inner)).length;
// The fixture's last frame-margins line for an application: [top, left, right, bottom].
function margins(appId) {
    let text = '';
    try { text = new TextDecoder().decode(GLib.file_get_contents(log)[1]); } catch {}
    const lines = text.split('\n').filter(l => l.startsWith(`${appId} frame-margins `));
    return lines.length ? lines.at(-1).split(' ').slice(2).map(Number) : null;
}
const children = [];
function launch(argv, env = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    launcher.setenv('APPMENU_LOG', log, true);
    for (const [k, v] of Object.entries(env)) launcher.setenv(k, v, true);
    children.push(launcher.spawnv(argv));
}
// A short command's stdout, trimmed; killed after ms.
async function output(argv, env = {}, ms = 20000) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDOUT_PIPE});
    for (const [k, v] of Object.entries(env)) launcher.setenv(k, v, true);
    const proc = launcher.spawnv(argv);
    const timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { proc.force_exit(); return GLib.SOURCE_REMOVE; });
    try {
        const stdout = await new Promise((resolve, reject) => proc.communicate_utf8_async(null, null, (p, res) => {
            try { resolve(p.communicate_utf8_finish(res)[1]); } catch (e) { reject(e); }
        }));
        return (stdout ?? '').trim();
    } finally {
        GLib.source_remove(timer);
    }
}
function desktopFile(id, name) {
    const dir = `${GLib.get_home_dir()}/.local/share/applications`;
    GLib.mkdir_with_parents(dir, 0o755);
    GLib.file_set_contents(`${dir}/${id}.desktop`,
        `[Desktop Entry]\nType=Application\nName=${name}\nExec=true\nIcon=applications-graphics\nX-Flatpak=${id}\n`);
}
const windowFor = title => global.get_window_actors().map(a => a.meta_window).find(w => w.get_title() === title && !w.is_override_redirect());
const rect = w => { const s = St.ThemeContext.get_for_stage(global.stage).scale_factor, f = w.get_frame_rect(), b = w.get_buffer_rect();
    return `frame ${f.x / s},${f.y / s} ${f.width / s}x${f.height / s} buffer ${b.x / s},${b.y / s} ${b.width / s}x${b.height / s} (stage ${global.stage.width}, St scale ${s})`; };

// The Settings portal's ReadAll on the session bus, unpacked, or null.
// Asynchronous: the portal's backends may need this compositor to answer.
function portalReadAll(namespaces) {
    return new Promise(resolve => Gio.DBus.session.call('org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop',
        'org.freedesktop.portal.Settings', 'ReadAll', new GLib.Variant('(as)', [namespaces]),
        null, Gio.DBusCallFlags.NONE, 5000, null, (bus, res) => {
            try { resolve(bus.call_finish(res).deepUnpack()[0]); } catch { resolve(null); }
        }));
}
// The mode the Settings portal reports, or null.
const portalMode = async () => (await portalReadAll(['org.projectluma.presentation']))?.['org.projectluma.presentation']?.mode?.deepUnpack() ?? null;
// The button-layout the Settings portal reports, or null.
const portalButtons = async () => (await portalReadAll(['org.gnome.desktop.wm.preferences']))?.['org.gnome.desktop.wm.preferences']?.['button-layout']?.deepUnpack() ?? null;
// The fixture's last window-controls line for an application: [layout, non-empty GtkWindowControls].
function windowControls(appId) {
    let text = '';
    try { text = new TextDecoder().decode(GLib.file_get_contents(log)[1]); } catch {}
    const lines = text.split('\n').filter(l => l.startsWith(`${appId} window-controls `));
    if (!lines.length) return null;
    const [layout, shown] = lines.at(-1).split(' ').slice(2);
    return [layout, Number(shown)];
}
async function untilAsync(fn, ms = 10000) {
    const end = GLib.get_monotonic_time() + ms * 1000;
    let value;
    while (!(value = await fn()) && GLib.get_monotonic_time() < end) await sleep(100);
    return value;
}

async function work() {
    const p = Main.presentation;
    await until(() => p.mode === 'tablet');
    St.Settings.get().inhibit_animations();
    const state = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
    const wm = new Gio.Settings({schema_id: 'org.gnome.desktop.wm.preferences'});
    state.set_string('surface-treatment', 'light');
    desktopFile('org.example.Tessera', 'Tessera');
    desktopFile('org.example.TesseraX', 'Tessera X11');
    desktopFile('org.example.Adw', 'Adw');

    // The presentation portal, before any libadwaita application starts.
    launch(['python3', `${source}/tests/gnome-shell/app-menus/presentation-portal.py`],
        {PYTHONPATH: `${source}/src/luma-platform/portal`});
    check('the presentation portal serves org.projectluma.presentation on the bus',
        await untilAsync(async () => await portalMode() === 'tablet', 10000), await portalMode());
    const adwEnv = {LD_LIBRARY_PATH: `${adw}/src`, GI_TYPELIB_PATH: `${adw}/src`, GSK_RENDERER: 'cairo'};
    // Asynchronous: importing Gtk connects to this compositor, so a
    // synchronous spawn here would deadlock until the rig's timeout.
    const version = await output(['python3', '-c',
        'import gi; gi.require_version("Adw", "1"); from gi.repository import Adw; print(Adw.get_major_version(), Adw.get_minor_version(), Adw.get_micro_version())'],
    adwEnv);
    if (!check('the fixture loads the Luma libadwaita build (1.9.3, the system has 1.9.4)', version === '1 9 3', version))
        throw new Error('libadwaita fixture build not loaded');

    launch(['python3', `${source}/tests/gnome-shell/app-menus/qt-menubar.py`, '--mockup',
        '--app-id', 'org.example.Tessera', '--title', 'Tessera'], {QT_QPA_PLATFORM: 'wayland', XDG_CURRENT_DESKTOP: 'GNOME'});
    launch(['python3', `${source}/tests/gnome-shell/presentation/inset-client.py`, '--toolkit', 'adw',
        '--app-id', 'org.example.Adw'], adwEnv);
    launch(['python3', `${source}/tests/gnome-shell/app-menus/qt-menubar.py`, '--mockup',
        '--app-id', 'org.example.TesseraX', '--title', 'Tessera X11'], {QT_QPA_PLATFORM: 'xcb', XDG_CURRENT_DESKTOP: 'GNOME'});
    const qt = await until(() => windowFor('Tessera'), 20000);
    const adwWindow = await until(() => windowFor('Adw'), 20000);
    const x11 = await until(() => windowFor('Tessera X11'), 20000);
    check('three apps map', qt && adwWindow && x11);
    for (const w of [qt, adwWindow, x11])
        check(`Tablet: ${w.get_title()} maximized`, await until(() => w.is_maximized(), 8000), rect(w));

    const focus = async window => {
        Main.activateWindow(window);
        await until(() => global.display.focus_window === window);
        await sleep(1200);
    };
    // Qt over Wayland: no title bar while handheld.
    await focus(qt);
    const handheldQt = await until(() => margins('org.example.Tessera')?.[0] === 0 && margins('org.example.Tessera'), 6000);
    check('Tablet: Qt (Wayland) draws no title bar (frame margins 0)', handheldQt, JSON.stringify(margins('org.example.Tessera')));
    await shot('partb-tablet-own-qt');

    // libadwaita: square while handheld.
    await focus(adwWindow);
    let c = corners(await shot('partb-tablet-adw'), adwWindow);
    check('Tablet: libadwaita maximized window is square (4/4 corners)', squareCount(c) === 4, `${rect(adwWindow)} ${JSON.stringify(c)}`);
    // ADR-058 rule 1: button-layout ':' leaves only the header's own contents.
    check('Tablet: libadwaita shows no window buttons (decoration layout ":")',
        await until(() => windowControls('org.example.Adw')?.join(' ') === ': 0', 6000),
        `fixture ${JSON.stringify(windowControls('org.example.Adw'))} portal button-layout ${JSON.stringify(await portalButtons())} dconf ${JSON.stringify(wm.get_string('button-layout'))}`);

    // Qt over X11: what Mutter's frame does.
    await focus(x11);
    await until(() => !x11.decorated && margins('org.example.TesseraX')?.[0] === 0, 4000);
    c = corners(await shot('partb-tablet-x11'), x11);
    check('Tablet: X11 window has no Mutter frame (no title bar)', !x11.decorated && margins('org.example.TesseraX')?.[0] === 0,
        `decorated ${x11.decorated} margins ${JSON.stringify(margins('org.example.TesseraX'))} ${rect(x11)}`);

    // Desktop: Qt's own title bar comes back live; libadwaita keeps 0034's round corners.
    state.set_string('presentation-mode', 'desktop');
    check('Desktop: presentation and handheld windows off',
        await until(() => p.mode === 'desktop' && !global.display.get_handheld_windows?.(), 8000));
    const desktopQt = await until(() => margins('org.example.Tessera')?.[0] > 0 && margins('org.example.Tessera'), 6000);
    check('Desktop: Qt (Wayland) has its own title bar back, live', desktopQt, `${JSON.stringify(margins('org.example.Tessera'))} ${rect(qt)}`);
    check('Desktop: the X11 window has its frame back', await until(() => x11.decorated, 4000), `${rect(x11)}`);
    // A Qt window opened on the desktop decorates itself the same way.
    launch(['python3', `${source}/tests/gnome-shell/app-menus/qt-menubar.py`, '--mockup',
        '--app-id', 'org.example.Tessera2', '--title', 'Tessera 2'], {QT_QPA_PLATFORM: 'wayland', XDG_CURRENT_DESKTOP: 'GNOME'});
    const qt2 = await until(() => windowFor('Tessera 2'), 20000);
    const fresh = await until(() => margins('org.example.Tessera2'), 6000);
    check('Desktop: a Qt window opened on the desktop has the same title bar', JSON.stringify(fresh) === JSON.stringify(desktopQt),
        `${JSON.stringify(fresh)} vs ${JSON.stringify(desktopQt)}`);
    qt2?.delete(global.get_current_time());
    await sleep(500);
    adwWindow.maximize();
    await until(() => adwWindow.is_maximized(), 4000);
    await focus(adwWindow);
    c = corners(await shot('partb-desktop-adw'), adwWindow);
    check('Desktop: libadwaita maximized window keeps round corners (0034)', squareCount(c) === 0, `${rect(adwWindow)} ${JSON.stringify(c)}`);
    check('Desktop: libadwaita has its window buttons back, live',
        await until(() => windowControls('org.example.Adw')?.[0] === wm.get_string('button-layout') && windowControls('org.example.Adw')[1] > 0, 6000),
        `fixture ${JSON.stringify(windowControls('org.example.Adw'))} portal button-layout ${JSON.stringify(await portalButtons())} dconf ${JSON.stringify(wm.get_string('button-layout'))}`);
    adwWindow.unmaximize();
    await focus(qt);
    await shot('partb-desktop-qt');

    // Back to Tablet: the title bar goes again.
    state.set_string('presentation-mode', 'tablet');
    await until(() => p.mode === 'tablet' && global.display.get_handheld_windows?.(), 8000);
    check('Back in Tablet: Qt (Wayland) drops its title bar again, live',
        await until(() => margins('org.example.Tessera')?.[0] === 0, 6000), JSON.stringify(margins('org.example.Tessera')));
    check('Back in Tablet: the X11 window loses its frame again', await until(() => !x11.decorated, 4000), rect(x11));
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
        work().catch(error => check('scenario completed', false, `${error}\n${error.stack}`)).finally(() => {
            for (const child of children) child.force_exit();
            GLib.file_set_contents(`${out}/results.json`, JSON.stringify(results, null, 2));
            global.context.terminate();
        });
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
