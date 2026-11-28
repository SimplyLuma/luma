// SPDX-License-Identifier: GPL-2.0-or-later
// TV bar status cells in a headless Shell (4K, TV by device class).
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {OverlayCell} from 'resource:///org/gnome/shell/ui/lumaLayerShellIndicator.js';

const OUT = GLib.getenv('ORACLE_OUT') ?? '/oracle/out';
const wait = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
async function shot(name) {
    const shooter = new Shell.Screenshot();
    const [content] = await new Promise((resolve, reject) => shooter.screenshot_stage_to_content((o, res) => {
        try { resolve(o.screenshot_stage_to_content_finish(res)); } catch (e) { reject(e); }
    }));
    const texture = content.get_texture();
    const file = Gio.File.new_for_path(`${OUT}/${name}.png`);
    const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
    await new Promise((resolve, reject) => Shell.Screenshot.composite_to_stream(texture, 2540, 0, 1300, 260, 1, null, 0, 0, 1, stream, (o, res) => {
        try { Shell.Screenshot.composite_to_stream_finish(res); resolve(); } catch (e) { reject(e); }
    }));
    stream.close(null);
}
async function probe() {
    const r = {};
    try {
        const tv = Main.presentation?._tv;
        r.active = tv?.active ?? null;
        if (!tv?.active) { GLib.file_set_contents(`${OUT}/status.json`, JSON.stringify(r)); return; }
        let clicked = 0;
        const sync = new St.Button({style_class: 'luma-status-slot luma-sync-cell luma-sync-cell-tv', can_focus: true,
            child: new St.Icon({icon_name: 'luma-cloud-alert-symbolic', fallback_icon_name: 'dialog-warning-symbolic', icon_size: 16,
                style_class: 'system-status-icon luma-sync-glyph luma-sync-warn'})});
        sync.connect('clicked', () => clicked++);
        r.syncAdded = tv.addStatus(sync);
        const ov = new OverlayCell();
        ov.set(['org.gnome.Settings']);
        ov.visible = true;
        r.ovAdded = tv.addStatus(ov);
        await wait(500);
        const [, weatherW] = tv._weatherIcon.get_preferred_width(-1);
        const [, syncW] = sync.get_child().get_preferred_width(-1);
        r.weatherGlyph = weatherW; r.syncGlyph = syncW; r.ovGlyph = ov._glyph;
        r.syncCell = [sync.width, sync.height]; r.ovCell = [ov.width, ov.height];
        r.statusX = tv._status.x; r.nowX = tv._now.x;
        tv._focus = {kind: 'tab', index: 2}; tv._move('right'); r.right1 = {...tv._focus};
        tv._move('right'); r.right2 = {...tv._focus};
        tv._move('right'); r.right3 = {...tv._focus};
        tv._move('left'); r.left1 = {...tv._focus};
        tv._move('left'); tv._draw(); r.left2 = {...tv._focus};
        await wait(300);
        await shot('bar-focus-sync');
        tv._ok(); r.clicked = clicked;
        tv._focus = {kind: 'tab', index: 0}; tv._draw();
        await wait(300);
        await shot('bar-rest');
    } catch (e) { r.error = `${e}\n${e.stack}`; }
    GLib.file_set_contents(`${OUT}/status.json`, JSON.stringify(r));
}
export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 12000, () => { probe(); return GLib.SOURCE_REMOVE; });
}
export async function run() { await wait(60000); }
