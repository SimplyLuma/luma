// SPDX-License-Identifier: GPL-2.0-or-later
// Puts the Shell into the state named by STATE, then ends it as the session
// does (SIGTERM). run.sh judges the log and the exit status.
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {getNotificationTray} from 'resource:///org/gnome/shell/ui/lumaNotificationBeacon.js';

const wait = ms => new Promise(r => GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, ms, r));
async function until(what, test) {
    for (let i = 0; i < 100; i++) {
        if (test())
            return;
        await wait(100);
    }
    throw new Error(`no ${what}`);
}

// The shelf gives way to the phone's status bar, home and dock.
async function posture(mode) {
    const p = Main.presentation;
    const state = JSON.parse(JSON.stringify(p._state ?? {}));
    if (mode !== 'tv')
        state.presentation = {effective: mode, selected: mode};
    state.posture = {effective: mode === 'tv' ? 'tv' : 'handheld', selected: 'automatic'};
    state.favorites ??= [];
    state.home_layouts ??= {};
    p._snapshot(state);
    await until(`${mode} mode`, () => mode === 'tv' ? p._tv?.active : p.mode !== 'desktop');
}

const states = {
    plain: async () => {},
    notification: async () => {
        Main.notify('Shutdown test', 'Still unread');
        await until('notification', () => Main.messageTray.getSources().some(s => s.count > 0));
    },
    options: async () => {
        const {menu} = Main.panel.statusArea.quickSettings;
        menu.open();
        await until('Quick Options', () => menu.isOpen && Main.modalCount > 0);
    },
    notifications: async () => {
        await states.notification();
        getNotificationTray().open();
        await until('open notifications', () => getNotificationTray().isOpen);
    },
    arrange: async () => {
        if (!Main.shelf._arrange.begin())
            throw new Error('the shelf cannot be arranged');
        await until('arrange mode', () => Main.modalCount > 0);
    },
    search: async () => {
        Main.lumaSearch.open();
        await until('search', () => Main.modalCount > 0);
        // Until its text has been drawn.
        await wait(1500);
    },
    overview: async () => {
        Main.overview.show();
        await wait(1500);
    },
    modal: async () => {
        Main.openRunDialog();
        await until('dialog', () => Main.modalCount > 0);
    },
    locked: async () => {
        Main.screenShield.lock(false);
        await until('lock screen', () => Main.sessionMode.isLocked);
    },
    tv: async () => posture('tv'),
    phone: async () => posture('mobile'),
    'phone-locked': async () => {
        await posture('mobile');
        await states.locked();
    },
    'locked-notification': async () => {
        await states.notification();
        await states.locked();
    },
};

/** What --automation-script calls; it ends with the Shell. */
export async function run() {
    await until('shelf', () => Main.shelf?.get_stage());
    await wait(3000);
    const state = GLib.getenv('STATE') ?? 'plain';
    try {
        await states[state]();
        await wait(1000);
        console.log(`SHUTDOWN-TEST state=${state} modals=${Main.modalCount}`);
    } catch (e) {
        console.log(`SHUTDOWN-TEST failed: ${e}`);
    }
    const [, stat] = GLib.file_get_contents('/proc/self/stat');
    GLib.spawn_command_line_async(`kill -TERM ${parseInt(new TextDecoder().decode(stat))}`);
    await new Promise(() => {});
}
