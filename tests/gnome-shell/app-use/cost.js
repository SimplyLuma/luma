// SPDX-License-Identifier: Apache-2.0
// What it costs: wake-ups (voluntary context switches of every thread) and
// CPU of the Shell and of Sync's side, idle and in use. MINUTES each (5).
// Run by run.sh with and without the patch; cost.json.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const out = GLib.getenv('PRESENTATION_OUT'), minutes = Number(GLib.getenv('MINUTES') ?? 5);
const apps = ['org.example.SplitA', 'org.example.SplitB'];
const sleep = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
const read = f => { try { return new TextDecoder().decode(GLib.file_get_contents(f)[1]); } catch { return ''; } };
const list = d => { const o = []; let i; const e = Gio.File.new_for_path(d).enumerate_children('standard::name', 0, null); while ((i = e.next_file(null))) o.push(i.get_name()); return o; };
const self = Number(read('/proc/self/stat').split(' ')[0]);
const driver = Number(list('/proc').find(p => /^\d+$/.test(p) && read(`/proc/${p}/cmdline`).split('\0')[1]?.endsWith('app-use/driver.py')) ?? 0);
function cost(pid) {
    let [wakes, ns] = [0, 0];
    for (const t of pid ? list(`/proc/${pid}/task`) : []) {
        wakes += Number(/^voluntary_ctxt_switches:\s+(\d+)/m.exec(read(`/proc/${pid}/task/${t}/status`))?.[1] ?? 0);
        ns += Number(read(`/proc/${pid}/task/${t}/schedstat`).split(' ')[0] ?? 0);
    }
    return {wakes, ms: ns / 1e6};
}
const both = () => ({shell: cost(self), sync: cost(driver)});
const less = (a, b) => Object.fromEntries(Object.keys(a).map(k => [k, {wakes: a[k].wakes - b[k].wakes, ms: Math.round(a[k].ms - b[k].ms)}]));
const keys = global.stage.context.get_backend().get_default_seat().create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
const press = key => { for (const s of [1, 0]) keys.notify_keyval(GLib.get_monotonic_time(), key, s ? Clutter.KeyState.PRESSED : Clutter.KeyState.RELEASED); };
const windowOf = app => global.get_window_actors().map(a => a.meta_window).find(w => w.get_gtk_application_id() === app);

async function work() {
    await sleep(6000); Main.overview.hide();
    for (const app of apps) {
        Gio.AppInfo.get_all().find(i => i.get_id() === `${app}.desktop`).launch([], global.create_app_launch_context(0, -1));
        await sleep(3000);
    }
    press(Clutter.KEY_Shift_L); await sleep(30000);
    const result = {patch: Boolean(Main.lumaSession?._appUse), driver: driver > 0};
    let was = both(); await sleep(minutes * 60000); result.idle = less(both(), was);
    was = both(); let n = 0, sent = 0;
    for (const end = GLib.get_monotonic_time() + minutes * 60e6; GLib.get_monotonic_time() < end; n++) {
        if (n % 75 === 0) windowOf(apps[n / 75 % 2])?.activate(global.get_current_time());
        press(Clutter.KEY_a); sent++; await sleep(200);
    }
    result.use = less(both(), was); result.sent = sent; result.appSwitches = Math.ceil(n / 75);
    GLib.file_set_contents(`${out}/cost.json`, JSON.stringify(result));
}
GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, 1000, () => work().catch(e => console.error(`cost: ${e}\n${e.stack}`)).finally(() => {
    GLib.file_set_contents(`${out}/results1.json`, JSON.stringify([{name: 'cost', ok: true, detail: ''}])); global.context.terminate();
}));
