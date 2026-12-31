// SPDX-License-Identifier: GPL-2.0-or-later
// During a call the end-session dialog asks, waits for an answer however long
// it takes, and a yes turns the phone off. See README.md; run by run.sh.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const PLAN = GLib.getenv('POC_PLAN'), OUT = GLib.getenv('POC_OUT');
const DIALOG = 'org.gnome.SessionManager.EndSessionDialog', PATH = '/org/gnome/SessionManager/EndSessionDialog';
const [SHUTDOWN, RESTART] = [1, 2];
const CALL = [4, 2, '5550100'], EMERGENCY = [4, 2, '112'];

const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
async function until(condition, ms = 6000) {
    for (let waited = 0; waited < ms; waited += 50) {
        if (condition())
            return true;
        await sleep(50);
    }
    return condition();
}
let failed = 0;
function check(name, ok, detail = '') {
    failed += ok ? 0 : 1;
    console.log(`[power-off] ${ok ? 'PASS' : 'FAIL'} ${name}${ok ? '' : ` (${detail})`}`);
}
const plan = what => GLib.file_set_contents(PLAN, JSON.stringify(what));
const log = () => {
    try {
        return new TextDecoder().decode(GLib.file_get_contents(`${PLAN}.log`)[1]).trim().split('\n');
    } catch {
        return [];
    }
};

const call = (bus, ...args) => new Promise((resolve, reject) => bus.call(...args, null, Gio.DBusCallFlags.NONE, 9000, null,
    (_bus, result) => {
        try {
            resolve(bus.call_finish(result));
        } catch (error) {
            reject(error);
        }
    }));
const signals = [];
const dialog = () => Main.endSessionDialog;
const said = () => dialog()._messageDialogContent.description;
const open = (type, seconds = 60) => {
    signals.length = 0;
    return call(Gio.DBus.session, Gio.DBus.session.get_unique_name(), PATH, DIALOG, 'Open',
        new GLib.Variant('(uuuao)', [type, 0, seconds, []]));
};
// The buttons are the dialog's own; the last one goes ahead.
const press = () => dialog().buttonLayout.get_children();
const button = n => press().filter(b => b.visible).at(n);
const click = n => button(n).emit('clicked', Clutter.BUTTON_PRIMARY);
// What gnome-session does with a confirmed dialog: straight to logind.
const turnOff = () => call(Gio.DBus.system, 'org.freedesktop.login1', '/org/freedesktop/login1',
    'org.freedesktop.login1.Manager', 'PowerOff', new GLib.Variant('(b)', [true])).then(() => 'off', () => 'refused');

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
Gio._promisify(Shell.Screenshot, 'composite_to_stream');
async function shot(name) {
    const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
    const stream = Gio.File.new_for_path(`${OUT}/${name}.png`).replace(null, false, Gio.FileCreateFlags.NONE, null);
    await Shell.Screenshot.composite_to_stream(content.get_texture(), 0, 0, global.stage.width,
        global.stage.height, scale, null, 0, 0, 1, stream);
    stream.close(null);
}

// A container without user namespaces can't save one; the checks don't need it.
const noPicture = error => console.log(`[power-off] no picture: ${error.message.split('\n')[0]}`);

async function work() {
    for (const name of ['ConfirmedShutdown', 'ConfirmedReboot', 'Canceled'])
        Gio.DBus.session.signal_subscribe(null, DIALOG, name, PATH, null, Gio.DBusSignalFlags.NONE, () => signals.push(name));

    await open(SHUTDOWN);
    await sleep(400);
    check('without a call it counts down as ever', !said().includes('on a call') && dialog()._timerId > 0, said());
    click(0);
    await until(() => dialog().state === 3 || !dialog().visible);

    plan({calls: [CALL]});
    await until(() => log().at(-1)?.startsWith('lock'));
    await open(SHUTDOWN, 2);
    await sleep(400);
    check('during a call it asks', said() === 'You’re on a call. Power off anyway?', said());
    await shot('call').catch(noPicture);
    await sleep(3500);
    check('and nothing happens by itself', dialog().visible && signals.length === 0, signals.join());
    check('the phone does not turn off by itself', await turnOff() === 'refused');
    click(0);
    await until(() => signals.includes('Canceled'));
    check('Cancel leaves the call alone', signals.join() === 'Canceled' && !log().includes('unlock'), log().join());

    plan({calls: []});
    await until(() => log().at(-1) === 'unlock', 14000);
    await open(RESTART, 2);
    plan({calls: [CALL]});
    await until(() => said().includes('on a call'), 5000);
    check('a call that begins during the countdown: it asks', said() === 'You’re on a call. Restart anyway?' && signals.length === 0,
        `${said()} ${signals}`);
    await sleep(2500);
    check('and waits', dialog().visible && signals.length === 0, signals.join());
    click(0);
    await until(() => signals.includes('Canceled'));

    plan({calls: [EMERGENCY]});
    await sleep(500);
    plan({calls: []});
    await until(() => log().at(-1) === 'unlock' && log().at(-2)?.includes('emergency'), 14000);
    await open(SHUTDOWN, 2);
    await sleep(400);
    check('after an emergency call it says why', said().startsWith('You just made an emergency call'), said());
    await shot('callback').catch(noPicture);
    click(-1);
    await until(() => signals.includes('ConfirmedShutdown'));
    check('a yes is a yes', signals.join() === 'ConfirmedShutdown', signals.join());
    check('and the phone turns off at once', await turnOff() === 'off', log().join());
}

/** What --automation-script calls; the Shell ends when it is over. */
export async function run() {
    await sleep(3000);
    await work().catch(error => check('ran to the end', false, `${error}\n${error.stack}`));
    console.log(`[power-off] ${failed ? `${failed} FAILED` : 'ALL PASS'}`);
    global.context.terminate();
}
