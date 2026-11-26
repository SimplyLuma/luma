// SPDX-License-Identifier: Apache-2.0
// ADR-058 in the headless Shell (PRESENTATION_INITIAL_MODE=tablet|mobile):
// handheld window settings and their restore on Desktop, the Registrar, the
// chip, the drawer over a GTK 4 and a GTK 3 menubar (org.gtk.Menus), an app
// that exports nothing, Qt over DBusMenu (Wayland appmenu, or RIG_X11=1 and
// the Registrar), activation, toggles, search, Escape, F10, Close, a
// client's minimize going Home, the dock's long press, and Desktop unchanged.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const results = [];
const out = GLib.getenv('PRESENTATION_OUT');
const source = GLib.getenv('PRESENTATION_SOURCE');
const x11 = GLib.getenv('RIG_X11') === '1';
const log = `${out}/appmenu.log`;
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { resolve(); return GLib.SOURCE_REMOVE; }));
function check(name, ok, detail = '') {
    results.push({name, ok: Boolean(ok), detail: typeof detail === 'string' ? detail : JSON.stringify(detail)});
    console.log(`[app-menus] ${ok ? 'PASS' : 'FAIL'} ${name} ${detail}`);
}
async function until(fn, ms = 8000) {
    const end = GLib.get_monotonic_time() + ms * 1000;
    let value;
    while (!(value = fn()) && GLib.get_monotonic_time() < end) await sleep(50);
    return value;
}
const logged = () => { try { return new TextDecoder().decode(GLib.file_get_contents(log)[1]); } catch { return ''; } };
const wm = new Gio.Settings({schema_id: 'org.gnome.desktop.wm.preferences'});
const lookup = id => Gio.SettingsSchemaSource.get_default().lookup(id, true);
const xsettings = lookup('org.gnome.settings-daemon.plugins.xsettings') ? new Gio.Settings({schema_id: 'org.gnome.settings-daemon.plugins.xsettings'}) : null;
const menubarOverride = () => xsettings?.get_value('overrides').deep_unpack()['Gtk/ShellShowsMenubar']?.unpack();
const keyboard = global.stage.context.get_backend().get_default_seat().create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
async function key(keyval) {
    keyboard.notify_keyval(GLib.get_monotonic_time(), keyval, Clutter.KeyState.PRESSED);
    keyboard.notify_keyval(GLib.get_monotonic_time() + 10, keyval, Clutter.KeyState.RELEASED);
    await sleep(150);
}
function desktopFile(id, name, extra = '') {
    const dir = `${GLib.get_home_dir()}/.local/share/applications`;
    GLib.mkdir_with_parents(dir, 0o755);
    GLib.file_set_contents(`${dir}/${id}.desktop`,
        `[Desktop Entry]\nType=Application\nName=${name}\nExec=true\nIcon=applications-graphics\nX-Flatpak=${id}\n${extra}`);
}
const children = [];
function launch(argv, env = {}) {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    launcher.setenv('APPMENU_LOG', log, true);
    for (const [k, v] of Object.entries(env)) launcher.setenv(k, v, true);
    const child = launcher.spawnv(argv);
    children.push(child);
    return child;
}
const windowFor = title => global.get_window_actors().map(a => a.meta_window).find(w => w.get_title() === title && !w.is_override_redirect());

async function drawerFor(p, title, kind, tops) {
    const am = p._appMenus;
    const window = await until(() => windowFor(title), 15000);
    check(`${title}: window maps`, window);
    if (!window) return null;
    Main.activateWindow(window);
    await until(() => p._statusWindow === window && am.chipTarget.visible);
    check(`${title}: chip after the time, in the status bar`, am.chipTarget.visible &&
        p._status.get_children().indexOf(am.chipTarget) === p._status.get_children().indexOf(p._clockButton) + 1);
    check(`${title}: chip shows the name only on a tablet`, am._chipName.visible === (p.mode === 'tablet'), am._chipName.text);
    if (kind) {
        // Submenus load after the top level; wait for every one.
        await until(() => am.source?.kind === kind && am.source.tree.length >= tops.length &&
            am.source.tree.every(n => n.children?.length));
        check(`${title}: menus read over ${kind}`, am.source?.kind === kind &&
            JSON.stringify(am.source.tree.map(n => n.label)) === JSON.stringify(tops), am.source?.tree?.map(n => n.label));
    }
    return window;
}

async function gtkCase(p, gtk) {
    const am = p._appMenus, title = `Tessera${gtk}`;
    launch(['python3', `${source}/tests/gnome-shell/app-menus/gtk-menubar.py`, '--gtk', gtk,
        '--app-id', 'org.example.Tessera', '--title', title]);
    const window = await drawerFor(p, title, 'gtk', ['File', 'Edit']);
    if (!window) return;
    // Over a window the Shell insets, the status bar is the Shell's own band.
    const inset = !(window.get_insets_itself?.());
    check(`GTK ${gtk}: status bar band over an inset window`, !inset || ['#000000', '#f5f6f9'].includes(p._statusGround),
        String(p._statusGround));
    // Open from the chip: the drawer, the header line, search, the system actions.
    am.chipTarget.emit('clicked', 1);
    let d = await until(() => am.drawer);
    let view = d?.describe();
    check(`GTK ${gtk}: chip opens the drawer`, am.isOpen && am.chip.has_style_pseudo_class('checked'));
    check(`GTK ${gtk}: header says its menus come from the app`, view?.subtitle === 'Flatpak · its menus, from the app', view?.subtitle);
    check(`GTK ${gtk}: search shown with exported menus`, view?.search);
    const actions = p.mode === 'tablet' ? ['Close', 'Beside…', 'App info'] : ['Close', 'App info'];
    check(`GTK ${gtk}: system actions at the foot`, JSON.stringify(view?.actions) === JSON.stringify(actions), view?.actions);
    await sleep(500);
    const geometry = (() => {
        const [x, y] = d.panel.get_transformed_position(), [w, h] = d.panel.get_transformed_size();
        return {x, y, w: Math.round(w / p._scale), h};
    })();
    const width = p.mode === 'tablet' ? 360 : Math.min(320, Main.layoutManager.primaryMonitor.width / p._scale - 52);
    check(`GTK ${gtk}: places-drawer width, left edge, full height`, geometry.w === width && geometry.y === 0, geometry);
    // Into Edit: accelerators, disabled, separator, check, submenu.
    d._activate(d.source.tree.find(n => n.label === 'Edit'));
    view = d.describe();
    const rows = view.rows;
    check(`GTK ${gtk}: Edit shows a Back row and the menu's items`, JSON.stringify(view.path) === '["Edit"]' &&
        rows[0].kind?.includes('subhead'), rows);
    const undo = rows.find(r => r.label === 'Undo Move object'), redo = rows.find(r => r.label === 'Redo');
    check(`GTK ${gtk}: accelerators as the app gives them`, undo?.accel === 'Ctrl+Z' && redo?.accel === 'Shift+Ctrl+Z', [undo, redo]);
    check(`GTK ${gtk}: disabled items`, redo && !redo.enabled && undo?.enabled);
    check(`GTK ${gtk}: separators between sections`, rows.filter(r => r.kind?.includes('gap')).length === 2, rows.map(r => r.label ?? r.kind));
    check(`GTK ${gtk}: a check, on`, rows.find(r => r.label === 'Snap to grid')?.toggle === 'check' && rows.find(r => r.label === 'Snap to grid')?.on);
    check(`GTK ${gtk}: a submenu`, rows.find(r => r.label === 'Transform')?.submenu);
    // A toggle flips in place; the drawer stays.
    d._activate(d.source.tree[1].children.find(n => n.label === 'Snap to grid'));
    await until(() => logged().includes(`snap False`), 4000);
    check(`GTK ${gtk}: a toggle calls the app and the drawer stays`, logged().includes('snap False') && am.isOpen &&
        d.describe().rows.find(r => r.label === 'Snap to grid')?.on === false);
    // Search covers every level and shows the path.
    d._back();
    d._search.set_text('rot');
    view = d.describe();
    check(`GTK ${gtk}: search finds a nested item with its path`, view.rows.length === 1 && view.rows[0].label === 'Rotate', view.rows);
    // Activating an item calls the action and closes the drawer.
    d._activate(d.source.tree[1].children.find(n => n.label === 'Undo Move object'));
    await until(() => logged().includes('org.example.Tessera undo'), 4000);
    check(`GTK ${gtk}: an item calls the app's action and the drawer closes`, logged().includes('undo') && !am.isOpen);
    await sleep(300);
    // Escape closes; F10 opens with the menus focused.
    // The key goes through the virtual seat; a loaded rig can take seconds
    // to dispatch it, so wait for the close as the F10 step waits for the open.
    am.openFocused();
    const escaped = GLib.get_monotonic_time();
    await key(Clutter.KEY_Escape);
    await until(() => !am.isOpen, 2000);
    check(`GTK ${gtk}: Escape closes`, !am.isOpen, `${Math.round((GLib.get_monotonic_time() - escaped) / 1000)} ms`);
    await sleep(300);
    await key(Clutter.KEY_F10);
    d = await until(() => am.drawer, 2000);
    const focus = global.stage.get_key_focus();
    check(`GTK ${gtk}: F10 opens the drawer with the menus focused`, d && focus?._luma_node?.label === 'File', focus?.toString());
    // Typing starts the search.
    await key(Clutter.KEY_u);
    check(`GTK ${gtk}: typing starts the search`, d?.describe().query === 'u', d?.describe().query);
    am.close();
    await sleep(300);
    // A client's own minimize goes Home; the app keeps running.
    am.openFocused();
    d = am.drawer;
    d._activate(d.source.tree[1].children.find(n => n.label === 'Minimize'));
    await until(() => window.minimized && p._home.visible, 4000);
    check(`GTK ${gtk}: the app's own minimize goes Home, the app keeps running`, window.minimized && p._home.visible &&
        Boolean(window.get_compositor_private()));
    check(`GTK ${gtk}: no chip on Home`, !am.chipTarget.visible);
    check(`GTK ${gtk}: no status band on Home`, !p._statusGround, String(p._statusGround));
    // Close from the drawer closes the window.
    Main.activateWindow(window);
    await until(() => !p._home.visible && am.chipTarget.visible);
    am.openFocused();
    am.drawer.describe();
    const close = am.drawer._closeButton;
    close.emit('clicked', 1);
    await until(() => !windowFor(title), 5000);
    check(`GTK ${gtk}: Close closes the app's window`, !windowFor(title));
    await sleep(300);
}

async function noMenuCase(p) {
    const am = p._appMenus;
    desktopFile('org.example.Bookshelf', 'Bookshelf');
    launch(['python3', `${source}/tests/gnome-shell/app-menus/gtk-menubar.py`, '--gtk', '4', '--no-menubar', '--headerbar',
        '--app-id', 'org.example.Bookshelf', '--title', 'Bookshelf']);
    const window = await drawerFor(p, 'Bookshelf', null, []);
    if (!window) return;
    await sleep(500);
    am.chipTarget.emit('clicked', 1);
    const view = am.drawer?.describe();
    check('No menus: one line, no search, then the system actions', view && !view.search &&
        view.rows.length === 1 && view.rows[0].kind?.includes('none') && view.subtitle === 'Flatpak', view);
    check('No menus: the line names the app', am.drawer?._list.get_first_child()?.get_children()[1]?.text ===
        'Bookshelf keeps its menu in its own window, at the top right.');
    am.close();
    await sleep(300);
    window.delete(global.get_current_time());
    await until(() => !windowFor('Bookshelf'));
}

async function qtCase(p) {
    const am = p._appMenus, title = 'TesseraQt';
    desktopFile('org.example.QtMenus', 'Tessera');
    launch(['python3', `${source}/tests/gnome-shell/app-menus/qt-menubar.py`, '--app-id', 'org.example.QtMenus', '--title', title],
        {QT_QPA_PLATFORM: x11 ? 'xcb' : 'wayland', XDG_CURRENT_DESKTOP: 'GNOME'});
    const window = await drawerFor(p, title, 'dbusmenu', ['File', 'Edit']);
    const route = x11 ? `X11 RegisterWindow (${am.registrar.count} registered)` : `Wayland appmenu ${window?.get_appmenu_service_name?.()}`;
    check(`Qt (${x11 ? 'xcb' : 'wayland'}): menus over DBusMenu`, am.source?.kind === 'dbusmenu', route);
    await until(() => logged().includes('menubar-native'), 4000);
    check('Qt: its in-window menubar is hidden', logged().includes('visible False'), logged().split('\n').filter(l => l.includes('menubar')).join(' '));
    if (!window || am.source?.kind !== 'dbusmenu') return;
    am.openFocused();
    const d = am.drawer;
    d._activate(d.source.tree.find(n => n.label === 'Edit'));
    const rows = d.describe().rows;
    check('Qt: Edit items with shortcuts, disabled and a check', rows.find(r => r.label === 'Undo')?.accel === 'Ctrl+Z' &&
        rows.find(r => r.label === 'Redo')?.enabled === false && rows.find(r => r.label === 'Snap to grid')?.on === true, rows);
    d._activate(d.source.tree[1].children.find(n => n.label === 'Undo'));
    await until(() => logged().includes('QtMenus undo'), 4000);
    check('Qt: an item calls the app', logged().includes('QtMenus undo'));
    window.delete(global.get_current_time());
    await until(() => !windowFor(title));
}

async function work() {
    const p = Main.presentation;
    await until(() => p.mode !== 'desktop', 10000);
    const mode = p.mode;
    check('Handheld fixture', mode === 'tablet' || mode === 'mobile', mode);
    const am = p._appMenus;
    const owner = name => { try { return Gio.DBus.session.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus',
        'org.freedesktop.DBus', 'GetNameOwner', new GLib.Variant('(s)', [name]), null, 0, 1000, null).deep_unpack()[0]; } catch { return null; } };
    check('The Shell owns com.canonical.AppMenu.Registrar', await until(() => am.registrar.owned) &&
        owner('com.canonical.AppMenu.Registrar') === Gio.DBus.session.get_unique_name());
    check('Mutter: handheld windows on', typeof global.display.get_handheld_windows !== 'function' ||
        global.display.get_handheld_windows(), String(global.display.get_handheld_windows?.()));
    await until(() => wm.get_string('button-layout') === ':');
    check('No window buttons: button-layout is ":"', wm.get_string('button-layout') === ':', wm.get_string('button-layout'));
    check('X11 GTK: Gtk/ShellShowsMenubar override is 1', !xsettings || menubarOverride() === 1, String(menubarOverride()));
    desktopFile('org.example.Tessera', 'Tessera');
    await sleep(500);
    if (GLib.getenv('PRESENTATION_APPMENU_ONLY') !== 'qt') {
        await gtkCase(p, '4');
        await gtkCase(p, '3');
        await noMenuCase(p);
    }
    await qtCase(p);
    // The dock's long press opens the same drawer for that app (Mobile has no drag there).
    if (mode === 'mobile') {
        new Gio.Settings({schema_id: 'org.gnome.shell'}).set_strv('favorite-apps', ['org.example.Tessera.desktop']);
        await until(() => p._state?.favorites?.includes('org.example.Tessera.desktop'), 4000);
        p.showHome();
        await sleep(600);
        const find = actor => actor.has_style_class_name?.('luma-converged-dock') ? actor
            : actor.get_children().map(find).find(Boolean) ?? null;
        const hold = find(p._home)?.get_children().flatMap(c => c.get_actions()).find(a => a.name === 'LumaAppHold');
        hold?.emit('recognize');
        check('Mobile: a long press on a dock icon opens its drawer', Boolean(hold) && am.isOpen, am.drawer?.describe().actions);
        am.close();
        await sleep(300);
    }
    // Desktop: every setting back, no chip, the Registrar released.
    const shellState = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
    shellState.set_string('presentation-mode', 'desktop');
    await until(() => p.mode === 'desktop' && wm.get_string('button-layout') !== ':', 8000);
    check('Desktop: button-layout restored', wm.get_string('button-layout') !== ':', wm.get_string('button-layout'));
    check('Desktop: Mutter handheld windows off', !global.display.get_handheld_windows?.());
    check('Desktop: the menubar override restored', !xsettings || menubarOverride() === undefined, String(menubarOverride()));
    const savedOverride = () => shellState.get_value('presentation-menubar-override').get_maybe()?.unpack() ?? null;
    check('Desktop: nothing saved any more', await until(() => savedOverride() === null, 4000),
        `saved ${savedOverride()}, overrides ${JSON.stringify(menubarOverride())}, handheld ${am.settings.handheld}`);
    check('Desktop: no chip, drawer closed', !am.chipTarget.visible && !am.isOpen);
    check('Desktop: the Registrar is released (Qt keeps its own menubar)',
        await until(() => !am.registrar.owned && !owner('com.canonical.AppMenu.Registrar'), 4000));
    check('Desktop: the window menu is the Shell\'s own again', !am._windowMenu);
    shellState.set_string('presentation-mode', mode);
    check('Back in Tablet or Mobile: the Shell owns the Registrar again',
        await until(() => am.registrar.owned && owner('com.canonical.AppMenu.Registrar') === Gio.DBus.session.get_unique_name(), 8000));
    await until(() => p.mode === mode);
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
