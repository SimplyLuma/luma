// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for the Continue banner (run.sh). Every
// state of the design (design-center mockups/continue, offer.html ?state=)
// is shown in the real banner, captured, and measured: the banner and its
// parts, the two choices' widths, the strip's icons and gaps.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {ContinueBanner} from 'resource:///org/gnome/shell/ui/lumaContinue.js';

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_area');

const out = GLib.getenv('LUMA_BANNER_OUT');
const mode = GLib.getenv('LUMA_BANNER_MODE') || 'dark';
const records = [];
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));

const APPS = ['org.projectluma.ContinueDocs.desktop', 'org.projectluma.ContinueCounter.desktop',
    'org.gnome.Settings.desktop', 'org.gnome.Nautilus.desktop', 'org.gnome.TextEditor.desktop',
    'org.gnome.Calculator.desktop', 'kiln.desktop', 'recipe.desktop'].map(id => ({id, windows: 1}));
const RESULT = {
    windows: 11, placed: 8, missing: ['studio-mixer.desktop'], unplaced: ['kiln.desktop'],
    installing: ['recipe.desktop'], progress: {'recipe.desktop': 62}, failed: [],
    withoutDocuments: [{id: 'org.gnome.TextEditor.desktop', document: 'Packing list'}],
    moved: [{id: 'org.projectluma.ContinueDocs.desktop', windows: 2}],
};

function measure(actor, depth = 0, list = []) {
    if (!actor?.visible)
        return list;
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    list.push({depth, style: actor.style_class ?? '', type: actor.constructor.name,
        text: actor.text ?? actor.label ?? '', x: Math.round(x), y: Math.round(y),
        width: Math.round(w), height: Math.round(h)});
    for (const child of actor.get_children())
        measure(child, depth + 1, list);
    return list;
}

async function capture(name) {
    await sleep(900);
    // The card the notification is shown in: a desktop card in the message
    // tray's banner bin, or the lip card on a handheld.
    const find = actor => {
        if (actor.notification && actor.notification === globalThis._lumaBanner?._notification && actor.visible)
            return actor;
        for (const child of actor.get_children()) {
            const found = find(child);
            if (found)
                return found;
        }
        return null;
    };
    const bin = Main.messageTray._bannerBin;
    const message = find(global.stage);
    const banner = message?.get_parent() ?? null;
    const [x, y] = banner ? banner.get_transformed_position() : [0, 0];
    const [w, h] = banner ? banner.get_transformed_size() : [0, 0];
    const parts = banner ? measure(banner) : [];
    const tray = Main.messageTray;
    const debug = {cards: tray._cards?.length, queue: tray._notificationQueue?.length, blocked: tray._bannerBlocked,
        state: banner ? null : String(globalThis._lumaBanner?._notification?.lifecycleState),
        presentation: Main.presentation?.mode ?? Main.sessionMode.currentMode, bin: bin.get_n_children(),
        message: Boolean(message)};
    records.push({name, mode, banner: {x, y, width: w, height: h}, parts, debug});
    if (banner && w > 0) {
        const pad = 30;
        const file = Gio.File.new_for_path(`${out}/${name}-${mode}.png`);
        const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
        await new Shell.Screenshot().screenshot_area(Math.max(0, x - pad), Math.max(0, y - pad),
            w + 2 * pad, h + 2 * pad, stream);
        stream.close(null);
    }
}

async function main() {
    await sleep(2000);
    const banner = new ContinueBanner();
    globalThis._lumaBanner = banner;
    const offer = busy => banner.offer({device: 'ThinkPad', windows: 11, apps: APPS, busy}, () => {}, () => {});
    try {
        offer(false);
        await capture('offer');
        offer(true);
        await capture('busy');
        banner.restoring({device: 'ThinkPad', total: 11, onStop: () => {}});
        for (const id of APPS.slice(0, 3).map(a => a.id))
            banner.placed(id);
        banner.placed(APPS[0].id);
        banner.placed(APPS[1].id);
        await capture('restoring');
        banner.result({result: RESULT, device: 'ThinkPad', at: Date.now() / 1000 - 240});
        await capture('partial');
        banner._notification.lumaContent.actions.find(a => a.label === 'Show')?.callback();
        await capture('list');
        banner.close();
        banner.result({result: {windows: 11, placed: 10, unplaced: ['kiln.desktop'], missing: [], failed: []},
            local: true, device: '', at: Date.now() / 1000});
        await capture('local');
        banner.close();
        banner.continued({device: 'Surface', at: Date.now() / 1000 - 7200});
        await capture('continued');
        banner.close();
        banner.offer({device: 'Surface', windows: 7, apps: APPS.slice(0, 5),
            continuedAt: Date.now() / 1000 - 600}, () => {}, () => {});
        await capture('reverse');
        banner.offer({device: 'Fairphone', windows: 1, apps: [{id: 'org.gnome.Calculator.desktop', windows: 1}],
            handheldApp: 'org.gnome.Calculator.desktop'}, () => {}, () => {});
        await capture('handheld');
        banner.close();
    } catch (e) {
        records.push({error: String(e.stack)});
    }
    GLib.file_set_contents(`${out}/banner-${mode}.json`, JSON.stringify(records, null, 1));
    global.context.terminate();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
        main();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
