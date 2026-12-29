// SPDX-License-Identifier: GPL-2.0-or-later
// The Dash is in the first frame of the desktop, at the place and length it
// keeps (patches/gnome-shell 0492). Started by run.sh; writes $DASH_OUT/NAME.
import GLib from 'gi://GLib';
import * as AppFavorites from 'resource:///org/gnome/shell/ui/appFavorites.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const wait = ms => new Promise(r => GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, ms, r));
let first = null, frames = 0;

function look() {
    const shelf = Main.shelf;
    const box = actor => {
        const [x, y] = actor.get_transformed_position(), [w, h] = actor.get_transformed_size();
        return [x, y, w, h].map(Math.round).join(',');
    };
    return {
        shown: shelf.mapped && shelf.get_paint_opacity() === 255,
        items: Main.overview.dash._box.get_n_children(),
        groups: shelf._groups.filter(g => g.width > 0).map(box).join(' '),
        icons: Main.overview.dash._box.get_children().filter(i => i.child).map(i => box(i.child)).join(' '),
    };
}

export function init() {
    Main.layoutManager.connect('startup-complete', () => {
        const id = global.stage.connect('after-paint', () => {
            frames++;
            const now = look();
            if (!now.shown && frames < 1000)
                return;
            first = {...now, frame: frames};
            global.stage.disconnect(id);
        });
    });
}

export async function run() {
    const words = [];
    try {
        await wait(5000);
        const last = look();
        const expected = AppFavorites.getAppFavorites().getFavorites().length;
        const ok = (yes, text) => words.push(`${yes ? 'ok' : 'FAILED'} ${text}`);
        ok(first?.frame === 1, `the Dash is in frame ${first?.frame}`);
        ok(first?.items >= expected, `with ${first?.items} items of ${expected}`);
        ok(first?.groups === last.groups, `at ${first?.groups}, later ${last.groups}`);
        ok(first?.icons === last.icons, 'every icon where it stays');
    } catch (error) {
        words.push(`FAILED ${error} ${error.stack}`);
    }
    const name = GLib.getenv('DASH_CASE');
    GLib.file_set_contents(`${GLib.getenv('DASH_OUT')}/${name}`, words.map(w => `${name}: ${w}\n`).join(''));
}
