// SPDX-License-Identifier: GPL-2.0-or-later
// ADR-058: the app drawer's pure rules. An application's exported menus
// (org.gtk.Menus or com.canonical.dbusmenu) become one tree of plain nodes;
// search, the drawer's lines and the handheld settings switch are decided
// here, without GObject, so node tests cover them.
//
// A node: {label, accel, toggle: 'check'|'radio'|null, on, enabled,
// separator, children: node[]|null, ref}. ref is the source's own handle
// for activation (a GTK action and target, or a DBusMenu item id).

// One line of plain text: mnemonic underscores go ('__' is a literal '_'),
// whitespace runs collapse.
export function cleanLabel(text) {
    return String(text ?? '').replace(/__|_/g, m => m === '__' ? '_' : '')
        .replace(/\s+/g, ' ').trim();
}

const KEYS = {
    comma: ',', period: '.', plus: '+', minus: '-', equal: '=', slash: '/', backslash: '\\',
    semicolon: ';', apostrophe: "'", bracketleft: '[', bracketright: ']', grave: '`',
    space: 'Space', return: 'Enter', kp_enter: 'Enter', escape: 'Esc', tab: 'Tab', backspace: 'Backspace',
    delete: 'Delete', insert: 'Insert', home: 'Home', end: 'End', page_up: 'Page Up', page_down: 'Page Down',
    prior: 'Page Up', next: 'Page Down', left: 'Left', right: 'Right', up: 'Up', down: 'Down',
    print: 'Print', kp_add: '+', kp_subtract: '-', kp_0: '0',
};
const MODIFIERS = [['shift', 'Shift'], ['ctrl', 'Ctrl'], ['alt', 'Alt'], ['super', 'Super']];
const MOD_ALIASES = {primary: 'ctrl', control: 'ctrl', ctl: 'ctrl', ctrl: 'ctrl', shift: 'shift',
    alt: 'alt', mod1: 'alt', super: 'super', meta: 'super', mod4: 'super'};

function keyName(key) {
    const known = KEYS[key.toLowerCase()];
    if (known) return known;
    if (key.length === 1) return key.toUpperCase();
    return key.replace(/_/g, ' ');
}

function joinAccel(mods, key) {
    if (!key) return '';
    return [...MODIFIERS.filter(([id]) => mods.has(id)).map(([, name]) => name), keyName(key)].join('+');
}

// GTK accelerator strings ("<Primary><Shift>z") as GTK labels them: "Shift+Ctrl+Z".
export function gtkAccel(accel) {
    if (!accel) return '';
    const mods = new Set();
    const key = String(accel).replace(/<([^>]+)>/g, (_m, name) => {
        const mod = MOD_ALIASES[name.toLowerCase()];
        if (mod) mods.add(mod);
        return '';
    }).trim();
    return joinAccel(mods, key);
}

// DBusMenu shortcuts (aas: [["Control", "Shift", "z"]]): the first chord.
export function dbusmenuAccel(shortcut) {
    const chord = Array.isArray(shortcut) ? shortcut[0] : null;
    if (!Array.isArray(chord) || !chord.length) return '';
    const mods = new Set();
    let key = '';
    for (const part of chord) {
        const mod = MOD_ALIASES[String(part).toLowerCase()];
        if (mod) mods.add(mod);
        else key = String(part);
    }
    return joinAccel(mods, key);
}

// No separator first, last or twice in a row.
export function trimSeparators(nodes) {
    const out = [];
    for (const node of nodes) {
        if (node.separator && (!out.length || out[out.length - 1].separator)) continue;
        out.push(node);
    }
    while (out.length && out[out.length - 1].separator) out.pop();
    return out;
}

const separator = () => ({label: '', accel: '', toggle: null, on: false, enabled: false,
    separator: true, children: null, ref: null});

// A GMenuModel read into plain items: {label, action, target, accel,
// hiddenWhen, submenu: item[]|null, section: item[]|null}. actionInfo(name)
// answers {enabled, state} for a known action, or null.
export function fromGtkMenu(items, actionInfo = () => null) {
    const out = [];
    const sections = [];
    let loose = [];
    const flush = () => {
        if (loose.length) sections.push(loose);
        loose = [];
    };
    for (const item of items ?? []) {
        if (item.section) {
            flush();
            sections.push(fromGtkMenu(item.section, actionInfo));
            continue;
        }
        const node = gtkNode(item, actionInfo);
        if (node) loose.push(node);
    }
    flush();
    for (const section of sections.filter(section => section.length)) {
        if (out.length) out.push(separator());
        out.push(...section);
    }
    return trimSeparators(out);
}

function gtkNode(item, actionInfo) {
    const label = cleanLabel(item.label);
    if (item.submenu) {
        const children = fromGtkMenu(item.submenu, actionInfo);
        if (!label) return null;
        return {label, accel: '', toggle: null, on: false, enabled: children.length > 0,
            separator: false, children, ref: null};
    }
    if (!label) return null;
    const action = item.action ?? null;
    const info = action ? actionInfo(action) : null;
    if (item.hiddenWhen === 'action-missing' && !info) return null;
    if (item.hiddenWhen === 'action-disabled' && !info?.enabled) return null;
    if (item.hiddenWhen === 'macos-menubar') return null;
    const hasTarget = item.target !== undefined && item.target !== null;
    let toggle = null, on = false;
    if (info && info.state !== undefined && info.state !== null) {
        if (!hasTarget && typeof info.state === 'boolean') {
            toggle = 'check'; on = info.state;
        } else if (hasTarget && typeof info.state === typeof item.target) {
            toggle = 'radio'; on = info.state === item.target;
        }
    }
    return {label, accel: gtkAccel(item.accel), toggle, on,
        enabled: Boolean(action && info?.enabled), separator: false, children: null,
        ref: {action, target: hasTarget ? item.target : null}};
}

// A DBusMenu layout (id, props, children) with props unpacked to JS values.
// The root's children are the top-level menus.
export function fromDbusmenu(layout) {
    if (!layout) return [];
    const [, , children] = layout;
    return trimSeparators((children ?? []).map(dbusmenuNode).filter(Boolean));
}

function dbusmenuNode(entry) {
    const [id, props = {}, children = []] = entry;
    if (props.visible === false) return null;
    if (props.type === 'separator') return separator();
    const label = cleanLabel(props.label);
    if (!label) return null;
    const enabled = props.enabled !== false;
    if (props['children-display'] === 'submenu' || children.length) {
        const kids = trimSeparators(children.map(dbusmenuNode).filter(Boolean));
        return {label, accel: '', toggle: null, on: false, enabled, separator: false,
            children: kids, ref: {id}};
    }
    const type = props['toggle-type'];
    return {label, accel: dbusmenuAccel(props.shortcut),
        toggle: type === 'checkmark' ? 'check' : type === 'radio' ? 'radio' : null,
        on: props['toggle-state'] === 1, enabled, separator: false, children: null, ref: {id}};
}

// Every activatable item at any level whose label holds the query, with the
// path of menus above it ("Edit › Transform").
export function searchMenus(tree, query, limit = 40) {
    const needle = String(query ?? '').trim().toLowerCase();
    if (!needle) return [];
    const found = [];
    const walk = (nodes, path) => {
        for (const node of nodes ?? []) {
            if (found.length >= limit) return;
            if (node.separator) continue;
            if (node.children) walk(node.children, [...path, node.label]);
            else if (node.label.toLowerCase().includes(needle)) found.push({node, path: path.join(' › ')});
        }
    };
    walk(tree, []);
    return found;
}

// The node at a path of labels, or null when the menus changed under it.
export function nodeAt(tree, path) {
    let nodes = tree, node = null;
    for (const label of path) {
        node = (nodes ?? []).find(item => item.children && item.label === label) ?? null;
        if (!node) return null;
        nodes = node.children;
    }
    return node;
}

// What an activated item does to the drawer: toggles flip in place.
export function closesDrawer(node) {
    return !node.toggle;
}

// The line under an application that exports nothing. side: 'right',
// 'left' or null when the window's header does not say.
export function noMenuLine(name, side = null) {
    return side === 'left' || side === 'right'
        ? `${name} keeps its menu in its own window, at the top ${side}.`
        : `${name} keeps its menu in its own window.`;
}

export function drawerSubtitle(format, exported) {
    const parts = [format, exported ? 'its menus, from the app' : null].filter(Boolean);
    const text = parts.join(' · ');
    return text ? text[0].toUpperCase() + text.slice(1) : '';
}

// The app's format from its desktop entry keys.
export function appFormat(keys = {}) {
    if (keys['X-Flatpak']) return 'Flatpak';
    if (keys['X-SnapInstanceName']) return 'Snap';
    if (keys['X-AppImage-Version'] || keys['X-AppImage-Name']) return 'AppImage';
    if (keys['X-Luma-Android-Package']) return 'Android';
    return null;
}

// Which menu source a window has, in order of preference: GTK's menubar,
// else its app menu; then DBusMenu (Wayland appmenu or the Registrar).
export function pickSource({gtkName = null, menubar = null, appMenu = null, dbusName = null, dbusPath = null} = {}) {
    if (gtkName && (menubar || appMenu)) return {kind: 'gtk', name: gtkName, path: menubar ?? appMenu};
    if (dbusName && dbusPath && dbusPath !== '/') return {kind: 'dbusmenu', name: dbusName, path: dbusPath};
    return null;
}

// The drawer's width: the places drawer's, min(320, 100% - 52) on a phone
// and 360 on a tablet.
export function drawerWidth(mode, width) {
    return mode === 'tablet' ? 360 : Math.max(0, Math.min(320, width - 52));
}

// The X11 side of "the Shell shows the menubar": the xsettings override
// Gtk/ShellShowsMenubar=1 in Tablet and Mobile (Wayland GTK learns it from
// Mutter 0051). The value it replaced is kept in org.project_luma.shell-state
// presentation-menubar-override (nothing: not owned; -1: there was none), so
// a crash in Tablet or Mobile is undone at the next start in Desktop. The
// button layout is the shell-state service's (presentation-button-layout).
export const MENUBAR_OVERRIDE = 'Gtk/ShellShowsMenubar';
export const NO_OVERRIDE = -1;

export function enterHandheldOverrides(saved, overrides) {
    const kept = saved ?? (MENUBAR_OVERRIDE in overrides ? overrides[MENUBAR_OVERRIDE] : NO_OVERRIDE);
    return {saved: kept, overrides: {...overrides, [MENUBAR_OVERRIDE]: 1}};
}

// The overrides Desktop restores, or null when the Shell owns nothing.
export function leaveHandheldOverrides(saved, overrides) {
    if (saved === null || saved === undefined) return null;
    const restored = {...overrides};
    if (saved === NO_OVERRIDE) delete restored[MENUBAR_OVERRIDE];
    else restored[MENUBAR_OVERRIDE] = saved;
    return restored;
}
