// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for double tap to wake (run.sh, mutter 0060).
// A Clutter virtual touchscreen is mapped to the virtual monitor, the screens
// are turned off through DisplayConfig's PowerSaveMode as gsd-power does, and
// the core idle monitor says whether a touch counted as activity (that is what
// gsd-power wakes the screens on).
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const out = GLib.getenv('LUMA_WAKE_OUT');
const results = [];

const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
const check = (name, ok, detail = '') => {
    results.push({name, ok: !!ok, detail: String(detail)});
    console.log(`${ok ? 'PASS' : 'FAIL'} ${name} ${detail}`);
};
const now = () => GLib.get_monotonic_time();

const seat = Clutter.get_default_backend().get_default_seat();
const idle = global.backend.get_core_idle_monitor();
let touch = null;

function displayConfig(iface, method, params) {
    return new Promise((resolve, reject) => {
        Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig',
            '/org/gnome/Mutter/DisplayConfig', iface, method, params, null,
            Gio.DBusCallFlags.NONE, -1, null, (conn, res) => {
                try {
                    resolve(conn.call_finish(res));
                } catch (e) {
                    reject(e);
                }
            });
    });
}

async function powerSave(mode) {
    await displayConfig('org.freedesktop.DBus.Properties', 'Set',
        new GLib.Variant('(ssv)', ['org.gnome.Mutter.DisplayConfig',
            'PowerSaveMode', new GLib.Variant('i', mode)]));
    await sleep(300);
}

// Map the virtual touchscreen to the virtual monitor through its "output"
// setting, as Settings does for a touchscreen Mutter cannot place itself.
async function mapTouchscreen() {
    const state = (await displayConfig('org.gnome.Mutter.DisplayConfig',
        'GetCurrentState', null)).deep_unpack();
    const [connector, vendor, product, serial] = state[1][0][0];
    const device = seat.list_devices().find(d =>
        d.get_device_type() === Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
    if (!device)
        throw new Error('no touchscreen device on the seat');
    const id = n => n.toString(16).padStart(4, '0');
    const settings = new Gio.Settings({
        schema_id: 'org.gnome.desktop.peripherals.touchscreen',
        path: `/org/gnome/desktop/peripherals/touchscreens/${id(device.get_vendor_id())}:${id(device.get_product_id())}/`,
    });
    settings.set_strv('output', [vendor, product, serial, connector]);
    Gio.Settings.sync();
    await sleep(300);
}

// Let the idle time grow, act, and say whether the act counted as activity.
async function counts(act) {
    await sleep(1600);
    await act();
    await sleep(150);
    return idle.get_idletime() < 1000;
}

const down = (slot, x, y) => touch.notify_touch_down(now(), slot, x, y);
const move = (slot, x, y) => touch.notify_touch_motion(now(), slot, x, y);
const up = slot => touch.notify_touch_up(now(), slot);

async function tap(x, y, holdMs = 60) {
    down(0, x, y);
    await sleep(holdMs);
    up(0);
}

async function doubleTap(x1, y1, x2, y2, gapMs = 120, holdMs = 60) {
    await tap(x1, y1, holdMs);
    await sleep(gapMs);
    await tap(x2, y2, holdMs);
}

async function work() {
    touch = seat.create_virtual_device(Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
    await sleep(500);
    await mapTouchscreen();

    const peripherals = new Gio.Settings({schema_id: 'org.projectluma.peripherals.touchscreen'});
    check('double-tap-to-wake is on by default',
        peripherals.get_boolean('double-tap-to-wake'));

    check('screens on: a tap is activity', await counts(() => tap(400, 300)));

    await powerSave(3);
    check('screens off: a single tap is not activity',
        !(await counts(() => tap(400, 300))));
    check('screens off: a double tap wakes',
        await counts(() => doubleTap(400, 300, 410, 305)));
    check('screens off: a double tap far apart does not wake',
        !(await counts(() => doubleTap(400, 300, 700, 300))));
    check('screens off: a slow double tap does not wake',
        !(await counts(() => doubleTap(400, 300, 400, 300, 450))));
    check('screens off: a long press then a tap does not wake',
        !(await counts(() => doubleTap(400, 300, 400, 300, 120, 400))));
    check('screens off: a dragged tap does not wake',
        !(await counts(async () => {
            await tap(400, 300);
            await sleep(120);
            down(0, 400, 300);
            await sleep(20);
            move(0, 460, 300);
            await sleep(20);
            up(0);
        })));
    check('screens off: two fingers twice (a palm) does not wake',
        !(await counts(async () => {
            for (let i = 0; i < 2; i++) {
                down(0, 400, 300);
                down(1, 480, 340);
                await sleep(60);
                up(1);
                up(0);
                await sleep(120);
            }
        })));

    // A finger resting on the screen when it turns off.
    await powerSave(0);
    down(0, 300, 200);
    await sleep(100);
    await powerSave(3);
    check('a finger down before the screens turned off lifts without waking them',
        !(await counts(() => up(0))));

    // A contact taken while dark stays taken after the screens wake.
    await sleep(400);
    await doubleTap(400, 300, 400, 300);
    down(0, 400, 300);
    await sleep(60);
    await powerSave(0);
    up(0);
    check('screens on again: a tap is activity', await counts(() => tap(400, 300)));

    peripherals.set_boolean('double-tap-to-wake', false);
    Gio.Settings.sync();
    await sleep(300);
    await powerSave(3);
    // Off, Mutter is upstream's: it disables a touchscreen in touch mode only
    // when it is mapped to the built-in panel. The virtual monitor is not
    // built in, so every touch is activity, as on an external monitor.
    const single = await counts(() => tap(400, 300));
    check('setting off: a single tap is activity (not a built-in panel)',
        single === true, `touch-mode=${seat.get_touch_mode()}`);
    await powerSave(0);
}

async function finish() {
    GLib.file_set_contents(`${out}/result.json`,
        JSON.stringify({pass: results.every(r => r.ok), results}, null, 2));
    global.context.terminate();
}

let started = null;
function start() {
    started ??= (async () => {
        try {
            await work();
        } catch (error) {
            check('scenario completed', false, String(error.stack));
        }
        await finish();
    })();
    return started;
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 5000, () => {
        start();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await sleep(3000);
    await start();
}
