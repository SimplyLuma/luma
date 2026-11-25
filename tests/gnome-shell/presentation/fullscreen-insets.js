// SPDX-License-Identifier: Apache-2.0
// Tablet and Mobile place every window fullscreen. A window that does not
// inset itself (not LumaUI) and did not ask for fullscreen keeps the status
// bar and the home gesture bar clear (Mutter 0050 fullscreen insets); LumaUI
// windows and applications that asked for fullscreen keep the whole screen.
// Desktop and TV are unchanged.
// Run: node fullscreen-insets.js
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {windowInsets} from '../../../src/luma-shell-presentation/layout.js';

const read = path => fs.readFileSync(new URL(`../../../src/luma-shell-presentation/${path}`, import.meta.url), 'utf8');
const source = read('presentation.js');
const between = (text, start, end) => {
    const from = text.indexOf(start), to = text.indexOf(end, from);
    assert.ok(from >= 0 && to > from, `${start.trim()} … ${end.trim()} in the source`);
    return text.slice(from, to);
};

// The model.
const bars = {status: 88, gesture: 56};
for (const mode of ['desktop', 'tablet', 'mobile', 'tv']) {
    const handheld = mode === 'tablet' || mode === 'mobile';
    assert.deepEqual(windowInsets(mode, bars), handheld ? {top: 88, bottom: 56} : {top: 0, bottom: 0},
        `${mode}: a third-party window ${handheld ? 'sits between the bars' : 'covers the screen'}`);
    assert.deepEqual(windowInsets(mode, {...bars, lumaui: true}), {top: 0, bottom: 0}, `${mode}: LumaUI insets itself`);
    assert.deepEqual(windowInsets(mode, {...bars, clientFullscreen: true}), {top: 0, bottom: 0},
        `${mode}: an application that asked for fullscreen covers the screen`);
}
assert.deepEqual(windowInsets('mobile', {status: 87.6, gesture: -3}), {top: 88, bottom: 0}, 'whole, non-negative pixels');

// The presentation's own code, on stubs.
class Signals {
    constructor() { this._handlers = new Map(); this._serial = 0; }
    connect(name, callback) { this._handlers.set(++this._serial, {name, callback}); return this._serial; }
    disconnect(id) { assert.ok(this._handlers.delete(id), 'disconnects a live handler'); }
    emit(name, ...args) { for (const {name: n, callback} of [...this._handlers.values()]) if (n === name) callback(this, ...args); }
    get connected() { return this._handlers.size; }
}
class Actions extends Signals {
    constructor() { super(); this.names = []; }
    has_action(name) { return this.names.includes(name); }
    list_actions() { return [...this.names]; }
    load(names) { this.names = names; for (const name of names) this.emit('action-added', name); }
}
const groups = new Map();
const Gio = {DBus: {session: {}}, DBusActionGroup: {get(_bus, name, path) {
    const key = `${name}${path}`;
    if (!groups.has(key)) groups.set(key, new Actions());
    return groups.get(key);
}}};
const Main = {layoutManager: {primaryIndex: 0}};
const St = {ThemeContext: {get_for_stage: () => ({scale_factor: 2})}};
const context = vm.createContext({Main, St, Gio, global: {stage: {}}, windowInsets});
vm.runInContext(`${between(source, 'const GESTURE_HEIGHT', '\n')}
${between(source, 'const STATUS_HEIGHT', '\n')}
${between(source, 'function clientFullscreen(window)', '\nfunction button')}
this.Fixture = class {
${between(source, '    // Stage pixels a Shell-placed window keeps clear', '    // Tablet and Mobile give the screen to an application')}
}`, context);

let serial = 0;
class Window extends Signals {
    constructor({wmClass = 'org.example.Third', older = false} = {}) {
        super();
        this.id = ++serial; this.wmClass = wmClass; this.bus = null; this.path = null;
        this.monitor = 0; this.asked = false; this.insets = [];
        if (older) this.set_fullscreen_insets = undefined;
    }
    set_fullscreen_insets(top, bottom) { this.insets.push([top, bottom]); }
    get last() { return this.insets.at(-1)?.join(); }
    get_monitor() { return this.monitor; }
    get_wm_class() { return this.wmClass; }
    get_gtk_application_id() { return null; }
    get_client_fullscreen() { return this.asked; }
    get_gtk_unique_bus_name() { return this.bus; }
    get_gtk_window_object_path() { return this.path; }
    publish() { this.bus = `:1.${this.id}`; this.path = `/org/example/window/${this.id}`; this.emit('notify::gtk-window-object-path'); }
}
const layouts = [];
const fixture = mode => Object.assign(new context.Fixture(), {mode, _windows: new Map(), _lumaApps: new Set(),
    _tasks: {active: null, _layoutSplit: 600, layout(split) { layouts.push(split); }}});
// What _manage() does for a new window.
const manage = (p, window) => {
    p._windows.set(window, {});
    p._watchLumaUI(window, p._windows.get(window));
    p._syncInsets(window);
};

for (const mode of ['tablet', 'mobile']) {
    const p = fixture(mode);
    const third = new Window();
    manage(p, third);
    assert.equal(third.last, '88,56', `${mode}: a third-party window sits below the status bar, above the gesture bar`);
    third.publish(); groups.get(`${third.bus}${third.path}`).load(['about', 'quit']);
    assert.equal(third.last, '88,56', `${mode}: GTK window actions without luma-status-ink keep the insets`);
    third.asked = true; p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode}: asking for fullscreen takes the whole screen`);
    third.asked = false; p._syncInsets(third);
    assert.equal(third.last, '88,56', `${mode}: leaving fullscreen puts it back between the bars`);

    const luma = new Window({wmClass: 'org.projectluma.Notes'});
    manage(p, luma);
    assert.equal(luma.last, '88,56', `${mode}: a LumaUI window counts as third-party until its actions load`);
    luma.publish(); groups.get(`${luma.bus}${luma.path}`).load(['luma-status-ink', 'about']);
    assert.equal(luma.last, '0,0', `${mode}: luma-status-ink: the window insets itself, no double gap`);
    const again = new Window({wmClass: 'org.projectluma.Notes'});
    manage(p, again);
    assert.equal(again.insets.length && again.insets.every(([top, bottom]) => top === 0 && bottom === 0), true,
        `${mode}: a second window of an application seen as LumaUI never gets insets`);

    const elsewhere = new Window(); elsewhere.monitor = 1; manage(p, elsewhere);
    assert.equal(elsewhere.last, '0,0', `${mode}: the bars are on the primary display only`);
    const unplaced = new Window(); unplaced.monitor = -1; manage(p, unplaced);
    assert.equal(unplaced.last, '88,56', `${mode}: a window not yet placed counts as on the primary display`);

    // A side-by-side pair is placed by the Shell: an inset change lays it out again.
    layouts.length = 0;
    const paired = new Window({wmClass: 'org.projectluma.Photos'}); manage(p, paired);
    p._tasks.active = {left: paired, right: third};
    paired.publish(); groups.get(`${paired.bus}${paired.path}`).load(['luma-status-ink']);
    assert.deepEqual(layouts, [600], `${mode}: a paired window that turns out LumaUI is laid out again`);
    p._syncInsets(third);
    assert.deepEqual(layouts, [600], `${mode}: unchanged insets leave the pair alone`);
    p._tasks.active = null;

    // Leaving handheld (Desktop, TV) or unmanaging resets to 0 and drops the watch.
    const saved = p._windows.get(third);
    p._unwatchLumaUI(saved);
    assert.equal(third.connected, 0, `${mode}: no window handlers left`);
    assert.equal(groups.get(`${third.bus}${third.path}`).connected, 0, `${mode}: no action-group handlers left`);
    p.mode = 'desktop'; p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode} → desktop: covers the screen again`);
    p.mode = mode; p._windows.delete(third); p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode}: an unmanaged window has no insets`);

    const older = new Window({older: true});
    assert.doesNotThrow(() => manage(p, older), 'an older Mutter without fullscreen insets is harmless');
    assert.deepEqual(older.insets, []);
}
for (const mode of ['desktop']) {
    const p = fixture(mode), window = new Window(); manage(p, window);
    assert.equal(window.last, '0,0', 'Desktop and TV: unchanged');
}

// The wiring the stubs above cannot reach.
const manageSource = between(source, '    _manage(window) {', '    // Stage pixels a Shell-placed window keeps clear');
assert.ok(manageSource.indexOf('this._syncInsets(window);\n        if (!this._tasks.manage(window)) window.make_fullscreen();') > 0,
    'insets are set before the window is made fullscreen');
assert.match(manageSource, /'notify::client-fullscreen', \(\) => \{\n\s+this\._syncInsets\(window\);/,
    'a fullscreen request re-syncs the insets');
assert.match(manageSource, /this\._unwatchLumaUI\(kept\);\n\s+setInsets\(window, \{top: 0, bottom: 0\}\);/, 'unmanage resets the insets');
assert.match(between(source, '    _leaveHandheld() {', '    _queueKeep(window)'),
    /this\._unwatchLumaUI\(saved\);\n\s+setInsets\(window, \{top: 0, bottom: 0\}\);/, 'leaving handheld resets the insets');
assert.match(between(source, '    _configureMobileWindow(window, config) {', '    _manage(window) {'),
    /const \{top, bottom\} = this\.windowInsets\(window\);[^]*set_position\(monitor\.x, monitor\.y \+ top\);\n\s+config\.set_size\(monitor\.width, monitor\.height - top - bottom\);/,
    'the first configure already has the insets');
assert.match(between(source, "'monitors-changed', () => {", '});'), /this\._syncAllInsets\(\);/, 'rotation re-syncs');
assert.match(between(source, "'notify::scale-factor', () => {", '});'), /this\._syncAllInsets\(\);/, 'a scale change re-syncs');
const tasks = read('tabletTasks.js');
assert.match(between(tasks, '    layout(split', '    _showPicker()'),
    /this\.home\.windowInsets\?\.\(window\)[^]*const y = m\.y \+ top, h = Math\.min\(height, m\.height - bottom\) - top;[^]*move_resize_frame\(false, Math\.round\(x\), y, Math\.round\(width\), h\)/,
    'a side-by-side pair keeps the bars clear too, above the on-screen keyboard');
console.log('PASS fullscreen insets: third-party windows between the handheld bars; LumaUI, client fullscreen, Desktop and older Mutter unchanged');
