// SPDX-License-Identifier: Apache-2.0
// TV posture: the shell's TV presentation. The shared state service owns the
// posture (luma-shell-state `posture`); Presentation hands it here. While it
// is active this owns the screen: the TV home (Home, Apps, Search), apps full
// screen without chrome, and no overview, dock, panel or desktop gestures.
// Every length comes from tvTokens.js in TV units, so any screen size or
// aspect works; nothing here is specific to one device.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GdkPixbuf from 'gi://GdkPixbuf';
import GnomeDesktop from 'gi://GnomeDesktop';
import Graphene from 'gi://Graphene';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Background from 'resource:///org/gnome/shell/ui/background.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {AuthPrompt} from 'resource:///org/gnome/shell/gdm/authPrompt.js';
import {getInputSourceManager} from 'resource:///org/gnome/shell/ui/status/keyboard.js';
import {getNotificationTray} from 'resource:///org/gnome/shell/ui/lumaNotificationBeacon.js';
import {tv as TOKENS} from './tvTokens.js';
import * as MessageTray from 'resource:///org/gnome/shell/ui/messageTray.js';
import {okPress, okRelease, toastParts} from './tvQuickPanelModel.js';
import {TvAppSwitcher, TvItemMenu, appRunning, requestQuit, switcherApp} from './tvAppSwitcher.js';
import {TvDialogs} from './tvDialogs.js';
import {TvInput} from './tvInput.js';
import {TvPointer} from './tvPointer.js';
import {TvScreenEdges} from './tvScreenEdges.js';
import {TvQuickPanel} from './tvQuickPanel.js';
import {TvContinueHero} from 'resource:///org/gnome/shell/ui/lumaTvContinue.js';
import {tileMenu} from './tvAppSwitcherModel.js';
import {declaresTv, edgeColour, flatpakTile, flatpakTv, greetingPart, nearest, remoteAction, repeatAllowed, searchTvApps, tileGrid, tvApps, tvEntry, tvUnit,
    weatherGlyph} from './tvModel.js';
import {gettext as _} from 'gettext';

// The home's backdrop is the desktop wallpaper blurred and dimmed as
// render-tv-backdrop.sh renders the prism: blur sigma 3.7% of the width,
// brightness 0.62, black 0.18 at the top fading out by 30% and black 0.35 at
// the bottom from 55%.
const BACKDROP_SIGMA = 0.037;
const BACKDROP_BRIGHTNESS = 0.62;
const PAGES = ['home', 'apps', 'search'];
// Presses closer than this to the last one belong to the same held OK.
const OK_QUIET_MS = 300;
const iconTheme = new St.IconTheme();

function normalWindow(window) {
    return window && window.get_window_type() === Meta.WindowType.NORMAL &&
        !window.is_override_redirect() && !window.is_skip_taskbar() && !window.get_transient_for();
}

function visibleAppWindows() {
    return global.get_window_actors().map(actor => actor.meta_window)
        .filter(window => normalWindow(window) && !window.minimized && window.showing_on_its_workspace());
}

// The shared TV toast (tokens.toast; Design Center tv/toast.js): bottom centre
// on the safe line in toast material, one at a time (a new one replaces the
// one showing). Parts: lead (an app's tile), title, value (a short figure),
// sub (a quiet line). It rises in over motion.toast_in_ms and leaves after
// motion.toast_ms, or toast_long_ms when it has a sub line to read.
const VALUE_GAP = 14;  // toast.js: the value's margin from the words

export class TvToast {
    constructor(tv) {
        this._tv = tv;
        this.actor = new St.BoxLayout({style_class: 'luma-tv-toast', reactive: false, opacity: 0});
        this._lead = new St.Icon({y_align: Clutter.ActorAlign.CENTER});
        this._text = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, y_align: Clutter.ActorAlign.CENTER});
        this._title = new St.Label();
        this._sub = new St.Label();
        this._value = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        this._text.add_child(this._title);
        this._text.add_child(this._sub);
        [this._lead, this._text, this._value].forEach(child => this.actor.add_child(child));
        // Top chrome: above full-screen apps. It takes no input (a toast says one thing and goes).
        Main.layoutManager.addTopChrome(this.actor);
        this.actor.hide();
        this._timeout = 0;
    }

    show({gicon, title, value = null, sub = null}) {
        const tv = this._tv, {toast: t, motion} = TOKENS, px = v => tv._px(v);
        tv._u = tv._unit();
        const ink = TOKENS.materials.ink, ink3 = TOKENS.materials.ink_3;
        // St has no line-height: the half-leading of v70's 1.45 lines over Figtree's own 1.2 as padding.
        const lead = size => `padding: ${px(size * 0.125)} 0;`;
        // toast.js sizes the box border-box (min_height includes the padding) and sets its words on
        // v70's 1.45 lines; its rim is a shadow outside the box, not a border.
        this.actor.style = `min-height: ${px(t.min_height - 2 * t.padding_y)}; padding: ${px(t.padding_y)} ${px(t.padding_end)} ${px(t.padding_y)} ${px(gicon ? t.padding_start : t.padding_end)};
            spacing: ${px(t.gap)}; border-radius: ${px(t.radius)}; background-color: ${tv._material('toast')};
            box-shadow: 0 ${px(18)} ${px(44)} ${px(-10)} rgba(0,0,0,.55); color: ${ink};`;
        this._lead.visible = Boolean(gicon);
        if (gicon) {
            this._lead.gicon = gicon;
            this._lead.icon_size = Math.round(t.lead * tv._u);
        }
        this._title.text = title;
        this._title.style = `${tv._font(t.title_size, t.title_weight)} color: ${ink}; ${lead(t.title_size)}`;
        this._sub.visible = Boolean(sub);
        this._sub.text = sub ?? '';
        this._sub.style = `${tv._font(t.sub_size, t.sub_weight)} color: ${ink3}; margin-top: ${px(2)}; ${lead(t.sub_size)}`;
        this._value.visible = Boolean(value);
        this._value.text = value ?? '';
        // toast.js: the value's own 14 on top of the gap.
        this._value.style = `${tv._font(t.value_size, t.value_weight)} color: ${ink}; margin-left: ${px(VALUE_GAP)}; ${lead(t.value_size)}`;
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor) return;
        this.actor.show();
        const [, width] = this.actor.get_preferred_width(-1);
        const [, height] = this.actor.get_preferred_height(width);
        const y = monitor.y + monitor.height - t.bottom * tv._u - height;
        this.actor.set_position(Math.round(monitor.x + (monitor.width - width) / 2), Math.round(y));
        this.actor.remove_all_transitions();
        this.actor.translation_y = t.rise * tv._u;
        this.actor.opacity = 0;
        this.actor.ease({translation_y: 0, opacity: 255, duration: motion.toast_in_ms, mode: Clutter.AnimationMode.EASE_OUT_BACK});
        if (this._timeout) GLib.source_remove(this._timeout);
        this._timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, sub ? motion.toast_long_ms : motion.toast_ms, () => {
            this._timeout = 0;
            this.actor?.ease({opacity: 0, duration: 300, mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onComplete: () => this.actor?.hide()});
            return GLib.SOURCE_REMOVE;
        });
    }

    destroy() {
        if (this._timeout) GLib.source_remove(this._timeout);
        this._timeout = 0;
        this.actor?.destroy();
        this.actor = null;
    }
}

export class TvPresentation {
    constructor(presentation) {
        this._presentation = presentation;
        this.active = false;
        this._signals = [];
        this._activeSignals = [];
        this._page = 'home';
        this._focus = {kind: 'tab', index: 0};
        this._query = '';
        this._apps = [];
        this._results = [];
        this._tiles = [];
        this._fullscreened = new Map();
        this._minimizedOnEnter = new Set();
        this._settings = presentation._settings;
        this._tokens = TOKENS;
        // What another device was playing (Continue), for the home's hero.
        this._continue = null;
        this._clock = new GnomeDesktop.WallClock({time_only: true});
        this._appSystem = Shell.AppSystem.get_default();
    }

    // ── posture ───────────────────────────────────────────────────────────

    setActive(active) {
        if (active === this.active || Main.sessionMode.isGreeter) return;
        this.active = active;
        if (active) this._enter();
        else this._leave();
    }

    _enter() {
        this._build();
        Main.shelf?.setPresentationMode?.('tv');
        Main.shelf?._trackWorkArea?.(false);
        if (Main.shelf) Main.layoutManager.setChromeHidden(Main.shelf, true);
        if (Main.stickyDock) Main.layoutManager.setChromeHidden(Main.stickyDock, true);
        Main.layoutManager.panelBox.hide();
        Main.panel.hide();
        Main.layoutManager.setChromeHidden(Main.layoutManager.panelBox, true);
        if (Main.overview.visible) Main.overview.hide();
        // What was open stays open, out of the way; the TV home comes first.
        for (const window of visibleAppWindows()) {
            this._minimizedOnEnter.add(window);
            window.minimize();
        }
        const watch = (object, signal, callback) =>
            this._activeSignals.push([object, object.connect(signal, callback)]);
        watch(global.window_manager, 'map', (_wm, actor) => this._windowShown(actor.meta_window));
        watch(global.window_manager, 'minimize', () => this._queueHomeCheck());
        // The closing window is still mid-effect when the check runs: never count it.
        watch(global.window_manager, 'destroy', (_wm, actor) => this._queueHomeCheck(actor?.meta_window ?? null));
        watch(global.display, 'notify::focus-window', () => {
            const window = global.display.focus_window;
            if (normalWindow(window) && !window.minimized) this._windowShown(window);
        });
        watch(Main.overview, 'showing', () => {
            // Super and the overview's gestures go home on a TV.
            Main.overview.hide();
            this.showHome('home');
        });
        watch(Main.layoutManager, 'monitors-changed', () => this._layout());
        watch(this._clock, 'notify::clock', () => this._tick());
        // An install or update can change a Flatpak's deployed TV keys: read them again.
        this._flatpakTv = new Map();
        watch(this._appSystem, 'installed-changed', () => {
            this._flatpakTv.clear();
            this._loadApps();
        });
        watch(Gio.AppInfoMonitor.get(), 'changed', () => this._loadApps());
        // A running app's tile carries the running light under its name.
        watch(this._appSystem, 'app-state-changed', () => this._syncRunning());
        watch(this._settings, 'changed::reduce-transparency', () => this._restyle());
        // No notification lip on a TV; notifications still arrive and wait. The
        // lip attaches itself lazily and re-shows on each notification, so keep
        // it hidden for as long as the posture lasts.
        this._notificationLip = getNotificationTray();
        const hideLip = () => {
            if (this.active && this._notificationLip?.visible) this._notificationLip.hide();
        };
        watch(this._notificationLip, 'notify::visible', hideLip);
        watch(this._notificationLip, 'parent-set', hideLip);
        hideLip();
        // What would be a banner is the shared TV toast; the notification waits
        // in the quick panel's list, where its actions are.
        this._toast = new TvToast(this);
        const noticeFrom = source => source.connectObject('notification-request-banner',
            (_source, notification) => this._notice(source, notification), this);
        Main.messageTray.getSources().forEach(noticeFrom);
        Main.messageTray.connectObject('source-added', (_tray, source) => noticeFrom(source), this);
        watch(St.Settings.get(), 'notify::high-contrast', () => this._restyle());
        const model = this._presentation._liveWidgets?.model;
        if (model) watch(model, 'changed', () => this._tick());
        this._loadApps();
        this.showHome('home');
        // The quick panel: the TV posture of Quick Options and notifications
        // (tvQuickPanel.js), from the bar's cluster or a long press of Home.
        this._quick = new TvQuickPanel({unit: () => this._unit(), opaque: () => this._opaque(),
            opened: () => this._draw(), closed: origin => this._quickClosed(origin),
            // The cluster never moves: the panel adopts it as its header while open.
            cluster: {take: () => this._now, give: now => this._returnCluster(now)},
            // Leave TV Mode: the same SetPosture('automatic') as Quick Options' mode picker.
            leave: {available: () => this._presentation._state?.posture?.selected === 'tv',
                run: () => this._presentation._call('SetPosture', new GLib.Variant('(s)', ['automatic']),
                    () => this._presentation._refresh())}});
        // Running apps and closing them (tvAppSwitcher.js): Home pressed twice.
        this._switcher = new TvAppSwitcher({unit: () => this._unit(), opaque: () => this._opaque(),
            host: () => ({parent: this._home, below: this._track}),
            tile: (shellApp, width, height) => this._plate(this._apps.find(app => app.id === shellApp.get_id()) ??
                {id: shellApp.get_id(), name: shellApp.get_name(), tile: ''}, width, height),
            closed: (reason, returnTo) => this._switcherClosed(reason, returnTo)});
        // A tile's menu (a held OK): Open and Close while its app runs.
        this._itemMenu = new TvItemMenu({unit: () => this._unit(), opaque: () => this._opaque()});
        // Every remote and gamepad becomes the TV's keys (tvInput.js).
        // The pointer hides while the remote is in use and once it rests (tvPointer.js).
        this._pointer = new TvPointer();
        // Home from an app returns to the page it was opened from (Apps, say);
        // Home on the home screen itself goes to the first page.
        this._input = new TvInput({home: () => this.showHome(this._home?.visible ? 'home' : (this._page ?? 'home')),
            quickPanel: () => this._quick?.toggle('remote'),
            // Start is the system's pause menu: the quick panel over whatever is showing.
            pause: () => this._quick?.toggle('start'),
            showQuickPanel: () => this._quick?.open('app'),
            switcher: () => this.toggleSwitcher()});
        // Every field, the Shell's and every app's, gets the TV keyboard.
        Main.keyboard?.setTvPosture?.(true);
        // System dialogs take the TV sheet and the remote (tvDialogs.js).
        this._dialogs = new TvDialogs({unit: () => this._unit(), opaque: () => this._opaque()});
        // Screen edges: the whole picture, drawn smaller for a TV that overscans.
        this._edges = new TvScreenEdges(this._settings, Main.uiGroup);
        this._edges.enable();
    }

    _leave() {
        for (const [object, id] of this._activeSignals) object.disconnect(id);
        this._activeSignals = [];
        Main.messageTray.getSources().forEach(source => source.disconnectObject(this));
        Main.messageTray.disconnectObject(this);
        this._toast?.destroy();
        this._toast = null;
        this._input?.destroy();
        this._pointer?.destroy();
        this._pointer = null;
        this._input = null;
        this._quick?.destroy();
        this._quick = null;
        this._switcher?.destroy();
        this._switcher = null;
        this._itemMenu?.close();
        this._itemMenu = null;
        if (this._holdTimer) GLib.source_remove(this._holdTimer);
        this._holdTimer = 0;
        this._dialogs?.destroy();
        this._dialogs = null;
        Main.keyboard?.setTvPosture?.(false);
        this._edges?.destroy();
        this._edges = null;
        if (this._homeCheck) GLib.source_remove(this._homeCheck);
        this._homeCheck = 0;
        if (this._statusIdle) GLib.source_remove(this._statusIdle);
        this._statusIdle = 0;
        this._status = null;
        if (this._home) {
            this._wallpaper?.destroy();
            this._wallpaper = null;
            this._wallpaperKey = null;
            this._home.destroy();
            this._home = null;
        }
        this._tiles = [];
        for (const [window, wasFullscreen] of this._fullscreened) {
            window.disconnectObject(this);
            if (window.get_compositor_private() && !wasFullscreen) window.unmake_fullscreen();
        }
        this._fullscreened.clear();
        for (const window of this._minimizedOnEnter) {
            if (window.get_compositor_private()) window.unminimize();
        }
        this._minimizedOnEnter.clear();
        if (Main.stickyDock) Main.layoutManager.setChromeHidden(Main.stickyDock, false);
        this._notificationLip?.show();
        this._notificationLip = null;
        if (Main.shelf) Main.layoutManager.setChromeHidden(Main.shelf, false);
        Main.layoutManager.setChromeHidden(Main.layoutManager.panelBox, false);
        Main.layoutManager.panelBox.show();
        Main.panel.show();
        // The presentation underneath takes the chrome back: the Dash hides the
        // panel again on a desktop; a handheld presentation re-enters itself.
        Main.shelf?.setPresentationMode?.(this._presentation.mode);
    }

    // ── windows: full screen, no chrome; the TV home when none shows ───────

    _windowShown(window) {
        if (!this.active || !normalWindow(window) || Main.sessionMode.isLocked) return;
        if (!this._fullscreened.has(window)) {
            this._fullscreened.set(window, window.is_fullscreen());
            window.connectObject('unmanaged', () => this._fullscreened.delete(window), this);
            // A window that maps at a fixed size (an Android task's phone-sized
            // first frame) refuses full screen then and grows into a framed,
            // maximized window later: take it full screen as soon as it can be.
            window.connectObject('size-changed', () => {
                if (this.active && !window.is_fullscreen() && !window.minimized && normalWindow(window))
                    window.make_fullscreen();
            }, this);
        }
        if (!window.is_fullscreen()) window.make_fullscreen();
        this._minimizedOnEnter.delete(window);
        this._hideHome();
    }

    _queueHomeCheck(closing = null) {
        if (closing) (this._closingWindows ??= new Set()).add(closing);
        if (this._homeCheck) return;
        this._homeCheck = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._homeCheck = 0;
            // Back at an app's top level minimises it: the Apps page it came from.
            const closing = this._closingWindows ?? new Set();
            this._closingWindows = null;
            if (this.active && !this._home?.visible &&
                !visibleAppWindows().filter(window => !closing.has(window)).length) this.showHome('apps');
            return GLib.SOURCE_REMOVE;
        });
    }

    showHome(page = 'home') {
        if (!this.active || !this._home) return;
        this._quick?.close();
        this._switcher?.close('home');
        this._itemMenu?.close();
        for (const window of visibleAppWindows()) window.minimize();
        this._open(page);
        // Focus starts on Continue, as it does on Resume.
        this._focus = page === 'home' && this._hero?.visible ? {kind: 'hero', index: 0}
            : {kind: 'tab', index: PAGES.indexOf(page)};
        this._home.show();
        Main.uiGroup.set_child_above_sibling(this._home, global.window_group);
        // Never from under a system dialog or menu that holds the grab: its
        // keys would go nowhere. The focus comes here as the grab ends.
        if (!Main.modalCount) this._home.grab_key_focus();
        this._draw();
    }

    _hideHome() {
        if (!this._home?.visible) return;
        this._entry?.clutter_text.set_editable(false);
        this._home.hide();
    }

    // ── the TV home ───────────────────────────────────────────────────────

    _build() {
        this._home = new St.Widget({name: 'lumaTvHome', reactive: true, can_focus: true,
            layout_manager: new Clutter.FixedLayout(), accessible_name: _('TV home')});
        Main.layoutManager.addChrome(this._home, {affectsStruts: false, trackFullscreen: false});
        // The desktop's own wallpaper actors (ui/background.js
        // BackgroundManager, as layoutManager, the overview and the lock
        // screen use), so a new wallpaper, set here or synced, crossfades in
        // exactly as on the desktop and phone. The blur is cached by the
        // effect and redrawn only while the wallpaper changes.
        this._backdrop = new St.Widget({layout_manager: new Clutter.FixedLayout(), clip_to_allocation: true});
        this._wallpaperGroup = new Meta.BackgroundGroup();
        this._wallpaperBlur = new Shell.BlurEffect({mode: Shell.BlurMode.ACTOR, brightness: BACKDROP_BRIGHTNESS});
        this._wallpaperGroup.add_effect(this._wallpaperBlur);
        this._backdrop.add_child(this._wallpaperGroup);
        this._shadeTop = new St.Widget({style: 'background-gradient-direction: vertical; background-gradient-start: rgba(0,0,0,0.18); background-gradient-end: rgba(0,0,0,0);'});
        this._shadeBottom = new St.Widget({style: 'background-gradient-direction: vertical; background-gradient-start: rgba(0,0,0,0); background-gradient-end: rgba(0,0,0,0.35);'});
        this._backdrop.add_child(this._shadeTop);
        this._backdrop.add_child(this._shadeBottom);
        this._home.add_child(this._backdrop);

        // The bar: Home · Apps · Search in a recessed track; weather | time.
        this._track = new St.BoxLayout({});
        this._tabs = PAGES.map((page, index) => {
            const box = new St.BoxLayout({y_align: Clutter.ActorAlign.CENTER});
            if (page === 'search')
                box.add_child(new St.Icon({icon_name: 'lumaui-search-symbolic', y_align: Clutter.ActorAlign.CENTER}));
            const text = new St.Label({text: [_('Home'), _('Apps'), _('Search')][index],
                y_align: Clutter.ActorAlign.CENTER});
            box.add_child(text);
            const tab = new St.Button({child: box, can_focus: false, reactive: true,
                accessible_name: text.text});
            tab.connect('clicked', () => {
                this._open(page);
                this._focus = page === 'search' ? {kind: 'field'} : {kind: 'tab', index};
                this._draw();
            });
            this._track.add_child(tab);
            return {tab, box, text, icon: box.get_first_child() !== text ? box.get_first_child() : null};
        });
        this._home.add_child(this._track);
        this._now = new St.BoxLayout({});
        this._weather = new St.BoxLayout({y_align: Clutter.ActorAlign.CENTER});
        this._weatherIcon = new St.Icon({y_align: Clutter.ActorAlign.CENTER});
        this._weatherText = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        this._weather.add_child(this._weatherIcon);
        this._weather.add_child(this._weatherText);
        this._divider = new St.Widget({y_align: Clutter.ActorAlign.CENTER});
        this._time = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        this._now.add_child(this._weather);
        this._now.add_child(this._divider);
        this._now.add_child(this._time);
        this._home.add_child(this._now);
        // Shell status cells (addStatus) sit on the bar left of the cluster.
        this._status = new St.BoxLayout({y_align: Clutter.ActorAlign.CENTER, visible: false});
        this._home.add_child(this._status);

        // Home: the greeting, bottom left, its baseline on the safe line.
        this._greeting = new St.Label({});
        this._pages = {
            home: new St.Widget({layout_manager: new Clutter.FixedLayout()}),
            apps: new St.Widget({layout_manager: new Clutter.FixedLayout()}),
            search: new St.Widget({layout_manager: new Clutter.FixedLayout()}),
        };
        this._pages.home.add_child(this._greeting);
        // Home: the hero carries what another device was playing (Continue).
        this._hero = new TvContinueHero(this);
        this._pages.home.add_child(this._hero.actor);
        this._home.insert_child_above(this._hero.backdrop, this._backdrop);
        if (this._continue) this._hero.set(this._continue.offer, this._continue.play);
        // Apps: the grid of wide tiles, or the empty state.
        this._grid = new St.Widget({layout_manager: new Clutter.FixedLayout()});
        this._empty = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL});
        this._emptyTitle = new St.Label({text: _('No TV apps yet'), x_align: Clutter.ActorAlign.CENTER});
        this._emptyText = new St.Label({text: _('Apps that work on a TV appear here.'),
            x_align: Clutter.ActorAlign.CENTER});
        this._empty.add_child(this._emptyTitle);
        this._empty.add_child(this._emptyText);
        this._pages.apps.add_child(this._grid);
        this._pages.apps.add_child(this._empty);
        // Search: a recessed field; results are the same tiles.
        this._field = new St.BoxLayout({reactive: true});
        this._fieldIcon = new St.Icon({icon_name: 'lumaui-search-symbolic', y_align: Clutter.ActorAlign.CENTER});
        this._entry = new St.Entry({hint_text: _('Search apps'), can_focus: true, x_expand: true,
            y_align: Clutter.ActorAlign.CENTER});
        this._entry.clutter_text.connect('text-changed', () => {
            this._query = this._entry.get_text();
            this._drawResults();
        });
        this._entry.clutter_text.connect('key-press-event', (_actor, event) => this._fieldKey(event));
        // The TV keyboard's action key searches here.
        Main.keyboard?.setFieldAction?.(this._entry.clutter_text, _('Search'));
        this._field.add_child(this._fieldIcon);
        this._field.add_child(this._entry);
        this._field.connect('button-press-event', () => {
            this._focus = {kind: 'field'};
            this._draw();
            return Clutter.EVENT_STOP;
        });
        this._resultGrid = new St.Widget({layout_manager: new Clutter.FixedLayout()});
        this._noResults = new St.Label({x_align: Clutter.ActorAlign.CENTER});
        this._pages.search.add_child(this._field);
        // The field's focus ring: a border on its own actor around the field (anti-aliased).
        this._fieldRing = new St.Widget({visible: false, reactive: false});
        this._pages.search.add_child(this._fieldRing);
        this._pages.search.add_child(this._resultGrid);
        this._pages.search.add_child(this._noResults);
        for (const page of PAGES) this._home.add_child(this._pages[page]);
        this._home.connect('key-press-event', (_actor, event) => this._key(event));
        this._home.connect('key-release-event', (_actor, event) => this._keyUp(event));
        this._layout();
    }

    // A notification that would raise a banner: the TV toast, unless the tray
    // holds banners back (Do Not Disturb, a low-urgency notice, a muted source).
    _notice(source, notification) {
        if (!this.active || !this._toast) return;
        if (Main.messageTray.bannerBlocked || notification.urgency === MessageTray.Urgency.LOW) return;
        if (source.policy?.showBanners === false && notification.urgency !== MessageTray.Urgency.CRITICAL) return;
        this._toast.show({gicon: notification.gicon ?? source.icon ?? null, ...toastParts(notification)});
    }

    _unit() {
        const monitor = Main.layoutManager.primaryMonitor;
        return monitor ? tvUnit(monitor.width, monitor.height, TOKENS.layout) : 1;
    }

    // CSS lengths: TV units, in the theme's own pixels.
    _px(value) {
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor || 1;
        return `${(value * this._u / scale).toFixed(2)}px`;
    }

    _opaque() {
        return this._settings.get_boolean('reduce-transparency') || St.Settings.get().high_contrast;
    }

    // A material colour; Reduce Transparency and High Contrast make it opaque.
    _material(name) {
        const value = TOKENS.materials[name];
        if (!this._opaque()) return value;
        return value.replace(/rgba\(([^,]+),([^,]+),([^,]+),[^)]+\)/, 'rgba($1,$2,$3, 1)');
    }

    _font(size, weight) {
        return `font-family: Figtree, sans-serif; font-size: ${this._px(size)}; font-weight: ${weight};`;
    }

    _layout() {
        if (!this._home) return;
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor) return;
        this._u = this._unit();
        const u = this._u;
        const {bar, layout, home} = TOKENS;
        this._home.set_position(monitor.x, monitor.y);
        this._home.set_size(monitor.width, monitor.height);
        this._backdrop.set_size(monitor.width, monitor.height);
        // A BackgroundManager's actor keeps the monitor geometry it was made
        // for (layout.js rebuilds its own on every change), so a new one comes
        // whenever the primary monitor moves or resizes too: a remote session's
        // virtual monitor is resized in place, under the same index.
        const wallpaperKey = `${Main.layoutManager.primaryIndex} ${monitor.x},${monitor.y} ` +
            `${monitor.width}x${monitor.height}@${monitor.geometry_scale}`;
        if (this._wallpaperKey !== wallpaperKey) {
            this._wallpaper?.destroy();
            this._wallpaperKey = wallpaperKey;
            // controlPosition puts each new wallpaper under the old one,
            // which the manager then fades out; it places them in stage
            // coordinates, so the group sits at the stage origin.
            this._wallpaper = new Background.BackgroundManager({container: this._wallpaperGroup,
                monitorIndex: Main.layoutManager.primaryIndex});
        }
        this._wallpaperGroup.set_position(-monitor.x, -monitor.y);
        this._wallpaperBlur.radius = Math.round(2 * BACKDROP_SIGMA * monitor.width);
        this._shadeTop.set_size(monitor.width, Math.round(0.3 * monitor.height));
        this._shadeBottom.set_size(monitor.width, Math.round(0.45 * monitor.height));
        this._shadeBottom.set_position(0, monitor.height - this._shadeBottom.height);
        this._hero.backdrop.set_size(monitor.width, monitor.height);
        for (const page of PAGES) this._pages[page].set_size(monitor.width, monitor.height);
        this._track.set_position(layout.safe_x * u, bar.top * u);
        this._track.set_height(bar.height * u);
        this._fieldWidth = Math.min(home.field_width * u, monitor.width - 2 * layout.safe_x * u);
        this._field.set_size(this._fieldWidth, home.field_height * u);
        this._field.set_position((monitor.width - this._fieldWidth) / 2, home.search_top * u);
        this._fieldRingWidth = Math.round(home.field_ring * u);
        this._fieldRing.set_position(this._field.x - this._fieldRingWidth, this._field.y - this._fieldRingWidth);
        this._fieldRing.set_size(this._fieldWidth + 2 * this._fieldRingWidth,
            home.field_height * u + 2 * this._fieldRingWidth);
        this._restyle();
    }

    _restyle() {
        if (!this._home) return;
        for (const cell of this._status?.get_children() ?? []) this._styleStatus(cell);
        const {bar, home, tile} = TOKENS;
        const m = name => this._material(name);
        this._track.style = `padding: ${this._px(bar.track_padding)}; spacing: ${this._px(bar.tab_gap)};
            border-radius: ${this._px(bar.track_radius)}; background-color: ${m('well')};
            border: ${this._px(1.5)} solid ${m('well_rim')};
            box-shadow: inset 0 ${this._px(2)} ${this._px(4)} ${m('well_shade')};`;
        for (const {box, icon, text} of this._tabs) {
            box.style = `spacing: ${this._px(bar.tab_icon_gap)};`;
            text.style = this._font(bar.tab_size, bar.tab_weight);
            if (icon) icon.style = `icon-size: ${this._px(bar.tab_icon)};`;
        }
        this._now.style = `spacing: ${this._px(bar.now_gap)};`;
        this._weather.style = `spacing: ${this._px(bar.now_icon_gap)};`;
        const clock = `${this._font(bar.clock_size, bar.clock_weight)} color: ${m('ink')};
            font-feature-settings: "tnum";`;
        this._weatherText.style = clock;
        this._time.style = clock;
        this._divider.style = `width: ${this._px(bar.divider_width)}; height: ${this._px(bar.divider_height)};
            border-radius: ${this._px(1)}; background-color: ${m('divider')};`;
        this._greeting.style = `${this._font(home.greeting_size, home.greeting_weight)} color: ${m('ink')};
            letter-spacing: ${this._px(home.greeting_size * home.greeting_tracking)};`;
        this._emptyTitle.style = `${this._font(TOKENS.type.h1.size, 700)} color: ${m('ink')};`;
        this._emptyText.style = `${this._font(28, 500)} color: ${m('ink_3')};`;
        this._empty.style = `spacing: ${this._px(18)};`;
        this._field.style = `padding: 0 ${this._px(home.field_padding_x)}; spacing: ${this._px(home.field_gap)};
            border-radius: ${this._px(home.field_radius)}; background-color: ${m('well')};
            border: ${this._px(1.5)} solid ${m('well_rim')};
            box-shadow: inset 0 ${this._px(2)} ${this._px(4)} ${m('well_shade')};`;
        this._fieldIcon.style = `icon-size: ${this._px(home.field_icon)}; color: ${m('ink_3')};`;
        this._entry.style = `${this._font(home.field_size, 500)} color: ${m('ink')}; caret-color: ${m('ink')};
            selected-color: ${m('key_ink')}; background: none; border: 0; box-shadow: none; padding: 0;
            min-height: 0; caret-size: ${this._px(3)};`;
        this._noResults.style = `${this._font(28, 500)} color: ${m('ink_3')};`;
        this._hero?.restyle();
        this._tileStyle = {
            label: this._font(tile.label_size, tile.label_weight),
            radius: this._px(tile.width * tile.corner_x),
        };
        this._buildTiles();
        this._tick();
    }

    // ── content ───────────────────────────────────────────────────────────

    _loadApps() {
        const entries = this._appSystem.get_installed()
            .filter(info => info.should_show?.() !== false && info.get_string)
            .map(info => tvEntry(info.get_id(), info.get_display_name() ?? info.get_name(),
                key => info.get_string(key)) ?? this._flatpakEntry(info));
        this._apps = tvApps(entries);
        this._buildTiles();
    }

    // A Flatpak whose export lost its TV keys: the keys of its own deployed desktop file
    // (tvModel.js flatpakTv), read once per app until the installed apps change.
    _flatpakEntry(info) {
        const flatpakId = info.get_string('X-Flatpak');
        if (!flatpakId) return null;
        const id = info.get_id();
        if (!this._flatpakTv.has(id)) {
            const home = GLib.get_home_dir();
            const roots = [{exports: '/var/lib/flatpak/exports/share/applications/', deploy: '/var/lib/flatpak/app'}];
            if (home && home.startsWith('/'))
                roots.push({exports: `${home}/.local/share/flatpak/exports/share/applications/`,
                    deploy: `${home}/.local/share/flatpak/app`});
            const read = path => {
                try {
                    const [ok, bytes] = GLib.file_get_contents(path);
                    return ok ? new TextDecoder().decode(bytes) : null;
                } catch {
                    return null;
                }
            };
            this._flatpakTv.set(id, flatpakTv(id, flatpakId, info.get_filename?.() ?? '', roots, read));
        }
        const found = this._flatpakTv.get(id);
        if (!found) return null;
        const entry = tvEntry(id, info.get_display_name() ?? info.get_name(), key => found.keys[key] ?? null);
        if (entry) entry.files = found.files;
        return entry;
    }

    _tileFile(app, width) {
        if (!app.tile) return null;
        const deployed = flatpakTile(app.files, app.tile);
        if (deployed && GLib.file_test(deployed, GLib.FileTest.IS_REGULAR)) return Gio.File.new_for_path(deployed);
        const path = iconTheme.lookup_icon(app.tile, Math.round(width), 0)?.get_filename?.();
        return path ? Gio.File.new_for_path(path) : null;
    }

    // An app's TV tile at this size: its wide tile, else its icon on the bar material.
    _plate(app, width, height) {
        const plate = new St.Widget({layout_manager: new Clutter.BinLayout(), width, height,
            pivot_point: new Graphene.Point({x: 0.5, y: 0.5})});
        const file = this._tileFile(app, width);
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor || 1;
        if (file) {
            plate.add_child(St.TextureCache.get_default().load_file_async(file,
                Math.round(width / scale), Math.round(height / scale), scale, plate.get_resource_scale()));
        } else {
            // An opted-in app without a wide tile (an Android app): its icon at
            // the tile's full height, on the colour of the icon's own edge so
            // the tile reads as one banner. An icon with no opaque edge keeps
            // the bar material behind a half-height icon.
            const shellApp = this._appSystem.lookup_app(app.id);
            const edge = this._edgeColour(shellApp);
            const icon = shellApp?.create_icon_texture(Math.round(height * (edge ? 1 : 0.5) / scale));
            if (icon) {
                icon.x_align = icon.y_align = Clutter.ActorAlign.CENTER;
                plate.add_child(icon);
            }
            plate.style = `background-color: ${edge ?? this._material('bar')};`;
        }
        return plate;
    }

    // The colour at an app icon's edge (tvModel.edgeColour) as rgb(); null when
    // the icon has no file or no opaque edge. Cached per icon file.
    _edgeColour(shellApp) {
        let path = shellApp?.get_app_info?.()?.get_string?.('Icon') ?? '';
        if (path && !path.startsWith('/'))
            path = iconTheme.lookup_icon(path, 256, 0)?.get_filename?.() ?? '';
        if (!path || !GLib.file_test(path, GLib.FileTest.IS_REGULAR))
            return null;
        this._edgeColours ??= new Map();
        if (this._edgeColours.has(path))
            return this._edgeColours.get(path);
        let colour = null;
        try {
            const size = 64;
            const pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size);
            const rgb = edgeColour(pixbuf.get_pixels(), pixbuf.get_width(), pixbuf.get_height(),
                pixbuf.get_n_channels(), pixbuf.get_rowstride(), pixbuf.get_has_alpha());
            if (rgb) colour = `rgb(${rgb.join(', ')})`;
        } catch (error) {
            logError(error, `TV tile edge colour for ${path}`);
        }
        this._edgeColours.set(path, colour);
        return colour;
    }

    _makeTile(app) {
        const {tile, app_switcher: s} = TOKENS;
        const u = this._u;
        const width = tile.width * u, height = width * tile.aspect_height / tile.aspect_width;
        const cell = new St.Widget({layout_manager: new Clutter.FixedLayout(), reactive: true});
        const plate = this._plate(app, width, height);
        // The name, centred on the tile; under it the running light, a short
        // soft line like a set's standby light. It always takes its room, so the
        // name never moves as apps start and quit; only its opacity changes.
        const label = new St.Label({x_align: Clutter.ActorAlign.CENTER, text: app.name});
        label.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        const light = new St.Widget({x_align: Clutter.ActorAlign.CENTER, width: s.running_light_width * u,
            height: s.running_light_height * u, opacity: 0});
        const name = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL,
            x_align: Clutter.ActorAlign.CENTER});
        name.style = `spacing: ${this._px(s.running_light_gap)};`;
        name.add_child(label);
        name.add_child(light);
        const caption = new St.Bin({child: name, width});
        caption.set_position(0, height + tile.label_gap * u);
        cell.add_child(plate);
        // The focus ring: its own actor just outside the plate, drawn as a border
        // (anti-aliased) and lifted with the plate about the same centre.
        const ringWidth = Math.round(tile.ring * u);
        const ringActor = new St.Widget({visible: false, reactive: false,
            x: -ringWidth, y: -ringWidth, width: width + 2 * ringWidth, height: height + 2 * ringWidth,
            pivot_point: new Graphene.Point({x: 0.5, y: 0.5})});
        cell.add_child(ringActor);
        cell.add_child(caption);
        cell.connect('button-release-event', () => {
            this._launch(app);
            return Clutter.EVENT_STOP;
        });
        const made = {app, cell, plate, label, light, ring: ringActor, ringWidth, baseStyle: plate.style ?? ''};
        light.opacity = this._running(app) ? 255 : 0;
        return made;
    }

    _running(app) {
        const shellApp = this._appSystem.lookup_app(app.id);
        return switcherApp(shellApp) && appRunning(shellApp);
    }

    _syncRunning() {
        for (const made of [...this._tiles, ...(this._resultTiles ?? [])]) {
            made.light.remove_transition('opacity');
            made.light.ease({opacity: this._running(made.app) ? 255 : 0, duration: TOKENS.app_switcher.running_light_fade_ms,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD});
        }
        // A tile's menu for an app that has just quit no longer applies.
        if (this._itemMenu?.isOpen && this._itemMenuApp && !this._running(this._itemMenuApp)) this._itemMenu.close();
        this._draw();
    }

    _buildTiles() {
        if (!this._home || !this._u) return;
        const build = (parent, apps, top) => {
            parent.destroy_all_children();
            const monitor = Main.layoutManager.primaryMonitor;
            const grid = tileGrid(apps.length, this._u, monitor.width, TOKENS);
            return apps.map((app, index) => {
                const made = this._makeTile(app);
                const cell = grid.cells[index];
                made.cell.set_position(cell.x, top + cell.y);
                made.rect = {x: cell.x, y: top + cell.y, width: cell.width, height: cell.height};
                parent.add_child(made.cell);
                return made;
            });
        };
        const {home} = TOKENS;
        this._tiles = build(this._grid, this._apps, home.apps_top * this._u);
        const monitor = Main.layoutManager.primaryMonitor;
        this._empty.visible = !this._apps.length;
        this._empty.set_width(monitor.width);
        this._empty.set_position(0, (monitor.height - this._empty.get_preferred_height(-1)[1]) / 2);
        this._resultTop = (home.search_top + home.field_height + home.search_gap) * this._u;
        this._drawResults();
    }

    _drawResults() {
        if (!this._home) return;
        this._results = searchTvApps(this._apps, this._query);
        this._resultGrid.destroy_all_children();
        const monitor = Main.layoutManager.primaryMonitor;
        const grid = tileGrid(this._results.length, this._u, monitor.width, TOKENS);
        this._resultTiles = this._results.map((app, index) => {
            const made = this._makeTile(app);
            const cell = grid.cells[index];
            made.cell.set_position(cell.x, this._resultTop + cell.y);
            made.rect = {x: cell.x, y: this._resultTop + cell.y, width: cell.width, height: cell.height};
            this._resultGrid.add_child(made.cell);
            return made;
        });
        const nothing = Boolean(this._query.trim()) && !this._results.length;
        this._noResults.visible = nothing;
        if (nothing) {
            this._noResults.text = _('Nothing installed matches “%s”').format(this._query.trim());
            this._noResults.set_width(monitor.width);
            this._noResults.set_position(0, this._resultTop);
        }
        if (this._focus.kind === 'result' && !this._resultTiles.length) this._focus = {kind: 'field'};
        this._draw();
    }

    _tick() {
        if (!this._home) return;
        const now = GLib.DateTime.new_now_local();
        this._time.text = this._clock.clock.trim();
        const weather = this._presentation._liveWidgets?.snapshot?.weather;
        const value = weather?.value && weather.value !== '—' ? weather.value : '';
        this._weather.visible = this._divider.visible = Boolean(value);
        if (value) {
            const glyph = weatherGlyph(weather.description, now.get_hour());
            this._weatherIcon.icon_name = glyph.icon;
            // Its own colour (yellow sun, pale moon), except in the key, where it takes the key's ink.
            this._weatherTint = glyph.tint ? this._material(glyph.tint) : this._material('ink');
            this._weatherIcon.style = `icon-size: ${this._px(TOKENS.bar.tab_icon + 2)};
                color: ${this._focus?.kind === 'cluster' && !this._quick?.isOpen ? this._material('key_ink') : this._weatherTint};`;
            this._weatherText.text = value;
        }
        const name = GLib.get_real_name()?.split(' ')[0] || GLib.get_user_name();
        const part = {morning: _('Good morning, %s'), afternoon: _('Good afternoon, %s'),
            evening: _('Good evening, %s')}[greetingPart(now.get_hour())].format(name);
        const accent = TOKENS.materials.greeting_accent;
        this._greeting.clutter_text.set_markup(
            `${GLib.markup_escape_text(part, -1)}<span foreground="${accent}">.</span>`);
        this._placeGreeting();
        this._placeNow();
    }

    _placeGreeting() {
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor || !this._greeting) return;
        const {layout, home} = TOKENS;
        // The style just set (_restyle) reaches the text's font only once St
        // recomputes it; measure with that font, not the one before it.
        this._greeting.ensure_style();
        const baseline = this._greeting.clutter_text.get_layout().get_baseline() / Pango.SCALE;
        const [, labelHeight] = this._greeting.get_preferred_height(-1);
        const textHeight = this._greeting.clutter_text.get_layout().get_pixel_extents()[1].height;
        // The label may pad its text; the baseline sits where the eye measures it.
        const inset = Math.max(0, (labelHeight - textHeight) / 2);
        this._greeting.set_position(layout.safe_x * this._u,
            monitor.height - home.greeting_baseline * this._u - baseline - inset);
    }

    _placeNow() {
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor) return;
        const {bar, layout} = TOKENS;
        const [, width] = this._now.get_preferred_width(-1);
        const [, height] = this._now.get_preferred_height(-1);
        // The cluster is a bar item with a key's padding and border; its text
        // stays exactly where the clock is on every TV screen, its right edge
        // on the side safe line.
        const node = this._now.get_theme_node();
        const inset = node.get_padding(St.Side.RIGHT) + node.get_border_width(St.Side.RIGHT);
        const x = monitor.width - layout.safe_x * this._u - width + inset;
        const middle = (bar.top + bar.height / 2) * this._u;
        this._now.set_position(x, middle - height / 2);
        if (!this._status) return;
        this._status.visible = this._statusCells().length > 0;
        const [, statusWidth] = this._status.get_preferred_width(-1);
        const [, statusHeight] = this._status.get_preferred_height(-1);
        this._status.set_position(x - statusWidth, middle - statusHeight / 2);
    }

    // ── status cells on the bar ───────────────────────────────────────────

    // A Shell status cell (Connect Sync's attention cloud, apps drawing over
    // others) on the bar, left of the weather | time cluster: its glyph the
    // weather glyph's size, on a key of the cluster's height, and a stop for
    // the remote (Right past the last tab, Left from the cluster); OK
    // presses it, which opens its own TV page. A cell with setTvGlyph(px)
    // draws its glyph at px itself; otherwise every icon in it takes px as
    // its icon_size (the cell sets its own back when it leaves the bar).
    // Returns false while the TV home is not built (the cell stays where it was).
    addStatus(actor) {
        if (!this._status) return false;
        if (actor.get_parent() !== this._status) {
            actor.get_parent()?.remove_child(actor);
            this._status.add_child(actor);
            actor.connectObject('notify::visible', () => this._queueStatus(),
                'destroy', () => this._queueStatus(), this);
        }
        this._styleStatus(actor);
        this._queueStatus();
        return true;
    }

    _statusCells() {
        return this._status?.get_children().filter(cell => cell.visible) ?? [];
    }

    _queueStatus() {
        if (this._statusIdle) return;
        this._statusIdle = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._statusIdle = 0;
            if (!this._home) return GLib.SOURCE_REMOVE;
            if (this._focus.kind === 'status' && !this._statusCells()[this._focus.index])
                this._focus = this._statusCells().length ? {kind: 'status', index: this._statusCells().length - 1} : {kind: 'cluster'};
            this._placeNow();
            this._draw();
            return GLib.SOURCE_REMOVE;
        });
    }

    _styleStatus(actor) {
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor || 1;
        const glyph = Math.round((TOKENS.bar.tab_icon + 2) * this._u / scale);
        if (actor.setTvGlyph) {
            actor.setTvGlyph(glyph);
            return;
        }
        const walk = node => {
            if (node instanceof St.Icon) node.icon_size = glyph;
            for (const child of node.get_children()) walk(child);
        };
        walk(actor);
    }

    // Each cell is a key of the cluster's height around its glyph: lit while
    // the remote is on it, clear otherwise. Its glyph keeps its own colour.
    _drawStatus() {
        const {quick_panel: q} = TOKENS;
        const m = name => this._material(name);
        const side = this._px(q.cluster_height);
        this._statusCells().forEach((cell, index) => {
            const focused = this._focus.kind === 'status' && this._focus.index === index && !this._quick?.isOpen;
            cell.style = `min-width: ${side}; min-height: ${side}; padding: 0; margin: 0;
                border-radius: ${this._px(q.cluster_radius)};` + (focused
                ? `background-gradient-direction: vertical; background-gradient-start: ${m('key_top')};
                   background-gradient-end: ${m('key_bottom')}; border: ${this._px(1.5)} solid ${m('key_rim')};
                   box-shadow: 0 ${this._px(3)} ${this._px(10)} ${m('key_drop')};`
                : `background-color: transparent; background-gradient-direction: none;
                   border: ${this._px(1.5)} solid transparent; box-shadow: none;`);
        });
        // The keys' size is known only now: the cells end where the cluster begins.
        this._placeNow();
    }

    // ── focus and the remote ──────────────────────────────────────────────

    _open(page) {
        this._itemMenu?.close();
        if (this._page === 'search' && page !== 'search') this._entry.set_text('');
        this._page = page;
        for (const name of PAGES) {
            const actor = this._pages[name];
            const on = name === page;
            actor.remove_all_transitions();
            actor.reactive = on;
            if (on) actor.show();
            actor.ease({opacity: on ? 255 : 0, duration: TOKENS.motion.page_ms,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onComplete: () => { if (!on && this._page !== name) actor.hide(); }});
        }
        this._hero?.showBackdrop(page === 'home', TOKENS.motion.page_ms);
    }

    _items() {
        if (this._page === 'home') return this._hero?.items() ?? [];
        if (this._page === 'apps') return this._tiles.map((tile, index) => ({kind: 'tile', index, ...tile.rect}));
        if (this._page === 'search') {
            const field = {kind: 'field', x: this._field.x, y: this._field.y,
                width: this._field.width, height: this._field.height};
            return [field, ...(this._resultTiles ?? []).map((tile, index) => ({kind: 'result', index, ...tile.rect}))];
        }
        return [];
    }

    _focusedItem(items) {
        return items.find(item => item.kind === this._focus.kind && item.index === this._focus.index) ??
            items.find(item => item.kind === this._focus.kind && this._focus.kind === 'field');
    }

    _move(direction) {
        const tab = PAGES.indexOf(this._page);
        if (this._focus.kind === 'tab') {
            if (direction === 'right' && this._focus.index === PAGES.length - 1) {
                // Past the last tab: the status cells, then the cluster at the bar's far right.
                this._focus = this._statusCells().length ? {kind: 'status', index: 0} : {kind: 'cluster'};
            } else if (direction === 'left' || direction === 'right') {
                // Moving along the bar opens the page; no OK needed.
                const next = Math.max(0, Math.min(PAGES.length - 1, this._focus.index + (direction === 'right' ? 1 : -1)));
                if (next !== this._focus.index) {
                    this._open(PAGES[next]);
                    this._focus = {kind: 'tab', index: next};
                }
            } else if (direction === 'down') {
                const items = this._items();
                if (items.length) {
                    const from = {x: this._track.x + this._tabs[tab].tab.x, y: this._track.y,
                        width: this._tabs[tab].tab.width, height: this._track.height};
                    const target = nearest(items, from, 'down');
                    if (target) this._focus = {kind: target.kind, index: target.index};
                }
            }
            return;
        }
        if (this._focus.kind === 'cluster') {
            const cells = this._statusCells().length;
            if (direction === 'left' && cells) {
                this._focus = {kind: 'status', index: cells - 1};
            } else if (direction === 'left') {
                this._open(PAGES[PAGES.length - 1]);
                this._focus = {kind: 'tab', index: PAGES.length - 1};
            }
            return;
        }
        if (this._focus.kind === 'status') {
            const cells = this._statusCells().length;
            if (direction === 'right')
                this._focus = this._focus.index + 1 < cells ? {kind: 'status', index: this._focus.index + 1} : {kind: 'cluster'};
            else if (direction === 'left' && this._focus.index > 0)
                this._focus = {kind: 'status', index: this._focus.index - 1};
            else if (direction === 'left') {
                this._open(PAGES[PAGES.length - 1]);
                this._focus = {kind: 'tab', index: PAGES.length - 1};
            }
            return;
        }
        const items = this._items();
        const current = this._focusedItem(items);
        const target = current ? nearest(items, current, direction) : null;
        if (target) this._focus = {kind: target.kind, index: target.index};
        else if (direction === 'up') this._focus = {kind: 'tab', index: tab};
    }

    _ok() {
        const {kind, index} = this._focus;
        if (kind === 'cluster') this._quick?.open('bar');
        else if (kind === 'status') this._statusCells()[index]?.emit('clicked', 1);
        else if (kind === 'tab' && this._page === 'search') this._focus = {kind: 'field'};
        else if (kind === 'tile' || kind === 'result') this._tileDown();
        else if (kind === 'hero') this._hero.activate(index);
    }

    _focusedTile() {
        const {kind, index} = this._focus;
        return kind === 'tile' ? this._tiles[index] : kind === 'result' ? this._resultTiles?.[index] : null;
    }

    // OK on a tile opens it when let go; held (focus.hold_ms) on a running
    // app's tile, it drops the tile's menu once instead.
    _tileDown() {
        const made = this._focusedTile();
        if (!made) return;
        this._tileHeld = made;
        if (this._holdTimer) GLib.source_remove(this._holdTimer);
        this._holdTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, TOKENS.focus.hold_ms, () => {
            this._holdTimer = 0;
            if (this._tileHeld !== made || !this._home?.visible) return GLib.SOURCE_REMOVE;
            const keys = tileMenu(this._running(made.app));
            if (!keys.length) return GLib.SOURCE_REMOVE;
            this._tileHeld = null;
            this._openTileMenu(made, keys);
            return GLib.SOURCE_REMOVE;
        });
    }

    _keyUp(event) {
        if (remoteAction(Clutter.keyval_name(event.get_key_symbol()) ?? '') !== 'ok') return Clutter.EVENT_PROPAGATE;
        if (this._itemMenu?.isOpen) okRelease(this._itemMenu.gate);
        if (this._holdTimer) GLib.source_remove(this._holdTimer);
        this._holdTimer = 0;
        const made = this._tileHeld;
        this._tileHeld = null;
        if (made && made === this._focusedTile()) this._launch(made.app);
        return Clutter.EVENT_STOP;
    }

    // Under the tile and its name (tv.menu), its rows the remote's.
    _openTileMenu(made, keys, opener = GLib.get_monotonic_time() / 1000) {
        const {tile} = TOKENS;
        const parent = this._page === 'search' ? this._pages.search : this._pages.apps;
        const anchor = {x: made.rect.x, y: made.rect.y, width: made.rect.width,
            height: made.rect.height + (tile.label_gap + tile.label_size * 1.3) * this._u};
        this._itemMenuApp = made.app;
        this._itemMenu.open(parent, keys, anchor, 'below', null, opener);
        this._draw();
    }

    _itemMenuKey(action) {
        if (action === 'ok') {
            if (!okPress(this._itemMenu.gate, GLib.get_monotonic_time() / 1000, OK_QUIET_MS)) return;
            const key = this._itemMenu.current;
            const app = this._itemMenuApp;
            this._itemMenu.close();
            const shellApp = this._appSystem.lookup_app(app.id);
            if (key === 'open') this._launch(app);
            else if (key === 'close' && shellApp) requestQuit(shellApp);
        } else if (action === 'back' || action === 'left' || action === 'right') {
            this._itemMenu.close();
        } else if (!this._itemMenu.move(action) && action === 'up') {
            // Up past the first row (the menu is under the tile) returns to it.
            this._itemMenu.close();
        }
    }

    // ── running apps: the switcher (Home twice) ───────────────────────────

    // Over an app or the TV home; double Home while it is up goes home.
    toggleSwitcher() {
        if (!this.active || !this._home) return;
        if (this._switcher?.isOpen) {
            this.showHome('home');
            return;
        }
        if (Main.modalCount > 0 && !this._quick?.isOpen) return;
        this._quick?.close();
        this._itemMenu?.close();
        const focused = global.display.focus_window;
        const overApp = !this._home.visible;
        const returnTo = overApp && normalWindow(focused) && !focused.minimized
            ? Shell.WindowTracker.get_default().get_window_app(focused) : null;
        this._focusBefore = overApp ? {kind: 'tab', index: PAGES.indexOf(this._page)} : this._focus;
        for (const window of visibleAppWindows()) window.minimize();
        this._home.show();
        Main.uiGroup.set_child_above_sibling(this._home, global.window_group);
        // The switcher is its own scene: the room, the bar, the cards.
        for (const page of PAGES) this._pages[page].hide();
        this._focus = {kind: 'switcher'};
        if (!this._switcher.open(returnTo)) {
            this._switcherClosed('home', null);
            return;
        }
        this._draw();
    }

    _switcherClosed(reason, returnTo) {
        if (!this.active || !this._home) return;
        this._pages[this._page].show();
        this._focus = this._focusBefore ?? {kind: 'tab', index: PAGES.indexOf(this._page)};
        this._focusBefore = null;
        // Back returns to the app it opened over, unless that app was closed
        // in the switcher: activating it would start it again.
        if (reason === 'back' && returnTo && appRunning(returnTo)) {
            returnTo.activate();
            return;
        }
        if (this._focus.kind === 'tile' && !this._tiles[this._focus.index])
            this._focus = {kind: 'tab', index: PAGES.indexOf(this._page)};
        this._draw();
    }

    _back() {
        if (this._focus.kind === 'cluster') this._focus = {kind: 'tab', index: PAGES.indexOf(this._page)};
        else if (this._focus.kind !== 'tab') this._focus = {kind: 'tab', index: PAGES.indexOf(this._page)};
        else if (this._page !== 'home') {
            this._open('home');
            this._focus = {kind: 'tab', index: 0};
        }
    }

    _key(event) {
        const name = Clutter.keyval_name(event.get_key_symbol()) ?? '';
        // Menu opens a running app's tile menu, as a held OK does.
        if (name === 'Menu' && !(event.get_flags() & Clutter.EventFlags.FLAG_REPEATED) && !this._itemMenu?.isOpen) {
            const made = this._focusedTile();
            const keys = made ? tileMenu(this._running(made.app)) : [];
            if (keys.length) this._openTileMenu(made, keys, null);
            return keys.length ? Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
        }
        const action = remoteAction(name);
        if (!action) return Clutter.EVENT_PROPAGATE;
        // OK is held down for a long press: its key repeat is not more OKs (nor Back more Backs).
        if (action === 'ok' && (event.get_flags() & Clutter.EventFlags.FLAG_REPEATED)) return Clutter.EVENT_STOP;
        if (!repeatAllowed(action) && (event.get_flags() & Clutter.EventFlags.FLAG_REPEATED)) return Clutter.EVENT_STOP;
        if (this._itemMenu?.isOpen) this._itemMenuKey(action);
        else if (action === 'ok') this._ok();
        else if (action === 'back') this._back();
        else this._move(action);
        this._draw();
        return Clutter.EVENT_STOP;
    }

    // The field types (a real keyboard types straight in); Up, Down and Escape
    // move the remote's focus, as everywhere else.
    _fieldKey(event) {
        const name = Clutter.keyval_name(event.get_key_symbol()) ?? '';
        if (name === 'Up') this._focus = {kind: 'tab', index: PAGES.indexOf('search')};
        else if (name === 'Down' && this._resultTiles?.length) this._focus = {kind: 'result', index: 0};
        else if (name === 'Escape') this._focus = {kind: 'tab', index: PAGES.indexOf('search')};
        else if (name === 'Return' || name === 'KP_Enter') {
            if (this._resultTiles?.length) this._launch(this._resultTiles[0].app);
        } else return Clutter.EVENT_PROPAGATE;
        this._draw();
        return Clutter.EVENT_STOP;
    }

    // One bright thing: the focus is the key; the open tab is a chip while the
    // focus is elsewhere; a focused tile lifts 1.06 with a white ring.
    _draw() {
        if (!this._home || !this._u) return;
        const {bar, tile} = TOKENS;
        const m = name => this._material(name);
        const open = PAGES.indexOf(this._page);
        this._tabs.forEach(({tab, text, icon}, index) => {
            const focused = this._focus.kind === 'tab' && this._focus.index === index;
            const chosen = index === open && !focused;
            const base = `height: ${this._px(bar.tab_height)}; padding: 0 ${this._px(bar.tab_padding_x)};
                border-radius: ${this._px(bar.tab_radius)};`;
            const ink = focused ? m('key_ink') : chosen ? m('ink') : m('ink_2');
            tab.style = base + (focused
                ? `background-gradient-direction: vertical; background-gradient-start: ${m('key_top')};
                   background-gradient-end: ${m('key_bottom')}; border: ${this._px(1.5)} solid ${m('key_rim')};
                   box-shadow: 0 ${this._px(3)} ${this._px(10)} ${m('key_drop')};`
                : chosen
                    ? `background-color: ${m('chip')}; border: ${this._px(1.5)} solid ${m('chip_rim')};
                       box-shadow: 0 ${this._px(2)} ${this._px(5)} ${m('chip_drop')};`
                    : `border: ${this._px(1.5)} solid transparent;`);
            text.style = `${this._font(bar.tab_size, bar.tab_weight)} color: ${ink};`;
            if (icon) icon.style = `icon-size: ${this._px(bar.tab_icon)}; color: ${ink};`;
        });
        const paint = (tiles, kind) => (tiles ?? []).forEach((made, index) => {
            const focused = this._focus.kind === kind && this._focus.index === index;
            // Its menu down: still lifted, without the ring (the menu's row is the bright thing).
            const ring = focused && !this._itemMenu?.isOpen;
            made.plate.remove_all_transitions();
            made.plate.ease({scale_x: focused ? tile.focus_scale : 1, scale_y: focused ? tile.focus_scale : 1,
                duration: TOKENS.motion.focus_ms, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
            made.plate.style = `${made.baseStyle} border-radius: ${this._tileStyle.radius};
                box-shadow: ${ring ? 'none' : `0 ${this._px(16)} ${this._px(40)} ${m('tile_drop')}`};`;
            // Concentric with the tile: inner radius the tile's, outer that plus the ring.
            const radius = tile.width * tile.corner_x * this._u;
            made.ring.style = `border: ${made.ringWidth}px solid ${m('ring')};
                border-radius: ${Math.round(radius + made.ringWidth)}px;`;
            made.ring.remove_all_transitions();
            made.ring.visible = ring;
            made.ring.ease({scale_x: focused ? tile.focus_scale : 1, scale_y: focused ? tile.focus_scale : 1,
                duration: TOKENS.motion.focus_ms, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
            const ink = focused ? m('ink') : m('ink_2');
            made.label.style = `${this._tileStyle.label} color: ${ink};`;
            // Focused, the light widens and brightens with the lifted tile.
            made.light.remove_transition('width');
            made.light.ease({width: this._u * (focused ? TOKENS.app_switcher.running_light_focus_width
                : TOKENS.app_switcher.running_light_width),
                duration: TOKENS.motion.focus_ms, mode: Clutter.AnimationMode.EASE_OUT_QUAD});
            made.light.style = `border-radius: ${this._px(TOKENS.app_switcher.running_light_height / 2)};
                background-color: ${focused ? m('ink') : m('ink_3')};
                box-shadow: 0 0 ${this._px(focused ? 10 : 6)} ${focused ? m('ink_3') : m('divider')};`;
            if (focused) made.cell.get_parent()?.set_child_above_sibling(made.cell, null);
        });
        this._drawCluster();
        this._drawStatus();
        this._hero?.draw(this._focus);
        paint(this._tiles, 'tile');
        paint(this._resultTiles, 'result');
        const fieldFocused = this._focus.kind === 'field';
        this._field.style = this._field.style.replace(/box-shadow:[^;]*;/,
            fieldFocused ? 'box-shadow: none;'
                : `box-shadow: inset 0 ${this._px(2)} ${this._px(4)} ${m('well_shade')};`);
        this._fieldRing.visible = fieldFocused;
        this._fieldRing.style = `border: ${this._fieldRingWidth}px solid ${m('ink')};
            border-radius: ${Math.round(TOKENS.home.field_radius * this._u + this._fieldRingWidth)}px;`;
        if (fieldFocused && this._page === 'search') {
            this._entry.clutter_text.set_editable(true);
            if (!Main.modalCount) this._entry.grab_key_focus();
        } else if (this._home.visible) {
            this._entry.clutter_text.set_editable(false);
            if (!Main.modalCount) this._home.grab_key_focus();
        }
    }

    // The cluster (weather | time; later the user's picture) is the quick
    // panel's bar item: the key while the remote is on it, plain otherwise;
    // while the panel is open it is the right of the panel's header.
    _drawCluster() {
        const {bar, quick_panel: q} = TOKENS;
        const m = name => this._material(name);
        const focused = this._focus.kind === 'cluster' && !this._quick?.isOpen;
        // While the panel is open the cluster is its header's, on the sheet: no material of its own.
        this._now.style = `spacing: ${this._px(bar.now_gap)}; min-height: ${this._px(q.cluster_height)};
            padding: 0 ${this._px(q.cluster_padding_x)}; border-radius: ${this._px(q.cluster_radius)};` + (focused
            ? `background-gradient-direction: vertical; background-gradient-start: ${m('key_top')};
               background-gradient-end: ${m('key_bottom')}; border: ${this._px(1.5)} solid ${m('key_rim')};
               box-shadow: 0 ${this._px(3)} ${this._px(10)} ${m('key_drop')};`
            : `background-gradient-direction: none; border: ${this._px(1.5)} solid transparent; box-shadow: none;`);
        const ink = focused ? m('key_ink') : m('ink');
        for (const label of [this._weatherText, this._time])
            label.style = label.style.replace(/color:[^;]*;/, `color: ${ink};`);
        // Every part follows the label's ink in the key, the weather icon too.
        if (this._weatherIcon.style)
            this._weatherIcon.style = this._weatherIcon.style.replace(/color:[^;]*;/, `color: ${focused ? ink : this._weatherTint ?? ink};`);
        this._divider.style = this._divider.style.replace(/background-color:[^;]*;/,
            `background-color: ${focused ? 'rgba(0, 0, 0, 0.25)' : m('divider')};`);
    }

    // The panel gives the cluster back: on the bar, exactly where it was.
    _returnCluster(now) {
        if (!this._home || now !== this._now) return;
        this._home.add_child(now);
        this._placeNow();
        this._draw();
    }

    // The panel shut: opened from the cluster, the focus goes back to it.
    _quickClosed(origin) {
        if (!this.active || !this._home?.visible) return;
        if (origin === 'bar') this._focus = {kind: 'cluster'};
        this._draw();
    }

    // Continue (ADR-055 §6): what another device was playing, in the home's
    // hero; play(fromStart, offer) starts it. null gives the hero back to the
    // TV's own. Only a TV app this TV has; nothing else ever shows.
    setContinue(offer, play) {
        const id = offer?.media?.app;
        const usable = id && this._apps.some(app => app.id === id) && this._appSystem.lookup_app(id);
        this._continue = usable ? {offer, play: (fromStart, chosen) => {
            this._continue = null;
            play(fromStart, chosen);
        }} : null;
        this._hero?.set(this._continue?.offer ?? null, this._continue?.play);
        if (this._focus.kind === 'hero' && !this._hero?.visible)
            this._focus = {kind: 'tab', index: PAGES.indexOf(this._page)};
        else if (this._hero?.visible && this._page === 'home' && this._focus.kind === 'tab')
            this._focus = {kind: 'hero', index: 0};
        this._draw();
        return Boolean(this._continue);
    }

    // Continue's app, raised or started; the shell has its item and position ready for it.
    launchApp(id) {
        this._launch({id});
    }

    _launch(app) {
        const shellApp = this._appSystem.lookup_app(app.id);
        if (!shellApp) return;
        // Raised if running (Back minimised it), started if not; the window
        // goes full screen as it maps.
        shellApp.activate();
    }

    destroy() {
        this.setActive(false);
        for (const [object, id] of this._signals) object.disconnect(id);
        this._signals = [];
    }
}

function readMarker(path) {
    try {
        const [, bytes] = GLib.file_get_contents(path);
        return new TextDecoder().decode(bytes.subarray(0, 17));
    } catch {
        return '';
    }
}

// TV posture of the login screen. The greeter builds no Presentation (and has
// no shell-state snapshot), so main.js builds this when the device declares
// itself a television: "tv" in /run/luma/experience or /etc/luma-device-class,
// luma-shell-state's own rule. The login screen keeps its look; the remote
// drives it:
//   - every remote and gamepad becomes the TV's keys (tvInput.js): arrows move
//     over the user list, OK picks a user and presses a button, Back (Escape)
//     takes a sign-in back to the user list;
//   - the password field takes the TV keyboard, its action key Sign In;
//   - the greeter's own dialogs (power off, restart) take the TV sheet
//     (tvDialogs.js); the pointer hides while the remote is in use.
// docs/developer-platform/tv-mode.md ("The login screen").
export class TvGreeter {
    static wanted() {
        return declaresTv(['/run/luma/experience', '/etc/luma-device-class'].map(readMarker));
    }

    constructor() {
        this._settings = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
        this._pointer = new TvPointer();
        // Home has no home to go to before a sign-in: it brings the focus back to the login screen.
        this._input = new TvInput({home: () => this._refocus()});
        // The keyboard builds its layout from the current input source, which
        // the greeter has only once localed has answered.
        this._sources = getInputSourceManager();
        if (this._sources.currentSource)
            Main.keyboard?.setTvPosture?.(true);
        else
            this._sources.connectObject('current-source-changed', () => this._keyboard(), this);
        this._dialogs = new TvDialogs({unit: () => this._unit(), opaque: () => this._opaque()});
        global.stage.connectObject('notify::key-focus', () => this._focusChanged(), this);
        this._focusChanged();
    }

    _keyboard() {
        if (!this._sources.currentSource) return;
        this._sources.disconnectObject(this);
        Main.keyboard?.setTvPosture?.(true);
    }

    destroy() {
        this._sources.disconnectObject(this);
        global.stage.disconnectObject(this);
        if (this._field) Main.keyboard?.setFieldAction?.(this._field, '');
        this._field = null;
        this._dialogs?.destroy();
        this._dialogs = null;
        Main.keyboard?.setTvPosture?.(false);
        this._input?.destroy();
        this._input = null;
        this._pointer?.destroy();
        this._pointer = null;
    }

    _unit() {
        const monitor = Main.layoutManager.primaryMonitor;
        return monitor ? tvUnit(monitor.width, monitor.height, TOKENS.layout) : 1;
    }

    _opaque() {
        return this._settings.get_boolean('reduce-transparency') || St.Settings.get().high_contrast;
    }

    // The sign-in field's TV keyboard says what its action key does.
    _focusChanged() {
        const focus = global.stage.key_focus;
        if (focus === this._field || !(focus instanceof Clutter.Text)) return;
        let prompt = focus.get_parent();
        while (prompt && !(prompt instanceof AuthPrompt)) prompt = prompt.get_parent();
        if (!prompt) return;
        if (this._field) Main.keyboard?.setFieldAction?.(this._field, '');
        this._field = focus;
        Main.keyboard?.setFieldAction?.(focus, _('Sign In'));
    }

    // Nothing focused (a click elsewhere, a dialog closing): back to the login screen's own focus.
    _refocus() {
        const focus = global.stage.key_focus;
        if (focus && focus !== global.stage) return;
        Main.screenShield?._dialog?.navigate_focus(null, St.DirectionType.TAB_FORWARD, false);
    }
}
