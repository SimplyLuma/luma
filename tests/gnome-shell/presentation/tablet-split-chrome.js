// SPDX-License-Identifier: Apache-2.0
// Tablet side-by-side: the hidden top panel reserves no strut in a handheld
// presentation, so a pair starts at the top edge under the status bar like a
// single fullscreen app; a client that outgrows its half takes the screen
// itself, and the pair it leaves is dissolved, so its former partner cannot
// bring the half Home picker back over it later.
// Run: gjs -m tablet-split-chrome.js (node tablet-split-chrome.js works too).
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
};
const between = (text, start, end) => {
    const from = text.indexOf(start), to = text.indexOf(end, from);
    assert.ok(from >= 0 && to > from, `${start.trim()} … ${end.trim()} in the source`);
    return text.slice(from, to);
};

// The panel box's strut follows the presentation.
const presentation = read('presentation.js');
const tracked = [];
const panelBox = {name: 'panelBox'};
const Main = {layoutManager: {
    panelBox,
    untrackChrome: actor => tracked.push(['untrack', actor.name]),
    trackChrome: (actor, params) => tracked.push(['track', actor.name, params.affectsStruts, params.trackFullscreen]),
}};
const shell = {};
new Function('Main', `this.Fixture = class {
${between(presentation, '    _reservePanelBox(reserve) {', '    // Tablet and Mobile give the screen to an application')}
}`).call(shell, Main);
const p = new shell.Fixture();
p._reservePanelBox(false);
p._reservePanelBox(false);
p._reservePanelBox(true);
assert.deepEqual(tracked, [['untrack', 'panelBox'], ['track', 'panelBox', false, true],
    ['untrack', 'panelBox'], ['track', 'panelBox', true, true]], 'handheld releases the panel strut once; Desktop restores it');
const enter = between(presentation, '    _enterHandheld() {', '\n    }\n');
const leave = between(presentation, '    _leaveHandheld() {', '\n    }\n');
assert.ok(enter.includes('this._reservePanelBox(false)'), 'entering a handheld presentation releases the strut');
assert.ok(leave.indexOf('this._reservePanelBox(true)') >= 0 &&
    leave.indexOf('this._reservePanelBox(true)') < leave.indexOf('setChromeHidden(Main.layoutManager.panelBox, false)'),
    'leaving restores the strut before the panel is shown again');

// A pair whose member stops fitting.
const tasks = read('tabletTasks.js');
const scope = {};
new Function('global', `const live = window => Boolean(window?.get_compositor_private());
this.Tasks = class {
${between(tasks, '    groupFor(window) {', '    _minimumFrameWidth(window) {')}
${between(tasks, '    fill(window) {', '\n    focus(window) {')}
${between(tasks, '    layout(split) {', '        const seam')}
    }
}`).call(scope, {get_current_time: () => 0});
const window = (name, fits = true) => ({name, fits, minimized: false, fullscreen: false, alive: true,
    get_compositor_private() { return this.alive ? {} : null; },
    minimize() { this.minimized = true; }, unminimize() { this.minimized = false; },
    make_fullscreen() { this.fullscreen = true; }, activate() {}});
const setup = () => {
    const left = window('left'), right = window('right');
    const t = Object.assign(new scope.Tasks(), {
        enabled: true, monitor: {width: 1280, height: 800}, pickerSide: null,
        home: {_homeMinimized: new Set(), _home: {hide() {}}, _scale: 1,
            _placeHandheldWindow(w) { w.placed = true; }},
        closeOverlay() {}, sync() {}, _trackPlacement() {},
        canFit: w => w.fits});
    t.groups = [{left, right, ratio: .5}];
    t.active = t.groups[0];
    return {t, left, right};
};

{
    const {t, left, right} = setup();
    right.fits = false;
    t.layout();
    assert.ok(right.fullscreen && !right.minimized, 'the member that outgrew its half takes the screen');
    assert.ok(left.minimized && left.alive, 'its partner steps aside, still running');
    assert.deepEqual(t.groups, [], 'no one-sided pair is left to reopen the half Home picker');
    assert.equal(t.groupFor(left), undefined, 'the former partner has no group');
    assert.ok(left.placed && !left.fullscreen, 'the former partner comes back over the whole screen on its own');
}
{
    const {t, left, right} = setup();
    t.fill(left);
    assert.ok(left.fullscreen && right.minimized && right.alive && t.groups.length === 0,
        'Fill keeps one app and dissolves the pair');
}
// The second app of a pair: its window exists seconds before its first frame.
// Until then the half keeps what it shows (the half Home, or the app the new
// one opens beside); the pair forms when the window maps, never earlier, so
// no bare wallpaper is left behind the clock and no grid over the app.
const opening = {};
new Function('GLib', 'live', `this.Tasks = class {
${between(tasks, '    // A window is managed as soon as', '    unmanaged(window) {')}
}`).call(opening, {source_remove() {}}, window => Boolean(window?.get_compositor_private()));
const open = () => {
    const placed = [], halves = [];
    const base = {...window('base'), actor: {visible: true}}, second = {...window('second'), actor: {visible: false}};
    for (const w of [base, second]) Object.assign(w, {get_compositor_private() { return w.actor; },
        get_transient_for: () => w.parent ?? null, connect: () => 1, disconnect() {}});
    const t = Object.assign(new opening.Tasks(), {
        enabled: true, monitor: {width: 1280, height: 800}, _mapped: new WeakSet(),
        _appId: w => w.name, canFit: w => w.fits, groupFor: () => undefined, layout() {},
        _seamFor: () => 640, _placeHalf: (w, side, seam) => halves.push([w.name, side, seam]),
        place: (w, side, from) => placed.push([w.name, side, from?.name]),
        _choosingBeside: () => t.beside ?? null, pickerSide: 'right',
        _expect(id, side, from) { this.pending = {id, side, base: from}; },
        pending: {id: 'second', side: 'right', base}});
    return {t, base, second, placed, halves};
};
{
    const {t, second, placed, halves} = open();
    assert.equal(t.manage(second), true, 'a window without a frame is the pair\'s, not placed over the whole screen');
    assert.deepEqual(placed, [], 'the pair does not form before the first frame');
    assert.deepEqual(halves, [['second', 'right', 640]], 'its first frame is already drawn for its half');
    assert.ok(t.pending, 'the intent is kept until the window maps');
    t.mapped(second);
    t.manage(second);
    assert.deepEqual(placed, [['second', 'right', 'base']], 'the pair forms with the first frame');
    assert.equal(t.pending, null, 'and nothing stays pending');
}
{
    const {t, second, placed} = open();
    t.manage(second);
    second.fits = false;
    t.mapped(second);
    t.manage(second);
    assert.deepEqual(placed, [], 'a first frame that does not fit waits for the client');
    assert.equal(t.pending.window, second, 'and its size is watched');
    second.fits = true;
    t.manage(second);
    assert.deepEqual(placed, [['second', 'right', 'base']], 'then joins the pair');
}
{
    // Opened from search or a notification while the picker waits: same half.
    const {t, base, second, placed} = open();
    t.pending = null; t.beside = base;
    second.parent = base;
    assert.equal(t.manage(second), false, 'a dialog is nobody\'s second app');
    second.parent = null;
    assert.equal(t.manage(second), true, 'a window opened beside the picker is meant for the empty half');
    second.name = 'renamed';
    t.mapped(second);
    t.manage(second);
    assert.deepEqual(placed, [['renamed', 'right', 'base']], 'it joins as the window it is, whatever its id became');
}

// A half-empty pair lasts while its second app is chosen, no longer.
const choice = {};
new Function('live', `this.Tasks = class {
${between(tasks, '    groupFor(window) {', '    _minimumFrameWidth(window) {')}
${between(tasks, '    _endChoice(next = null) {', '    activate(group) {')}
${between(tasks, '    focus(window) {', '    // A window is managed as soon as')}
}`).call(choice, window => Boolean(window?.get_compositor_private()));
const choosing = () => {
    const a = {...window('a'), get_transient_for: () => null, raise() {}};
    const b = {...window('b'), get_transient_for: () => null, raise() {}};
    const t = Object.assign(new choice.Tasks(), {enabled: true, pickerSide: 'right', joined: [],
        home: {_windows: new Map([[a, {}], [b, {}]]), _home: {hide() {}}, _placeHandheldWindow(w) { w.whole = true; }},
        canFit: w => w.fits, _drawn: () => true, layout() {}, sync() {}, _showPicker() {}, _trackPlacement() {},
        place(w, side, base) { this.joined.push([w.name, side, base.name]); }});
    t.groups = [{left: a, right: null}];
    t.active = t.groups[0];
    return {t, a, b};
};
{
    const {t, a} = choosing();
    t._endChoice();
    assert.ok(a.whole && t.groups.length === 0 && t.active === null && t.pickerSide === null,
        'Home ends the choice: the app has the whole screen the next time it is opened');
    t.focus(a);
    assert.equal(t.active, null, 'and the half Home picker does not come back over it');
}
{
    const {t, b} = choosing();
    t._drawn = () => false;
    t.focus(b);
    assert.ok(t.joined.length === 0 && t.pickerSide === 'right', 'focus before the first frame leaves the picker in place');
    t._drawn = () => true;
    t.focus(b);
    assert.deepEqual(t.joined, [['b', 'right', 'a']], 'an open app picked from search or the switcher takes the empty half');
}
{
    const {t, a, b} = choosing();
    b.fits = false;
    t.focus(b);
    assert.ok(t.joined.length === 0 && a.whole && t.groups.length === 0, 'one that needs more room has the screen and ends the choice');
}
{
    const {t, a, b} = choosing();
    t.groups = [{left: a, right: b}]; t.active = t.groups[0]; t.pickerSide = null;
    t._endChoice();
    assert.equal(t.groups.length, 1, 'a full pair comes back from Home as one');
}
assert.ok(between(tasks, '    beforeHome() {', '\n').includes('this._endChoice()'), 'Home ends the choice');
const launch = between(tasks, '    launchAt(info, side', '    launchFromHome(info) {');
assert.ok(launch.includes('existing && this._drawn(existing)'), 'a second tap during startup does not place an empty half');
const map = between(presentation, "global.window_manager, 'map'", '_setStatusWindow(actor.meta_window)');
assert.ok(map.indexOf('this._tasks.mapped(') >= 0 && map.indexOf('this._tasks.mapped(') < map.indexOf('this._manage('),
    'map marks the first frame before the window is managed');
(globalThis.print ?? console.log)('tablet-split-chrome: ok');
