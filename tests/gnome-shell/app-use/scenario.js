// SPDX-License-Identifier: Apache-2.0
// A person at a real Shell: input through virtual devices, two apps with real
// windows, and after every step what Sync has recorded (driver.py). Modes by
// USE_MODE, run by run.sh. Every expectation is about `sure` (used) or
// `maybe` (was in front, nobody can say) of one app.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const env = name => GLib.getenv(name) ?? '';
const [out, mode, run, source, here] = ['PRESENTATION_OUT', 'USE_MODE', 'USE_RUN', 'SOURCE', 'USE_HERE'].map(env);
const only = env('ONLY');
const A = 'org.example.SplitA', B = 'org.example.SplitB';
const results = [];
const up = () => Math.floor(GLib.get_monotonic_time() / 1000);
const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
async function until(test, ms = 8000) {
    for (let t = 0; t < ms && !test(); t += 50)
        await sleep(50);
    return Boolean(test());
}
function call(name, path, iface, method, args = null) {
    return new Promise((resolve, reject) => Gio.DBus.session.call(name, path, iface, method, args, null, 0, 5000, null,
        (bus, result) => { try { resolve(bus.call_finish(result).deepUnpack()); } catch (e) { reject(e); } }));
}
const driver = (method, args) => call('org.test.AppUse', '/org/test/AppUse', 'org.test.AppUse', method, args);
const recorded = async () => JSON.parse((await driver('Dump'))[0]);

const seat = global.stage.context.get_backend().get_default_seat();
const keys = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
const mouse = mode === 'desktop' ? seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE) : null;
const finger = mode === 'mobile' ? seat.create_virtual_device(Clutter.InputDeviceType.TOUCHSCREEN_DEVICE) : null;
const now = () => GLib.get_monotonic_time();
async function press(...chord) {
    if (env('IDLE')) console.log(`[app-use] keys ${up()} ${chord} overview ${Main.overview.visible} modal ${Main.modalCount} key ${global.stage.key_focus}`);
    for (const key of chord) { keys.notify_keyval(now(), key, Clutter.KeyState.PRESSED); await sleep(40); }
    for (const key of chord.reverse()) { keys.notify_keyval(now(), key, Clutter.KeyState.RELEASED); await sleep(40); }
}
async function tap(x, y) {
    finger.notify_touch_down(now(), 0, x, y); await sleep(50);
    finger.notify_touch_up(now(), 0); await sleep(30);
    const idle = global.backend.get_core_idle_monitor().get_idletime();
    if (env('IDLE') && idle > 150) console.log(`[app-use] tap ${x},${y} not seen: idle ${idle} on ${global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE, x, y)}`);
}
const middle = () => { const m = Main.layoutManager.primaryMonitor; return [m.x + m.width / 2, m.y + m.height * 0.6]; };
let last = 0, jig = 0;
// One input of the kind the mode has. Harmless for whatever is in front.
async function input() {
    const [x, y] = middle();
    if (mouse) { mouse.notify_absolute_motion(now(), x + (jig ^= 8), y); last = up(); await sleep(20); await press(Clutter.KEY_Shift_L); }
    else if (finger) await tap(x, y);
    else await press(Clutter.KEY_Shift_L);
    last = up();
}
async function use(ms) {
    const end = up() + ms;
    do { await input(); await sleep(300); } while (up() < end);
    if (env('IDLE')) console.log(`[app-use] idle ${global.backend.get_core_idle_monitor().get_idletime()} focus ${focused()} key ${global.stage.key_focus}`);
    return last;
}

const windows = app => global.get_window_actors().map(a => a.meta_window).filter(w => w.get_gtk_application_id() === app);
const focused = () => global.display.focus_window?.get_gtk_application_id() ?? null;
function launch(app) {      // as the Shell launches: with its activation token
    const info = Gio.DesktopAppInfo?.new(`${app}.desktop`) ?? Gio.AppInfo.get_all().find(i => i.get_id() === `${app}.desktop`);
    info.launch([], global.create_app_launch_context(0, -1));
}
async function open(app) {
    const had = windows(app).length;
    launch(app);
    await until(() => windows(app).length > had && focused() === app);
    await sleep(700);
}
// The person's own way to the other app.
async function go(app) {
    if (focused() === app) return;
    if (mode === 'desktop') {
        keys.notify_keyval(now(), Clutter.KEY_Alt_L, Clutter.KeyState.PRESSED); await sleep(60);
        await press(Clutter.KEY_Tab); await sleep(400);
        keys.notify_keyval(now(), Clutter.KEY_Alt_L, Clutter.KeyState.RELEASED);
        await until(() => focused() === app && !Main.modalCount, 700);
        if (Main.modalCount) { await press(Clutter.KEY_Escape); await sleep(200); }
    } else {
        await input();
        if (mode === 'mobile') await home();    // a phone shows one app: the way to the next is Home
    }
    if (focused() !== app) Main.activateWindow(windows(app)[0]);
    await until(() => focused() === app);
    await sleep(600);
}
async function home() {
    if (mode === 'tv') { await press(Clutter.KEY_HomePage); await sleep(700); if (focused()) Main.presentation._tv.showHome(); }
    else Main.presentation.showHome();
    await until(() => !focused(), 3000); await sleep(400);
}

// expect: {app: ['used', from, to] | 'same' | 'never' | 'maybe'}
async function step(name, act, expect) {
    if (only && !name.includes(only) && !name.startsWith('('))
        return;
    const label = `${mode}: ${name}`;
    let before = {uses: {}};
    try { before = await recorded(); } catch {}
    try {
        const wanted = await act() ?? expect;
        await sleep(500);
        const after = await recorded(), seen = {};
        let ok = true;
        for (const [app, want] of Object.entries(wanted)) {
            const [a, b] = [after.uses[app], before.uses[app]];
            seen[app] = {sure: a?.sure?.up ?? null, maybe: a?.maybe?.up ?? null, count: a?.count ?? 0, want, before: b?.sure?.up ?? null, beforeCount: b?.count ?? 0};
            if (want === 'same') ok &&= JSON.stringify(a) === JSON.stringify(b);
            else if (want === 'never') ok &&= !a;
            else if (want === 'maybe') ok &&= Boolean(a?.maybe) && a.count > (b?.count ?? 0);
            else ok &&= a?.sure && a.sure.up >= want[1] - 60 && a.sure.up <= want[2] + 60;
        }
        ok &&= mode !== 'mobile' || Main.presentation.mode === 'mobile';
        results.push({name: label, ok: Boolean(ok), detail: {seen, focus: focused(), mode: Main.presentation.mode, asked: after.asked - (before.asked ?? 0)}});
    } catch (e) {
        results.push({name: label, ok: false, detail: String(e.stack ?? e)});
    }
    console.log(`[app-use] ${JSON.stringify(results.at(-1))}`);
}
const at = (t, slack = 0) => ['used', t - slack, t + slack];

async function work() {
    await until(() => !Main.layoutManager._startingUp, 20000);
    await until(() => mode === 'tv' ? Main.presentation?._state?.posture?.effective === 'tv' : Main.presentation?.mode === mode, 10000);
    if (mode === 'desktop') { Main.overview.hide(); await sleep(800); }
    if (mode === 'mobile') {    // chosen by hand: our virtual keyboard must not make it a desktop
        const settings = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
        settings.set_string('presentation-mode', 'automatic'); await sleep(300);
        settings.set_string('presentation-mode', 'mobile'); await sleep(1500);
        await until(() => Main.presentation.mode === 'mobile', 5000);
    }
    results.push({name: `${mode}: the Shell is in this mode with a lock screen`, ok: Boolean(Main.screenShield) && Main.lumaSession?._appUse !== undefined,
        detail: `${Main.presentation?.mode} ${Main.presentation?._state?.posture?.effective} shield ${Boolean(Main.screenShield)}`});

    if (env('IDLE')) {
        const model = Main.lumaSession._appUse._use, front = model.front;
        model.front = function (app, chosen) {
            if ((app?.app ?? null) !== (this._front?.app ?? null))
                console.log(`[app-use] front ${up()} ${app?.app ?? null} chosen ${chosen} focus ${focused()} key ${global.stage.key_focus}`);
            return front.call(this, app, chosen);
        };
    }
    if (run === '2') {
        await step('after the Shell started again, earlier uses stay', async () => { await sleep(500); return {[A]: 'same', [B]: 'same'}; });
        await open(A);
        await step('and new ones count', async () => { const t = await use(2500);
            // The Shell may still be reopening the other app's windows (session restore): don't depend on them.
            await (mode === 'desktop' ? open(B) : home()); return {[A]: ['used', t - 400, up()]}; });
        return;
    }

    if (only) { await open(A); await open(B); }
    await step('opened but not touched isn\'t used', async () => { await open(A); await sleep(1500); await open(B); return {[A]: 'never'}; });
    await step('used, then another app', async () => { await use(2500); const t = up(); await go(A); return {[B]: ['used', t - 500, up()], [A]: 'never'}; });
    await step('looked at for a second on the way isn\'t used', async () => { await go(B); return {[A]: 'never'}; });
    await step('two windows of one app are one app', async () => {
        await go(A); await use(2000); await open(A); await use(800);
        const t = last; await go(B);
        return {[A]: ['used', t - 100, up()], [B]: 'same'};
    });

    if (mode === 'desktop') {
        await step('input in the overview isn\'t the app\'s', async () => {
            const t = await use(2500);
            await press(Clutter.KEY_Super_L); if (!await until(() => Main.overview.visible, 400)) Main.overview.show();
            await sleep(600);
            for (let i = 0; i < 12; i++) { await press(Clutter.KEY_Right); await sleep(250); }
            const left = up(); Main.overview.hide(); await sleep(600); await go(A);
            return {[B]: ['used', t - 100, left - 2500]};
        });
        await step('nor is input in quick settings', async () => {
            await go(B); const t = await use(2500);
            Main.panel.statusArea.quickSettings.menu.open(); await sleep(600);
            for (let i = 0; i < 12; i++) { await press(Clutter.KEY_Down); await sleep(250); }
            const left = up(); Main.panel.statusArea.quickSettings.menu.close(); await sleep(400); await go(A);
            return {[B]: ['used', t - 100, left - 2500]};
        });
        await go(B);
    } else {
        await step('input on Home isn\'t the app\'s', async () => {
            await go(B); const t = await use(2500);
            await home(); const left = up();
            for (let i = 0; i < 8; i++) { await press(Clutter.KEY_Down); await sleep(250); }
            await open(A);
            return {[B]: ['used', t - 100, left]};
        });
        await open(B);
    }

    const shield = Main.screenShield;
    const lock = async () => { shield.lock(false); await until(() => Main.sessionMode.isLocked); await sleep(600); };
    const unlock = async () => { shield.deactivate(false); await until(() => !Main.sessionMode.isLocked && !shield.active); await sleep(600); };
    await step('locked: the use ends there', async () => {
        await go(A); const t = await use(2500); await lock(); const locked = up();
        for (let i = 0; i < 8; i++) { await press(Clutter.KEY_Shift_L); await sleep(300); }
        return {[A]: ['used', t - 100, locked]};
    });
    await step('unlocked, the app still in front, not touched', async () => { await unlock(); await sleep(1500); await go(B); return {[A]: 'same'}; });
    await step('unlocked and used', async () => {
        await lock(); await unlock(); const t = await use(6500); await go(A);
        return {[B]: ['used', t - 400, up()]};
    });

    await step('asleep: the use ends there', async () => {
        const t = await use(2500);
        await new Promise(r => Gio.DBus.system.call('org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager',
            'Sleep', null, null, 0, 2000, null, () => r()));
        await sleep(3500); if (Main.sessionMode.isLocked) await unlock();
        await go(B);
        return {[A]: ['used', t - 100, t + 900]};
    });

    let left = 0;
    await step('no input for a minute', async () => { left = await use(2500); await sleep(62000); return {[B]: at(left, 60)}; });
    await step('back, and straight to the other app', async () => { await input(); await go(A); return {[B]: 'same'}; });
    await step('back, and used again', async () => {
        await use(2500); await go(B); await use(2500); await sleep(62000);
        const t = await use(7000); await go(A);
        return {[B]: ['used', t - 400, up()]};
    });

    await step('closed while in front', async () => {
        const t = await use(2500);
        await press(Clutter.KEY_Shift_L);
        for (const w of windows(A)) w.delete(global.get_current_time());
        await until(() => !windows(A).length); await sleep(400);
        return {[A]: ['used', t - 100, up()]};
    });
    await step('gone while in front (killed)', async () => {
        await open(A); const t = await use(2500);
        windows(A)[0].kill(); await until(() => !windows(A).length); await sleep(400);
        return {[A]: ['used', t - 100, up()]};
    });

    // A controller the Shell doesn't read: what stood in front without input was possibly used.
    const pad = Gio.File.new_for_path(`${out}/pad`);
    if (mode !== 'tv') {
        await step('a minute in front without input, no controller', async () => { await open(A); await sleep(63000); await go(B); return {[A]: 'same'}; });
        await step('the same with a controller: possibly used', async () => {
            await go(A); pad.replace_contents('1', null, false, 0, null); await sleep(64000); await go(B); pad.delete(null);
            return {[A]: 'maybe'};
        });
    } else {
        const tv = Main.presentation._tv._input;
        const fake = {id: 99, stick: null, buttons: new Set(), x: 0, y: 0, identity: {}, name: 'Test pad', confirm: 'south'};
        const button = async () => {
            const event = {get_button: () => [true, 0x136]};       // a shoulder button: no TV key
            tv._button(fake, event, true); await sleep(80); tv._button(fake, event, false); await sleep(200);
        };
        await step('only a controller', async () => {
            await open(A); const end = up() + 70000;
            while (up() < end) { await button(); await sleep(1500); }
            const t = up(); await go(B);
            return {[A]: ['used', t - 12000, up()]};
        });
        await step('the game reads the controller itself', async () => {
            await go(A); await new Promise(r => tv.ClaimGamepadsAsync([true], {get_sender: () => Gio.DBus.session.get_unique_name(),
                return_value: r, return_error_literal: r}));
            const end = up() + 20000;
            while (up() < end) { await button(); await sleep(700); }
            const t = up(); await go(B);
            return {[A]: ['used', t - 12000, up()]};
        });
    }

    await step('Sync isn\'t running, starts later', async () => {
        await go(A); await driver('Quit'); await sleep(500);
        const t = await use(2500); await go(B); await sleep(800);
        Gio.Subprocess.new(['sh', '-c', `exec python3 ${here}/driver.py >> ${out}/driver.log 2>&1`], Gio.SubprocessFlags.NONE);
        for (let i = 0; i < 40; i++) { await sleep(200); try { await driver('Dump'); break; } catch {} }
        await sleep(700);
        return {[A]: ['used', t - 100, t + 900]};
    });
    await step('in the server\'s time', async () => {
        const t = await use(2500); await go(A); await driver('Contact'); await sleep(200);
        const all = await recorded(), {at: when, near, sure} = all.last[B], really = all.now - (all.up - t);
        results.push({name: `${mode}: ... within its bounds, under 4 s`, ok: sure && Math.abs(when - really) <= near + 700 && near < 4000, detail: {when, really, near}});
        return {};
    });
}

GLib.timeout_add(GLib.PRIORITY_DEFAULT, 3000, () => {
    work().catch(e => results.push({name: `${mode}: the script`, ok: false, detail: String(e.stack ?? e)})).finally(() => {
        GLib.file_set_contents(`${out}/results${run}.json`, JSON.stringify(results));
        global.context.terminate();
    });
    return GLib.SOURCE_REMOVE;
});
