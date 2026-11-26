// SPDX-License-Identifier: Apache-2.0
// Tablet and Mobile place every window fullscreen. A window that does not
// say it insets itself (Mutter 0050 MetaWindow:insets-itself, which LumaUI
// sets) and did not ask for fullscreen keeps the status bar and the home
// gesture bar clear (Mutter 0050 fullscreen insets); a window that insets
// itself and an application that asked for fullscreen keep the whole
// screen. Desktop and TV are unchanged. Real clients: window-insets.js.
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
        `${mode}: a window that does not inset itself ${handheld ? 'sits between the bars' : 'covers the screen'}`);
    assert.deepEqual(windowInsets(mode, {...bars, insetsItself: true}), {top: 0, bottom: 0}, `${mode}: insets itself`);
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
}
const Main = {layoutManager: {primaryIndex: 0}};
const St = {ThemeContext: {get_for_stage: () => ({scale_factor: 2})}};
const context = vm.createContext({Main, St, global: {stage: {}}, windowInsets});
vm.runInContext(`${between(source, 'const GESTURE_HEIGHT', '\n')}
${between(source, 'const STATUS_HEIGHT', '\n')}
${between(source, 'function clientFullscreen(window)', '\nfunction button')}
this.Fixture = class {
${between(source, '    // Stage pixels a Shell-placed window keeps clear', '    // Tablet and Mobile give the screen to an application')}
}`, context);

class Window extends Signals {
    constructor({itself = false, older = false} = {}) {
        super();
        this.monitor = 0; this.asked = false; this.itself = itself; this.insets = [];
        if (older) { this.set_fullscreen_insets = undefined; this.get_insets_itself = undefined; }
    }
    set_fullscreen_insets(top, bottom) { this.insets.push([top, bottom]); }
    get last() { return this.insets.at(-1)?.join(); }
    get_monitor() { return this.monitor; }
    get_client_fullscreen() { return this.asked; }
    get_insets_itself() { return this.itself; }
    mark(value) { this.itself = value; this.emit('notify::insets-itself'); }
}
const layouts = [];
const fixture = mode => Object.assign(new context.Fixture(), {mode, _windows: new Map(),
    _tasks: {active: null, _layoutSplit: 600, layout(split) { layouts.push(split); }}});
// What _manage() does for a new window.
const manage = (p, window) => {
    p._windows.set(window, {});
    window.connect('notify::insets-itself', () => p._syncInsets(window));
    p._syncInsets(window);
};

for (const mode of ['tablet', 'mobile']) {
    const p = fixture(mode);
    const third = new Window();
    manage(p, third);
    assert.equal(third.last, '88,56', `${mode}: a window that does not inset itself sits between the bars`);
    third.asked = true; p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode}: asking for fullscreen takes the whole screen`);
    third.asked = false; p._syncInsets(third);
    assert.equal(third.last, '88,56', `${mode}: leaving fullscreen puts it back between the bars`);

    const luma = new Window({itself: true});
    manage(p, luma);
    assert.deepEqual(luma.insets, [[0, 0]], `${mode}: a window that insets itself never gets insets`);
    luma.mark(false);
    assert.equal(luma.last, '88,56', `${mode}: a LumaUI window that leaves its handheld frame gets the insets`);
    luma.mark(true);
    assert.equal(luma.last, '0,0', `${mode}: and loses them when it inset itself again`);

    const elsewhere = new Window(); elsewhere.monitor = 1; manage(p, elsewhere);
    assert.equal(elsewhere.last, '0,0', `${mode}: the bars are on the primary display only`);
    const unplaced = new Window(); unplaced.monitor = -1; manage(p, unplaced);
    assert.equal(unplaced.last, '88,56', `${mode}: a window not yet placed counts as on the primary display`);

    // A side-by-side pair is placed by the Shell: an inset change lays it out again.
    layouts.length = 0;
    const paired = new Window(); manage(p, paired);
    p._tasks.active = {left: paired, right: third};
    paired.mark(true);
    assert.deepEqual(layouts, [600], `${mode}: a paired window that starts insetting itself is laid out again`);
    p._syncInsets(third);
    assert.deepEqual(layouts, [600], `${mode}: unchanged insets leave the pair alone`);
    p._tasks.active = null;

    p.mode = 'desktop'; p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode} → desktop: covers the screen again`);
    p.mode = mode; p._windows.delete(third); p._syncInsets(third);
    assert.equal(third.last, '0,0', `${mode}: an unmanaged window has no insets`);

    const older = new Window({older: true});
    assert.doesNotThrow(() => manage(p, older), 'an older Mutter without fullscreen insets is harmless');
    assert.deepEqual(older.insets, []);
}
{
    const p = fixture('desktop'), window = new Window(); manage(p, window);
    assert.equal(window.last, '0,0', 'Desktop and TV: unchanged');
}

// The wiring the stubs above cannot reach.
const manageSource = between(source, '    _manage(window) {', '    // Stage pixels a Shell-placed window keeps clear');
assert.ok(manageSource.indexOf('this._syncInsets(window);\n        if (!this._tasks.manage(window)) this.maximizeWindow(window);') > 0,
    'insets are set before the window is maximized');
assert.match(manageSource, /'notify::client-fullscreen', \(\) => \{\n\s+this\._syncInsets\(window\);/,
    'a fullscreen request re-syncs the insets');
assert.match(manageSource, /'notify::insets-itself', \(\) => \{\n\s+this\._syncInsets\(window\);/, 'the marker re-syncs the insets');
assert.match(manageSource, /kept\.keepIds\?\.forEach\(id => window\.disconnect\(id\)\);\n\s+setInsets\(window, \{top: 0, bottom: 0\}\);/,
    'unmanage resets the insets');
assert.match(between(source, '    _leaveHandheld() {', '    _queueKeep(window)'),
    /for \(const \[window, saved\] of this\._windows\) \{\n\s+setInsets\(window, \{top: 0, bottom: 0\}\);/, 'leaving handheld resets the insets');
assert.match(between(source, '    _configureMobileWindow(window, config) {', '    _manage(window) {'),
    /const \{top, bottom\} = this\.windowInsets\(window\);[^]*set_position\(monitor\.x, monitor\.y \+ top\);\n\s+config\.set_size\(monitor\.width, monitor\.height - top - bottom\);/,
    'the first configure already has the insets');
assert.match(between(source, "'monitors-changed', () => {", '});'), /this\._syncAllInsets\(\);/, 'rotation re-syncs');
assert.match(between(source, "'notify::scale-factor', () => {", '});'), /this\._syncAllInsets\(\);/, 'a scale change re-syncs');
const tasks = read('tabletTasks.js');
assert.match(between(tasks, '    layout(split', '    _showPicker()'),
    /this\.home\.windowInsets\?\.\(window\)[^]*const y = m\.y \+ top, h = Math\.min\(height, m\.height - bottom\) - top;[^]*move_resize_frame\(false, Math\.round\(x\), y, Math\.round\(width\), h\)/,
    'a side-by-side pair keeps the bars clear too, above the on-screen keyboard');
console.log('PASS fullscreen insets: windows that do not inset themselves sit between the handheld bars; insets-itself, client fullscreen, Desktop and older Mutter unchanged');
