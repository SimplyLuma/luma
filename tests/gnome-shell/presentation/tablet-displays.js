// SPDX-License-Identifier: Apache-2.0
// A tablet with another display attached (displays.js, displaysModel.js):
// which display is the tablet, which windows are its own, where an app opens,
// and what happens to windows when the display goes and comes back.
// Run: gjs -m tablet-displays.js [lumaPresentation directory]
// (node tablet-displays.js works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const files = gjs ? (await import('gi://GLib')).default : await import('node:fs');
const argument = gjs ? globalThis.ARGV[0] : process.argv[2];
let directory;
if (gjs) {
    const here = files.path_get_dirname(files.filename_from_uri(import.meta.url)[0]);
    directory = files.canonicalize_filename(argument ??
        files.build_filenamev([here, '..', '..', '..', 'src', 'luma-shell-presentation']), files.get_current_dir());
} else {
    const {resolve} = await import('node:path');
    directory = argument ? resolve(argument)
        : new URL('../../../src/luma-shell-presentation', import.meta.url).pathname;
}
const read = name => gjs ? new TextDecoder().decode(files.file_get_contents(`${directory}/${name}`)[1])
    : files.readFileSync(`${directory}/${name}`, 'utf8');
const model = await import(`file://${directory}/displaysModel.js`);
let checks = 0;
const equal = (actual, expected, message) => {
    if (JSON.stringify(actual) !== JSON.stringify(expected))
        throw new Error(`FAIL: ${message}: ${JSON.stringify(actual)} !== ${JSON.stringify(expected)}`);
    checks++;
};

// -- The rules ---------------------------------------------------------------

const PANEL = {index: 0, builtIn: true, connector: 'eDP-1', id: 'panel'};
const MONITOR = {index: 1, builtIn: false, connector: 'DP-2', id: 'monitor'};
equal(model.tabletIndex([PANEL, MONITOR], 1), 0, 'the built-in panel is the tablet, also when not the primary');
equal(model.tabletIndex([{...PANEL, builtIn: false}, MONITOR], 1), 1, 'without one, the primary display is');
equal(model.tabletIndex([], 0), 0, 'no display is known yet');

equal(model.matchDisplay([PANEL, MONITOR], MONITOR, 0), MONITOR, 'the same display on the same connector');
const moved = {...MONITOR, connector: 'DP-3'};
equal(model.matchDisplay([PANEL, moved], MONITOR, 0), moved, 'the same display on another connector');
equal(model.matchDisplay([PANEL, {...MONITOR, id: 'other'}], MONITOR, 0), null, 'another display on that connector');
equal(model.matchDisplay([PANEL, moved, {...moved, index: 2, connector: 'DP-4'}], MONITOR, 0), null,
    'two identical displays, neither on that connector');
equal(model.matchDisplay([{...PANEL, id: 'monitor'}], MONITOR, 0), null, 'never the tablet itself');

const at = {x: 1280, y: 100, width: 1920, height: 1080};
const rect = {x: 1480, y: 250, width: 900, height: 700};
equal(model.fitPlace(model.relativePlace(rect, at), at), rect, 'a place survives the round trip');
equal(model.fitPlace({x: 1500, y: 600, width: 900, height: 700}, {x: 800, y: 0, width: 1280, height: 720}),
    {x: 1180, y: 20, width: 900, height: 700}, 'it fits a smaller display');
equal(model.fitPlace({x: 0, y: 0, width: 2000, height: 1200}, at), at, 'a window larger than the display');
equal([model.samePlace(rect, {...rect}), model.samePlace(rect, {...rect, width: 901})], [true, false], 'the same place');

const tablet = {x: 0, y: 0, width: 1280, height: 800}, area = {x: 1280, y: 0, width: 1920, height: 1080};
equal(model.windowedSize({width: 900, height: 640}, tablet, area), {width: 900, height: 640}, 'its own size');
for (const saved of [null, {width: 0, height: 0}, {width: 1280, height: 800}, {width: 2500, height: 600}])
    equal(model.windowedSize(saved, tablet, area), {width: 1344, height: 864}, 'else a share of the display');

const [back, middle, over] = ['back', 'middle', 'over'];
const came = new Map([[over, 4], [back, 0], [middle, 3], ['closed since', 1]]);
equal(model.restack(came, ['app', over, back, middle]), [back, middle, over], 'overlapping windows overlap as they did');
equal(model.restack(came, [back, 'app', middle, over]), [], 'nothing to raise when they still do');
equal(model.restack(new Map(), ['app', back]), [], 'nothing came back');

// -- The windows -------------------------------------------------------------

// displays.js with its imports replaced by this scene.
function scene({mode = 'tablet', displays = [PANEL, MONITOR], primary = 0} = {}) {
    const s = {windows: [], timers: new Map(), calls: [], monitors: []};
    let nextTimer = 1;
    const geometry = [{x: 0, y: 0, width: 1280, height: 800}, {x: 1280, y: 0, width: 1920, height: 1080}];
    s.attach = list => {
        s.displays = list;
        s.monitors = list.map(({index}) => ({index, ...geometry[index]}));
        layoutManager.monitors = s.monitors;
        layoutManager.primaryMonitor = s.monitors[layoutManager.primaryIndex];
    };
    const layoutManager = {primaryIndex: primary, getWorkAreaForMonitor: index => s.monitors[index]};
    const Main = {layoutManager, sessionMode: {isLocked: false, isGreeter: false},
        activateWindow: window => s.calls.push(`activate ${window.name}`)};
    const GLib = {PRIORITY_DEFAULT: 0, SOURCE_CONTINUE: true, SOURCE_REMOVE: false,
        timeout_add: (_priority, _ms, run) => { s.timers.set(nextTimer, run); return nextTimer++; },
        source_remove: id => s.timers.delete(id)};
    const Meta = {WindowType: {NORMAL: 0}};
    const global = {
        get_window_actors: () => s.windows.filter(({gone}) => !gone).map(meta_window => ({meta_window})),
        display: {get_n_monitors: () => s.monitors.length, get_monitor_geometry: index => s.monitors[index],
            is_grabbed: () => false, sort_windows_by_stacking: windows => s.windows.filter(window => windows.includes(window))},
        backend: {get_monitor_manager: () => ({get_logical_monitors: () => s.displays.map(display => ({
            get_number: () => display.index,
            get_monitors: () => [{is_builtin: () => display.builtIn, get_connector: () => display.connector,
                get_vendor: () => display.id, get_product: () => '', get_serial: () => ''}]}))})},
    };
    s.now = 1e6;
    const clock = {now: () => s.now};
    const source = read('displays.js').replace(/^import .*$/gm, '').replace('export class', 'this.Displays = class');
    const scope = {};
    new Function('GLib', 'Meta', 'Main', 'global', 'Date', 'fitPlace', 'matchDisplay', 'samePlace', 'relativePlace',
        'restack', 'tabletIndex', 'windowedSize', source).call(scope, GLib, Meta, Main, global, clock, model.fitPlace,
        model.matchDisplay, model.samePlace, model.relativePlace, model.restack, model.tabletIndex, model.windowedSize);
    s.Main = Main;
    s.home = {mode, _windows: new Map(), _homeMinimized: new Set(), _home: {visible: false}, _statusWindow: null,
        _tasks: {pickerSide: null, _appId: window => window.app, groupFor: () => null, layout() {}},
        _manage(window) {
            if (!s.displayRules.onTablet(window)) return false;
            this._windows.set(window, {fullscreen: false, rect: window.rect});
            window.full = true;
            window.rect = {...s.displayRules.tablet};
            return true;
        },
        _release(window) {
            const saved = this._windows.get(window) ?? null;
            this._windows.delete(window);
            return saved;
        },
        _inFront(window) { s.calls.push(`front ${window.name}`); },
        _homeIfEmpty() { s.calls.push('home'); },
        _queueArrange() { s.calls.push('queued'); },
        _reportDesktopOutputs: outputs => s.calls.push(`report ${outputs.join()}`)};
    s.attach(displays);
    s.displayRules = new scope.Displays(s.home);
    s.window = (name, monitor, options = {}) => {
        const handlers = new Map();
        const window = {name, app: `${name}.desktop`, minimized: false, full: false, max: 0, monitor,
            rect: {x: geometry[monitor].x + 100, y: 80, width: 700, height: 500},
            get_compositor_private: () => !window.gone, get_window_type: () => 0,
            is_override_redirect: () => false, is_skip_taskbar: () => false, get_transient_for: () => null,
            get_monitor: () => window.monitor, has_focus: () => Boolean(window.focused),
            get_frame_rect: () => window.rect, get_buffer_rect: () => window.buffer ?? window.rect, is_fullscreen: () => window.full, get_maximize_flags: () => window.max,
            make_fullscreen: () => { window.full = true; }, unmake_fullscreen: () => { window.full = false; },
            set_maximize_flags: flags => { window.max = flags; }, unmaximize: () => { window.max = 0; },
            minimize: () => { window.minimized = true; }, unminimize: () => { window.minimized = false; },
            raise: () => { s.windows.splice(s.windows.indexOf(window), 1); s.windows.push(window); },
            move_to_monitor: index => {
                window.rect = {...window.rect, x: window.rect.x - geometry[window.monitor].x + geometry[index].x};
                window.monitor = index;
            },
            move_resize_frame: (_user, x, y, width, height) => {
                window.rect = {x, y, width, height};
                window.monitor = s.monitors.find(m => x >= m.x && x < m.x + m.width)?.index ?? window.monitor;
            },
            connect: (signal, run) => { const id = Symbol(signal); handlers.set(id, [signal, run]); return id; },
            disconnect: id => handlers.delete(id),
            emit: signal => [...handlers.values()].filter(([name_]) => name_ === signal).forEach(([, run]) => run()),
            ...options};
        s.windows.push(window);
        return window;
    };
    // Every window has taken the place it was asked for, and nothing changes any more.
    s.settle = () => {
        for (let turn = 0; s.timers.size && turn < 50; turn++) {
            for (const [id, run] of [...s.timers]) {
                if (s.timers.has(id) && !run()) s.timers.delete(id);
            }
        }
        s.now += 5000;
        s.displayRules.arrange();
    };
    return s;
}

// Split is Tablet with a second display, and nothing else.
for (const [mode, displays, split] of [['tablet', [PANEL, MONITOR], true], ['tablet', [PANEL], false],
    ['desktop', [PANEL, MONITOR], false], ['mobile', [PANEL, MONITOR], false]]) {
    const s = scene({mode, displays});
    equal(s.displayRules.split, split, `${mode} on ${displays.length} display(s)`);
    s.displayRules.report();
    equal(s.calls, [`report ${split ? 'DP-2' : ''}`], `${mode} on ${displays.length} display(s) reports its Desktop displays`);
    const there = s.window('there', displays.length - 1);
    equal(s.displayRules.onTablet(there), !split, 'only a window on the other display is not on the tablet');
}

// A window that has not been shown has no display yet: it was created on the
// pointer's. Adopted there, it opened full screen on the tablet whatever
// display it was meant for.
for (const [pointer, inUse, opens] of [[0, 1, 1], [1, 1, 1], [0, 0, 0], [1, 0, 0]]) {
    const s = scene(), name = `pointer on ${pointer}, ${inUse ? 'monitor' : 'tablet'} in use`;
    const other = s.window('other', inUse);
    s.displayRules.arrange();
    s.settle();
    s.displayRules.used(other);
    const opening = s.window('opening', pointer);
    s.displayRules.created(opening);
    s.displayRules.arrange();
    equal([opening.full, s.home._windows.has(opening)], [false, false], `${name}: left alone until it is shown`);
    s.displayRules.place(opening);
    equal(opening.monitor, opens, `${name}: opens on the display in use`);
    s.displayRules.arrange();
    equal(s.home._windows.has(opening), opens === 0, `${name}: the tablet has only its own apps`);
}
// Its application answers the move later: until then the window still reports
// the tablet. Filled there, it stayed there.
{
    const s = scene(), other = s.window('other', 1);
    s.displayRules.used(other);
    const slow = s.window('slow', 0), {move_to_monitor: move} = slow;
    slow.move_to_monitor = () => {};
    s.displayRules.created(slow);
    s.displayRules.place(slow);
    equal([slow.monitor, s.displayRules.onTablet(slow)], [0, false], 'on its way to the monitor: not a tablet window');
    s.displayRules.arrange();
    equal([slow.full, s.home._windows.has(slow)], [false, false], 'nor taken by the next arrangement');
    s.displayRules.used(slow);
    const next = s.window('next', 0);
    s.displayRules.created(next);
    s.displayRules.place(next);
    equal(next.monitor, 1, 'an app opened from it meanwhile opens beside it');
    move(1);
    equal(s.displayRules.onTablet(slow), false, 'there');
    move(0);
    equal(s.displayRules.onTablet(slow), true, 'and brought back later: a tablet window');
}
// Mutter maximizes a window that is large for the tablet. On the monitor it is
// a window, unless its application asked.
for (const [asked, max] of [[false, 0], [true, 3]]) {
    const s = scene(), other = s.window('other', 1);
    s.displayRules.used(other);
    const large = s.window('large', 0, {max: 3});
    s.displayRules.created(large);
    s.displayRules.opening(large, asked);
    s.displayRules.place(large);
    equal([large.monitor, large.max], [1, max], asked ? 'opened maximized by its application' : 'maximized by Mutter');
}
// One that opens minimized is never shown.
{
    const s = scene(), opening = s.window('opening', 0, {minimized: true});
    s.displayRules.created(opening);
    s.displayRules.arrange();
    equal(s.home._windows.has(opening), true, 'a window that opens minimized is adopted');
}
// Started from the tablet's Home: on the tablet, whatever is in use.
{
    const s = scene(), other = s.window('other', 1);
    s.displayRules.used(other);
    s.displayRules.launched('notes.desktop');
    const notes = s.window('notes', 1);
    s.displayRules.created(notes);
    s.displayRules.place(notes);
    equal(notes.monitor, 0, 'an app started from Home opens on the tablet');
    const second = s.window('notes', 1);
    s.displayRules.created(second);
    s.displayRules.place(second);
    equal(second.monitor, 1, 'the next window of that app follows the display in use');
}

// Unplugged and plugged back in.
{
    const s = scene(), own = s.window('own', 0), far = s.window('far', 1), place = {...far.rect};
    s.displayRules.arrange();
    s.settle();
    equal([s.home._windows.has(own), s.home._windows.has(far)], [true, false], 'each display has its own windows');
    const unplug = () => {
        far.monitor = 0;
        far.rect = {x: 100, y: 80, width: 700, height: 500};
        s.attach([PANEL]);
        s.displayRules.refresh();
        s.displayRules.arrange();
    };
    const plug = display => {
        s.attach([PANEL, display]);
        s.displayRules.refresh();
        s.displayRules.arrange();
        s.settle();
    };
    s.home._statusWindow = own;
    unplug();
    equal([s.home._windows.has(far), far.full, far.minimized], [true, true, false], 'unplugged: an app of the tablet');
    equal(s.calls.includes('activate own'), true, 'behind the one in use');
    plug({...MONITOR, id: 'other'});
    equal(far.monitor, 0, 'another display does not take it');
    unplug();
    plug(MONITOR);
    equal([s.home._windows.has(far), far.full, far.monitor, far.rect], [false, false, 1, place], 'its own display does');
    far.max = 3;
    far.emit('notify::maximized-horizontally');
    unplug();
    far.max = 0;
    plug(MONITOR);
    equal([far.max, far.monitor], [3, 1], 'maximized again');
    s.home._home.visible = true;
    unplug();
    equal([s.home._windows.has(far), far.minimized], [true, true], 'unplugged with Home up: Home stays');
    plug(MONITOR);
    equal([far.minimized, far.monitor], [false, 1], 'and the window returns shown');
    s.home._home.visible = false;
    const over = s.window('over', 1);
    s.displayRules.arrange();
    s.settle();
    unplug();
    over.monitor = 0;
    over.rect = {...far.rect};
    s.displayRules.arrange();
    far.raise();
    plug(MONITOR);
    equal(s.windows.map(({name}) => name), ['own', 'far', 'over'], 'the windows overlap as they did');
}

// Unplugged and plugged back in under the lock, which is only arranged when it
// opens. Mutter leaves the windows on the tablet, and an application's late
// answer takes its window there again.
{
    const s = scene(), far = s.window('far', 1), place = {...far.rect};
    s.displayRules.arrange();
    s.settle();
    s.Main.sessionMode.isLocked = true;
    for (const list of [[PANEL], [PANEL, MONITOR]]) {
        s.attach(list);
        s.displayRules.refresh();
        far.monitor = 0;
        far.rect = {x: 0, y: 0, width: 1280, height: 800};
        far.emit('position-changed');
        s.displayRules.arrange();
        s.now += 5000;
        far.emit('size-changed');
    }
    s.Main.sessionMode.isLocked = false;
    s.displayRules.arrange();
    for (let turn = 0; turn < 4; turn++) [...s.timers].forEach(([id, run]) => run() || s.timers.delete(id));
    s.now += 1000;
    far.rect = {x: 192, y: 80, width: 900, height: 600};
    far.monitor = 0;
    s.displayRules.arrange();
    s.settle();
    equal([far.monitor, far.rect, s.home._windows.has(far)], [1, place, false], 'both under the lock: back on its display');
    far.move_to_monitor(0);
    s.displayRules.arrange();
    equal([far.monitor, s.home._windows.has(far)], [0, true], 'and moved by the person since: it stays');
}

// Its application answers late, as after a slow wake: the window has its place
// when it does, and is not taken for one that was moved there.
{
    const s = scene(), far = s.window('far', 1), place = {...far.rect};
    s.displayRules.arrange();
    s.settle();
    far.monitor = 0;
    far.rect = {x: 100, y: 80, width: 700, height: 500};
    s.attach([PANEL]);
    s.displayRules.refresh();
    s.displayRules.arrange();
    const {move_to_monitor: move, move_resize_frame: resize} = far;
    far.move_to_monitor = far.move_resize_frame = () => {};
    s.attach([PANEL, MONITOR]);
    s.displayRules.refresh();
    s.displayRules.arrange();
    for (let turn = 0; turn < 30; turn++) {
        s.now += 100;
        [...s.timers].forEach(([id, run]) => run() || s.timers.delete(id));
        s.displayRules.arrange();
    }
    equal([far.monitor, s.home._windows.has(far)], [0, false], 'no answer for 3 s: still on its way');
    Object.assign(far, {move_to_monitor: move, move_resize_frame: resize});
    move(1);
    s.displayRules.arrange();
    s.settle();
    equal([far.monitor, far.rect, s.home._windows.has(far)], [1, place, false], 'a late answer: its own place');
    far.move_to_monitor = far.move_resize_frame = () => {};
    far.monitor = 0;
    s.displayRules.refresh();
    s.displayRules.arrange();
    s.settle();
    equal(s.timers.size, 0, 'one that never answers is not asked for ever');
}

// Brought from the other display into a pair: whole first, so that it has left
// that display before it takes its half.
{
    const s = scene(), far = s.window('far', 1);
    s.displayRules.arrange();
    s.settle();
    let half = 0;
    const {move_to_monitor: move} = far;
    far.move_to_monitor = () => {};
    s.displayRules.bring(far, () => half++);
    equal(s.home._windows.has(far), true, 'managed before its application has answered');
    move(0);
    equal([far.monitor, s.home._windows.has(far), half], [0, true, 0], 'brought to the tablet, not in its half yet');
    far.buffer = {x: -100, y: -60, width: 1500, height: 1000};
    for (let turn = 0; turn < 5; turn++) [...s.timers].forEach(([id, run]) => run() || s.timers.delete(id));
    equal(half, 0, 'nor while its shadow reaches the other display');
    far.buffer = null;
    s.settle();
    equal(half, 1, 'then in its half');
    s.displayRules.bring(far, () => half++);
    equal(half, 2, 'one that is there already: at once');
}

// A tablet that never had another display is left alone.
{
    const s = scene({displays: [PANEL]});
    const window = s.window('window', 0);
    s.displayRules.created(window);
    s.displayRules.place(window);
    s.displayRules.arrange();
    equal([s.calls, window.full, s.timers.size], [[], false, 0], 'single display: nothing to arrange');
}
// -- presentation.js ---------------------------------------------------------

// An app that opened on the tablet beside another display was maximized by the
// Shell in its first configure. That is not a state of its own to go back to
// when the keyboard cover makes it a Desktop window.
{
    const source = read('presentation.js');
    const method = name => {
        const start = source.indexOf(`\n    ${name}(`), end = source.indexOf('\n    }\n', start);
        return source.slice(start, end + 7);
    };
    const s = scene();
    const Home = new Function('Meta', 'clientFullscreen',
        `return class {${method('_configureTabletWindow')}${method('_manage')}}`)(
        {WindowType: {NORMAL: 0}}, window => Boolean(window.client));
    const home = Object.assign(new Home(), {_windows: new Map(), _openedHere: new Map(), _displays: s.displayRules,
        _placesInWorkArea: () => true, _watchToolkit() {}, _tasks: {manage: () => true, unmanaged() {}}});
    const open = (name, options, configured) => {
        const window = s.window(name, 0, options);
        s.displayRules.launched(window.app);
        if (configured) {
            home._configureTabletWindow(window, {set_is_fullscreen: full => { window.full = full; },
                set_is_maximized: maximized => { window.max = maximized ? 3 : 0; }, set_position() {}, set_size() {}});
        }
        home._manage(window);
        const {fullscreen, maximized, rect} = home._windows.get(window);
        return [window.full, window.max, fullscreen, maximized, rect.width, rect.height];
    };
    equal(open('opened', {}, true), [false, 3, false, 0, 896, 640], 'opened by the tablet: a window on Desktop');
    equal(open('video', {client: true}, true), [true, 0, true, 0, 700, 500], 'its application asked for full screen');
    equal(open('before', {}, false), [false, 0, false, 0, 700, 500], 'a window before: its own place');
    equal(open('large', {max: 3}, false), [false, 3, false, 3, 700, 500], 'maximized before: maximized');
    equal(home._openedHere.size, 0, 'nothing is kept');
}
(gjs ? globalThis.print : console.log)(`tablet displays: ${checks} checks: PASS`);
