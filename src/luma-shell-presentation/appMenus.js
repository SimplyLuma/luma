// SPDX-License-Identifier: GPL-2.0-or-later
// ADR-058: window controls and app menus on a tablet or a phone.
// - No window buttons: button-layout ':' is the shell-state service's
//   (presentation-button-layout). The Shell sets Mutter's handheld windows
//   (0051: client maximize ignored, gtk-shell-shows-menubar) and, for X11
//   GTK, the xsettings override Gtk/ShellShowsMenubar, restored on Desktop
//   (also after a crash).
// - The app chip in the status bar, after the time, opens the app drawer:
//   the places drawer's shape from the left, with the application's
//   exported menus (appMenuSources.js) and the system's actions.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Graphene from 'gi://Graphene';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {gettext as _} from 'gettext';
import {appFormat, closesDrawer, drawerSubtitle, drawerWidth, enterHandheldOverrides, leaveHandheldOverrides,
    MENUBAR_OVERRIDE, nodeAt, noMenuLine, searchMenus} from './appMenuModel.js';
import {AppMenuRegistrar, createMenuSource} from './appMenuSources.js';

const OPEN_MS = 380;
const CLOSE_MS = 220;
const SAVED_KEY = 'presentation-menubar-override';
const XSETTINGS_SCHEMA = 'org.gnome.settings-daemon.plugins.xsettings';
const MENU_PROPERTIES = ['gtk-unique-bus-name', 'gtk-menubar-object-path', 'gtk-app-menu-object-path',
    'appmenu-service-name', 'appmenu-object-path'];

const icon = (name, styleClass = null) => new St.Icon({icon_name: `luma-app-menu-${name}-symbolic`,
    style_class: styleClass, y_align: Clutter.ActorAlign.CENTER});

function settingsFor(schemaId, key) {
    const schema = Gio.SettingsSchemaSource.get_default()?.lookup(schemaId, true);
    return schema?.has_key(key) ? new Gio.Settings({settings_schema: schema}) : null;
}

export function appForWindow(window) {
    return window ? Shell.WindowTracker.get_default().get_window_app(window) : null;
}

function formatOf(app) {
    const info = app?.get_app_info?.();
    if (!info?.get_string) return null;
    const keys = {};
    for (const key of ['X-Flatpak', 'X-SnapInstanceName', 'X-AppImage-Version', 'X-AppImage-Name', 'X-Luma-Android-Package'])
        keys[key] = info.get_string(key);
    return appFormat(keys);
}

// The app's page in Settings › Apps, with its permissions.
export function openAppInfo(app) {
    const settings = Shell.AppSystem.get_default().lookup_app('org.gnome.Settings.desktop');
    const id = app?.get_id()?.replace(/\.desktop$/, '') ?? '';
    const param = new GLib.Variant('av', [new GLib.Variant('(sav)',
        ['applications', id ? [new GLib.Variant('s', id)] : []])]);
    settings?.activate_action('launch-panel', param, 0, -1, null)?.catch?.(error =>
        console.warn(`App info: ${error.message}`));
}

// Mutter's handheld windows and the X11 menubar override.
export class HandheldWindowSettings {
    constructor(state) {
        this._state = state?.settings_schema?.has_key(SAVED_KEY) ? state : null;
        this._xsettings = settingsFor(XSETTINGS_SCHEMA, 'overrides');
        this.handheld = null;
    }

    _overrides() {
        const overrides = {...this._xsettings.get_value('overrides').deep_unpack()};
        if (MENUBAR_OVERRIDE in overrides) overrides[MENUBAR_OVERRIDE] = overrides[MENUBAR_OVERRIDE].unpack();
        return overrides;
    }

    _write(overrides) {
        const value = {};
        for (const [name, v] of Object.entries(overrides))
            value[name] = v instanceof GLib.Variant ? v : new GLib.Variant('i', v);
        const variant = new GLib.Variant('a{sv}', value);
        if (!variant.equal(this._xsettings.get_value('overrides'))) this._xsettings.set_value('overrides', variant);
    }

    set(handheld) {
        if (typeof global.display.set_handheld_windows === 'function') global.display.set_handheld_windows(handheld);
        this.handheld = handheld;
        if (!this._xsettings || !this._state) return;
        const saved = this._state.get_value(SAVED_KEY).get_maybe()?.unpack() ?? null;
        if (handheld) {
            const next = enterHandheldOverrides(saved, this._overrides());
            // Record ownership before writing, as the button layout does.
            if (next.saved !== saved) this._state.set_value(SAVED_KEY, new GLib.Variant('mi', next.saved));
            this._write(next.overrides);
        } else {
            const restored = leaveHandheldOverrides(saved, this._overrides());
            if (!restored) return;
            this._write(restored);
            this._state.reset(SAVED_KEY);
        }
    }
}

// The drawer: the places drawer's shape (left, full height, scrim), above
// the windows and below the status bar.
class AppDrawer {
    constructor(owner, {window = null, app = null, focusMenus = false}) {
        this._owner = owner;
        this.home = owner.home;
        this.window = window;
        this.app = app ?? appForWindow(window);
        this._path = [];
        this._query = '';
        this._closing = false;
        const name = this.app?.get_name() ?? window?.get_title() ?? _('App');
        this._name = name;
        const scale = this.home._scale ?? 1;
        const monitor = Main.layoutManager.primaryMonitor;
        this._light = owner.lightSurface();

        this.actor = new St.Widget({reactive: true, can_focus: true, accessible_role: Atk.Role.DIALOG,
            x: monitor.x, y: monitor.y, width: monitor.width, height: monitor.height});
        this.actor.accessible_name = name;
        this._scrim = new St.Widget({style_class: 'luma-app-drawer-scrim', width: monitor.width, height: monitor.height,
            opacity: 0});
        this.actor.add_child(this._scrim);
        const width = drawerWidth(this.home.mode, monitor.width / scale) * scale;
        this.panel = new St.BoxLayout({style_class: `luma-app-drawer${this._light ? ' light' : ''}`,
            orientation: Clutter.Orientation.VERTICAL, reactive: true, width, height: monitor.height});
        this.actor.add_child(this.panel);
        Main.layoutManager.addChrome(this.actor, {affectsStruts: false, trackFullscreen: false});
        this.home.stackDrawer?.(this.actor);

        const header = new St.BoxLayout({style_class: 'luma-app-drawer-header'});
        header.add_child(this.app?.create_icon_texture(40) ?? new St.Icon({icon_name: 'application-x-executable', icon_size: 40}));
        const titles = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, y_align: Clutter.ActorAlign.CENTER, x_expand: true});
        titles.add_child(new St.Label({text: name, style_class: 'luma-app-drawer-name'}));
        this._sub = new St.Label({style_class: 'luma-app-drawer-sub'});
        this._sub.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        titles.add_child(this._sub);
        header.add_child(titles);
        this.panel.add_child(header);

        this._search = new St.Entry({style_class: 'luma-app-drawer-search', can_focus: true,
            hint_text: _('Search %s’s menus').format(name), primary_icon: icon('search'), visible: false});
        this._search.clutter_text.connect('text-changed', () => {
            this._query = this._search.get_text();
            this._render();
        });
        this.panel.add_child(this._search);

        this._scroll = new St.ScrollView({style_class: 'luma-app-drawer-scroll', x_expand: true, y_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC, overlay_scrollbars: true});
        this._list = new St.BoxLayout({style_class: 'luma-app-drawer-list', orientation: Clutter.Orientation.VERTICAL, x_expand: true});
        this._scroll.set_child(this._list);
        this.panel.add_child(this._scroll);
        this._actions = new St.BoxLayout({style_class: 'luma-app-drawer-actions'});
        // Equal-width system actions (SPEC: flex 1 each).
        this._actions.layout_manager.homogeneous = true;
        this.panel.add_child(this._actions);
        this._buildActions();

        this.actor.connect('button-press-event', (_a, event) => this._outside(event));
        this.actor.connect('touch-event', (_a, event) => event.type() === Clutter.EventType.TOUCH_BEGIN ? this._outside(event) : Clutter.EVENT_PROPAGATE);
        this.actor.connect('key-press-event', (_a, event) => this._key(event));
        this._swipe = new Clutter.PanGesture({min_n_points: 1, max_n_points: 1, pan_axis: Clutter.PanAxis.X});
        this._swipe.set_begin_threshold(12);
        this._swipe.connect('pan-update', gesture => {
            this.panel.translation_x = Math.min(0, gesture.get_accumulated_delta().get_x());
        });
        this._swipe.connect('end', gesture => {
            if (gesture.get_accumulated_delta().get_x() < -Math.min(96 * scale, this.panel.width / 4)) this.close();
            else this.panel.ease({translation_x: 0, duration: 200, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        });
        this._swipe.connect('cancel', () => { this.panel.translation_x = 0; });
        this.panel.add_action(this._swipe);

        this._grab = Main.pushModal(this.actor, {actionMode: Shell.ActionMode.POPUP});
        this.setSource(owner.sourceFor(window));
        this._render();
        this._animateIn();
        const first = focusMenus ? this._list.get_children().find(child => child.can_focus) : null;
        (first ?? this.actor).grab_key_focus();
    }

    get light() {
        return this._light;
    }

    setSource(source) {
        this.source = source;
        this._render();
    }

    _exported() {
        return Boolean(this.source?.tree?.length);
    }

    _animateIn() {
        if (!St.Settings.get().enable_animations) {
            this._scrim.opacity = 255;
            return;
        }
        this._scrim.ease({opacity: 255, duration: OPEN_MS, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        // phdrawer .38s cubic-bezier(.3, 1.1, .4, 1)
        const transition = new Clutter.PropertyTransition({property_name: 'translation-x', duration: OPEN_MS,
            remove_on_complete: true});
        transition.set_from(-1.04 * this.panel.width);
        transition.set_to(0);
        transition.set_cubic_bezier_progress(new Graphene.Point({x: 0.3, y: 1.1}), new Graphene.Point({x: 0.4, y: 1}));
        this.panel.add_transition('luma-phdrawer', transition);
        this.panel.translation_x = 0;
    }

    _outside(event) {
        const [x, y] = event.get_coords();
        const [px, py] = this.panel.get_transformed_position();
        const [pw, ph] = this.panel.get_transformed_size();
        if (x >= px && x < px + pw && y >= py && y < py + ph) return Clutter.EVENT_PROPAGATE;
        this.close();
        return Clutter.EVENT_STOP;
    }

    _key(event) {
        const symbol = event.get_key_symbol();
        if (symbol === Clutter.KEY_Escape) {
            this.close();
            return Clutter.EVENT_STOP;
        }
        const focus = global.stage.get_key_focus();
        const inSearch = focus === this._search.clutter_text;
        if (!inSearch && (symbol === Clutter.KEY_Left || symbol === Clutter.KEY_BackSpace) && this._path.length) {
            this._back();
            return Clutter.EVENT_STOP;
        }
        if (symbol === Clutter.KEY_Down || symbol === Clutter.KEY_Up || symbol === Clutter.KEY_Tab) {
            const direction = symbol === Clutter.KEY_Up ? St.DirectionType.UP : St.DirectionType.DOWN;
            const from = this.panel.contains(focus) ? focus : null;
            if (!this.panel.navigate_focus(from, direction, false) && !from)
                this.panel.navigate_focus(null, St.DirectionType.TAB_FORWARD, false);
            return Clutter.EVENT_STOP;
        }
        if (symbol === Clutter.KEY_Right && focus?._luma_node?.children) {
            this._enter(focus._luma_node);
            return Clutter.EVENT_STOP;
        }
        // Typing starts the search.
        const unicode = event.get_key_unicode();
        if (!inSearch && this._search.visible && unicode && unicode.length === 1 && unicode >= ' ' &&
            !(event.get_state() & (Clutter.ModifierType.CONTROL_MASK | Clutter.ModifierType.MOD1_MASK))) {
            this._path = [];
            this._search.grab_key_focus();
            this._search.set_text(this._search.get_text() + unicode);
            this._search.clutter_text.set_cursor_position(-1);
            return Clutter.EVENT_STOP;
        }
        return Clutter.EVENT_PROPAGATE;
    }

    _buildActions() {
        this._actions.destroy_all_children();
        const add = (iconName, label, callback) => {
            const button = new St.Button({style_class: 'luma-app-drawer-action', can_focus: true, x_expand: true,
                accessible_name: label});
            const box = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL,
                x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER});
            box.add_child(icon(iconName));
            box.add_child(new St.Label({text: label, x_align: Clutter.ActorAlign.CENTER}));
            button.set_child(box);
            button.connect('clicked', callback);
            this._actions.add_child(button);
            return button;
        };
        const window = this.window;
        if (window)
            this._closeButton = add('x', _('Close'), () => {
                this.close();
                window.delete(global.get_current_time());
            });
        const tasks = this.home._tasks;
        if (this.home.mode === 'tablet' && tasks?.enabled) {
            const group = window ? tasks.groupFor(window) : null;
            if (group?.left && group?.right) {
                add('columns-2', _('Back to full screen'), () => { this.close(); tasks.fill(window); });
            } else {
                add('columns-2', _('Beside…'), () => {
                    this.close();
                    if (window) tasks.place(window, 'left', null);
                    else if (this.app) tasks.launchAt(this.app.get_app_info(), 'right');
                });
            }
        }
        add('info', _('App info'), () => { this.close(); openAppInfo(this.app); });
    }

    _row(node, {path = '', onActivate}) {
        const row = new St.Button({style_class: 'luma-app-menu-row', can_focus: node.enabled, reactive: node.enabled,
            x_expand: true, accessible_name: node.label});
        if (!node.enabled) row.add_style_pseudo_class('insensitive');
        if (node.toggle) row.accessible_role = node.toggle === 'radio' ? Atk.Role.RADIO_MENU_ITEM : Atk.Role.CHECK_MENU_ITEM;
        if (node.toggle && node.on) row.add_accessible_state(Atk.StateType.CHECKED);
        row._luma_node = node;
        const box = new St.BoxLayout({x_expand: true});
        if (node.toggle && node.on) box.add_child(icon('check', 'luma-app-menu-check'));
        const label = new St.Label({text: node.label, x_expand: true, y_align: Clutter.ActorAlign.CENTER});
        label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        box.add_child(label);
        if (path) box.add_child(new St.Label({text: path, style_class: 'luma-app-menu-path', y_align: Clutter.ActorAlign.CENTER}));
        else if (node.accel) box.add_child(new St.Label({text: node.accel, style_class: 'luma-app-menu-accel', y_align: Clutter.ActorAlign.CENTER}));
        if (node.children) box.add_child(icon('chevron-right', 'luma-app-menu-chevron'));
        row.set_child(box);
        row.connect('clicked', () => onActivate(node));
        return row;
    }

    _enter(node) {
        if (!node.enabled) return;
        this._path.push(node.label);
        this.source?.prepare(node);
        this._render(true);
    }

    _back() {
        this._path.pop();
        this._render(true);
    }

    _activate(node) {
        if (node.children) {
            this._enter(node);
            return;
        }
        this.source?.activate(node);
        if (closesDrawer(node)) {
            this.close();
            return;
        }
        // Toggles flip in place; the app's own update follows.
        if (node.toggle === 'radio') {
            const siblings = (this._path.length ? nodeAt(this.source.tree, this._path)?.children : this.source.tree) ?? [];
            for (const sibling of siblings.filter(s => s.toggle === 'radio')) sibling.on = false;
            node.on = true;
        } else {
            node.on = !node.on;
        }
        this._render(true);
    }

    _render(keepFocus = false) {
        if (!this._list || this._closing) return;
        const focusedLabel = keepFocus ? global.stage.get_key_focus()?._luma_node?.label : null;
        this._list.destroy_all_children();
        const exported = this._exported();
        this._sub.text = drawerSubtitle(formatOf(this.app), exported);
        this._search.visible = exported && !this._path.length;
        const tree = this.source?.tree ?? [];
        if (this._path.length && !nodeAt(tree, this._path)) this._path = [];
        if (exported && this._query.trim() && !this._path.length) {
            for (const {node, path} of searchMenus(tree, this._query))
                this._list.add_child(this._row(node, {path, onActivate: n => this._activate(n)}));
        } else if (exported) {
            let nodes = tree;
            if (this._path.length) {
                const parent = nodeAt(tree, this._path);
                nodes = parent.children;
                const head = new St.BoxLayout({style_class: 'luma-app-menu-subhead'});
                const back = new St.Button({style_class: 'luma-app-menu-back', can_focus: true,
                    accessible_name: _('Back to %s’s menus').format(this._name), child: icon('chevron-left')});
                back.connect('clicked', () => this._back());
                head.add_child(back);
                head.add_child(new St.Label({text: parent.label, style_class: 'luma-app-menu-subtitle',
                    y_align: Clutter.ActorAlign.CENTER}));
                this._list.add_child(head);
                if (!keepFocus || !focusedLabel) back.grab_key_focus();
            }
            for (const node of nodes) {
                if (node.separator) this._list.add_child(new St.Widget({style_class: 'luma-app-menu-gap'}));
                else this._list.add_child(this._row(node, {onActivate: n => this._activate(n)}));
            }
        } else {
            const none = new St.BoxLayout({style_class: 'luma-app-menu-none'});
            none.add_child(icon('app-window'));
            const line = new St.Label({text: noMenuLine(this._name, this._owner.menuSide(this.window)), x_expand: true});
            line.clutter_text.line_wrap = true;
            line.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
            none.add_child(line);
            this._list.add_child(none);
        }
        if (focusedLabel) {
            const again = this._list.get_children().find(child => child._luma_node?.label === focusedLabel && child.can_focus);
            again?.grab_key_focus();
        }
    }

    // Test and capture hooks: what the drawer shows now.
    describe() {
        return {
            path: [...this._path], search: this._search.visible, query: this._query,
            rows: this._list.get_children().map(child => child._luma_node
                ? {label: child._luma_node.label, accel: child._luma_node.accel, enabled: child._luma_node.enabled,
                    toggle: child._luma_node.toggle, on: child._luma_node.on, submenu: Boolean(child._luma_node.children)}
                : {kind: child.style_class}),
            actions: this._actions.get_children().map(child => child.accessible_name),
            subtitle: this._sub.text,
        };
    }

    close() {
        if (this._closing) return;
        this._closing = true;
        if (this._grab) Main.popModal(this._grab);
        this._grab = null;
        this._owner._drawerClosed(this);
        const done = () => {
            Main.layoutManager.removeChrome(this.actor);
            this.actor.destroy();
            // The gesture strip goes back above the on-screen keyboard.
            this.home._syncGestureVisibility?.();
        };
        if (!St.Settings.get().enable_animations) {
            done();
            return;
        }
        this._scrim.ease({opacity: 0, duration: CLOSE_MS, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        this.panel.ease({translation_x: -1.04 * this.panel.width, duration: CLOSE_MS,
            mode: Clutter.AnimationMode.EASE_IN_CUBIC, onStopped: done});
    }
}

export class HandheldAppMenus {
    constructor(home) {
        this.home = home;
        this._stylesheet = Gio.File.new_for_uri(GLib.uri_resolve_relative(import.meta.url, 'appMenus.css', GLib.UriFlags.NONE));
        St.ThemeContext.get_for_stage(global.stage).get_theme().load_stylesheet(this._stylesheet);
        this.registrar = new AppMenuRegistrar();
        this._registrarChanged = this.registrar.connectChanged(() => this._bindSource(this._sourceWindow, true));
        this.settings = new HandheldWindowSettings(home._settings);
        this.drawer = null;
        this.source = null;
        this._sourceWindow = null;
        this._windowSignals = [];

        // The chip: the full status height over its width + 8 px each side.
        this.chip = new St.BoxLayout({style_class: 'luma-app-chip', y_align: Clutter.ActorAlign.CENTER});
        this._chipIcon = new St.Bin({y_align: Clutter.ActorAlign.CENTER});
        this._chipName = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        this._chipName.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this.chip.add_child(this._chipIcon);
        this.chip.add_child(this._chipName);
        this.chip.add_child(icon('chevron-down', 'luma-app-chip-chevron'));
        this.chipTarget = new St.Button({style_class: 'luma-app-chip-target', can_focus: true, reactive: true,
            y_align: Clutter.ActorAlign.FILL, x_expand: false, visible: false, child: this.chip,
            style: 'padding: 0 8px; background-color: transparent; border: 0; box-shadow: none;'});
        this.chipTarget.connect('clicked', () => this.toggle());
        home._status.insert_child_above(this.chipTarget, home._clockButton);

        this._accelerator = 0;
        this._acceleratorSignal = global.display.connect('accelerator-activated', (_d, action) => {
            if (action && action === this._accelerator) this.openFocused({focusMenus: true});
        });
    }

    lightSurface() {
        const treatment = this.home._settings.get_user_value('surface-treatment')?.deep_unpack();
        return treatment ? treatment === 'light' : this.home._state?.appearance !== 'prefer-dark';
    }

    // Mode changes: tablet/mobile on, desktop (and TV) off.
    setHandheld(handheld) {
        if (this.settings.handheld !== handheld) this.settings.set(handheld);
        this.registrar.setOwned(handheld);
        if (handheld && !this._accelerator) {
            this._accelerator = global.display.grab_accelerator('F10', Meta.KeyBindingFlags.NONE);
            if (this._accelerator)
                Main.wm.allowKeybinding(Meta.external_binding_name_for_action(this._accelerator), Shell.ActionMode.NORMAL);
        } else if (!handheld && this._accelerator) {
            global.display.ungrab_accelerator(this._accelerator);
            this._accelerator = 0;
        }
        this._hookWindowMenu(handheld);
        if (!handheld) this.close();
        this.sync();
    }

    // The Shell's window menu (Alt+Space, a titlebar right-click) opens the
    // app drawer in Tablet and Mobile.
    _hookWindowMenu(handheld) {
        const manager = Main.wm?._windowMenuManager;
        if (!manager) return;
        if (handheld && !this._windowMenu) {
            this._windowMenu = manager.showWindowMenuForWindow;
            manager.showWindowMenuForWindow = window => this.open({window});
        } else if (!handheld && this._windowMenu) {
            manager.showWindowMenuForWindow = this._windowMenu;
            this._windowMenu = null;
        }
    }

    get handheld() {
        return this.home.mode === 'tablet' || this.home.mode === 'mobile';
    }

    _chipShown() {
        const home = this.home;
        return this.handheld && Boolean(home._statusWindow) && !home._home.visible && !home._tasks?._overlay &&
            !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter && Boolean(appForWindow(home._statusWindow));
    }

    sync() {
        if (!this.chipTarget) return;
        const window = this.handheld ? this.home._statusWindow : null;
        this._bindSource(window);
        const shown = this._chipShown();
        this.chipTarget.visible = shown;
        if (!shown) return;
        const app = appForWindow(window);
        const phone = this.home.mode === 'mobile';
        if (this._chipApp !== app) {
            this._chipApp = app;
            this._chipIcon.set_child(app.create_icon_texture(18));
            this._chipName.text = app.get_name();
        }
        this.chipTarget.accessible_name = _('%s: menus and window').format(app.get_name());
        // The target's 8 px sides are hit area only: the chip itself sits
        // the status bar's 10 px gap and its own 2 px margin after the time
        // (mockups/app-menus .mn-sb gap, .mn-chip margin-left).
        this.chipTarget.translation_x = -6 * (this.home._scale ?? 1);
        this._chipName.visible = !phone;
        this.chip[phone ? 'add_style_class_name' : 'remove_style_class_name']('phone');
        this.updateInk();
    }

    updateInk() {
        if (!this.chip) return;
        this.chip[this.home._statusInk === 'dark' ? 'add_style_class_name' : 'remove_style_class_name']('light');
    }

    // Keeps the focused window's menus read while it is focused, so the
    // drawer opens on what the app exports now.
    _bindSource(window, force = false) {
        if (window === this._sourceWindow && !force) return;
        for (const [object, id] of this._windowSignals) object.disconnect(id);
        this._windowSignals = [];
        this.source?.destroy();
        this.source = null;
        this._sourceWindow = window ?? null;
        if (!window) return;
        this.source = createMenuSource(window, this.registrar, () => this._sourceChanged());
        for (const property of MENU_PROPERTIES) {
            const getter = `get_${property.replace(/-/g, '_')}`;
            if (typeof window[getter] === 'function')
                this._windowSignals.push([window, window.connect(`notify::${property}`, () => this._bindSource(window, true))]);
        }
        this._windowSignals.push([window, window.connect('unmanaged', () => this._bindSource(null))]);
        if (this.drawer?.window === window) this.drawer.setSource(this.source);
    }

    _sourceChanged() {
        if (this.drawer && this.drawer.source === this.source) this.drawer.setSource(this.source);
    }

    sourceFor(window) {
        if (!window) return null;
        if (window === this._sourceWindow) return this.source;
        // Another app's window (from the dock or the switcher): read it for
        // as long as its drawer is open.
        this._otherSource?.destroy();
        this._otherSource = createMenuSource(window, this.registrar, source => this.drawer?.setSource(source));
        return this._otherSource;
    }

    // Which side of its header the window keeps its own menu on; Luma cannot
    // read another toolkit's header, so it is not known.
    // Where an app that exports no menus keeps its own: a GTK window that
    // draws its own header bar has its primary menu at the top right (GNOME
    // HIG). Other toolkits and server-decorated windows: not known.
    menuSide(window) {
        return window && !window.decorated && window.get_gtk_unique_bus_name?.() ? 'right' : null;
    }

    get isOpen() {
        return Boolean(this.drawer);
    }

    open({window = null, app = null, focusMenus = false} = {}) {
        if (Main.sessionMode.isLocked || Main.sessionMode.isGreeter || !this.handheld) return null;
        if (!window && app) {
            const windows = app.get_windows().filter(w => this.home._windows.has(w));
            window = windows[0] ?? null;
        }
        if (!window && !app) return null;
        this.close(false);
        this.drawer = new AppDrawer(this, {window, app, focusMenus});
        this.chip.add_style_pseudo_class('checked');
        this.home._updateStatusStyle();
        return this.drawer;
    }

    openFocused({focusMenus = false} = {}) {
        return this._chipShown() ? this.open({window: this.home._statusWindow, focusMenus}) : null;
    }

    toggle() {
        if (this.drawer) this.close();
        else this.openFocused();
    }

    close() {
        this.drawer?.close();
    }

    _drawerClosed(drawer) {
        if (this.drawer !== drawer) return;
        this.drawer = null;
        this._otherSource?.destroy();
        this._otherSource = null;
        this.chip?.remove_style_pseudo_class('checked');
        this.home._updateStatusStyle();
    }

    // Long-press on a Home dock icon or a switcher card where nothing else
    // owns the press (Mobile; Tablet's drags call hold from attachDrag).
    attachHold(actor, callback) {
        const hold = new Clutter.LongPressGesture({name: 'LumaAppHold'});
        hold.connect('recognize', () => callback());
        actor.add_action(hold);
        return hold;
    }

    destroy() {
        this.close();
        this._hookWindowMenu(false);
        if (this._accelerator) global.display.ungrab_accelerator(this._accelerator);
        this._accelerator = 0;
        global.display.disconnect(this._acceleratorSignal);
        this._bindSource(null);
        this._registrarChanged?.();
        this.registrar.destroy();
        this.chipTarget.destroy();
        this.chipTarget = null;
        this.chip = null;
        St.ThemeContext.get_for_stage(global.stage).get_theme().unload_stylesheet(this._stylesheet);
    }
}
