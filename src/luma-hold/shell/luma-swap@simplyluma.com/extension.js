// The part of a desktop change that only the shell itself can do. Asked over the session bus by the controller.
//   Yield / Reclaim   two GNOME Shells can't own the same names: the one on screen lends them to the one that starts hidden, and takes them back if that fails
//   Cover / Go        the last picture of the desktop before, over everything, then a dissolve from the top left
//   Agent             ask for the administrator's password: see below
//   Places / Place    where every window is; put them there (one line per window, tab separated)
import Clutter from 'gi://Clutter'; import Cogl from 'gi://Cogl'; import Gio from 'gi://Gio'; import GLib from 'gi://GLib';
import GObject from 'gi://GObject'; import IBus from 'gi://IBus'; import Meta from 'gi://Meta'; import Mtk from 'gi://Mtk'; import Shell from 'gi://Shell'; import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const IFACE = `<node><interface name="org.simplyluma.Swap">
<method name="State"><arg type="s" direction="out"/></method><method name="Yield"/><method name="Reclaim"/><method name="Cover"><arg type="s" direction="in"/><arg type="s" direction="in"/></method><method name="Go"/><method name="Agent"><arg type="b" direction="in"/></method><method name="Settled"/><method name="Shut"><arg type="s" direction="out"/></method>
<method name="Places"><arg type="s" direction="out"/></method><method name="Place"><arg type="s" direction="in"/><arg type="i" direction="out"/></method></interface></node>`;
const AGENT = `<node><interface name="org.freedesktop.PolicyKit1.AuthenticationAgent"><method name="BeginAuthentication"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="a{ss}" direction="in"/><arg type="s" direction="in"/><arg type="a(sa{sv})" direction="in"/></method><method name="CancelAuthentication"><arg type="s" direction="in"/></method></interface></node>`;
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
        if (GLib.getenv('LUMA_FIRST')) this._letters();
        this._obj = Gio.DBusExportedObject.wrapJSObject(IFACE, this); this._obj.export(Gio.DBus.session, '/org/simplyluma/Swap');
        this._own = Gio.bus_own_name_on_connection(Gio.DBus.session, `org.simplyluma.Swap.${this._desk}`, 0, null, null);
    }
    // the shell was quicker than this file and has opened its overview already
    _away() { if (!Main.overview.visible) return; const st = St.Settings.get(); st.inhibit_animations(); Main.overview.hide(); GLib.idle_add(0, () => { st.uninhibit_animations(); return false; }); }
    disable() { /* the desktop change must work whatever mode the shell is in */ }
    State() { const k = global.stage.get_key_focus(), w = global.display.focus_window; return `window ${w?.title}, actor ${k}, mode ${Main.actionMode}, modal ${Main.modalCount}, overview ${Main.overview.visible}, grab ${global.stage.get_grab_actor?.()}, starting ${Main.layoutManager._startingUp}`; }
    Shut() { return Main.screenShield?.active && !this._covers && !this._fading ? 'yes' : ''; } // locked, and nothing else is seen any more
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
            const a = new Clutter.Actor({content: c, x: g.x, y: g.y, width: g.width, height: g.height}); a.set_hidden_from_capture?.(true) /* windows that hide from recordings are in this picture */; a._fx = new Dissolve(); global.stage.add_child(a); a.add_effect(a._fx); a._fx.set(0); this._covers.push(a);
        }
        global.compositor.disable_unredirect?.();
    }
    // Every Shell has an ibus of its own, under the name of its display. Apps look for one under theirs, which is the same in all desktops: they find the one of the Shell in use.
    _letters() {
        try {
            const p = IBus.get_socket_path(), to = p.replace(/-unix-[^/]*$/, '-unix-wayland-0'), f = Gio.File.new_for_path(`${to}.new`); if (p === to) return;
            if (f.query_exists(null)) f.delete(null); f.make_symbolic_link(GLib.path_get_basename(p), null); f.move(Gio.File.new_for_path(to), Gio.FileCopyFlags.OVERWRITE | Gio.FileCopyFlags.NOFOLLOW_SYMLINKS, null, null);
        } catch (e) { logError(e); }
    }
    Go() {
        this._letters();
        // X11 apps have a helper that is tied to one ibus; the unit refuses to start where there is no X11 app
        Gio.DBus.session.call('org.freedesktop.systemd1', '/org/freedesktop/systemd1', 'org.freedesktop.systemd1.Manager', 'RestartUnit', new GLib.Variant('(ss)', ['luma-x11-letters.service', 'replace']), null, Gio.DBusCallFlags.NO_AUTO_START, -1, null, null);
        this._rows && this._put(this._rows); const rows = this._rows; this._rows = null; GLib.timeout_add(0, 120, () => { rows && this._put(rows); return false; }); const m = rows && global.window_manager.connect('map', () => { this._put(rows, true, true); }); if (m) GLib.timeout_add(0, 2500, () => { global.window_manager.disconnect(m); return false; });
        for (const t of [400, 900, 1600, 2500]) GLib.timeout_add(0, t, () => { rows && this._put(rows, true, true); return false; }); // only windows that came even later
        if (this._still) { this._still = false; St.Settings.get().uninhibit_animations(); }
        GLib.timeout_add(0, 6500, () => { this._keep?.(); this._keep = null; return false; }); // the controller ends it before, as soon as the keyboard is where it belongs: see Settled
        const l = this._covers; if (!l) return; this._covers = null; if (!l.length) { global.compositor.enable_unredirect?.(); return; } let t0 = 0; this._fading = true; // counts from the first picture that is really shown
        const id = global.stage.connect('after-paint', () => { const now = GLib.get_monotonic_time(); t0 ||= now; const t = Math.min(1, (now - t0) / 550000); for (const a of l) a._fx.set(t * t * (3 - 2 * t));
            if (t >= 1) { global.stage.disconnect(id); GLib.idle_add(0, () => { for (const a of l) a.destroy(); this._fading = false; global.compositor.enable_unredirect?.(); return false; }); } });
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
        // a window of a program that was not there before the change asks something, for a password maybe: it keeps the keyboard
        const rows = s.split('\n').map(l => l.split('\t')), there = rows.find(r => r[0] === 'luma:there')?.[1].split('|'), asks = f => f && there && key(f)[0] && !there.includes(key(f)[0].replace(/ /g, '_'));
        const back = () => { if (!this._keep) return false; if (!focus?.get_compositor_private()) focus = find(); const f = global.display.focus_window; if (asks(f)) focus = f; // as long as the question is open a late window gives the keyboard back to it
            if (focus && f !== focus && f?.get_transient_for() !== focus) focus.activate(global.display.get_current_time_roundtrip()); return false; };
        // a click goes to an app's window without the stage hearing of it: it is what is being dealt with while the window gets the keyboard
        const pressed = () => { const t = Clutter.get_current_event?.()?.type(); return t === Clutter.EventType.BUTTON_PRESS || t === Clutter.EventType.TOUCH_BEGIN || (global.get_pointer()[2] & Clutter.ModifierType.BUTTON1_MASK) !== 0; };
        const mine = () => { this._keep?.(); this._keep = null; };
        const id = global.display.connect('notify::focus-window', () => { if (pressed()) mine(); else GLib.idle_add(0, back); }), new_ = global.display.connect('window-created', () => { GLib.timeout_add(0, 60, back); }), click = global.stage.connect('captured-event', (a, e) => { if (e.type() === Clutter.EventType.BUTTON_PRESS || e.type() === Clutter.EventType.TOUCH_BEGIN) mine(); return false; });
        this._keep = () => { global.display.disconnect(id); global.display.disconnect(new_); global.stage.disconnect(click); };
        focus?.get_workspace()?.activate(global.display.get_current_time_roundtrip()); back(); return n;
    }
    Agent(on) { this._agentOn = on; if (on) this._agent().catch(e => logError(e)); else this._agentBus?.close(null, null); }
    // Apps belong to the person's first session, this shell to one of its own, so the system would never send their questions here. It takes an answer only from a
    // program in the same session: the shell speaks to it through a small one that is there (systemd-stdio-bridge, as one of the person's services). The dialog is the shell's.
    async _agent() {
        if (this._agentRuns) return; this._agentRuns = true;
        const { Component } = await import('resource:///org/gnome/shell/ui/components/polkitAgent.js'), PK = 'org.freedesktop.PolicyKit1', path = '/org/simplyluma/Agent';
        const later = (o, f, end, ...a) => new Promise((ok, no) => o[f](...a, null, (q, r) => { try { ok(end(q ?? o, r)); } catch (e) { no(e); } })), wait = ms => new Promise(ok => GLib.timeout_add(0, ms, () => { ok(); return false; }));
        let told = false;
        while (this._agentOn) {
            let bus = null, obj = null, a = null, watch = 0; const line = []; let now = null;
            const next = () => { now = line.shift() ?? null; if (now) a._onInitiate({ get_request_detail: k => now.details[k] ?? null }, now.action, now.text, now.icon, now.cookie, now.names); };
            const done = dismissed => { const n = now; now = null; if (n) try { if (dismissed) n.back.return_dbus_error(`${PK}.Error.Cancelled`, 'dismissed'); else n.back.return_value(null); } catch (e) { logError(e); } next(); };
            try {
                const p = Gio.Subprocess.new(['systemd-run', '--user', '--pipe', '--quiet', '--collect', '--description=Asks for the administrator password', 'systemd-stdio-bridge', '--system'], Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
                bus = await later(Gio.DBusConnection, 'new', (_, r) => Gio.DBusConnection.new_finish(r), new Gio.SimpleIOStream({ input_stream: p.get_stdout_pipe(), output_stream: p.get_stdin_pipe() }), null, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, null);
                const call = (n, o, i, m, v) => later(bus, 'call', (q, r) => bus.call_finish(r).recursiveUnpack(), n, o, i, m, v, null, 0, 10000);
                const over = new Promise(ok => { bus.connect('closed', () => ok()); watch = bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', null, PK, 0, () => bus.close(null, null)); });
                const [[id]] = await call('org.freedesktop.login1', '/org/freedesktop/login1/user/self', 'org.freedesktop.DBus.Properties', 'Get', new GLib.Variant('(ss)', ['org.freedesktop.login1.User', 'Display']));
                a = new Component(); a.complete = done;
                obj = Gio.DBusExportedObject.wrapJSObject(AGENT, {
                    BeginAuthenticationAsync: ([action, text, icon, details, cookie, who], back) => {
                        const ids = who.filter(w => w[0] === 'unix-user').map(w => `${w[1].uid.recursiveUnpack?.() ?? w[1].uid}`), g = Gio.Subprocess.new(['getent', 'passwd', ...ids], Gio.SubprocessFlags.STDOUT_PIPE);
                        g.communicate_utf8_async(null, null, (_, r) => { let names = []; try { names = g.communicate_utf8_finish(r)[1].split('\n').map(l => l.split(':')[0]).filter(n => n); } catch (e) { logError(e); } line.push({ action, text, icon, details, cookie, names, back }); if (!now) next(); });
                    },
                    CancelAuthentication: cookie => { const i = line.findIndex(n => n.cookie === cookie); if (i >= 0) line.splice(i, 1)[0].back.return_dbus_error(`${PK}.Error.Cancelled`, 'cancelled'); else if (now?.cookie === cookie) a._onCancel(null); },
                }); obj.export(bus, path);
                await call(PK, `/org/freedesktop/PolicyKit1/Authority`, `${PK}.Authority`, 'RegisterAuthenticationAgent', new GLib.Variant('((sa{sv})ss)', [['unix-session', { 'session-id': new GLib.Variant('s', id) }], GLib.get_language_names()[0], path]));
                this._agentBus = bus; if (!this._agentOn) bus.close(null, null); await over;
            } catch (e) { if (!told) console.log(`${this._desk}: not yet the one that asks for the password: ${e.message}`); told = true; }
            this._agentBus = null; if (now) a._onCancel(null); obj?.unexport(); if (watch) bus.signal_unsubscribe(watch); if (bus && !bus.is_closed()) bus.close(null, null);
            if (this._agentOn) await wait(1000);
        }
        this._agentRuns = false; if (this._agentOn) this._agent().catch(e => logError(e));
    }
    Settled() { this._letters(); this._keep?.(); this._keep = null; }
}
