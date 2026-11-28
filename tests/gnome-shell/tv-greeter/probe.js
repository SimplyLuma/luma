// SPDX-License-Identifier: GPL-2.0-or-later
// The TV login screen in a headless greeter (gnome-shell --mode=gdm): is TV
// posture on (the TV keyboard, org.projectluma.Shell.Remote), and does the
// sign-in field's TV keyboard say Sign In? Writes $ORACLE_OUT/greeter.json.
// A container has no logind, so the Shell builds no login dialog; the probe
// builds one AuthPrompt of its own. The greeter's startup never completes
// without GDM, so run() is never called: the probe runs from init()'s timer.
import Gdm from 'gi://Gdm';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {AuthPrompt, AuthPromptMode} from 'resource:///org/gnome/shell/gdm/authPrompt.js';
import {getInputSourceManager} from 'resource:///org/gnome/shell/ui/status/keyboard.js';

const OUT = GLib.getenv('ORACLE_OUT') ?? '/oracle/out';
const wait = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));

async function probe() {
    const r = {greeter: Main.sessionMode.isGreeter, tvPosture: Main.keyboard?.tvPosture ?? null,
        source: getInputSourceManager().currentSource?.id ?? null};
    const [owner] = Gio.DBus.session.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus',
        'org.freedesktop.DBus', 'NameHasOwner', new GLib.Variant('(s)', ['org.projectluma.Shell.Remote']),
        null, 0, -1, null).deep_unpack();
    r.remote = owner;
    const prompt = Main.screenShield?._dialog?._authPrompt ??
        new AuthPrompt(new Gdm.Client(), AuthPromptMode.UNLOCK_OR_LOG_IN);
    if (!prompt.get_parent()) Main.uiGroup.add_child(prompt);
    prompt.show();
    prompt._entry.clutter_text.grab_key_focus();
    await wait(300);
    r.focus = global.stage.key_focus?.constructor?.name ?? null;
    r.action = Main.keyboard?.tvActionLabel?.() ?? null;
    r.keyboardVisible = Main.keyboard?.visible ?? null;
    GLib.file_set_contents(`${OUT}/greeter.json`, JSON.stringify(r));
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 8000, () => {
        probe().catch(e => console.log(`tv-greeter probe: ${e}`));
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await wait(60000);
}
