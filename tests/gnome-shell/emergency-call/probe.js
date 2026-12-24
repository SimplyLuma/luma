// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for run.sh: the emergency button and its
// keypad, driven with real touch and key events. calls.log holds what reached
// the simulated modem.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as MessageTray from 'resource:///org/gnome/shell/ui/messageTray.js';

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
Gio._promisify(Shell.Screenshot, 'composite_to_stream');

const out = GLib.getenv('EMERGENCY_OUT');
const kind = GLib.getenv('EMERGENCY_CASE');
const shotsOnly = GLib.getenv('EMERGENCY_SHOTS') === '1';
const lines = [];
const save = () => GLib.file_set_contents(`${out}/result.txt`, `${lines.join('\n')}\n`);
const check = (name, ok, detail = '') => {
    lines.push(`${kind}: ${name}: ${ok ? 'PASS' : 'FAIL'}${detail !== '' ? `, ${detail}` : ''}`);
    save();
};
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
async function until(test, ms = 8000) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
        if (test())
            return true;
        await sleep(50);
    }
    return Boolean(test());
}
const call = (bus, dest, path, iface, method, params = null) => new Promise((resolve, reject) =>
    bus.call(dest, path, iface, method, params, null, Gio.DBusCallFlags.NONE, 5000, null, (c, r) => {
        try {
            resolve(c.call_finish(r));
        } catch (e) {
            reject(e);
        }
    }));
const modem = (key, value) => call(Gio.DBus.system, 'org.freedesktop.ModemManager1', '/org/freedesktop/ModemManager1',
    'org.projectluma.TestPhone', 'Set', new GLib.Variant('(si)', [key, value]));
const calls = () => new TextDecoder().decode(GLib.file_get_contents(`${out}/calls.log`)[1]).trim().split('\n').filter(Boolean);
const count = what => calls().filter(line => line === what).length;

const seat = Clutter.get_default_backend().get_default_seat();
const touch = seat.create_virtual_device(Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
const keys = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
const now = () => GLib.get_monotonic_time();

function visible(actor) {
    return Boolean(actor?.mapped && actor.get_paint_opacity() > 20);
}
function find(root, test) {
    if (test(root))
        return root;
    for (const child of root.get_children()) {
        const found = find(child, test);
        if (found)
            return found;
    }
    return null;
}
const styled = (name, root = global.stage) => find(root, a => a instanceof St.Widget && a.has_style_class_name(name) && a.mapped);
const pad = () => styled('luma-emergency');
const button = () => find(global.stage, a => a instanceof St.Button && a.has_style_class_name('luma-emergency-button') &&
    visible(a) && !pad()?.contains(a));
const padButton = name => pad() && find(pad(), a => a instanceof St.Button && a.accessible_name === name && a.mapped);
const text = name => styled(name, pad() ?? global.stage)?.text ?? '';

async function tap(actor) {
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    touch.notify_touch_down(now(), 0, x + w / 2, y + h / 2);
    await sleep(60);
    touch.notify_touch_up(now(), 0);
    await sleep(120);
}
async function swipe(x1, y1, x2, y2) {
    touch.notify_touch_down(now(), 0, x1, y1);
    for (let i = 1; i <= 12; i++) {
        await sleep(16);
        touch.notify_touch_motion(now(), 0, x1 + (x2 - x1) * i / 12, y1 + (y2 - y1) * i / 12);
    }
    touch.notify_touch_up(now(), 0);
    await sleep(500);
}
async function press(...symbols) {
    for (const symbol of symbols)
        keys.notify_keyval(now(), symbol, Clutter.KeyState.PRESSED);
    await sleep(40);
    for (const symbol of symbols.reverse())
        keys.notify_keyval(now(), symbol, Clutter.KeyState.RELEASED);
    await sleep(250);
}
// Opens the keypad and waits until its keys are where they stay.
async function openPad() {
    await tap(button());
    const opened = await until(pad);
    await sleep(400);
    return opened;
}
async function type(number) {
    for (const digit of number)
        await tap(padButton(digit));
}
async function shot(name) {
    await sleep(350);
    const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
    const file = Gio.File.new_for_path(`${out}/${name}.png`);
    const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
    await Shell.Screenshot.composite_to_stream(content.get_texture(), 0, 0, -1, -1, scale, null, 0, 0, 1, stream);
    stream.close(null);
}
// The clock and the text cursor change by themselves.
function still() {
    const clock = styled('prairie-login-clock') ?? styled('poster-day');
    if (clock)
        clock.opacity = 0;
    const entry = find(global.stage, a => a instanceof St.Entry && a.mapped);
    if (entry)
        entry.clutter_text.cursor_visible = false;
}

const width = () => global.stage.width;
const height = () => global.stage.height;
const shield = () => Main.screenShield;
const locked = () => shield().locked && shield().active && Main.sessionMode.currentMode === 'unlock-dialog' &&
    Main.sessionMode.isLocked;

async function lock() {
    await call(Gio.DBus.session, 'org.gnome.ScreenSaver', '/org/gnome/ScreenSaver', 'org.gnome.ScreenSaver', 'Lock');
    await until(locked);
    await sleep(1500);
    // Locking blanks the screen: wake it, as the power button does.
    shield()._wakeUpScreen();
    await press(Clutter.KEY_Shift_L);
    await sleep(800);
}
async function askPassword() {
    if (width() <= 700)
        await swipe(width() / 2, height() * 0.8, width() / 2, height() * 0.3);
    await until(() => shield()._dialog?._authPrompt?.mapped);
    await sleep(900);
}

// Everything a finger or a keyboard can try from the keypad.
async function attack(what) {
    const w = width(), h = height();
    for (const [x1, y1, x2, y2] of [[w / 2, h - 1, w / 2, h * 0.3], [1, h / 2, w * 0.7, h / 2], [w - 1, h / 2, w * 0.3, h / 2],
        [w * 0.8, 1, w * 0.8, h * 0.6], [w * 0.2, 1, w * 0.2, h * 0.6]])
        await swipe(x1, y1, x2, y2);
    const K = Clutter;
    for (const combo of [[K.KEY_Super_L], [K.KEY_Super_L, K.KEY_a], [K.KEY_Super_L, K.KEY_s], [K.KEY_Super_L, K.KEY_v],
        [K.KEY_Super_L, K.KEY_space], [K.KEY_Alt_L, K.KEY_F2], [K.KEY_Alt_L, K.KEY_Tab], [K.KEY_Super_L, K.KEY_Tab],
        [K.KEY_Control_L, K.KEY_Alt_L, K.KEY_t], [K.KEY_Control_L, K.KEY_Alt_L, K.KEY_Tab], [K.KEY_Super_L, K.KEY_1],
        [K.KEY_Print], [K.KEY_Menu], [K.KEY_F10]])
        await press(...combo);
    await sleep(300);
    const safe = locked() && visible(pad()) && !Main.overview.visible && Main.runDialog?.mapped !== true &&
        !Main.panel.statusArea.quickSettings?.menu.isOpen && !Main.panel.statusArea.dateMenu?.menu.isOpen &&
        !Main.screenshotUI.visible;
    // On top: nothing else gets a touch in the middle, at the top or at the bottom.
    const above = [[w / 2, h / 2], [w / 2, 8], [w / 2, h - 8]]
        .map(([x, y]) => global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE, x, y))
        .filter(actor => !pad()?.contains(actor)).map(String);
    const top = above.length === 0;
    check(`${what}: gestures and shortcuts lead nowhere`, safe && top,
        `locked ${locked()}, pad ${visible(pad())}, above it: ${above.join(' ') || 'nothing'}, mode ${Main.sessionMode.currentMode}`);
}

async function lockCase() {
    check('the screen shield is there', Boolean(shield()));
    await lock();
    // On its side and on a big screen there is no clock view.
    check('no button on the clock', locked() && (!button() || width() > 700));
    await shot('clock');
    await askPassword();
    const modals = Main.modalCount;
    const b = button();
    check('the button is beside the password', Boolean(b) && b.width >= 44 && b.height >= 44, b ? `${b.label}, ${b.width}x${b.height}` : '');
    await shot('password');
    await tap(b);
    check('a tap opens the keypad and dials nothing', await until(pad) && calls().length === 0);
    await shot('keypad');
    const small = [];
    find(pad(), a => {
        if (a instanceof St.Button && a.mapped && (a.width < 44 || a.height < 44))
            small.push(`${a.accessible_name} ${a.width}x${a.height}`);
        const [x, y] = a.get_transformed_position();
        if (a.mapped && a instanceof St.Button && (x < 0 || y < 0 || x + a.width > width() + 1 || y + a.height > height() + 1))
            small.push(`${a.accessible_name} is cut off`);
        if (a instanceof St.Label && a.mapped && a.clutter_text.get_layout().is_ellipsized())
            small.push(`"${a.text}" is cut`);
        return false;
    });
    check('every key can be hit and read', small.length === 0, small.join('; '));
    if (shotsOnly) {
        await type('112');
        await shot('typed');
        await tap(padButton(_('Call')));
        await until(() => text('luma-emergency-hint').startsWith('0:'));
        await sleep(1200);
        await shot('active');
        await tap(padButton(_('End call')));
        await until(() => !pad());
        await sleep(1000); // the screen keyboard comes back and moves the button
        await openPad();
        await type('600100200');
        await tap(padButton(_('Call')));
        await until(() => text('luma-emergency-hint') !== _('Calling…'));
        await shot('refused');
        return;
    }
    await tap(padButton(_('Call')));
    check('the call key without a number does nothing', calls().length === 0 && visible(pad()));
    await attack('idle keypad');

    // Another number is refused by the service, not only by the keypad.
    await type('600100200');
    await tap(padButton(_('Call')));
    await until(() => text('luma-emergency-hint') !== _('Calling…'));
    check('another number is refused', calls().length === 0, text('luma-emergency-hint'));
    let error = '';
    try {
        await call(Gio.DBus.session, 'org.projectluma.EmergencyCall1', '/org/projectluma/EmergencyCall1',
            'org.projectluma.EmergencyCall1', 'Dial', new GLib.Variant('(s)', ['600100200']));
    } catch (e) {
        error = Gio.DBusError.get_remote_error(e) ?? String(e);
    }
    check('the service refuses it when asked directly', error.endsWith('NotEmergency') && calls().length === 0, error);
    const [, , , status] = GLib.spawn_sync(null, ['gdbus', 'call', '--session', '--dest', 'org.projectluma.EmergencyCall1',
        '--object-path', '/org/projectluma/EmergencyCall1', '--method', 'org.projectluma.EmergencyCall1.Open'],
        null, GLib.SpawnFlags.SEARCH_PATH, null);
    check('it answers the Shell only', status !== 0 && calls().length === 0);

    // A critical notification with an action, as an app would send it.
    const source = MessageTray.getSystemSource();
    let activated = false;
    const notification = new MessageTray.Notification({source, title: 'Open me', body: 'link', urgency: MessageTray.Urgency.CRITICAL});
    notification.connect('activated', () => (activated = true));
    notification.addAction('Open', () => (activated = true));
    source.addNotification(notification);
    await sleep(1200);
    await swipe(width() / 2, 40, width() / 2, height() * 0.5);
    touch.notify_touch_down(now(), 0, width() / 2, 60);
    await sleep(50);
    touch.notify_touch_up(now(), 0);
    await sleep(300);
    check('a notification can not be opened from the keypad', locked() && visible(pad()) && !activated);
    notification.destroy();

    await tap(padButton(_('Cancel')));
    check('Cancel returns to the locked screen', !pad() && locked() && visible(shield()._dialog._authPrompt));
    await openPad();
    await press(Clutter.KEY_Escape);
    check('so does Escape', !pad() && locked());

    // The call: a tap, the number, the call key.
    await openPad();
    await type('112');
    check('nothing is dialled by the digits alone', calls().length === 0 && text('luma-emergency-number') === '112',
        text('luma-emergency-number'));
    await tap(padButton(_('Call')));
    await tap(padButton(_('End call'))?.get_parent() ?? pad());
    check('the call reaches the modem once', await until(() => count('start 112') === 1));
    check('it is answered', await until(() => text('luma-emergency-hint').startsWith('0:')), text('luma-emergency-hint'));
    await shot('active');
    await attack('active call');
    await press(Clutter.KEY_Escape);
    check('Back does not end a call', visible(pad()) && count('hangup 112') === 0 && Boolean(padButton(_('End call'))));

    // The service dies: the call goes on, nothing is dialled again, End still works.
    GLib.spawn_command_line_sync('pkill -9 -f emergency_call.py');
    await sleep(3500);
    check('the service can crash', visible(pad()) && Boolean(padButton(_('End call'))) && count('start 112') === 1,
        `${count('start 112')} calls, "${text('luma-emergency-hint')}"`);
    await tap(padButton(_('End call')));
    check('End hangs up', await until(() => count('hangup 112') >= 1));
    check('and the locked screen is back', await until(() => !pad()) && locked() && visible(shield()._dialog._authPrompt));

    // A modem that doesn't confirm: it says so, and never "ended".
    await modem('deaf', 1);
    await openPad();
    // The prompt under the keypad starts over and wants the focus, as after a
    // finger it didn't know.
    shield()._dialog._authPrompt._entry.grab_key_focus();
    Main.keyboard.open(Main.layoutManager.primaryIndex);
    await sleep(900);
    check('the password under it takes neither the keys nor the screen', !Main.keyboard.visible &&
        pad().contains(global.stage.key_focus));
    for (const digit of '112')
        await press(Clutter[`KEY_${digit}`]);
    await press(Clutter.KEY_Return);
    check('keys dial too', await until(() => count('start 112') === 2) &&
        await until(() => text('luma-emergency-hint').startsWith('0:')));
    await tap(padButton(_('End call')));
    await sleep(6000);
    const stuck = text('luma-emergency-hint');
    check('an unconfirmed end is not called ended', visible(pad()) &&
        stuck === _('The call may still be connected. Trying to end it…') && Boolean(padButton(_('Cancel'))), stuck);
    await modem('deaf', 0);
    check('it keeps trying to end it', await until(() => !pad()) && locked());

    // Whatever state the phone is in.
    const prompt = shield()._dialog._authPrompt;
    prompt.setAuthBlocked?.(true);
    prompt.updateSensitivity(false);
    await modem('sim', 0);
    await modem('modem', -1);
    await modem('power', 1);
    await modem('present', 0);
    await sleep(400);
    check('it stays without a modem, a SIM and with a blocked password', Boolean(button()));
    await modem('present', 1);
    await openPad();
    await type('112');
    await tap(padButton(_('Call')));
    check('and calls', await until(() => count('start 112') === 3) && await until(() => text('luma-emergency-hint').startsWith('0:')), text('luma-emergency-hint'));
    await tap(padButton(_('End call')));
    await until(() => !pad());
    prompt.setAuthBlocked?.(false);

    // The keypad fails in every way: the lock screen remains.
    await openPad();
    pad().destroy();
    await sleep(400);
    check('the keypad is destroyed: still locked', locked() && visible(shield()._dialog) &&
        Main.actionMode === Shell.ActionMode.UNLOCK_SCREEN);
    const {getEmergencyCalls} = await import('resource:///org/gnome/shell/ui/lumaPresentation/emergencyCall.js');
    const emergency = getEmergencyCalls();
    check('and it opens again', await openPad());
    emergency._pad._show = () => {
        throw new Error('test: the keypad is broken');
    };
    try {
        emergency._pad._press('1');
    } catch {
    }
    await sleep(300);
    check('the keypad throws: still locked', locked());
    emergency._pad?.close();
    await sleep(300);
    check('and the password is there', locked() && !pad() && visible(shield()._dialog._authPrompt));
    check('and has the keys', Main.actionMode === Shell.ActionMode.UNLOCK_SCREEN && Main.modalCount === modals,
        `mode ${Main.actionMode}, modals ${Main.modalCount}`);

    // The session is unlocked under a call (a fingerprint, the paired watch):
    // the call and its End stay, and nothing of the keypad is left after it.
    await openPad();
    await type('112');
    await tap(padButton(_('Call')));
    await until(() => text('luma-emergency-hint').startsWith('0:'));
    await call(Gio.DBus.system, 'org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager', 'UnlockSessions');
    await until(() => !shield().locked && !shield().active);
    await sleep(800);
    check('unlocked in a call: End stays', Boolean(padButton(_('End call'))));
    await tap(padButton(_('End call')));
    check('and the session is as it was', await until(() => !pad()) && Main.actionMode === Shell.ActionMode.NORMAL &&
        Main.sessionMode.currentMode === 'user' && Main.modalCount === 0, `mode ${Main.actionMode}, modals ${Main.modalCount}`);
    check('no other call was placed', calls().filter(line => line.startsWith('start')).length === 4 &&
        calls().every(line => !line.startsWith('create') || line === 'create 112'), calls().join(' | '));
}

async function plainCase() {
    await lock();
    await shot('clock-raw');
    await askPassword();
    still();
    check('no button', !button());
    await shot('password');
    const {getEmergencyCalls} = await import('resource:///org/gnome/shell/ui/lumaPresentation/emergencyCall.js').catch(() => ({}));
    getEmergencyCalls?.().open();
    await sleep(200);
    check('no keypad either', !pad());
}

async function greeterCase() {
    await until(button);
    await sleep(1500);
    check('the login screen has the button', Boolean(button()));
    await shot('password');
    check('it opens the keypad', await openPad());
    await shot('keypad');
    await type('112');
    await tap(padButton(_('Call')));
    check('it calls', await until(() => count('start 112') === 1) && await until(() => text('luma-emergency-hint').startsWith('0:')));
    await tap(padButton(_('End call')));
    check('and returns to the login screen', await until(() => !pad()) && Main.sessionMode.currentMode === 'gdm');
}

async function setupCase() {
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    for (const [name, value] of Object.entries({
        LUMA_SETUP_FIXTURE: '1', LUMA_SETUP_SHELL_PAD: '1', LUMA_SETUP_POSTURE: 'phone', GTK_A11Y: 'none',
        GSK_RENDERER: 'cairo', PYTHONPATH: GLib.getenv('EMERGENCY_SETUP'),
        WAYLAND_DISPLAY: GLib.getenv('WAYLAND_DISPLAY') ?? 'wayland-0',
    }))
        launcher.setenv(name, value, true);
    launcher.spawnv(['python3', '-m', 'luma_setup']);
    await until(() => global.get_window_actors().length > 0, 20000);
    await sleep(4000);
    const window = global.get_window_actors()[0]?.meta_window;
    check('the setup is up', Boolean(window), window?.get_title() ?? '');
    await shot('page1');
    // The button is in the sheet's foot, at the left.
    const box = window.get_frame_rect();
    const target = JSON.parse(GLib.getenv('EMERGENCY_SETUP_BUTTON') ?? '[60, 836]');
    touch.notify_touch_down(now(), 0, box.x + target[0], box.y + target[1]);
    await sleep(60);
    touch.notify_touch_up(now(), 0);
    check('its button opens the keypad', await until(pad));
    await sleep(400);
    await shot('keypad');
    await type('112');
    await tap(padButton(_('Call')));
    check('it calls', await until(() => count('start 112') === 1) && await until(() => text('luma-emergency-hint').startsWith('0:')));
    await tap(padButton(_('End call')));
    check('and returns to the setup', await until(() => !pad()) && window.appears_focused);
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
        const work = {lock: lockCase, greeter: greeterCase, setup: setupCase}[kind] ?? plainCase;
        work().catch(e => {
            check('no error', false, `${e}\n${e.stack}`);
            return shot('error');
        }).then(() => global.context.terminate());
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
