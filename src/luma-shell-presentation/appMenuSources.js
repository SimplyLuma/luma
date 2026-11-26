// SPDX-License-Identifier: GPL-2.0-or-later
// ADR-058: thin live adapters from an application's exported menus to the
// pure tree in appMenuModel.js. GTK: org.gtk.Menus and org.gtk.Actions at the
// paths the window carries (gtk_shell1 set_dbus_properties or _GTK_* X11
// properties). DBusMenu: com.canonical.dbusmenu at the window's
// org_kde_kwin_appmenu address (Mutter 0052) or what the window registered
// with com.canonical.AppMenu.Registrar, which the Shell owns in Tablet and
// Mobile only (Qt exports its menu, and hides its menubar, only while that
// name has an owner; Desktop has no menu surface, so it stays unowned there).
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {fromDbusmenu, fromGtkMenu, pickSource} from './appMenuModel.js';

const REGISTRAR = 'com.canonical.AppMenu.Registrar';
const REGISTRAR_PATH = '/com/canonical/AppMenu/Registrar';
const REGISTRAR_XML = `<node>
  <interface name="${REGISTRAR}">
    <method name="RegisterWindow">
      <arg type="u" name="windowId" direction="in"/>
      <arg type="o" name="menuObjectPath" direction="in"/>
    </method>
    <method name="UnregisterWindow">
      <arg type="u" name="windowId" direction="in"/>
    </method>
    <method name="GetMenuForWindow">
      <arg type="u" name="windowId" direction="in"/>
      <arg type="s" name="service" direction="out"/>
      <arg type="o" name="menuObjectPath" direction="out"/>
    </method>
    <signal name="WindowRegistered">
      <arg type="u" name="windowId"/>
      <arg type="s" name="service"/>
      <arg type="o" name="menuObjectPath"/>
    </signal>
    <signal name="WindowUnregistered">
      <arg type="u" name="windowId"/>
    </signal>
  </interface>
</node>`;
const DBUSMENU = 'com.canonical.dbusmenu';

const call = (window, name) => typeof window?.[name] === 'function' ? window[name]() : null;

// The X11 window id of an Xwayland or X11 client, when Mutter exposes it.
export function xwindowOf(window) {
    try {
        return call(window, 'get_xwindow') ?? null;
    } catch {
        return null;
    }
}

export class AppMenuRegistrar {
    constructor() {
        this._windows = new Map(); // window id -> {service, path}
        this._watches = new Map(); // unique name -> watch id
        this._listeners = new Set();
        this.owned = false;
        this._object = Gio.DBusExportedObject.wrapJSObject(REGISTRAR_XML, this);
        this._owner = 0;
    }

    // Exported and owned only while Tablet or Mobile is on.
    setOwned(owned) {
        if (owned === Boolean(this._owner)) return;
        if (!owned) {
            Gio.bus_unown_name(this._owner);
            this._owner = 0;
            this.owned = false;
            this._object.unexport();
            return;
        }
        try {
            this._object.export(Gio.DBus.session, REGISTRAR_PATH);
        } catch (error) {
            console.warn(`AppMenu Registrar not exported: ${error.message}`);
            return;
        }
        this._owner = Gio.bus_own_name_on_connection(Gio.DBus.session, REGISTRAR,
            Gio.BusNameOwnerFlags.REPLACE, () => {
                this.owned = true;
            }, () => {
                this.owned = false;
            });
    }

    RegisterWindowAsync([windowId, path], invocation) {
        const service = invocation.get_sender();
        this._windows.set(windowId, {service, path});
        if (service && !this._watches.has(service)) {
            this._watches.set(service, Gio.bus_watch_name_on_connection(Gio.DBus.session, service,
                Gio.BusNameWatcherFlags.NONE, null, () => this._vanished(service)));
        }
        invocation.return_value(null);
        this._object.emit_signal('WindowRegistered', new GLib.Variant('(uso)', [windowId, service, path]));
        this._notify();
    }

    UnregisterWindowAsync([windowId], invocation) {
        this._drop(windowId);
        invocation.return_value(null);
    }

    GetMenuForWindowAsync([windowId], invocation) {
        const entry = this._windows.get(windowId);
        if (!entry) {
            invocation.return_dbus_error('com.canonical.AppMenu.Registrar.Error.WindowNotFound',
                `No menu for window ${windowId}`);
            return;
        }
        invocation.return_value(new GLib.Variant('(so)', [entry.service, entry.path]));
    }

    _drop(windowId) {
        if (!this._windows.delete(windowId)) return;
        this._object.emit_signal('WindowUnregistered', new GLib.Variant('(u)', [windowId]));
        this._notify();
    }

    _vanished(service) {
        const watch = this._watches.get(service);
        if (watch) Gio.bus_unwatch_name(watch);
        this._watches.delete(service);
        for (const [id, entry] of [...this._windows])
            if (entry.service === service) this._drop(id);
    }

    _notify() {
        for (const listener of this._listeners) listener();
    }

    connectChanged(listener) {
        this._listeners.add(listener);
        return () => this._listeners.delete(listener);
    }

    lookup(window) {
        const xid = xwindowOf(window);
        return xid ? this._windows.get(xid) ?? null : null;
    }

    get count() {
        return this._windows.size;
    }

    destroy() {
        for (const watch of this._watches.values()) Gio.bus_unwatch_name(watch);
        this._watches.clear();
        this._windows.clear();
        this._listeners.clear();
        this.setOwned(false);
        this._object = null;
    }
}

// Where a window's menus are: GTK paths, else a DBusMenu address.
export function windowMenuAddress(window, registrar) {
    const registered = registrar?.lookup(window);
    return pickSource({
        gtkName: call(window, 'get_gtk_unique_bus_name'),
        menubar: call(window, 'get_gtk_menubar_object_path'),
        appMenu: call(window, 'get_gtk_app_menu_object_path'),
        dbusName: call(window, 'get_appmenu_service_name') ?? registered?.service ?? null,
        dbusPath: call(window, 'get_appmenu_object_path') ?? registered?.path ?? null,
    });
}

// Shared shape: tree (normalised nodes), changed() callback, activate(node),
// prepare(node) before a submenu shows, destroy().
class Source {
    constructor(onChanged) {
        this.tree = [];
        this._onChanged = onChanged;
        this._queued = 0;
        this._destroyed = false;
    }

    _queue(delay = 30) {
        if (this._queued || this._destroyed) return;
        this._queued = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delay, () => {
            this._queued = 0;
            if (!this._destroyed) this._reload();
            return GLib.SOURCE_REMOVE;
        });
    }

    _publish(tree) {
        if (this._destroyed) return;
        this.tree = tree;
        this._onChanged?.(this);
    }

    prepare() {}

    destroy() {
        this._destroyed = true;
        if (this._queued) GLib.source_remove(this._queued);
        this._queued = 0;
        this._onChanged = null;
    }
}

export class GtkMenuSource extends Source {
    constructor({name, path}, window, onChanged) {
        super(onChanged);
        this.kind = 'gtk';
        const connection = Gio.DBus.session;
        this._groups = new Map();
        this._groupSignals = [];
        const paths = {app: call(window, 'get_gtk_application_object_path'),
            win: call(window, 'get_gtk_window_object_path'), unity: path};
        for (const [prefix, objectPath] of Object.entries(paths)) {
            if (!objectPath) continue;
            const group = Gio.DBusActionGroup.get(connection, name, objectPath);
            this._groups.set(prefix, group);
            for (const signal of ['action-added', 'action-removed', 'action-enabled-changed', 'action-state-changed'])
                this._groupSignals.push([group, group.connect(signal, () => this._queue())]);
            group.list_actions(); // starts the describe-all
        }
        this._menu = Gio.DBusMenuModel.get(connection, name, path);
        this._models = [];
        this._reload();
    }

    _actionInfo(name) {
        const dot = name.indexOf('.');
        const group = this._groups.get(name.slice(0, dot));
        const action = name.slice(dot + 1);
        if (!group || !group.has_action(action)) return null;
        return {enabled: group.get_action_enabled(action), state: group.get_action_state(action)?.recursiveUnpack()};
    }

    _read(model, depth = 0) {
        if (!this._models.includes(model)) {
            this._models.push(model);
            model._lumaChanged = model.connect('items-changed', () => this._queue());
        }
        const items = [];
        const n = model.get_n_items();
        for (let i = 0; i < n; i++) {
            const value = key => model.get_item_attribute_value(i, key, null)?.recursiveUnpack();
            const section = model.get_item_link(i, 'section');
            const submenu = model.get_item_link(i, 'submenu');
            const item = {label: value('label'), action: value('action'), target: value('target'),
                accel: value('accel'), hiddenWhen: value('hidden-when')};
            if (depth < 8 && section) item.section = this._read(section, depth + 1);
            if (depth < 8 && submenu) item.submenu = this._read(submenu, depth + 1);
            items.push(item);
        }
        return items;
    }

    _reload() {
        const raw = this._read(this._menu);
        this._publish(fromGtkMenu(raw, name => this._actionInfo(name)));
    }

    activate(node) {
        const {action, target} = node.ref ?? {};
        if (!action) return;
        const dot = action.indexOf('.');
        const group = this._groups.get(action.slice(0, dot));
        const name = action.slice(dot + 1);
        if (!group?.has_action(name)) return;
        let parameter = null;
        if (target !== null && target !== undefined) {
            const type = group.get_action_parameter_type(name);
            parameter = type ? new GLib.Variant(type.dup_string(), target) : null;
        }
        group.activate_action(name, parameter);
    }

    destroy() {
        for (const [object, id] of this._groupSignals) object.disconnect(id);
        this._groupSignals = [];
        for (const model of this._models) model.disconnect(model._lumaChanged);
        this._models = [];
        super.destroy();
    }
}

export class DbusMenuSource extends Source {
    constructor({name, path}, onChanged) {
        super(onChanged);
        this.kind = 'dbusmenu';
        this._name = name;
        this._path = path;
        this._cancellable = new Gio.Cancellable();
        this._signal = Gio.DBus.session.signal_subscribe(name, DBUSMENU, null, path, null,
            Gio.DBusSignalFlags.NONE, (_c, _s, _p, _i, signal) => {
                if (signal === 'LayoutUpdated' || signal === 'ItemsPropertiesUpdated') this._queue(50);
            });
        this._call('AboutToShow', new GLib.Variant('(i)', [0]), () => this._reload());
    }

    _call(method, parameters, done = null, replyType = null) {
        Gio.DBus.session.call(this._name, this._path, DBUSMENU, method, parameters,
            replyType ? new GLib.VariantType(replyType) : null, Gio.DBusCallFlags.NONE, 2000,
            this._cancellable, (connection, result) => {
                let reply = null;
                try {
                    reply = connection.call_finish(result);
                } catch (error) {
                    if (error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED)) return;
                }
                if (!this._destroyed) done?.(reply);
            });
    }

    _reload() {
        this._call('GetLayout', new GLib.Variant('(iias)', [0, -1, []]), reply => {
            if (!reply) return;
            const [, layout] = reply.recursiveUnpack();
            this._publish(fromDbusmenu(layout));
            // Qt and others fill menus when they are about to show: ask for
            // the top level once, and read again if anything changed.
            if (!this._primed) {
                this._primed = true;
                for (const node of this.tree.filter(node => node.children)) this.prepare(node);
            }
        }, '(u(ia{sv}av))');
    }

    prepare(node) {
        if (node.ref?.id === undefined) return;
        this._call('AboutToShow', new GLib.Variant('(i)', [node.ref.id]), reply => {
            if (reply?.deep_unpack()[0]) this._queue(10);
        });
    }

    activate(node) {
        if (node.ref?.id === undefined) return;
        this._call('Event', new GLib.Variant('(isvu)', [node.ref.id, 'clicked',
            new GLib.Variant('i', 0), global.get_current_time()]));
    }

    destroy() {
        this._cancellable.cancel();
        if (this._signal) Gio.DBus.session.signal_unsubscribe(this._signal);
        this._signal = 0;
        super.destroy();
    }
}

export function createMenuSource(window, registrar, onChanged) {
    const address = windowMenuAddress(window, registrar);
    if (!address) return null;
    return address.kind === 'gtk'
        ? new GtkMenuSource(address, window, onChanged)
        : new DbusMenuSource(address, onChanged);
}
