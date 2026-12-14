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
${between(tasks, '    layout(split) {', '        const minimum')}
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
(globalThis.print ?? console.log)('tablet-split-chrome: ok');
