// SPDX-License-Identifier: GPL-2.0-or-later
// A tap on a button while the on-screen keyboard is open: the button takes the
// focus as the finger goes down, and the keyboard may only close, and the
// window only move, once the finger has lifted.
// Run: gjs -m keyboard-touch-hold-policy.js js/ui/keyboard.js
// (node works too). The methods are taken from the source and run on stubs.
const gjs = typeof globalThis.ARGV !== 'undefined';
const args = gjs ? globalThis.ARGV : process.argv.slice(2);
const GLibReal = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const source = gjs ? new TextDecoder().decode(GLibReal.file_get_contents(args[0])[1])
    : fs.readFileSync(args[0], 'utf8');

function equal(got, want, message) {
    if (got !== want)
        throw new Error(`FAIL: ${message}: ${got}, not ${want}`);
}

function method(name, ...params) {
    const start = source.indexOf(`\n    ${name}(`);
    if (start < 0)
        throw new Error(`FAIL: keyboard.js has no ${name}()`);
    const body = source.indexOf('{\n', start);
    const end = source.indexOf('\n    }', body);
    return new Function('Clutter', 'Meta', 'GLib', 'Main', 'global', 'monotonicMs', 'TOUCH_HOLD_TIME',
        ...params, source.slice(body + 1, end));
}

const hold = Number(/TOUCH_HOLD_TIME = (\d+);/.exec(source)?.[1]);
equal(hold > 1000, true, 'a slow press counts as a tap');

const Clutter = {
    EVENT_PROPAGATE: false,
    EventType: {TOUCH_BEGIN: 1, TOUCH_UPDATE: 2, TOUCH_END: 3, TOUCH_CANCEL: 4},
};
class WindowActor {
    get_meta_window() {
        return this;
    }
}
const Meta = {WindowActor};

function setup({locked = false} = {}) {
    let lastId = 0;
    const sources = new Map();
    const add = (delay, callback) => {
        sources.set(++lastId, {delay, callback});
        return lastId;
    };
    const GLib = {
        timeout_add_once: (_priority, delay, callback) => add(delay, callback),
        idle_add_once: (_priority, callback) => add(0, callback),
        source_remove: id => equal(sources.delete(id), true, 'only a live source is removed'),
        Source: {set_name_by_id() {}},
    };
    const Main = {};
    const window = new WindowActor();
    const global = {display: {focus_window: window}};
    const bind = (object, name, ...params) => {
        const call = method(name, ...params);
        object[name] = (...values) =>
            call.call(object, Clutter, Meta, GLib, Main, global, () => 0, hold, ...values);
    };
    const keyboard = {
        _keyboardVisible: true, _touchHoldId: 0, closed: 0,
        _locked: () => locked,
        close() {
            this._clearTouchHold();
            this.closed++;
            this._keyboardVisible = false;
        },
    };
    bind(keyboard, '_closeAfterTouch', 'immediate');
    bind(keyboard, '_clearTouchHold');
    bind(keyboard, 'windowReleased');
    const manager = {
        _keyboard: keyboard, fieldTap: null, _windowTouches: new Set(),
        get windowTouched() {
            return this._windowTouches.size > 0;
        },
    };
    bind(manager, '_onStageTouch', 'stage', 'event');
    Main.keyboard = manager;
    const touch = (type, slot = 0, actor = window) => manager._onStageTouch({get_event_actor: () => actor},
        {type: () => type, get_event_sequence: () => ({get_slot: () => slot})});
    const pass = delay => {
        for (const [id, {delay: after, callback}] of [...sources]) {
            if (after <= delay && sources.delete(id))
                callback();
        }
    };
    return {keyboard, manager, touch, pass, sources};
}

const {TOUCH_BEGIN, TOUCH_END, TOUCH_CANCEL} = Clutter.EventType;

for (const end of [TOUCH_END, TOUCH_CANCEL]) {
    const t = setup();
    t.touch(TOUCH_BEGIN);
    t.keyboard._closeAfterTouch(true);
    t.keyboard._closeAfterTouch(true);
    equal(t.sources.size, 1, 'one wait for one touch');
    t.pass(hold - 1);
    equal(t.keyboard.closed, 0, 'the keyboard stays while the finger is down');
    t.touch(end);
    equal(t.keyboard.closed, 0, 'the window gets the end of the touch first');
    t.pass(0);
    equal(t.keyboard.closed, 1, 'then the keyboard closes');
    equal(t.sources.size, 0, 'nothing is left waiting');
}

let t = setup();
t.keyboard._closeAfterTouch(true);
equal(t.keyboard.closed, 1, 'without a finger on a window it closes at once');

t = setup();
t.touch(TOUCH_BEGIN, 0, {get_parent: () => null});
t.keyboard._closeAfterTouch(true);
equal(t.keyboard.closed, 1, 'a finger on the Shell itself (the hide key) does not hold it');

t = setup({locked: true});
t.touch(TOUCH_BEGIN);
t.keyboard._closeAfterTouch(true);
equal(t.keyboard.closed, 1, 'locking closes it at once');

t = setup();
t.touch(TOUCH_BEGIN, 0);
t.touch(TOUCH_BEGIN, 1);
t.keyboard._closeAfterTouch(true);
t.touch(TOUCH_END, 0);
t.pass(0);
equal(t.keyboard.closed, 0, 'a second finger still holds it');
t.touch(TOUCH_END, 1);
t.pass(0);
equal(t.keyboard.closed, 1, 'the last finger lets it close');

t = setup();
t.touch(TOUCH_BEGIN);
t.keyboard._closeAfterTouch(true);
t.pass(hold);
equal(t.keyboard.closed, 1, 'a touch whose end never comes does not keep it open');
t.touch(TOUCH_BEGIN, 0, {get_parent: () => null});
equal(t.manager.windowTouched, false, 'and is forgotten with the next touch');

t = setup();
t.touch(TOUCH_BEGIN);
t.keyboard._closeAfterTouch(true);
t.touch(TOUCH_END);
t.keyboard._clearTouchHold();   // open(): a field took the focus
t.pass(hold);
equal(t.keyboard.closed, 0, 'a field that takes the focus keeps it open');

for (const name of ['open', 'close']) {
    const start = source.indexOf(`\n    ${name}(immediate = false) {`);
    equal(source.slice(start, start + 120).includes('this._clearTouchHold();'), true, `${name}() ends the wait`);
}
(gjs ? print : console.log)('PASS: the keyboard closes after the touch, not during it');
