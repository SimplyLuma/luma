// SPDX-License-Identifier: Apache-2.0
// Conform captures for ADR-058, the Design Center's mockups/app-menus states:
// own (an app with its own header: Bookshelf, GTK 4, exports nothing),
// own-qt (Tessera, Qt, its menubar exported), menu, sub (inside Edit) and
// sys (Bookshelf's drawer), dark and light, at the run's monitor and scale.
// Writes <form>-<state>-<dark|light>.png to PRESENTATION_OUT.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import Pango from 'gi://Pango';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const results = [];
const out = GLib.getenv('PRESENTATION_OUT');
const source = GLib.getenv('PRESENTATION_SOURCE');
// The face Pango resolves for a label, its requested font and line height:
// a conform measurement means nothing if the rig lacks the design's font.
function fontReport(styleClass) {
    const walk = actor => actor.has_style_class_name?.(styleClass) ? actor
        : actor.get_children().reduce((found, child) => found ?? walk(child), null);
    const label = walk(global.stage);
    if (!label) return `${styleClass}: not found`;
    const layout = label.clutter_text.get_layout();
    const desc = label.get_theme_node().get_font();
    const face = layout.get_context().load_font(desc)?.describe();
    const [, logical] = layout.get_pixel_extents();
    return `${styleClass}: css "${desc.to_string()}" face "${face?.get_family()}" ${face ? face.get_size() / Pango.SCALE : '?'}pt line ${logical.height}px`;
}
// What the status area draws (fake devices in the rig), left to right.
function statusIcons() {
    const icons = actor => [...(actor instanceof St.Icon && actor.mapped ? [actor] : []),
        ...actor.get_children().flatMap(icons)];
    return icons(Main.panel.statusArea.quickSettings)
        .sort((a, b) => a.get_transformed_position()[0] - b.get_transformed_position()[0])
        .map(icon => icon.gicon?.to_string() ?? icon.icon_name);
}
// Logical boxes of the status bar's parts (clock label, chip and its
// children, status icons) and the window under it: what a conform compares.
function statusGeometry(p, am) {
    const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
    const box = a => {
        const [x, y] = a.get_transformed_position(), [w, h] = a.get_transformed_size();
        return `${a.visible ? '' : 'hidden '}${(x / scale).toFixed(1)},${(y / scale).toFixed(1)} ${(w / scale).toFixed(1)}x${(h / scale).toFixed(1)}`;
    };
    const chip = am.chip;
    const window = p._statusWindow, f = window?.get_frame_rect();
    return `clock ${box(p._time)} chip ${box(chip)} [${chip.get_style_class_name()}] children ${chip.get_children().map(box).join(' | ')} ` +
        `icons ${p._statusRight.get_children().map(box).join(' | ')} handle ${box(p._gestureBar.get_child())} ` +
        `window ${f ? `${f.x / scale},${f.y / scale} ${f.width / scale}x${f.height / scale} maximized ${window.is_maximized()} fullscreen ${window.is_fullscreen()}` : '-'}`;
}
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { resolve(); return GLib.SOURCE_REMOVE; }));
function check(name, ok, detail = '') {
    results.push({name, ok: Boolean(ok), detail: String(detail)});
    console.log(`[app-menus-capture] ${ok ? 'PASS' : 'FAIL'} ${name} ${detail}`);
}
async function until(fn, ms = 10000) {
    const end = GLib.get_monotonic_time() + ms * 1000;
    let value;
    while (!(value = fn()) && GLib.get_monotonic_time() < end) await sleep(50);
    return value;
}
// Step timing and stage paints since the last step: shows where a slow run spends its time.
let stepAt = GLib.get_monotonic_time(), paints = 0;
function step(name) {
    const now = GLib.get_monotonic_time();
    console.log(`[app-menus-capture] step ${name} ${Math.round((now - stepAt) / 1000)}ms ${paints} paints`);
    stepAt = now;
    paints = 0;
}
async function shot(name) {
    step(`before ${name}`);
    Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
    Gio._promisify(Shell.Screenshot, 'composite_to_stream');
    const [content] = await new Shell.Screenshot().screenshot_stage_to_content();
    const stream = Gio.File.new_for_path(`${out}/${name}.png`).replace(null, false, Gio.FileCreateFlags.NONE, null);
    // The texture is in device pixels (2x on a phone): keep them all.
    const texture = content.get_texture();
    await Shell.Screenshot.composite_to_stream(texture, 0, 0,
        texture.get_width(), texture.get_height(), 1, null, 0, 0, 1, stream);
    stream.close(null);
    step(`wrote ${name}`);
}
function desktopFile(id, name, icon) {
    const dir = `${GLib.get_home_dir()}/.local/share/applications`;
    GLib.mkdir_with_parents(dir, 0o755);
    GLib.file_set_contents(`${dir}/${id}.desktop`,
        `[Desktop Entry]\nType=Application\nName=${name}\nExec=true\nIcon=${icon}\nX-Flatpak=${id}\n`);
}
const children = [];
function launch(argv, env = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    for (const [k, v] of Object.entries(env)) launcher.setenv(k, v, true);
    children.push(launcher.spawnv(argv));
}
const windowFor = title => global.get_window_actors().map(a => a.meta_window).find(w => w.get_title() === title);

async function work() {
    const p = Main.presentation, am = p._appMenus;
    await until(() => p.mode !== 'desktop');
    const form = p.mode === 'tablet' ? 'tablet' : 'phone';
    St.Settings.get().inhibit_animations();
    global.stage.connect('after-paint', () => paints++);
    desktopFile('org.example.Tessera', 'Tessera', 'applications-graphics');
    desktopFile('org.example.Bookshelf', 'Bookshelf', 'accessories-dictionary');
    await sleep(800);
    launch(['python3', `${source}/tests/gnome-shell/app-menus/qt-menubar.py`, '--mockup',
        '--app-id', 'org.example.Tessera', '--title', 'Tessera'], {QT_QPA_PLATFORM: 'wayland', XDG_CURRENT_DESKTOP: 'GNOME'});
    launch(['python3', `${source}/tests/gnome-shell/app-menus/gtk-menubar.py`, '--gtk', '4', '--no-menubar', '--headerbar',
        '--app-id', 'org.example.Bookshelf', '--title', 'Bookshelf'],
    // The rig has no GPU: GTK 4's GL renderer runs on zink/lavapipe and blocks
    // the fixture's main loop 10-20 s a frame at scale 2, past Mutter's ping
    // ("Not Responding" over the drawer). The fixture's rendering is not under test.
    {GSK_RENDERER: 'cairo'});
    const tessera = await until(() => windowFor('Tessera'), 15000);
    const bookshelf = await until(() => windowFor('Bookshelf'), 15000);
    check('both apps map', tessera && bookshelf);
    const state = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
    for (const mode of ['dark', 'light']) {
        state.set_string('surface-treatment', mode);
        await sleep(300);
        const focus = async window => {
            Main.activateWindow(window);
            await until(() => p._statusWindow === window && am.chipTarget.visible);
            await sleep(600);
        };
        await focus(bookshelf);
        await shot(`${form}-own-${mode}`);
        console.log(`[app-menus-capture] status ${statusGeometry(p, am)}`);
        await focus(tessera);
        await until(() => am.source?.tree?.length >= 7);
        check(`${mode}: Tessera's menus exported`, am.source?.tree?.length >= 7, am.source?.kind);
        await shot(`${form}-own-qt-${mode}`);
        let d = am.openFocused();
        await sleep(400);
        await shot(`${form}-menu-${mode}`);
        {
            const box = a => { const [x] = a.get_transformed_position(); const [w] = a.get_transformed_size(); return `${x}+${w}`; };
            const e = d._search ?? am._drawer?._search;
            if (e) console.log(`[app-menus-capture] search entry ${box(e)} icon ${box(e.primary_icon)} text ${box(e.clutter_text)} hint ${e.hint_actor ? box(e.hint_actor) : '-'} scale ${St.ThemeContext.get_for_stage(global.stage).scale_factor}`);
        }
        d._activate(d.source.tree.find(n => n.label === 'Edit'));
        await until(() => d.describe().rows.length > 10, 3000);
        global.stage.set_key_focus(null);
        await sleep(400);
        await shot(`${form}-sub-${mode}`);
        am.close();
        await focus(bookshelf);
        d = am.openFocused();
        global.stage.set_key_focus(null);
        await sleep(400);
        await shot(`${form}-sys-${mode}`);
        console.log(`[app-menus-capture] font ${fontReport('luma-app-drawer-name')}`);
        console.log(`[app-menus-capture] status icons ${statusIcons().join(', ')}`);
        am.close();
        step('drawer closed');
        await sleep(200);
        step('after close');
        check(`${mode}: five states captured`, true, form);
    }
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
        work().catch(error => check('capture completed', false, `${error}\n${error.stack}`)).finally(() => {
            for (const child of children) child.force_exit();
            GLib.file_set_contents(`${out}/results.json`, JSON.stringify(results, null, 2));
            global.context.terminate();
        });
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
