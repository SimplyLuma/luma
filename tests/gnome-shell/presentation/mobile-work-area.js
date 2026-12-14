// SPDX-License-Identifier: Apache-2.0
// Mobile: the status bar reserves the top edge and an ordinary window is
// maximized into the work area below it. Tablet maximizes too, into a work
// area that reserves nothing, so a client sees fullscreen only when it asked.
// A window whose application asked for fullscreen keeps it, Android task
// windows (which inset themselves from bars.json) stay full screen, and
// Desktop is unchanged.
// Run: gjs -m mobile-work-area.js (node mobile-work-area.js works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const files = gjs ? (await import('gi://GLib')).default : await import('node:fs');
const read = path => {
    if (!gjs) return files.readFileSync(new URL(`../../../src/luma-shell-presentation/${path}`, import.meta.url), 'utf8');
    const here = files.path_get_dirname(files.filename_from_uri(import.meta.url)[0]);
    const file = files.build_filenamev([here, '..', '..', '..', 'src', 'luma-shell-presentation', path]);
    return new TextDecoder().decode(files.file_get_contents(file)[1]);
};
const fail = message => { throw new Error(message); };
const assert = {
    ok: (value, message) => value || fail(message ?? 'expected a true value'),
    equal: (actual, expected, message) => actual === expected ||
        fail(`${message ?? 'equal'}: ${JSON.stringify(actual)} !== ${JSON.stringify(expected)}`),
    deepEqual: (actual, expected, message) => JSON.stringify(actual) === JSON.stringify(expected) ||
        fail(`${message ?? 'deepEqual'}: ${JSON.stringify(actual)} !== ${JSON.stringify(expected)}`),
    match: (text, pattern, message) => pattern.test(text) || fail(message ?? `${pattern} not found`),
};
const source = read('presentation.js');
const between = (text, start, end) => {
    const from = text.indexOf(start), to = text.indexOf(end, from);
    assert.ok(from >= 0 && to > from, `${start.trim()} … ${end.trim()} in the source`);
    return text.slice(from, to);
};

// The presentation's own code, on stubs.
const tracked = [];
const Main = {layoutManager: {
    untrackChrome: actor => tracked.push(['untrack', actor.name]),
    trackChrome: (actor, params) => tracked.push(['track', actor.name, params.affectsStruts, params.trackFullscreen]),
}};
const apps = new Map();
const Shell = {WindowTracker: {get_default: () => ({get_window_app: window => apps.get(window) ?? null})}};
const Meta = {MaximizeFlags: {BOTH: 3}};
const Gio = {DBus: {session: {}}, DBusCallFlags: {NONE: 0}};
const GLib = {VariantType: class {}};
const {earlierToolkit} = new Function(`${read('layout.js').match(/export (function earlierToolkit[\s\S]*?\n})/)[1]}
return {earlierToolkit};`)();
const context = {};
new Function('Main', 'Shell', 'Meta', 'Gio', 'GLib', 'earlierToolkit', `${between(source, 'function clientFullscreen(window)', '\nfunction button')}
this.Fixture = class {
${between(source, '    // A handheld window the side-by-side tasks do not place.', '    // Tablet and Mobile give the screen to an application')}
}`).call(context, Main, Shell, Meta, Gio, GLib, earlierToolkit);

// A window: fullscreen and maximized state, whether its application asked
// for fullscreen (absent on a Mutter without 0049), and what the Shell did.
const window = ({fullscreen = false, maximized = false, asked = false, mutter0049 = true, wmClass = 'org.example.App'} = {}) => {
    const w = {calls: [], fullscreen, maximized,
        is_fullscreen() { return this.fullscreen; },
        is_maximized() { return this.maximized; },
        get_wm_class: () => wmClass,
        unmaximize() { this.calls.push('unmaximize'); this.maximized = false; },
        make_fullscreen() { this.calls.push('make_fullscreen'); this.fullscreen = true; },
        unmake_fullscreen() { this.calls.push('unmake_fullscreen'); this.fullscreen = false; },
        maximize(...args) { this.calls.push(['maximize', ...args].join(':')); this.maximized = true; }};
    if (mutter0049) w.get_client_fullscreen = () => asked;
    return w;
};
const fixture = (mode, toolkits = []) => Object.assign(new context.Fixture(), {mode, _status: {name: 'status'},
    _windows: new Map(toolkits), _queueKeep(window) { this._placeHandheldWindow(window); }});
const placed = (mode, options, app = null) => {
    const w = window(options);
    if (app) apps.set(w, {get_id: () => app});
    fixture(mode)._placeHandheldWindow(w);
    return w.calls.join();
};

// Which windows Mobile places below the status bar.
assert.equal(fixture('mobile')._placesInWorkArea(window()), true, 'mobile: an ordinary window uses the work area');
assert.equal(fixture('tablet')._placesInWorkArea(window()), true, 'tablet: an ordinary window uses the work area');
assert.equal(fixture('desktop')._placesInWorkArea(window()), false, 'desktop: unchanged');
const android0 = () => { const w = window(); apps.set(w, {get_id: () => 'waydroid.org.example.game'}); return w; };
const android = android0();
assert.equal(fixture('mobile')._placesInWorkArea(android), false, 'mobile: a Waydroid app window stays full screen');
assert.equal(fixture('tablet')._placesInWorkArea(android0()), false, 'tablet: a Waydroid app window stays full screen');
assert.equal(fixture('mobile')._placesInWorkArea(window({wmClass: 'org.projectluma.android'})), false,
    'mobile: the Android task window stays full screen');
assert.equal(fixture('mobile')._placesInWorkArea(window({wmClass: 'Waydroid.org.example.Game'})), false,
    'mobile: a Waydroid window class stays full screen');

// How they are placed.
assert.equal(placed('mobile', {}), 'maximize', 'mobile: an ordinary window is maximized into the work area');
assert.equal(placed('mobile', {maximized: true}), '', 'mobile: an already maximized window is left alone');
assert.equal(placed('mobile', {fullscreen: true, asked: true}), '',
    'mobile: a window that asked for fullscreen (a video) keeps it');
assert.equal(placed('mobile', {fullscreen: true}), 'unmake_fullscreen,maximize',
    'mobile: fullscreen the Shell gave a window (Tablet, before this rule) becomes the work area');
assert.equal(placed('mobile', {fullscreen: true, mutter0049: false}), '',
    'mobile: without client-fullscreen a fullscreen window keeps it (it may have asked)');
assert.equal(placed('mobile', {}, 'waydroid.org.example.game'), 'make_fullscreen',
    'mobile: an Android task window is made full screen');
assert.equal(placed('tablet', {}), 'maximize', 'tablet: an ordinary window is maximized, not made fullscreen');
assert.equal(placed('tablet', {fullscreen: true}), 'unmake_fullscreen,maximize',
    'tablet: fullscreen the Shell gave a window before this rule becomes maximized');
assert.equal(placed('tablet', {fullscreen: true, asked: true}), '', 'tablet: a window that asked for fullscreen keeps it');
assert.equal(placed('tablet', {maximized: true, asked: true}), 'make_fullscreen',
    'tablet: a window that asked and lost fullscreen to the Shell gets it back');
assert.match(source, /get_action\('Window unfullscreen top drag'\);\n\s+if \(unfullscreen\) this\._connect\(unfullscreen, 'may-recognize', \(\) => this\.mode === 'desktop'\);/,
    'the top edge takes fullscreen from a window on the Desktop only');
assert.equal(placed('tablet', {}, 'waydroid.org.example.game'), 'make_fullscreen',
    'tablet: an Android task window is made full screen');

// A window of an earlier LumaUI loses its status inset while maximized, so
// Tablet keeps it fullscreen, not maximized underneath, and Mobile places it
// like any other.
const earlier = (mode, options) => {
    const w = window(options);
    const p = fixture(mode, [[w, {earlierToolkit: true}]]);
    p._placeHandheldWindow(w);
    p._placeHandheldWindow(w);
    return w.calls.join();
};
assert.equal(earlier('tablet', {maximized: true}), 'make_fullscreen,unmaximize,make_fullscreen',
    'tablet: a window of an earlier LumaUI is fullscreen and not maximized');
assert.equal(earlier('mobile', {}), 'maximize', 'mobile: a window of an earlier LumaUI uses the work area');

// The toolkit answers from the window's own actions.
for (const [actions, expected] of [
    [['luma-status-ink', 'show-app-menu'], 'make_fullscreen'],
    [['luma-status-ink', 'luma-tablet-maximized'], ''],
    [['show-help-overlay'], ''],
    [null, '']]) {
    const w = Object.assign(window({maximized: true}), {get_gtk_unique_bus_name: () => ':1.7',
        get_gtk_window_object_path: () => '/org/example/App/window/1'});
    const p = fixture('tablet', [[w, {}]]);
    let calls = 0;
    Gio.DBus.session.call = (name, path, iface, method, _parameters, _type, _flags, _timeout, _cancellable, done) => {
        calls++;
        assert.deepEqual([name, path, iface, method], [':1.7', '/org/example/App/window/1', 'org.gtk.Actions', 'List']);
        done({call_finish: () => { if (!actions) throw new Error('no such object'); return {deepUnpack: () => [actions]}; }}, null);
    };
    p._watchToolkit(w);
    p._watchToolkit(w);
    assert.equal(calls, 1, 'a window is asked once');
    assert.equal(w.calls.join(), expected ? `${expected},unmaximize` : '', `tablet: placed by its actions ${actions}`);
}

// No window the application did not make fullscreen may be left fullscreen: a
// LumaUI window reads it as its own request and drops its frame.
const tasks = read('tabletTasks.js');
assert.equal(tasks.match(/\.make_fullscreen\(\)/g).length, 1, 'side-by-side tasks place windows by the same rule');
assert.match(source, /JSON\.stringify\(\{schema: 1, mode: this\.mode, top, bottom, clientFullscreen\}\)/,
    'the bars say whether fullscreen is the application\'s own');

// The status bar's strut: reserved in Mobile only, re-tracked once per change.
const p = fixture('mobile');
p._reserveStatusBar(true);
p._reserveStatusBar(true);
p._reserveStatusBar(false);
assert.deepEqual(tracked, [['untrack', 'status'], ['track', 'status', true, false],
    ['untrack', 'status'], ['track', 'status', false, false]], 'the status bar reserves its edge in Mobile only');

// Mode changes set the strut: Desktop releases it, Mobile reserves it, Tablet
// releases it; and the first configure of a window uses the same rule.
const modes = between(source, "        if (mode === 'desktop') {\n            // Return borrowed status actors", '        this._tasks.setMode();');
assert.match(modes, /this\._leaveHandheld\(\);\n\s+this\._reserveStatusBar\(false\);/, 'desktop releases the strut');
assert.match(modes, /this\._rebuild\(\);\n\s+this\._reserveStatusBar\(mode === 'mobile'\);/, 'handheld modes set the strut');
const configure = between(source, '    _configureMobileWindow(window, config) {', '    _manage(window) {');
assert.match(configure, /if \(this\._placesInWorkArea\(window\) && !clientFullscreen\(window\)\) \{\n\s+const area = Main\.layoutManager\.getWorkAreaForMonitor\(monitor\.index\);/,
    'the first configure uses the work area, unless the application maps asking for fullscreen');
assert.match(between(source, '    _manage(window) {', '    // A handheld window the side-by-side tasks'),
    /if \(!this\._tasks\.manage\(window\)\) this\._placeHandheldWindow\(window\);/, 'managed windows go through the rule');

(globalThis.print ?? console.log)('mobile-work-area: ok');
