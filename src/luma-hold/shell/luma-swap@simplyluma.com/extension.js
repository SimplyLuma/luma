// The part of a desktop change that only the shell itself can do. Asked over the session bus by the controller.
//   Yield / Reclaim   two GNOME Shells can't own the same names: the one on screen lends them to the one that starts hidden, and takes them back if that fails
//   Cover / Go        the last picture of the desktop before, over everything, then a dissolve from the top left
//   Places / Place    where every window is; put them there (one line per window, tab separated)
import Clutter from 'gi://Clutter'; import Cogl from 'gi://Cogl'; import Gio from 'gi://Gio'; import GLib from 'gi://GLib';
import GObject from 'gi://GObject'; import Meta from 'gi://Meta'; import Mtk from 'gi://Mtk'; import Shell from 'gi://Shell'; import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const IFACE = `<node><interface name="org.simplyluma.Swap">
<method name="State"><arg type="s" direction="out"/></method><method name="Yield"/><method name="Reclaim"/><method name="Cover"><arg type="s" direction="in"/><arg type="s" direction="in"/></method><method name="Go"/><method name="Settled"/>
<method name="Places"><arg type="s" direction="out"/></method><method name="Place"><arg type="s" direction="in"/><arg type="i" direction="out"/></method></interface></node>`;
const DBUS = ['org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus'];
const bus = (m, sig, ...a) => Gio.DBus.session.call_sync(...DBUS, m, sig ? new GLib.Variant(sig, a) : null, null, 0, 2000, null).deepUnpack()[0];

const Dissolve = GObject.registerClass(class extends Shell.GLSLEffect {
    vfunc_build_pipeline() {
        this.add_glsl_snippet(Cogl.SnippetHook.FRAGMENT, 'uniform float t;',
            'float u = (cogl_tex_coord_in[0].x + cogl_tex_coord_in[0].y) * 0.5; cogl_color_out *= clamp((u - t * 1.35 + 0.35) / 0.35, 0.0, 1.0);', false);
    }
    set(t) { this._u ??= this.get_uniform_location('t'); this.set_uniform_float(this._u, 1, [t]); this.queue_repaint(); }
});
const wins = () => global.display.sort_windows_by_stacking(global.get_window_actors().map(a => a.meta_window).filter(w => !w.skip_taskbar && !w.get_transient_for() && [Meta.WindowType.NORMAL, Meta.WindowType.DIALOG, Meta.WindowType.MODAL_DIALOG].includes(w.window_type)));
const key = w => [w.get_wm_class() ?? '', (w.title ?? '').replace(/[\t\n]/g, ' ')];
const maxed = w => w.get_maximize_flags ? w.get_maximize_flags() : w.get_maximized();

export default class {
    enable() {
        this._desk = GLib.getenv('LUMA_DESK'); if (!this._desk || this._own) return; // stays through the lock screen
        if (Main.layoutManager._startingUp && !GLib.getenv('LUMA_FIRST')) { // the person was working: no overview that takes the keyboard
            const was = Main.sessionMode.hasOverview; Main.sessionMode.hasOverview = false; St.Settings.get().inhibit_animations(); this._still = true;
            this._up = Main.layoutManager.connect('startup-complete', () => { Main.sessionMode.hasOverview = was; Main.layoutManager.disconnect(this._up); this._away(); });
        } else if (!GLib.getenv('LUMA_FIRST')) this._away();
        // the person signs out (or the computer goes off): the session manager says so, and only then. A desktop that is changed never gets here, its manager is ended without a word
        Gio.DBus.session.signal_subscribe('org.gnome.SessionManager', 'org.gnome.SessionManager', 'SessionOver', '/org/gnome/SessionManager', null, 0, () => { if (!this._lent) try { Gio.Subprocess.new([`${GLib.getenv('LUMA_SWAP_LIB') ?? '/usr/libexec/luma-swap'}/swapd`, 'signout'], 0); } catch (e) { logError(e); } });
        this._obj = Gio.DBusExportedObject.wrapJSObject(IFACE, this); this._obj.export(Gio.DBus.session, '/org/simplyluma/Swap');
        this._own = Gio.bus_own_name_on_connection(Gio.DBus.session, `org.simplyluma.Swap.${this._desk}`, 0, null, null);
    }
    // the shell was quicker than this file and has opened its overview already
    _away() { if (!Main.overview.visible) return; const st = St.Settings.get(); st.inhibit_animations(); Main.overview.hide(); GLib.idle_add(0, () => { st.uninhibit_animations(); return false; }); }
    disable() { /* the desktop change must work whatever mode the shell is in */ }
    State() { const k = global.stage.get_key_focus(), w = global.display.focus_window; return `window ${w?.title}, actor ${k}, mode ${Main.actionMode}, modal ${Main.modalCount}, overview ${Main.overview.visible}, grab ${global.stage.get_grab_actor?.()}, starting ${Main.layoutManager._startingUp}`; }
    Yield() {
        const me = Gio.DBus.session.get_unique_name(); this._lent = bus('ListNames').filter(n => n[0] !== ':' && !n.startsWith('org.simplyluma.Swap.')).filter(n => { try { return bus('GetNameOwner', '(s)', n) === me; } catch { return false; } });
        for (const n of this._lent) bus('ReleaseName', '(s)', n);
    }
    Reclaim() { for (const n of this._lent ?? []) bus('RequestName', '(su)', n, 0); this._lent = null; }
    Cover(path, list) { // list: NAME:W:H:OFFSET of every screen in the file
        this._rows && this._put(this._rows); // a window that came late, or left its maximized state only now
        const [, d] = Gio.File.new_for_path(path).load_contents(null), ctx = global.stage.context.get_backend().get_cogl_context(), mm = global.backend.get_monitor_manager(), shots = list.split(' ').map(x => { const p = x.split(':'); return [p.slice(0, -3).join(':'), ...p.slice(-3).map(Number)]; });
        for (const c of this._covers ?? []) c.destroy(); this._covers = [];
        for (const [name, w, h, at] of shots) {
            let k = [name, name.replace('HDMI-A', 'HDMI')].map(n => mm.get_monitor_for_connector(n)).find(k => k >= 0) ?? -1; if (k < 0) { if (shots.length > 1) continue; k = 0; }
            const g = global.display.get_monitor_geometry(k); if ((g.width > g.height) !== (w > h)) continue; // a turned screen: a cut there
            const c = new St.ImageContent({preferred_width: w, preferred_height: h}); c.set_bytes(ctx, new GLib.Bytes(d.subarray(at, at + w * h * 4)), Cogl.PixelFormat.BGRX_8888, w, h, w * 4);
            const a = new Clutter.Actor({content: c, x: g.x, y: g.y, width: g.width, height: g.height}); a._fx = new Dissolve(); global.stage.add_child(a); a.add_effect(a._fx); a._fx.set(0); this._covers.push(a);
        }
        global.compositor.disable_unredirect?.();
    }
    Go() {
        this._rows && this._put(this._rows); const rows = this._rows; this._rows = null; GLib.timeout_add(0, 120, () => { rows && this._put(rows); return false; }); const m = rows && global.window_manager.connect('map', () => { this._put(rows, true, true); }); if (m) GLib.timeout_add(0, 2500, () => { global.window_manager.disconnect(m); return false; });
        for (const t of [400, 900, 1600, 2500]) GLib.timeout_add(0, t, () => { rows && this._put(rows, true, true); return false; }); // only windows that came even later
        if (this._still) { this._still = false; St.Settings.get().uninhibit_animations(); }
        GLib.timeout_add(0, 3700, () => { this._keep?.(); this._keep = null; return false; }); // the controller ends it before, as soon as the keyboard is where it belongs: see Settled
        const l = this._covers; if (!l) return; this._covers = null; if (!l.length) { global.compositor.enable_unredirect?.(); return; } let t0 = 0; // counts from the first picture that is really shown
        const id = global.stage.connect('after-paint', () => { const now = GLib.get_monotonic_time(); t0 ||= now; const t = Math.min(1, (now - t0) / 550000); for (const a of l) a._fx.set(t * t * (3 - 2 * t));
            if (t >= 1) { global.stage.disconnect(id); GLib.idle_add(0, () => { for (const a of l) a.destroy(); global.compositor.enable_unredirect?.(); return false; }); } });
        for (const a of l) a.queue_redraw();
    }
    Places() {
        const f = global.display.focus_window;
        return wins().map((w, z) => { const r = w.get_frame_rect(); return [...key(w), r.x, r.y, r.width, r.height, maxed(w), +w.minimized, +w.fullscreen, w.is_on_all_workspaces() ? -1 : w.get_workspace().index(), z, +(w === f)].join('\t'); }).join('\n');
    }
    _put(s, again = this._put_done, late = false) {
        this._put_done = true; this._placed ??= new WeakSet();
        const left = wins(), wm = global.workspace_manager; let n = 0, focus = null;
        const rows = s.split('\n').filter(l => l).map(l => l.split('\t')); const pairs = [];
        for (const same of [(w, r) => key(w)[0] === r[0] && key(w)[1] === r[1], (w, r) => key(w)[0] === r[0]])
            for (const r of rows) { if (r.done) continue; const i = left.findIndex(w => same(w, r)); if (i >= 0) { r.done = true; pairs.push([left.splice(i, 1)[0], r]); } }
        pairs.sort((a, b) => a[1][10] - b[1][10]);
        for (const [w, r] of pairs) {
            if (late && this._placed.has(w)) continue; if (w.get_compositor_private()?.mapped) this._placed.add(w);
            if (r[2] === '') { if (!again) w.raise(); if (r[11] === '1') focus = w; continue; } // no place is known, it only gets the keyboard
            const [x, y, W, H, max, min, fs, ws] = r.slice(2, 10).map(Number); n++; const now = w.get_frame_rect(), at = global.display.get_monitor_index_for_rect(new Mtk.Rectangle({x, y, width: W || now.width, height: H || now.height})), m = at < 0 ? w.get_monitor() : at; if (m !== w.get_monitor()) w.move_to_monitor(m); // the screen it was on
            if (ws >= 0 && !again) { while (wm.n_workspaces <= ws && wm.n_workspaces < 12) wm.append_new_workspace(false, global.get_current_time()); w.change_workspace_by_index(Math.min(ws, wm.n_workspaces - 1), true); }
            if (!max && !fs) { if (maxed(w)) w.unmaximize(); const a = w.get_work_area_for_monitor(m), k = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
                const cw = w.resizeable ? Math.min(W || w.get_frame_rect().width, a.width) : w.get_frame_rect().width, ch = w.resizeable ? Math.min(H || w.get_frame_rect().height, a.height) : w.get_frame_rect().height; w.move_resize_frame(true, k(x, a.x, a.x + a.width - cw), k(y, a.y, a.y + a.height - ch), cw, ch); }
            else if (fs) w.make_fullscreen(); else w.set_maximize_flags ? w.set_maximize_flags(max) : w.maximize(max);
            if (min) w.minimize(); else if (!again) w.raise(); if (r[11] === '1') focus = w;
        }
        return [n, focus];
    }
    Place(s) {
        this._rows = s; const [n, first] = this._put(s); this._keep?.(); let focus = first;
        // the apps may have shown a window that this shell has not come to yet: it goes to its place the moment it is there
        this._map ??= global.window_manager.connect('map', () => { if (this._rows) this._put(this._rows, true, true); else { global.window_manager.disconnect(this._map); this._map = null; } });
        // windows that come late must not take the keyboard from the one in use, and that one may come late itself, until the change is over or somebody clicks
        const want = s.split('\n').map(l => l.split('\t')).find(r => r[11] === '1'); if (!want) return n;
        const find = () => { const l = wins(); return l.find(w => key(w)[0] === want[0] && key(w)[1] === want[1]) ?? l.find(w => key(w)[0] === want[0]); };
        const back = () => { if (!this._keep) return false; if (!focus?.get_compositor_private()) focus = find(); const f = global.display.focus_window; if (focus && f !== focus && f?.get_transient_for() !== focus) focus.activate(global.display.get_current_time_roundtrip()); return false; };
        const id = global.display.connect('notify::focus-window', () => { GLib.idle_add(0, back); }), new_ = global.display.connect('window-created', () => { GLib.timeout_add(0, 60, back); }), click = global.stage.connect('captured-event', (a, e) => { if (e.type() === Clutter.EventType.BUTTON_PRESS || e.type() === Clutter.EventType.TOUCH_BEGIN) { this._keep?.(); this._keep = null; } return false; });
        this._keep = () => { global.display.disconnect(id); global.display.disconnect(new_); global.stage.disconnect(click); };
        focus?.get_workspace()?.activate(global.display.get_current_time_roundtrip()); back(); return n;
    }
    Settled() { this._keep?.(); this._keep = null; }
}
