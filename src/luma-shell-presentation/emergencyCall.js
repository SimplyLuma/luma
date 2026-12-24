// SPDX-License-Identifier: GPL-2.0-or-later
// The emergency call: a quiet button beside the password (lock screen and
// login screen) and in the first setup, and the keypad it opens.
//
// The keypad is part of the Shell and nothing else: it covers the locked
// screen under a modal grab, holds only digits, and leads nowhere but back.
// It never unlocks, starts an app or reads the session's data. If it fails,
// its own actor goes away and the lock screen under it is still locked.
//
// It doesn't decide what an emergency number is and places no call. It asks
// org.projectluma.EmergencyCall1 (src/luma-emergency-call), which does both
// with the Phone app's own code and refuses every other number. Nothing is
// dialled before the call key is pressed.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {gettext as _} from 'gettext';
import * as Main from '../main.js';
import * as PrairieLogin from '../prairieLogin.js';
import * as Signals from '../../misc/signals.js';
import {getCellularState} from '../status/cellular.js';
import {LIVE, clock, mayCall, padLayout, typed} from './emergencyCallModel.js';

const SERVICE = 'org.projectluma.EmergencyCall1';
const SERVICE_PATH = '/org/projectluma/EmergencyCall1';
const IMS = 'net.catcrafts.IMS1';
const IDLE_CLOSE = 120;     // seconds without a key before the keypad closes
const ENDED_STAYS = 1500;   // ms the end of a call shows before the locked screen is back
const PAD_XML = `<node><interface name="org.projectluma.EmergencyPad1">
  <property name="Available" type="b" access="read"/>
  <method name="Open"/>
</interface></node>`;

class EmergencyCalls extends Signals.EventEmitter {
    constructor() {
        super();
        this._chassis = null;
        this._ims = false;
        this._pad = null;
        this._stamp = Gio.File.new_for_path(GLib.build_filenamev(
            [GLib.get_user_state_dir(), 'luma', 'emergency-calls']));
        // A modem that is asleep, restarting or in airplane mode can be away
        // from the bus: a device that had one keeps its button.
        this._seen = this._stamp.query_exists(null);

        Gio.DBus.system.call('org.freedesktop.hostname1', '/org/freedesktop/hostname1',
            'org.freedesktop.DBus.Properties', 'Get',
            new GLib.Variant('(ss)', ['org.freedesktop.hostname1', 'Chassis']),
            new GLib.VariantType('(v)'), Gio.DBusCallFlags.NONE, 10000, null, (bus, result) => {
                try {
                    this._chassis = bus.call_finish(result).recursiveUnpack()[0];
                } catch {
                    this._chassis = '';
                }
                this._sync();
            });
        this._cellular = getCellularState();
        this._cellular.connect('notify::voice', () => this._sync());
        Gio.bus_watch_name(Gio.BusType.SYSTEM, IMS, Gio.BusNameWatcherFlags.NONE,
            () => { this._ims = true; this._sync(); },
            () => { this._ims = false; this._sync(); });

        if (Main.sessionMode.currentMode === 'initial-setup') {
            // The setup is a window of this session; its button asks for the
            // same keypad. Only there: no app ever opens it.
            this._object = Gio.DBusExportedObject.wrapJSObject(PAD_XML, {
                get Available() { return getEmergencyCalls().available; },
                Open: () => this.open(),
            });
            this._object.export(Gio.DBus.session, '/org/projectluma/EmergencyPad1');
        }
    }

    get available() {
        return this._available ?? false;
    }

    // A call placed here is on screen; the Phone app's own call screen
    // (incomingCall.js) waits.
    get calling() {
        return this._pad?.live ?? false;
    }

    _sync() {
        if (this._chassis === null)
            return;
        const modem = this._cellular.voice || this._ims;
        const available = mayCall({
            chassis: this._chassis,
            voiceModem: this._cellular.voice, imsService: this._ims, seenBefore: this._seen,
        });
        if (available && modem && !this._seen) {
            this._seen = true;
            try {
                GLib.mkdir_with_parents(this._stamp.get_parent().get_path(), 0o700);
                this._stamp.replace_contents('', null, false, Gio.FileCreateFlags.NONE, null);
            } catch (error) {
                console.debug(`Emergency button: ${error.message}`);
            }
        }
        if (available === this.available)
            return;
        this._available = available;
        if (available && !this._styled) {
            this._styled = true;
            St.ThemeContext.get_for_stage(global.stage).get_theme().load_stylesheet(
                Gio.File.new_for_uri('resource:///org/gnome/shell/theme/luma-emergency.css'));
        }
        this.emit('changed');
        this._object?.emit_property_changed('Available', new GLib.Variant('b', available));
    }

    open() {
        if (this._pad || !this.available)
            return;
        try {
            this._pad = new EmergencyPad(() => {
                this._pad = null;
                this.emit('calling-changed');
            }, () => this.emit('calling-changed'));
        } catch (error) {
            this._pad = null;
            logError(error, 'The emergency keypad could not be shown');
        }
    }
}

let _calls = null;

export function getEmergencyCalls() {
    return (_calls ??= new EmergencyCalls());
}

/** The quiet button beside the password field. */
export const EmergencyButton = GObject.registerClass(
class EmergencyButton extends St.Button {
    _init() {
        super._init({
            style_class: 'luma-emergency-button',
            label: _('Emergency'),
            accessible_name: _('Emergency call'),
            can_focus: true,
            visible: false,
            x_align: Clutter.ActorAlign.START,
            y_align: Clutter.ActorAlign.END,
        });
        this._shown = true;
        const calls = getEmergencyCalls();
        calls.connectObject('changed', () => this._sync(), this);
        this.connect('clicked', () => calls.open());
        this._sync();
    }

    // The plain clock view has no button.
    setShown(shown) {
        if (shown === this._shown)
            return;
        this._shown = shown;
        this._sync();
    }

    _sync() {
        this.visible = this._shown && getEmergencyCalls().available;
    }
});

class EmergencyPad {
    constructor(closed, changed) {
        this._closed = closed;
        this._changed = changed;
        this._number = '';
        this._state = {state: 'idle', number: '', text: '', seconds: 0};
        this._timers = new Map();
        this._cancellable = new Gio.Cancellable();
        this._interface = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
        try {
            this._build();
            this._fit();
            this._grabInput();
        } catch (error) {
            this.close();
            throw error;
        }
        this._changedId = Gio.DBus.session.signal_subscribe(SERVICE, SERVICE, 'Changed',
            SERVICE_PATH, null, Gio.DBusSignalFlags.NONE,
            (_bus, _sender, _path, _iface, _signal, value) => this._apply(value.recursiveUnpack()[0]));
        this._watchId = Gio.bus_watch_name_on_connection(Gio.DBus.session, SERVICE,
            Gio.BusNameWatcherFlags.NONE, () => (this._owned = true), () => this._serviceGone());
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => this._fit());
        // The password prompt under the keypad goes on working: when it starts
        // over it takes the focus, and the screen keyboard would cover the
        // End button.
        this._focusId = global.stage.connect('notify::key-focus', () => this._keepFocus());
        this._keyboardId = Main.keyboard.connect('visibility-changed', () => this._hideKeyboard());
        this._hideKeyboard();
        this._modeId = Main.sessionMode.connect('updated', () => this._sessionChanged());
        this._locked = Main.sessionMode.isLocked;
        this._show();
        this._touch();
        // Starts the service, so that the call key finds it ready, and shows
        // a call that is already under way.
        this._ask('Open', null, answer => this._apply(answer.recursiveUnpack()[0])); // i18n: ignore
    }

    get live() {
        return LIVE.has(this._state.state);
    }

    // -- what it looks like ---------------------------------------------------
    _build() {
        this._actor = new St.Widget({
            style_class: 'luma-emergency', reactive: true, can_focus: true,
            accessible_name: _('Emergency call'),
            layout_manager: new Clutter.BinLayout(),
        });
        this._background = new PrairieLogin.Background({
            monitorIndex: Main.layoutManager.primaryIndex, x_expand: true, y_expand: true,
        });
        this._background.setCompactProgress(1);
        this._actor.add_child(this._background);
        this._actor.add_child(new St.Widget({style_class: 'luma-emergency-shade', x_expand: true, y_expand: true}));

        this._page = new St.BoxLayout({style_class: 'luma-emergency-page', x_expand: true, y_expand: true});
        this._side = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL, x_align: Clutter.ActorAlign.CENTER, style_class: 'luma-emergency-side',
        });
        const label = (name, text = '') => {
            const actor = new St.Label({text, style_class: name, x_expand: true});
            actor.clutter_text.set({line_wrap: true, ellipsize: Pango.EllipsizeMode.NONE});
            actor.clutter_text.set_line_alignment(Pango.Alignment.CENTER);
            return actor;
        };
        this._title = label('luma-emergency-title', _('Emergency call'));
        this._digits = label('luma-emergency-number');
        this._hint = label('luma-emergency-hint');
        for (const actor of [this._title, this._digits, this._hint])
            this._side.add_child(actor);

        this._keys = new St.Widget({
            layout_manager: new Clutter.GridLayout(), x_align: Clutter.ActorAlign.CENTER,
            y_align: Clutter.ActorAlign.CENTER,
        });
        const grid = this._keys.layout_manager;
        const key = (name, child, accessible) => {
            const button = new St.Button({
                style_class: 'luma-emergency-key', child, can_focus: true, accessible_name: accessible,
            });
            button.connect('clicked', () => this._press(name));
            return button;
        };
        for (let n = 0; n < 10; n++) {
            const digit = String((n + 1) % 10);
            grid.attach(key(digit, new St.Label({text: digit}), digit),
                n === 9 ? 1 : n % 3, Math.floor(n / 3), 1, 1);
        }
        this._delete = key('delete', new St.Icon({icon_name: 'luma-phone-backspace-symbolic'}), _('Delete'));
        grid.attach(this._delete, 2, 3, 1, 1);

        // Cancel sits where the button that opened this was.
        this._foot = new St.Widget({layout_manager: new Clutter.BinLayout(), x_expand: true});
        this._cancel = new St.Button({
            style_class: 'luma-emergency-button', label: _('Cancel'), accessible_name: _('Cancel'), can_focus: true,
            x_expand: true, x_align: Clutter.ActorAlign.START, y_align: Clutter.ActorAlign.CENTER,
        });
        this._cancel.connect('clicked', () => this._back());
        this._actions = new St.BoxLayout({
            style_class: 'luma-emergency-actions', x_expand: true, x_align: Clutter.ActorAlign.CENTER,
        });
        this._call = this._round('luma-phone-symbolic', 'luma-emergency-call', _('Call'), () => this._dial());
        this._speaker = this._round('luma-phone-speaker-symbolic', 'luma-emergency-speaker', _('Speaker'),
            () => this._toggleSpeaker());
        this._end = this._round('luma-phone-hangup-symbolic', 'luma-emergency-end', _('End call'),
            () => this._hangUp());
        for (const button of [this._call, this._speaker, this._end])
            this._actions.add_child(button);
        this._foot.add_child(this._actions);
        this._foot.add_child(this._cancel);

        this._actor.add_child(this._page);
        // Before pushModal() watches it too: the grab is given back once.
        this._actor.connect('destroy', () => {
            this._actor = null;
            this.close();
        });
        this._actor.connect('key-press-event', (_a, event) => this._key(event));
        Main.layoutManager.modalDialogGroup.add_child(this._actor);
        global.focus_manager.add_group(this._actor);
    }

    _round(icon, styleClass, name, clicked) {
        const button = new St.Button({
            style_class: `luma-emergency-round ${styleClass}`, can_focus: true, accessible_name: name,
            child: new St.Icon({icon_name: icon}), y_align: Clutter.ActorAlign.CENTER,
        });
        button.connect('clicked', clicked);
        return button;
    }

    _fit() {
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor)
            return;
        const context = St.ThemeContext.get_for_stage(global.stage);
        const scale = context.scaleFactor;
        const textScale = this._interface.get_double('text-scaling-factor');
        this._actor.set_position(monitor.x, monitor.y);
        this._actor.set_size(monitor.width, monitor.height);
        const layout = padLayout(monitor.width / scale, monitor.height / scale, textScale);
        for (const child of [this._side, this._keys, this._foot])
            child.get_parent()?.remove_child(child);
        this._page.orientation = layout.beside
            ? Clutter.Orientation.HORIZONTAL : Clutter.Orientation.VERTICAL;
        this._page.set_style(`padding: ${layout.top}px 24px 24px 24px;`);
        this._side.set_style(`width: ${layout.column}px;`);
        this._page.add_child(this._side);
        this._page.add_child(this._keys);
        (layout.beside ? this._side : this._page).add_child(this._foot);
        this._keys.x_expand = layout.beside;
        this._foot.y_expand = layout.beside;
        this._foot.y_align = Clutter.ActorAlign.END;
        this._side.y_expand = true;
        this._side.y_align = layout.beside ? Clutter.ActorAlign.FILL : Clutter.ActorAlign.CENTER;
        for (const button of this._keys.get_children())
            button.set_style(`width: ${layout.key}px; height: ${layout.row}px;`);
    }

    _show() {
        const {state, text, number} = this._state;
        const idle = !this.live;
        this._keys.visible = idle && state !== 'ended';
        this._call.visible = this._keys.visible;
        this._cancel.visible = idle || Boolean(this._stuck);
        this._end.visible = this.live;
        this._speaker.visible = state === 'active' || state === 'calling';
        this._digits.text = this.live || state === 'ended' ? number : this._number;
        // Read out digit by digit, not as a hundred and twelve.
        this._digits.accessible_name = [...this._digits.text].join(' ');
        this._hint.text = {
            idle: this._refused || _('Only emergency numbers can be called here.'),
            calling: text,
            active: this._clockText(),
            ending: this._stuck
                ? _('The call may still be connected. Trying to end it…') : _('Ending the call…'),
            ended: _('Call ended'),
            failed: text || _('The emergency call could not be placed. Use another phone or ask someone nearby to call.'),
        }[state] ?? '';
        this._call.reactive = this._call.can_focus = this._number !== '';
        this._call.opacity = this._number ? 255 : 110;
        this._delete.reactive = this._delete.can_focus = this._number !== '';
        this._delete.opacity = this._number ? 255 : 0;
    }

    // -- input ----------------------------------------------------------------
    _key(event) {
        const symbol = event.get_key_symbol();
        const digit = String.fromCodePoint(event.get_key_unicode().codePointAt?.(0) ?? 32);
        if (symbol === Clutter.KEY_Escape || symbol === Clutter.KEY_Back)
            this._back();
        else if (symbol === Clutter.KEY_Return || symbol === Clutter.KEY_KP_Enter)
            this._dial();
        else if (symbol === Clutter.KEY_BackSpace)
            this._press('delete');
        else if (/^[0-9]$/.test(digit))
            this._press(digit);
        else
            return Clutter.EVENT_PROPAGATE;
        return Clutter.EVENT_STOP;
    }

    _press(key) {
        if (this.live || this._state.state === 'ended')
            return;
        this._touch();
        this._number = typed(this._number, key);
        this._refused = '';
        this._state = {...this._state, state: 'idle'};
        this._show();
    }

    // Back never ends a call: End does.
    _back() {
        if (!this.live || this._stuck)
            this.close();
    }

    _dial() {
        if (!this._number || this.live || this._state.state === 'ended')
            return;
        this._apply({state: 'calling', number: this._number, text: _('Calling…'), seconds: 0});
        const failed = error => {
            const remote = Gio.DBusError.get_remote_error(error) ?? '';
            if (remote.endsWith('.NotEmergency')) {
                this._refused = _('This is not an emergency number.');
                this._apply({state: 'idle'});
            } else if (!this._retried) {
                // The service went away before it answered. The next one looks
                // for a call that is under way before it places one.
                this._retried = true;
                ask();
            } else {
                this._retried = false;
                this._apply({state: 'failed', text: ''});
            }
        };
        const number = new GLib.Variant('(s)', [this._number]);
        const ask = () => this._ask('Dial', number, null, failed); // i18n: ignore
        ask();
    }

    _hangUp() {
        this._apply({state: 'ending'});
        this._ask('HangUp', null);
    }

    _toggleSpeaker() {
        const on = !this._speakerOn;
        this._ask('Speaker', new GLib.Variant('(b)', [on]), () => {
            this._speakerOn = on;
            this._speaker[on ? 'add_style_class_name' : 'remove_style_class_name']('luma-emergency-on');
            this._speaker[on ? 'add_accessible_state' : 'remove_accessible_state'](Atk.StateType.CHECKED);
        });
    }

    // -- the call -------------------------------------------------------------
    _ask(method, parameters, done = null, failed = null) {
        Gio.DBus.session.call(SERVICE, SERVICE_PATH, SERVICE, method, parameters, null,
            Gio.DBusCallFlags.NONE, 10000, this._cancellable, (bus, result) => {
                try {
                    const answer = bus.call_finish(result);
                    if (method === 'Dial') // i18n: ignore
                        this._retried = false;
                    done?.(answer);
                } catch (error) {
                    if (error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        return;
                    console.warn(`Emergency call, ${method}: ${error.message}`);
                    failed?.(error);
                }
            });
    }

    _apply(state) {
        if (!this._actor)
            return;
        // An answer to Open that was on its way when the call key was pressed.
        if (state.state === 'idle' && this.live && !this._refused)
            return;
        this._drop('gone');
        const before = this._state.state;
        this._state = {...this._state, ...state};
        const now = this._state.state;
        if (now !== before) {
            this._drop('stuck');
            this._drop('ended');
            this._drop('clock');
            this._stuck = false;
        }
        if (now === 'active') {
            this._since = GLib.get_monotonic_time() / 1e6 - (this._state.seconds ?? 0);
            this._after('clock', 1000, () => {
                this._hint.text = this._clockText();
                return GLib.SOURCE_CONTINUE;
            });
        } else if (now === 'ending' && !this._stuck) {
            this._after('stuck', 5000, () => {
                this._stuck = true;
                this._show();
            });
        } else if (now === 'ended') {
            this._after('ended', ENDED_STAYS, () => this.close());
        }
        if (now !== before)
            this._changed();
        this._show();
        if (now !== before && this.live)
            this._end.grab_key_focus();
        if (now === 'idle' || now === 'failed')
            this._touch();
    }

    // The service went away in the middle of a call; the call itself may not
    // have. A new service looks for it and says what it finds.
    _serviceGone() {
        if (!this._owned)
            return;
        this._owned = false;
        if (!this.live)
            return;
        this._ask('Open', null); // i18n: ignore
        this._after('gone', 6000, () => {
            if (this.live)
                this._apply({state: 'failed', text: ''});
        });
    }

    _clockText() {
        return clock(GLib.get_monotonic_time() / 1e6 - (this._since ?? GLib.get_monotonic_time() / 1e6));
    }

    // -- life -----------------------------------------------------------------
    _after(name, ms, work) {
        this._drop(name);
        this._timers.set(name, GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            const answer = work();
            if (answer !== GLib.SOURCE_CONTINUE)
                this._timers.delete(name);
            return answer ?? GLib.SOURCE_REMOVE;
        }));
    }

    _drop(name) {
        if (this._timers.has(name))
            GLib.source_remove(this._timers.get(name));
        this._timers.delete(name);
    }

    // Left alone, in a pocket or on a table, the keypad goes away.
    _touch() {
        this._after('idle', IDLE_CLOSE * 1000, () => {
            if (this.live)
                return GLib.SOURCE_CONTINUE;
            this.close();
            return GLib.SOURCE_REMOVE;
        });
    }

    _grabInput() {
        const mode = Main.sessionMode.isLocked ? Shell.ActionMode.LOCK_SCREEN
            : Main.sessionMode.isGreeter ? Shell.ActionMode.LOGIN_SCREEN : Shell.ActionMode.SYSTEM_MODAL;
        this._grab = Main.pushModal(this._actor, {actionMode: mode});
        this._actor.grab_key_focus();
    }

    // Something above the keypad (a ringing call, the power menu) has its own.
    _keepFocus() {
        if (global.stage.get_grab_actor() !== this._actor)
            return;
        const focus = global.stage.key_focus;
        if (!focus || !this._actor.contains(focus))
            this._actor.grab_key_focus();
    }

    _hideKeyboard() {
        if (Main.keyboard.visible)
            Main.keyboard.close();
    }

    _sessionChanged() {
        if (Main.sessionMode.isLocked === this._locked)
            return;
        this._locked = Main.sessionMode.isLocked;
        if (!this.live)
            this.close();
    }

    // Closing never ends a call and never unlocks: what was under the keypad
    // is there again.
    close() {
        if (!this._closed)
            return;
        const closed = this._closed;
        this._closed = null;
        for (const name of [...this._timers.keys()])
            this._drop(name);
        this._cancellable.cancel();
        if (this._changedId)
            Gio.DBus.session.signal_unsubscribe(this._changedId);
        if (this._watchId)
            Gio.bus_unwatch_name(this._watchId);
        this._interface.run_dispose();
        if (this._monitorsId)
            Main.layoutManager.disconnect(this._monitorsId);
        if (this._focusId)
            global.stage.disconnect(this._focusId);
        if (this._keyboardId)
            Main.keyboard.disconnect(this._keyboardId);
        if (this._modeId)
            Main.sessionMode.disconnect(this._modeId);
        this._changedId = this._watchId = this._monitorsId =
            this._focusId = this._keyboardId = this._modeId = 0;
        if (this._grab)
            Main.popModal(this._grab);
        this._grab = null;
        const actor = this._actor;
        this._actor = null;
        actor?.destroy();
        this._state = {...this._state, state: 'idle'};
        closed();
    }
}
