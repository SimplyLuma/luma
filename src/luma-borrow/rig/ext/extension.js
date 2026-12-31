// SPDX-License-Identifier: Apache-2.0
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
export default class {
    enable() {
        const file = `${GLib.get_user_runtime_dir()}/rig.json`;
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => { try {
            const rows = global.get_window_actors().map(a => a.meta_window).map(w => {
                const r = w.get_frame_rect();
                return {id: `${w.get_id()}`, type: w.get_window_type(), title: w.get_title(), app: w.get_wm_class(), tag: w.get_tag?.() ?? '', pid: w.get_pid(),
                    x: r.x, y: r.y, w: r.width, h: r.height, hidden: w.is_hidden(), focus: w.has_focus(), parent: `${w.get_transient_for()?.get_id() ?? ''}`, max: w.is_maximized?.() ?? false};
            });
            GLib.file_set_contents(file, JSON.stringify({unsafe: global.context.unsafe_mode, locked: global.sessionMode?.isLocked ?? null, running: Shell.AppSystem.get_default().get_running().map(a => `${a.get_id()} ${a.get_n_windows()}`), windows: rows, menu: this._menu(), borrow: this._borrow()}));
            // Where the rig wants a window before a step begins: part of an app's id, x y width height.
            const put = `${GLib.get_user_runtime_dir()}/rig.place`;
            if (GLib.file_test(put, GLib.FileTest.EXISTS)) {
                const [part, ...n] = new TextDecoder().decode(GLib.file_get_contents(put)[1]).trim().split(' ');
                GLib.unlink(put);
                const w = global.get_window_actors().map(a => a.meta_window).find(w => (w.get_wm_class() ?? '').includes(part) && !w.is_hidden());
                w?.unmaximize(); w?.move_resize_frame(true, ...n.map(Number)); w?.activate(global.get_current_time());
                // A window may choose another size; its place holds anyway.
                GLib.timeout_add(GLib.PRIORITY_DEFAULT, 600, () => { if (w?.get_compositor_private()) w.move_frame(true, Number(n[0]), Number(n[1])); return GLib.SOURCE_REMOVE; });
            }
            const slow = `${GLib.get_user_runtime_dir()}/rig.slow`;
            if (GLib.file_test(slow, GLib.FileTest.EXISTS)) {
                St.Settings.get().slow_down_factor = Number(new TextDecoder().decode(GLib.file_get_contents(slow)[1]));
                GLib.unlink(slow);
            }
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
    // What can be read in the Shell's open menus and cards, and where.
    _menu() {
        const out = [], box = a => { const [x, y] = a.get_transformed_position(), [w, h] = a.get_transformed_size(); return [x + w / 2, y + h / 2].map(Math.round); };
        const walk = a => {
            if (!a.mapped || a.get_paint_opacity() < 40) return;
            const t = a.text ?? a.label ?? '';
            if (typeof t === 'string' && t) out.push({t, at: box(a)});
            a.get_children().forEach(walk);
        };
        for (const a of Main.uiGroup.get_children()) if (/menu|popover|dialog|borrow/i.test(`${a.style_class} ${a.name} ${a.constructor.name}`)) walk(a);
        for (const a of global.window_group.get_children()) if (!a.meta_window && a.reactive) walk(a);
        return out;
    }
    // What the Shell thinks of it, when it is one that knows of borrowed windows.
    _borrow() {
        const b = Main.lumaBorrow?._borrow ?? Main.lumaBorrow;
        if (!b?._edges)
            return null;
        const box = a => { const [x, y] = a.get_transformed_position(), [w, h] = a.get_transformed_size(); return [x, y, w, h].map(Math.round).join(' '); };
        return {lift: !!b._lift, sessions: [...b.sessions.values()].map(s => [s.session, s.direction, s.state, s.pid, s.request].join(' ')),
            edges: [...b._edges].map(([w, e]) => ({id: `${w.get_id()}`, visible: e.visible, mapped: e.mapped, opacity: e.get_paint_opacity(), at: box(e), ring: box(e._ring), ringShown: e._ring.mapped,
                pieces: e._ring.get_children().map(c => `${c.visible ? 1 : 0}${c.content ? 'c' : '-'} ${box(c)}`), tab: e._tab ? `${e._tab.mapped} ${box(e._tab)}` : '', words: e._tab?._label.mapped ? e._tab._label.text : '',
                place: [...(e.get_parent()?.get_children() ?? [])].map(c => c === e ? 'EDGE' : c.constructor.name).join(',')}))};
    }
    disable() { GLib.source_remove(this._timer); }
}
