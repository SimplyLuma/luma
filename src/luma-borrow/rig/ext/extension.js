// SPDX-License-Identifier: Apache-2.0
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
export default class {
    enable() {
        const file = `${GLib.get_user_runtime_dir()}/rig.json`;
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => { try {
            const rows = global.get_window_actors().map(a => a.meta_window).map(w => {
                const r = w.get_frame_rect();
                return {id: `${w.get_id()}`, type: w.get_window_type(), title: w.get_title(), app: w.get_wm_class(), tag: w.get_tag?.() ?? '', pid: w.get_pid(),
                    x: r.x, y: r.y, w: r.width, h: r.height, hidden: w.is_hidden(), focus: w.has_focus(), parent: `${w.get_transient_for()?.get_id() ?? ''}`, max: w.is_maximized?.() ?? false};
            });
            GLib.file_set_contents(file, JSON.stringify({unsafe: global.context.unsafe_mode, locked: global.sessionMode?.isLocked ?? null, running: Shell.AppSystem.get_default().get_running().map(a => `${a.get_id()} ${a.get_n_windows()}`), windows: rows}));
            // Only the Shell may give a password: this is the box's place, until the Shell with the box is here.
            const ask = `${GLib.get_user_runtime_dir()}/rig.password`;
            if (GLib.file_test(ask, GLib.FileTest.EXISTS)) {
                const [request, ...words] = new TextDecoder().decode(GLib.file_get_contents(ask)[1]).trim().split(' ');
                GLib.unlink(ask);
                Gio.DBus.session.call('org.projectluma.Borrow1', '/org/projectluma/Borrow1', 'org.projectluma.Borrow1', 'Authenticate', new GLib.Variant('(us)', [Number(request), words.join(' ')]), null, 0, -1, null, null);
            }
            } catch (e) { logError(e, 'rig'); }
            return GLib.SOURCE_CONTINUE;
        });
    }
    disable() { GLib.source_remove(this._timer); }
}
