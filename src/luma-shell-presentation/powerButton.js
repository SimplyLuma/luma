// SPDX-License-Identifier: Apache-2.0
// The power button, in every presentation and session mode (main.js builds
// one). A short press sleeps the device: a laptop or desktop suspends (lock
// and screen off where suspend is unavailable or blocked), a tablet or phone
// locks and turns its screen off at once. A press while the screen is off
// wakes it. Holding the key for a second opens the power menu. The person's
// power-button-action is kept: 'suspend' is the sleep above, 'interactive'
// the power off dialog, 'hibernate' hibernates, 'nothing' leaves a short
// press alone (wake and the long press stay). Decisions: powerButtonModel.js.
//
// gsd-media-keys leaves the key to the Shell (media-keys power-static=@as []
// in Luma's dconf). Where luma-power-key-broker reads the key itself (the
// greetd luma-shell session) it owns org.project_luma.PowerKeyBroker and the
// Shell stays out of the way.
import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as ModalDialog from 'resource:///org/gnome/shell/ui/modalDialog.js';
import * as LoginManager from 'resource:///org/gnome/shell/misc/loginManager.js';
import * as SystemActions from 'resource:///org/gnome/shell/misc/systemActions.js';
import {gettext as _} from 'gettext';
import {LONG_PRESS_MS, RESUME_QUIET_MS, WAKE_QUIET_MS, isPortable, shortPress,
    sleepBlocked, sleepMethod} from './powerButtonModel.js';

const BROKER = 'org.project_luma.PowerKeyBroker';
const LOGIN1 = ['org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager'];

function deviceClass() {
    let value = GLib.getenv('LUMA_DEVICE_CLASS') ?? '';
    try {
        value ||= new TextDecoder().decode(GLib.file_get_contents('/etc/luma-device-class')[1]);
    } catch {}
    return value.trim().split(/\s+/)[0].toLowerCase();
}

function call(bus, [name, path, iface], method, args = null, type = null) {
    return new Promise((resolve, reject) => {
        bus.call(name, path, iface, method, args, type ? new GLib.VariantType(type) : null,
            Gio.DBusCallFlags.NONE, 5000, null, (source, result) => {
                try {
                    resolve(source.call_finish(result).deepUnpack());
                } catch (error) {
                    reject(error);
                }
            });
    });
}

const PowerMenu = GObject.registerClass(
class PowerMenu extends ModalDialog.ModalDialog {
    _init(items) {
        super._init({styleClass: 'luma-power-menu', destroyOnClose: true});
        const list = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            x_expand: true,
            style: 'spacing: 8px; min-width: 260px;',
        });
        for (const {label, activate} of items) {
            const button = new St.Button({
                label,
                style_class: 'button',
                can_focus: true,
                reactive: true,
                x_expand: true,
                style: 'min-height: 44px;',
            });
            button.connect('clicked', () => {
                this.close();
                try {
                    activate();
                } catch (error) {
                    console.warn(`Power button: ${error.message}`);
                }
            });
            list.add_child(button);
        }
        this.contentLayout.add_child(list);
        // Nothing destructive has the focus: Enter or Escape cancels.
        const cancel = this.addButton({label: _('Cancel'), action: () => this.close(), key: Clutter.KEY_Escape});
        this.setInitialKeyFocus(cancel);
    }
});

export class PowerButton {
    constructor() {
        this._action = 0;
        this._wakeAction = 0;
        this._lastWake = 0;
        this._blanked = false;
        this._pressing = false;
        this._consumed = false;
        this._longPress = 0;
        this._quietUntil = 0;
        this._suspending = false;
        this._broker = false;
        this._chassis = '';
        this._deviceClass = deviceClass();
        this._bus = Gio.DBus.session;
        this._cancellable = new Gio.Cancellable();
        this._power = new Gio.Settings({schema_id: 'org.gnome.settings-daemon.plugins.power'});
        Gio.DBus.system.call('org.freedesktop.hostname1', '/org/freedesktop/hostname1',
            'org.freedesktop.DBus.Properties', 'Get',
            new GLib.Variant('(ss)', ['org.freedesktop.hostname1', 'Chassis']),
            new GLib.VariantType('(v)'), Gio.DBusCallFlags.NONE, 5000, this._cancellable,
            (bus, result) => {
                try {
                    this._chassis = bus.call_finish(result).deepUnpack()[0].deepUnpack();
                } catch {}
            });
        this._brokerWatch = Gio.bus_watch_name(Gio.BusType.SESSION, BROKER,
            Gio.BusNameWatcherFlags.NONE, () => (this._broker = true), () => (this._broker = false));
        this._loginManager = LoginManager.getLoginManager();
        this._sleepChanged = this._loginManager.connect('prepare-for-sleep', (_manager, aboutToSuspend) => {
            // Some devices report the press that woke them after resume.
            this._suspending = aboutToSuspend;
            if (!aboutToSuspend)
                this._quietUntil = GLib.get_monotonic_time() + RESUME_QUIET_MS * 1000;
        });
        Gio.DBusProxy.new(this._bus, Gio.DBusProxyFlags.NONE, null,
            'org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig', this._cancellable, (_source, result) => {
                try {
                    const proxy = Gio.DBusProxy.new_finish(result);
                    if (this._destroyed) return;
                    this._proxy = proxy;
                    this._ready();
                } catch (error) {
                    if (!this._destroyed) console.warn(`Power button: display power unavailable: ${error.message}`);
                }
            });
    }

    _ready() {
        this._changed = this._proxy.connect('g-properties-changed', () => {
            if (this._displayMode() === 0 && this._blanked) {
                this._blanked = false;
                this._lastWake = GLib.get_monotonic_time();
            }
        });
        this._activated = global.display.connect('accelerator-activated',
            (_display, action) => this._pressed(action));
        this._deactivated = global.display.connect('accelerator-deactivated',
            (_display, action) => this._released(action));
        let attempts = 0;
        const grab = () => {
            // TRIGGER_RELEASE: Mutter also reports the release, which times
            // the long press. IGNORE_AUTOREPEAT: a held key is one press.
            if (!this._action) {
                this._action = this._grab('XF86PowerOff',
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE);
            }
            if (!this._wakeAction)
                this._wakeAction = this._grab('XF86WakeUp', Meta.KeyBindingFlags.IGNORE_AUTOREPEAT);
            if (this._action && this._wakeAction) {
                this._retry = 0;
                return GLib.SOURCE_REMOVE;
            }
            if (++attempts >= 20) {
                console.warn('Power button: another client holds the power or wake key (media-keys power-static?)');
                this._retry = 0;
                return GLib.SOURCE_REMOVE;
            }
            return GLib.SOURCE_CONTINUE;
        };
        if (grab() === GLib.SOURCE_CONTINUE)
            this._retry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, grab);
    }

    _grab(accelerator, flags) {
        const action = global.display.grab_accelerator(accelerator, flags);
        if (action)
            Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.ALL);
        return action;
    }

    _displayMode() {
        return this._proxy?.get_cached_property('PowerSaveMode')?.get_int32() ?? 0;
    }

    _pressed(action) {
        if (this._broker)
            return;
        // Controller gestures (double-tap) are wake-only, including on the
        // lock screen. Explicitly unblank instead of depending on an
        // idle-active watch: a short power press can blank while the session
        // is already active.
        if (this._wakeAction && action === this._wakeAction) {
            if (this._blanked || this._displayMode() > 0)
                this._wake();
            return;
        }
        if (!this._action || action !== this._action)
            return;
        const now = GLib.get_monotonic_time();
        this._pressing = true;
        this._consumed = true;
        this._clearLongPress();
        if (this._suspending || now < this._quietUntil || now - this._lastWake < WAKE_QUIET_MS * 1000)
            return;
        // The screen is off: wake at once, on the press, as a phone does;
        // neither the release nor holding on does anything more.
        if (this._blanked || this._displayMode() > 0) {
            this._wake();
            return;
        }
        this._consumed = false;
        this._longPress = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LONG_PRESS_MS, () => {
            this._longPress = 0;
            this._consumed = true;
            this._openMenu();
            return GLib.SOURCE_REMOVE;
        });
    }

    _released(action) {
        if (!this._action || action !== this._action || !this._pressing)
            return;
        this._pressing = false;
        this._clearLongPress();
        if (this._consumed || this._broker)
            return;
        this._consumed = true;
        this._menu?.close();
        this._short();
    }

    _clearLongPress() {
        if (this._longPress)
            GLib.source_remove(this._longPress);
        this._longPress = 0;
    }

    _short() {
        const setting = this._power.get_string('power-button-action');
        switch (shortPress(setting, {locked: Main.sessionMode.isLocked})) {
        case 'none':
            return;
        case 'dialog':
            try {
                SystemActions.getDefault().activatePowerOff();
            } catch (error) {
                console.warn(`Power button: ${error.message}`);
            }
            return;
        case 'blank':
            this._blank();
            return;
        case 'hibernate':
            this._hibernate().catch(error => {
                console.warn(`Power button: hibernate: ${error.message}`);
                this._sleep();
            });
            return;
        default:
            this._sleep();
        }
    }

    _portable() {
        return isPortable({deviceClass: this._deviceClass, chassis: this._chassis,
            presentation: Main.presentation?.mode});
    }

    async _sleep() {
        let method = 'blank';
        if (!this._portable()) {
            try {
                const [canSuspend] = await call(Gio.DBus.system, LOGIN1, 'CanSuspend', null, '(s)');
                const [inhibitors] = await call(Gio.DBus.system, LOGIN1, 'ListInhibitors', null, '(a(ssssuu))');
                method = sleepMethod({canSuspend, blocked: sleepBlocked(inhibitors)});
            } catch (error) {
                console.warn(`Power button: suspend check: ${error.message}`);
            }
        }
        if (method === 'suspend') {
            try {
                // Never interactive: an authorization prompt is not sleep.
                await call(Gio.DBus.system, LOGIN1, 'Suspend', new GLib.Variant('(b)', [false]));
                return;
            } catch (error) {
                console.warn(`Power button: suspend: ${error.message}`);
            }
        }
        this._blank();
    }

    async _hibernate() {
        const [can] = await call(Gio.DBus.system, LOGIN1, 'CanHibernate', null, '(s)');
        if (can !== 'yes')
            throw new Error(`CanHibernate: ${can}`);
        await call(Gio.DBus.system, LOGIN1, 'Hibernate', new GLib.Variant('(b)', [false]));
    }

    // Lock, then turn the screen off. The login screen has no session yet,
    // so it only turns off.
    _blank() {
        if (!Main.sessionMode.isGreeter && !Main.sessionMode.isLocked)
            Main.screenShield?.lock(false);
        this._blanked = true;
        this._setMode(3);
    }

    _wake() {
        this._blanked = false;
        this._lastWake = GLib.get_monotonic_time();
        this._setMode(0);
    }

    _openMenu() {
        if (this._menu)
            return;
        const actions = SystemActions.getDefault();
        const locked = Main.sessionMode.isLocked || Main.sessionMode.isGreeter;
        const items = [];
        // Power off and restart go through gnome-session, which shows its
        // end-session dialog: the countdown, and any application that holds
        // the session up, before anything is lost.
        if (actions.canPowerOff)
            items.push({label: _('Power off'), activate: () => actions.activatePowerOff()});
        if (actions.canRestart)
            items.push({label: _('Restart'), activate: () => actions.activateRestart()});
        items.push({label: _('Sleep'), activate: () => this._sleep()});
        if (!locked && actions.canLockScreen)
            items.push({label: _('Lock'), activate: () => actions.activateLockScreen()});
        this._menu = new PowerMenu(items);
        this._menu.connect('destroy', () => (this._menu = null));
        if (!this._menu.open())
            this._menu.destroy();
    }

    _setMode(mode) {
        this._bus.call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.freedesktop.DBus.Properties', 'Set', new GLib.Variant('(ssv)',
                ['org.gnome.Mutter.DisplayConfig', 'PowerSaveMode', new GLib.Variant('i', mode)]),
            null, Gio.DBusCallFlags.NONE, 3000, null, (bus, result) => {
                try {
                    bus.call_finish(result);
                } catch (error) {
                    console.warn(`Display power request failed: ${error.message}`);
                }
            });
    }

    destroy() {
        this._destroyed = true;
        this._cancellable.cancel();
        this._clearLongPress();
        this._menu?.destroy();
        if (this._retry) GLib.source_remove(this._retry);
        Gio.bus_unwatch_name(this._brokerWatch);
        this._loginManager.disconnect(this._sleepChanged);
        for (const action of [this._action, this._wakeAction]) {
            if (!action) continue;
            Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.NONE);
            global.display.ungrab_accelerator(action);
        }
        if (this._activated) global.display.disconnect(this._activated);
        if (this._deactivated) global.display.disconnect(this._deactivated);
        if (this._changed) this._proxy.disconnect(this._changed);
    }
}
