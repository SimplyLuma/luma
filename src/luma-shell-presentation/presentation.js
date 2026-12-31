// SPDX-License-Identifier: Apache-2.0
// Native Mutter/St presentation. The shared state service owns mode policy.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import GnomeDesktop from 'gi://GnomeDesktop';
import Meta from 'gi://Meta';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {allowOverShield} from 'resource:///org/gnome/shell/ui/lumaShield.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {peekNotificationLip} from 'resource:///org/gnome/shell/ui/lumaNotificationBeacon.js';
import {QuickMenuToggle} from 'resource:///org/gnome/shell/ui/quickSettings.js';
import {SwipeTracker} from 'resource:///org/gnome/shell/ui/swipeTracker.js';
import {barsStepAside, displayDensity, earlierToolkit, hiddenFromHome, homeLayout, inkFor, pageProgress, PEEK_EDGE, peekPullUp, statusGlyph,
    visiblePageRange} from './layout.js';
import {bottomInset} from './keycap.js';
import {bottomCornerClearance, foldMonitors, foldPanels, readDisplayProfiles, selectDisplayProfile, statusInsets} from './safeAreas.js';
import {CallTakeover} from './incomingCall.js';
import {reconcileGrid} from './grid.js';
import {HomeEditor} from './homeEditor.js';
import {HomeWidgets} from './widgets.js';
import {TabletTasks, HandheldMotion, HandheldBackNavigation} from './tabletTasks.js';
import {SwitcherDrag} from './switcherDrag.js';
import {HandheldOptions, StatusPulls} from './handheldOptions.js';
import {tabletFrame} from './frameTokens.js';
import {TvPresentation} from './tv.js';
import {gettext as _} from 'gettext';

const BUS = 'org.project_luma.ShellState1';
const PATH = '/org/project_luma/ShellState1';
// Logical height of the home gesture zone at the bottom of a handheld screen.
const GESTURE_HEIGHT = 28;
// Logical height of the handheld status bar drawn over applications.
const STATUS_HEIGHT = 44;
// Quiet time after the last repaint before status ink is sampled.
const INK_SAMPLE_MS = 400;
// Longest a sample waits while the screen keeps repainting (video, a game).
const INK_SETTLE_MAX_MS = 2000;
// How long bars peeked over a fullscreen application stay after the pull.
const PEEK_MS = 3000;
// How long peeked bars take to slide in from their edge.
const PEEK_SLIDE_MS = 180;

function move(actor, parent) {
    actor.get_parent()?.remove_child(actor);
    parent.add_child(actor);
}

// MetaWindow:client-fullscreen (Mutter 0049): the application itself asked
// for fullscreen. An older Mutter has no such property.
function clientFullscreen(window) {
    return Boolean(window?.get_client_fullscreen?.());
}

// A foldable's other panel is shown when nothing moved for this many rounds of
// this many milliseconds, or after the longest time it may stay dark.
const FOLD_COVER_ROUNDS = 5, FOLD_COVER_ROUND = 50, FOLD_COVER_MAX = 1500;

// Android task windows reserve the Shell's bars themselves (bars.json), so
// they stay full screen under them; every other client is maximized: below
// the status bar in Mobile, the whole screen in Tablet.
function isAndroidTaskWindow(window) {
    const app = Shell.WindowTracker.get_default().get_window_app(window);
    if ((app?.get_id?.() ?? '').startsWith('waydroid.'))
        return true;
    const windowClass = window.get_wm_class?.()?.toLowerCase?.() ?? '';
    return windowClass.startsWith('waydroid.') || windowClass === 'org.projectluma.android';
}

function button(name, onClick, styleClass = '') {
    const result = new St.Button({accessible_name: name, can_focus: true,
        reactive: true, track_hover: true, style_class: styleClass});
    result.connect('clicked', onClick);
    return result;
}

// While the handheld status bar holds GNOME's indicators, each icon is drawn
// as its LumaUI (Lucide) glyph, following the indicator's state as it changes.
class StatusGlyphs {
    constructor() {
        this._actors = new Map();
    }

    watch(actor) {
        if (this._actors.has(actor))
            return;
        const ids = [actor.connect('destroy', () => this._actors.delete(actor))];
        if (actor instanceof St.Icon) {
            const original = actor.icon_name;
            // Battery sets a themed gicon rather than an icon name.
            for (const signal of ['notify::icon-name', 'notify::gicon'])
                ids.push(actor.connect(signal, () => this._draw(actor)));
            this._actors.set(actor, {ids, original});
            this._draw(actor);
            return;
        }
        ids.push(actor.connect('child-added', (_actor, child) => this.watch(child)));
        this._actors.set(actor, {ids});
        for (const child of actor.get_children())
            this.watch(child);
    }

    _draw(icon) {
        const glyph = statusGlyph(icon.icon_name);
        if (!glyph)
            return;
        this._actors.get(icon).original = icon.icon_name;
        icon.icon_name = glyph;
    }

    release() {
        for (const [actor, {ids, original}] of this._actors) {
            this._actors.delete(actor);
            ids.forEach(id => actor.disconnect(id));
            if (original && actor.icon_name !== original)
                actor.icon_name = original;
        }
    }
}

function loadDisplayProfiles() {
    for (const path of ['/etc/luma/display-geometry.json', '/usr/share/luma/display-geometry.json']) {
        try {
            const [ok, bytes] = GLib.file_get_contents(path);
            const profiles = ok ? readDisplayProfiles(new TextDecoder().decode(bytes)) : null;
            if (profiles) return profiles;
        } catch { /* Displays without exclusions retain their normal insets. */ }
    }
    return null;
}

// A foldable lights the panel facing the person: its hinge service writes
// /run/luma/posture, its display profiles name the two panels. In every
// session mode, the login screen too (main.js). The presentation (Mobile
// outside, Tablet inside) follows the same word through the shell-state service.
export class FoldScreens {
    constructor() {
        this._cancellable = new Gio.Cancellable();
        this._panels = foldPanels(loadDisplayProfiles());
        if (!this._panels) return;
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => this._follow());
        this._file = Gio.File.new_for_path('/run/luma/posture');
        this._monitor = this._file.monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, null);
        this._monitor.connect('changed', () => {
            const before = this._posture;
            this._follow();
            // Opening a phone is a wish to use it: light it if it was dark.
            // Closing one never wakes it.
            if (before === 'folded' && this._posture === 'unfolded')
                Main.screenShield?._wakeUpScreen?.();
        });
        this._follow();
    }

    destroy() {
        this._destroyed = true;
        this._cancellable.cancel();
        this._monitor?.cancel();
        if (this._monitorsId) Main.layoutManager.disconnect(this._monitorsId);
        this._release()?.destroy();
    }

    _follow() {
        if (!this._panels) return;
        try {
            const [, bytes] = this._file.load_contents(null);
            this._posture = new TextDecoder().decode(bytes).trim();
        } catch {
            this._posture = null;   // hinge unknown: the panels stay as they are
            return;
        }
        // One change at a time; a hinge that moved meanwhile is read again after it.
        if (this._busy) {
            this._again = true;
            return;
        }
        this._busy = true;
        const done = error => {
            this._busy = false;
            if (this._destroyed) return;
            if (error) console.warn(`Panels after folding: ${error.message}`);
            if (this._again) {
                this._again = false;
                this._follow();
            }
        };
        const call = (method, parameters, callback) => Gio.DBus.session.call(
            'org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig', method, parameters, null, Gio.DBusCallFlags.NONE, 5000,
            this._cancellable, (bus, result) => {
                try { callback(bus.call_finish(result)); } catch (error) { done(error); }
            });
        call('GetCurrentState', null, reply => {
            const state = reply.deep_unpack();
            const monitors = foldMonitors(state, this._panels, this._posture);
            if (!monitors) {
                done();
                return;
            }
            this._hide();
            // 1: for now, not saved; the hinge decides again at the next start.
            call('ApplyMonitorsConfig', new GLib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
                [state[0], 1, monitors, {}]), () => {
                    this._applied = GLib.get_monotonic_time();
                    done();
                    this.moved();
                });
        });
    }

    // The other panel starts dark and stays so until everything has its new
    // place: the application, Home and the presentation arrive one after the
    // other, which would show as several jumps.
    _hide() {
        if (!this._cover) {
            this._cover = new St.Widget({style: 'background-color: #000000;', reactive: true});
            this._cover.add_constraint(new Clutter.BindConstraint({source: global.stage,
                coordinate: Clutter.BindCoordinate.SIZE}));
            global.stage.add_child(this._cover);
            this._window = global.display.focus_window;
            this._windowId = this._window?.connect('size-changed', () => this.moved()) ?? 0;
            this._began = GLib.get_monotonic_time();
            this._moves = 0;
            this._end = this._began + FOLD_COVER_MAX * 1000;
        }
        this.moved();
    }

    // Something moved: start counting again. The panel is shown once nothing
    // moved for a few rounds of the main loop, and in any case in time. Rounds,
    // not a clock: switching panels can hold the loop up for half a second.
    moved() {
        if (!this._cover) return;
        this._rounds = 0;
        this._moves++;
        this._moved = GLib.get_monotonic_time();
        this._tick ||= GLib.timeout_add(GLib.PRIORITY_DEFAULT, FOLD_COVER_ROUND, () => {
            const late = GLib.get_monotonic_time() > this._end;
            if (!late && (this._busy || ++this._rounds < FOLD_COVER_ROUNDS))
                return GLib.SOURCE_CONTINUE;
            this._tick = 0;
            const ms = time => Math.round((time - this._began) / 1000);
            console.log(`Panel after folding (${this._posture}): switched after ${ms(this._applied)} ms, ` +
                `the last of ${this._moves} moves after ${ms(this._moved)} ms, shown after ${ms(GLib.get_monotonic_time())} ms`);
            const cover = this._release();
            cover.reactive = false;
            cover.ease({opacity: 0, duration: 180, mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onStopped: () => cover.destroy()});
            return GLib.SOURCE_REMOVE;
        });
    }

    _release() {
        if (this._tick) GLib.source_remove(this._tick);
        if (this._windowId) this._window.disconnect(this._windowId);
        const cover = this._cover;
        this._cover = this._window = null;
        this._tick = this._windowId = 0;
        return cover;
    }
}

export class Presentation {
    constructor({stylesheet = null, widgets = null, settings = null} = {}) {
        this.mode = 'desktop';
        this._cancellable = new Gio.Cancellable();
        this._destroyed = false;
        this._stylesheet = stylesheet;
        if (stylesheet)
            St.ThemeContext.get_for_stage(global.stage).get_theme().load_stylesheet(stylesheet);
        this._signals = [];
        this._windows = new Map();
        this._initialWindows = new Map();
        this._homeMinimized = new Set();
        this._lastFocusedWindow = global.display.focus_window;
        this._statusWindowSignals = [];
        this._statusActionSignals = [];
        this._settings = settings ?? new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
        this._watchHomePreferences();
        this._callTakeover = new CallTakeover(this);
        this._motion = new HandheldMotion(this);
        this._page = 0;
        this._displayGeometry = null;
        this._displayGeometrySerial = 0;
        this._density = null;
        this._densitySerial = 0;
        this._sampledInk = null;
        this._inkSampleSource = 0;
        this._publishedBars = null;
        this._displayProfiles = loadDisplayProfiles();
        this._refreshDisplayGeometry();
        this._refreshDensity();
        this._liveWidgets = widgets === null ? new HomeWidgets(this) : null;
        this._widgetHosts = new Map((widgets ?? this._liveWidgets.definitions()).map(widget => [widget.id, widget]));
        this._appSystem = Shell.AppSystem.get_default();
        this._clock = new GnomeDesktop.WallClock({time_only: true});
        this._proxy = null;
        this._home = new St.Widget({name: 'lumaConvergedHome', reactive: true, can_focus: true,
            style_class: 'luma-converged-home', visible: false});
        // Home is shell chrome, like Overview, not a compositor window actor.
        // Its explicit visibility yields to apps; wallpaper/window restacking
        // never owns or covers it. Existing menus remain above this layer.
        Main.layoutManager.addChrome(this._home, {affectsStruts: false, trackFullscreen: false});
        Main.uiGroup.set_child_above_sibling(this._home, global.window_group);
        this._status = new St.BoxLayout({style_class: 'luma-converged-status',
            reactive: true, visible: false});
        this._time = new St.Label({text: this._clock.clock.trim(),
            x_expand: true, x_align: Clutter.ActorAlign.START,
            y_align: Clutter.ActorAlign.CENTER});
        const clockButton = button(_('Calendar'), () =>
            Main.panel.statusArea.dateMenu.menu.toggle(), 'luma-converged-clock');
        clockButton.x_expand = false;
        clockButton.set_child(this._time);
        this._status.add_child(clockButton);
        this._clockButton = clockButton;
        this._status.add_child(new St.Widget({x_expand: true,
            style: 'background-color: transparent; border: 0; box-shadow: none;'}));
        this._statusRight = new St.BoxLayout({reactive: true, y_align: Clutter.ActorAlign.FILL});
        this._status.add_child(this._statusRight);
        Main.layoutManager.addChrome(allowOverShield(this._status), {affectsStruts: false, trackFullscreen: false});
        this._connect(this._status, 'notify::visible', () => this._syncStatusCompositing());
        // Quick Options belongs to the whole right side of the status bar,
        // including its inset beside a rounded corner or camera, not only the
        // indicators: that inset is where a thumb pulls from.
        const quickOptionsPoint = gesture => {
            const event = gesture.get_point_event(0);
            if (!event) return false;
            const [x] = event.get_coords();
            const [statusX] = this._status.get_transformed_position();
            const [rightX] = this._statusRight.get_transformed_position();
            return x >= Math.min(rightX, statusX + this._status.width / 2);
        };
        // Indicators answer their own taps; the empty status area and its
        // inset open Quick Options.
        const settingsTap = new Clutter.ClickGesture();
        settingsTap.connect('may-recognize', gesture => !Main.sessionMode.isLocked &&
            [this._status, this._statusRight].includes(global.stage.get_event_actor(gesture.get_point_event(0))) &&
            quickOptionsPoint(gesture));
        settingsTap.connect('recognize', () => Main.panel.statusArea.quickSettings.menu.toggle());
        this._status.add_action(settingsTap);
        this._editor = new HomeEditor(this);
        this._gestureBar = button(_('Home'), () => this.showHome(), 'luma-converged-home-control');
        this._gestureBar.set_child(new St.Widget({style_class: 'luma-converged-home-pill',
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER}));
        Main.layoutManager.addChrome(allowOverShield(this._gestureBar), {affectsStruts: false, trackFullscreen: false});
        this._gestureBar.hide();
        // While the bars step aside for a fullscreen application, two thin
        // invisible bands at the top and bottom edges take the touches that
        // start there, so a pull that peeks the bars never reaches the
        // application as input (Android's sticky immersive). Touches anywhere
        // else go to the application untouched.
        this._edgeGuards = ['top', 'bottom'].map(edge => {
            const guard = new St.Widget({reactive: true, name: `luma-fullscreen-edge-${edge}`});
            Main.layoutManager.addChrome(guard, {affectsStruts: false, trackFullscreen: false});
            guard.hide();
            return guard;
        });
        this._tasks = new TabletTasks(this);
        this._backNavigation = new HandheldBackNavigation(this);
        this._gridDrag = new SwitcherDrag(this);
        this._pageSwipe = new SwipeTracker(this._home, Clutter.Orientation.HORIZONTAL,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW, {
                allowDrag: false, allowScroll: true, fingerCount: 1,
                exactFingerCount: true, phase: Clutter.EventPhase.CAPTURE,
                name: 'LumaHomePages',
            });
        this._pageSwipe.enabled = false;
        this._connect(this._pageSwipe, 'begin', tracker => {
            if (!this._layout || this._layout.pages < 2) return;
            this._strip.remove_all_transitions();
            const progress = this._paintedPage();
            this._syncPageViews(progress);
            tracker.confirmSwipe(this._home.width,
                this._pageViews.map((_page, index) => index), progress, Math.round(progress));
        });
        this._connect(this._pageSwipe, 'update', (_tracker, progress) => {
            this._strip.translation_x = this._pageOffset(progress);
        });
        this._connect(this._pageSwipe, 'end', (_tracker, duration, page) => {
            this._settlePage(Math.round(page), duration);
        });
        const homePan = new Clutter.PanGesture({min_n_points: 1, max_n_points: 1,
            pan_axis: Clutter.PanAxis.Y});
        homePan.set_begin_threshold(8);
        homePan.connect('may-recognize', gesture => {
            this._homePanPeek = false;
            if (Main.actionMode !== Shell.ActionMode.NORMAL) return false;
            const event = gesture.get_point_event(0);
            if (!event) return false;
            const delta = gesture.get_accumulated_delta_abs();
            const [x, y] = event.get_coords();
            // Bars stepped aside for a fullscreen application: a pull up from
            // the bottom edge peeks them; the next pull goes home. Recognizing
            // cancels the application's touch, so the pull is not game input.
            if (!this._gestureBar.visible && this._barsStepAside() && !Main.sessionMode.isLocked) {
                const bar = this._gestureBar;
                this._homePanPeek = peekPullUp(x - delta.get_x(), y - delta.get_y(), delta.get_y(),
                    {x: bar.x, y: bar.y, width: bar.width, height: bar.height}, this._scale);
                return this._homePanPeek;
            }
            if (!this._gestureBar.visible || !this._tasks.navigationEnabled) return false;
            const [left, top] = this._gestureBar.get_transformed_position();
            const [width, height] = this._gestureBar.get_transformed_size();
            return x - delta.get_x() >= left && x - delta.get_x() < left + width &&
                y - delta.get_y() >= top && y - delta.get_y() < top + height;
        });
        homePan.connect('recognize', gesture => {
            if (this._homePanPeek) {
                this.peekBars(true);
                return;
            }
            this._homePanDistance = 0;
            this._tasks.beginNavigation(this._gestureBar, gesture);
            this._tasks.beginLift();
        });
        homePan.connect('pan-update', gesture => {
            if (this._homePanPeek) return;
            this._homePanDistance += gesture.get_delta_abs().get_y();
            this._tasks.verticalUpdate(this._homePanDistance);
        });
        homePan.connect('end', () => {
            if (this._homePanPeek) {
                this._homePanPeek = false;
                this.peekBars(false);
                return;
            }
            this._tasks.endNavigation();
            this._tasks.verticalEnd(this._homePanDistance);
        });
        homePan.connect('cancel', () => {
            if (this._homePanPeek) {
                this._homePanPeek = false;
                this.peekBars(false);
                return;
            }
            this._tasks.endNavigation();
            if (this._tasks._hold) GLib.source_remove(this._tasks._hold);
            this._tasks._hold = 0;
            this._tasks._held = false;
            this._tasks.finishLift(false);
        });
        // Observe the edge without a reactive overlay above client controls.
        // Clutter cancels the client sequence only after a pan is recognized;
        // stationary taps therefore remain ordinary application input.
        global.stage.add_action_full('LumaHome', Clutter.EventPhase.CAPTURE, homePan);
        this._homePan = homePan;
        this._connect(this._home, 'notify::visible', () => {
            this._pageSwipe.enabled = this._home.visible && (this._layout?.pages ?? 1) > 1;
            this._updateStatusStyle();
            this._editor.syncVisibility();
            this._tasks?.sync();
            this._syncBars();
            if (!this._home.visible) this._editor.setEditing(false);
        });
        // Ink follows what the screen paints under the bar; sampling stops
        // when nothing repaints.
        this._connect(global.stage, 'after-paint', () => this._queueInkSample());
        this._connect(this._settings, 'changed::surface-treatment', () => this._updateStatusStyle());
        this._connect(this._settings, 'changed::reduce-transparency', () => this._syncAccessibilityStyles());
        this._connect(St.Settings.get(), 'notify::high-contrast', () => this._syncAccessibilityStyles());
        this._connect(this._clock, 'notify::clock', () => this._syncClockText());
        // Quick Options, the calendar and notifications opened over a
        // fullscreen application bring the status bar back while they are open.
        for (const menu of [Main.panel.statusArea.quickSettings?.menu, Main.panel.statusArea.dateMenu?.menu])
            if (menu) this._connect(menu, 'open-state-changed', () => this._syncBars());
        // GNOME's drag from the top edge takes fullscreen from any window. In
        // Tablet and Mobile that edge peeks the bars and opens Quick Options.
        const unfullscreen = global.stage.get_action('Window unfullscreen top drag');
        if (unfullscreen) this._connect(unfullscreen, 'may-recognize', () => this.mode === 'desktop');
        this._connect(this._appSystem, 'installed-changed', () => this._rebuild());
        this._connect(Gio.AppInfoMonitor.get(), 'changed', () => this._queueRebuild());
        this._connect(Main.layoutManager, 'monitors-changed', () => {
            this._editor.cancel();
            // No display (a TV switched off or on another input): nothing is
            // laid out until a monitor is back, which runs all of this again.
            if (!Main.layoutManager.primaryMonitor) return;
            this._refreshDisplayGeometry();
            this._refreshDensity();
            this._tasks.layout();
            this._queueRebuild();
        });
        const themeContext = St.ThemeContext.get_for_stage(global.stage);
        this._connect(themeContext, 'notify::scale-factor', () => this._queueRebuild());
        this._connect(themeContext, 'notify::font', () => this._queueRebuild());
        this._connect(global.display, 'window-created', (_display, window) => {
            this._watchInitialConfigure(window);
            if (this.mode !== 'desktop') {
                GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                    if (this._destroyed || this.mode === 'desktop' || Main.sessionMode.isLocked ||
                        Main.sessionMode.isGreeter || !window.get_compositor_private())
                        return GLib.SOURCE_REMOVE;
                    this._manage(window);
                    return GLib.SOURCE_REMOVE;
                });
            }
        });
        this._connect(global.window_manager, 'map', (_manager, actor) => {
            this._tasks.mapped(actor.meta_window);
            if (this.mode !== 'desktop' && !Main.sessionMode.isLocked &&
                this._manage(actor.meta_window)) {
                this._home.hide();
                this._tasks.focus(actor.meta_window);
                this._setStatusWindow(actor.meta_window);
            }
        });
        this._connect(global.display, 'notify::focus-window', () => {
            const window = global.display.focus_window;
            if (window && window.get_window_type() === Meta.WindowType.NORMAL && !window.is_skip_taskbar()) {
                this._lastFocusedWindow = window;
                if (this.mode !== 'desktop' && !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter) {
                    this._home.hide();
                    this._tasks.focus(window);
                    this._setStatusWindow(window);
                }
            }
        });
        this._connect(Main.sessionMode, 'updated', () => {
            this._syncVisibility();
            this._queueVisibilitySync();
        });
        // A session that cannot lock (no display manager) has no shield.
        if (Main.screenShield) {
            this._connect(Main.screenShield, 'locked-changed', () => this._queueVisibilitySync());
            this._connect(Main.screenShield, 'active-changed', () => this._queueVisibilitySync());
        }
        if (Main.keyboard)
            this._connect(Main.keyboard, 'visibility-changed', () => this._syncGestureVisibility());
        this._connect(Main.overview, 'showing', () => {
            if (this.mode !== 'desktop') {
                Main.overview.hide();
                this.showHome();
            }
        });
        this._connect(this._home, 'key-press-event', (_actor, event) => {
            if (this._editor.keyboard(event)) return Clutter.EVENT_STOP;
            if (event.get_key_symbol() === Clutter.KEY_Page_Down) this._changePage(1);
            else if (event.get_key_symbol() === Clutter.KEY_Page_Up) this._changePage(-1);
            else return Clutter.EVENT_PROPAGATE;
            return Clutter.EVENT_STOP;
        });
        const seat = Clutter.get_default_backend().get_default_seat();
        if (Number.isInteger(seat.tablet_mode_switch_state))
            this._connect(seat, 'notify::tablet-mode-switch-state', () => this._reportInput());
        this._connect(seat, 'notify::touch-mode', () => this._reportInput());
        this._connect(seat, 'device-added', () => this._reportInput());
        this._connect(seat, 'device-removed', () => this._reportInput());
        // TV posture owns the screen while it is on; nothing else changes.
        this._tv = new TvPresentation(this);
        this._addModeOptions();
        this._handheldOptions = new HandheldOptions(this);
        this._statusPulls = new StatusPulls(this);
        this._syncAccessibilityStyles();
        Gio.DBusProxy.new_for_bus(Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, null, BUS, PATH, BUS,
            this._cancellable, (_source, result) => {
                try {
                    const proxy = Gio.DBusProxy.new_for_bus_finish(result);
                    if (this._destroyed) return;
                    this._proxy = proxy;
                    this._connect(proxy, 'g-signal', (_p, _sender, signal, parameters) => {
                        if (signal === 'Changed')
                            this._snapshot(JSON.parse(parameters.deep_unpack()[1]));
                    });
                    this._connect(proxy, 'notify::g-name-owner', () => this._refresh());
                    this._refresh();
                } catch (error) {
                    if (!this._destroyed) console.warn(`Presentation state unavailable: ${error.message}`);
                }
            });
    }

    _connect(object, signal, callback) {
        this._signals.push([object, object.connect(signal, callback)]);
    }

    _call(method, parameters, callback = null, onError = null) {
        if (!this._proxy || this._destroyed) return;
        this._proxy.call(method, parameters, Gio.DBusCallFlags.NONE, 3000, this._cancellable,
            (proxy, result) => {
                try {
                    const value = proxy.call_finish(result);
                    if (!this._destroyed) callback?.(value);
                }
                catch (error) {
                    console.warn(`Presentation ${method}: ${error.message}`);
                    if (!this._destroyed) onError?.(error);
                }
            });
    }

    _watchHomePreferences() {
        for (const key of ['home-columns', 'home-rows', 'home-icon-size', 'home-show-labels']) {
            if (this._settings.settings_schema.has_key(key))
                this._connect(this._settings, `changed::${key}`, () => this._queueRebuild());
        }
    }

    _homePreferences() {
        const value = (key, method, fallback) => this._settings.settings_schema.has_key(key)
            ? this._settings[method](key) : fallback;
        return {columns: value('home-columns', 'get_uint', 0), rows: value('home-rows', 'get_uint', 0),
            iconSize: value('home-icon-size', 'get_string', 'automatic'),
            showLabels: value('home-show-labels', 'get_boolean', true)};
    }

    _refresh() {
        const ready = Boolean(this._proxy?.g_name_owner);
        for (const option of this._modeButtons.values()) {
            option.reactive = ready;
            option.can_focus = ready;
        }
        if (!ready)
            return;
        this._call('GetSnapshot', null, result => {
            this._snapshot(JSON.parse(result.deep_unpack()[0]));
            this._reportInput();
        });
    }

    _snapshot(snapshot) {
        const favoritesChanged = JSON.stringify(snapshot.favorites) !== JSON.stringify(this._state?.favorites);
        const homeChanged = JSON.stringify(snapshot.home_layouts) !== JSON.stringify(this._state?.home_layouts);
        this._state = snapshot;
        this._updateStatusStyle();
        // TV posture sits above the presentation: the handheld machinery stays
        // on Desktop underneath and TvPresentation draws the screen. Without a
        // posture in the snapshot (an older service) this is exactly as before.
        const tv = snapshot.posture?.effective === 'tv';
        if (!tv) this._tv.setActive(false);
        const mode = tv ? 'desktop' : snapshot.presentation?.effective ?? 'desktop';
        const selected = snapshot.posture?.selected === 'tv' ? 'tv' : snapshot.presentation?.selected ?? 'automatic';
        for (const [choice, option] of this._modeButtons) {
            option.checked = selected === choice;
            option.setOrnament(option.checked ? PopupMenu.Ornament.DOT : PopupMenu.Ornament.NONE);
        }
        this._options.iconName = {desktop: 'luma-monitor-symbolic', tablet: 'luma-tablet-symbolic',
            mobile: 'luma-smartphone-symbolic'}[mode] ?? 'luma-monitor-symbolic';
        this._options.menu.setHeader(this._options.iconName, _('Experience'));
        this._options.title = this._modeButtons.get(mode)?.label.text ?? mode;
        this._options.subtitle = null;
        if (this.mode === mode) {
            if ((favoritesChanged || homeChanged) && mode !== 'desktop') this._queueRebuild();
            this._tv.setActive(tv);
            return;
        }
        const previous = this.mode;
        Main.foldScreens?.moved();
        this._editor.setEditing(false);
        this.mode = mode;
        this._gridDrag.setMode();
        if (mode === 'desktop') {
            // Return borrowed status actors before measuring/showing the Dash.
            this._leaveHandheld();
            this._reserveStatusBar(false);
            this._publishBars(0, 0);
            Main.shelf?.setPresentationMode?.(mode);
        } else {
            Main.shelf?.setPresentationMode?.(mode);
            if (previous === 'desktop')
                this._enterHandheld();
            this._rebuild();
            this._reserveStatusBar(mode === 'mobile');
            this._syncVisibility();
            // Mobile and Tablet place windows differently; re-place them.
            for (const window of this._windows.keys()) this._queueKeep(window);
        }
        this._tasks.setMode();
        this._tv.setActive(tv);
    }

    // Runs on every monitor change: the primary display's connector picks its
    // profile (a foldable switches panels), and the transform is re-read.
    _refreshDisplayGeometry() {
        if (!this._displayProfiles) return;
        const serial = ++this._displayGeometrySerial;
        Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig', 'GetCurrentState', null, null,
            Gio.DBusCallFlags.NONE, 3000, this._cancellable, (bus, result) => {
                try {
                    const state = bus.call_finish(result).deep_unpack();
                    if (this._destroyed || serial !== this._displayGeometrySerial) return;
                    const monitor = Main.layoutManager.primaryMonitor;
                    const logical = state[2].find(entry => entry[0] === monitor?.x && entry[1] === monitor?.y);
                    const connector = logical?.[5]?.[0]?.[0];
                    const native = state[1].find(entry => entry[0][0] === connector);
                    const builtIn = native?.[2]?.['is-builtin']?.deep_unpack?.() ?? false;
                    const profile = selectDisplayProfile(this._displayProfiles, connector, builtIn, logical?.[3] ?? 0);
                    if (JSON.stringify(profile) === JSON.stringify(this._displayGeometry)) return;
                    this._displayGeometry = profile;
                    this._queueRebuild();
                } catch (error) {
                    if (!this._destroyed) console.warn(`Display exclusion transform unavailable: ${error.message}`);
                }
            });
    }

    // Home's density follows the primary panel's physical size and the user's
    // zoom; a panel without a plausible size keeps the logical-pixel rules.
    _refreshDensity() {
        const serial = ++this._densitySerial;
        const call = method => new Promise((resolve, reject) => Gio.DBus.session.call(
            'org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig', method, null, null, Gio.DBusCallFlags.NONE, 3000,
            this._cancellable, (bus, result) => {
                try { resolve(bus.call_finish(result).deep_unpack()); } catch (error) { reject(error); }
            }));
        Promise.all([call('GetCurrentState'), call('GetResources')]).then(([state, resources]) => {
            if (this._destroyed || serial !== this._densitySerial) return;
            const monitor = Main.layoutManager.primaryMonitor;
            const density = monitor ? displayDensity(state, resources, monitor.x, monitor.y) : null;
            if (JSON.stringify(density) === JSON.stringify(this._density)) return;
            this._density = density;
            this._queueRebuild();
        }).catch(error => {
            if (!this._destroyed) console.warn(`Display density unavailable: ${error.message}`);
        });
    }

    _reportInput() {
        const seat = Clutter.get_default_backend().get_default_seat();
        const devices = seat.list_devices();
        const touch = devices.some(d => d.get_device_type() === Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
        // Only the native hardware switch is posture evidence. Touch-mode may
        // merely mean that no mouse is present; older compositors leave this
        // unknown and retain the device profile instead of guessing.
        const hardwareState = seat.tablet_mode_switch_state;
        this._call('ReportInputCapabilities', new GLib.Variant('(s)', [JSON.stringify({
            touchscreen: touch, tablet_mode: hardwareState === 1 ? true : hardwareState === 0 ? false : null,
            keyboard: devices.some(d => d.get_device_type() === Clutter.InputDeviceType.KEYBOARD_DEVICE),
            pointer: devices.some(d => d.get_device_type() === Clutter.InputDeviceType.POINTER_DEVICE),
        })]));
    }

    _addModeOptions() {
        const menu = Main.panel.statusArea.quickSettings.menu;
        this._options = new QuickMenuToggle({title: _('Mode'),
            iconName: 'computer-symbolic', toggleMode: false, x_expand: true,
            menuButtonAccessibleName: _('Choose experience')});
        this._options.add_style_class_name('luma-options-utility');
        this._options.setPill(true);
        this._options.checked = true;
        this._options.menu.setHeader('computer-symbolic', _('Experience'));
        this._options.menu._studioTitle = _('Experience');
        this._options.connect('clicked', () => this._options.menu.open());
        this._modeButtons = new Map();
        for (const [mode, label] of [['automatic', _('Automatic')], ['desktop', _('Desktop')],
            ['tablet', _('Tablet')], ['mobile', _('Mobile')], ['tv', _('TV')]]) {
            const option = new PopupMenu.PopupMenuItem(label);
            option.reactive = false;
            option.can_focus = false;
            option.accessible_role = Atk.Role.RADIO_MENU_ITEM;
            option.connect('activate', () => {
                // TV is the posture; any other choice leaves TV for that presentation.
                if (mode === 'tv') this._call('SetPosture', new GLib.Variant('(s)', ['tv']), () => this._refresh());
                else this._call('SetPresentation', new GLib.Variant('(s)', [mode]), () => {
                    if (this._state?.posture?.selected === 'tv')
                        this._call('SetPosture', new GLib.Variant('(s)', ['automatic']), () => this._refresh());
                    else this._refresh();
                });
                menu.close();
            });
            this._options.menu.addMenuItem(option);
            this._modeButtons.set(mode, option);
        }
        const install = () => {
            if (!menu._mainPage || this._optionsInstalled) return;
            // Register through the same native detail-page path as Wi-Fi/Bluetooth.
            // The picker is footer text: addItem must not adopt it as a round
            // control of the surface's grid.
            this._options._lumaFooterControl = true;
            menu.addItem(this._options, 2);
            if (menu._surfaceLayout) {
                menu._surfaceLayout.setModePicker(this._options);
                this._optionsInstalled = true;
                this._handheldOptions?.setEnabled(this.mode !== 'desktop');
                return;
            }
            this._options.get_parent().remove_child(this._options);
            this._modeUtilityRow = new St.BoxLayout({style_class: 'luma-options-toggle-row luma-experience-row',
                x_expand: true});
            this._modeUtilityRow.layout_manager.homogeneous = true;
            this._modeUtilityRow.add_child(this._options);
            const utilities = menu._studioUtilities;
            utilities.add_child(this._modeUtilityRow);
            const pair = () => {
                if (this._modeTilingRow) return;
                const row = utilities.get_children().find(child => child !== this._modeUtilityRow &&
                    child.get_children().some(item => item.constructor.name === 'TilingToggle'));
                if (!row) return;
                const index = utilities.get_children().indexOf(row);
                utilities.remove_child(row);
                this._modeTilingRow = row;
                // Keep the native wrapper: its destruction callback owns Tiling.
                // Experience survives provider removal and late provider creation.
                this._modeUtilityRow.insert_child_at_index(row, 0);
                row.x_expand = true;
                utilities.set_child_at_index(this._modeUtilityRow, index);
                this._connect(row, 'destroy', () => {
                    this._modeTilingRow = null;
                    this._signals = this._signals.filter(([object]) => object !== row);
                });
            };
            this._connect(utilities, 'child-added', pair);
            pair();
            this._options._menuButton.child.child.icon_name = 'luma-chevron-right-symbolic';
            this._optionsInstalled = true;
            this._handheldOptions?.setEnabled(this.mode !== 'desktop');
        };
        if (menu._mainPage) install();
        else {
            // Native radio providers initialize asynchronously. Follow creation
            // of their menu page instead of assuming startup-complete means ready.
            this._connect(menu.box, 'child-added', () => {
                if (this._optionsInstallIdle || this._optionsInstalled) return;
                this._optionsInstallIdle = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                    this._optionsInstallIdle = 0;
                    if (!this._destroyed) install();
                    return GLib.SOURCE_REMOVE;
                });
            });
        }
    }

    _enterHandheld() {
        Main.shelf?._restorePanelActors();
        Main.shelf?._trackWorkArea(false);
        Main.layoutManager.setChromeHidden(Main.shelf, true);
        this._loanStatus();
        Main.layoutManager.panelBox.hide();
        Main.panel.hide();
        Main.layoutManager.setChromeHidden(Main.layoutManager.panelBox, true);
        this._reservePanelBox(false);
        for (const actor of global.get_window_actors())
            this._manage(actor.meta_window);
        const focused = [global.display.focus_window?.get_transient_for() ?? global.display.focus_window,
            this._lastFocusedWindow, ...this._windows.keys()].find(window =>
            window?.get_compositor_private() && !window.minimized &&
            window.showing_on_its_workspace() && this._windows.has(window));
        if (focused) {
            this._home.hide();
            this._setStatusWindow(focused);
            Main.activateWindow(focused);
        } else {
            this._home.show();
            this._home.grab_key_focus();
        }
    }

    _setHandheldQuickOptions(enabled) {
        this._handheldOptions?.setEnabled(enabled);
    }

    _loanStatus() {
        if (this._statusLoans?.size) return;
        this._statusLoans = new Map();
        const loans = this._statusLoans;
        for (const actor of Main.panel._rightBox.get_children()) {
            const destroyId = actor.connect('destroy', () => loans.delete(actor));
            loans.set(actor, {destroyId, properties: {x_expand: actor.x_expand,
                x_align: actor.x_align, clip_to_allocation: actor.clip_to_allocation}});
            // Indicators open on release here, so a drag that starts on them
            // is the status bar's pull rather than a press-time toggle.
            for (const indicator of [actor, actor.child].filter(Boolean)) {
                const click = indicator._clickGesture;
                if (click?.get_recognize_on_press?.()) {
                    click.set_recognize_on_press(false);
                    const presses = this._pressRecognizers ??= new Map();
                    const destroyId = indicator.connect('destroy', () => presses.delete(indicator));
                    presses.set(indicator, {click, destroyId});
                }
            }
            move(actor, this._statusRight);
            (this._statusGlyphs ??= new StatusGlyphs()).watch(actor);
            actor.set_size(-1, -1);
            actor.x_expand = false;
            actor.x_align = Clutter.ActorAlign.END;
            actor.clip_to_allocation = true;
        }
        Main.panel.statusArea.quickSettings.set_size(-1, -1);
    }

    _releaseStatus() {
        const glyphs = this._statusGlyphs;
        const presses = this._pressRecognizers;
        const loans = this._statusLoans;
        this._statusGlyphs = null;
        this._pressRecognizers = null;
        this._statusLoans = null;
        try {
            glyphs?.release();
        } finally {
            try {
                for (const [indicator, {click, destroyId}] of presses ?? []) {
                    indicator.disconnect(destroyId);
                    click.set_recognize_on_press(true);
                }
            } finally {
                for (const [actor, {destroyId, properties}] of loans ?? []) {
                    actor.disconnect(destroyId);
                    if (actor.get_parent() === this._statusRight)
                        move(actor, Main.panel._rightBox);
                    Object.assign(actor, properties);
                    actor.set_size(-1, -1);
                }
            }
        }
    }

    _leaveHandheld() {
        this._endPeek();
        this._setHandheldQuickOptions(false);
        this._setStatusWindow(null);
        this._home.hide();
        this._status.hide();
        this._syncStatusCompositing();
        this._gestureBar.hide();
        this._edgeGuards.forEach(guard => guard.hide());
        this._releaseStatus();
        this._restoreMobileLockPanel();
        for (const [window, saved] of this._windows) {
            if (!window.get_compositor_private()) continue;
            window.disconnect(saved.unmanagedId);
            window.disconnect(saved.identityId);
            saved.keepIds?.forEach(id => window.disconnect(id));
            if (saved.keepSource) GLib.source_remove(saved.keepSource);
            // A window whose application asked for fullscreen stays fullscreen.
            const fullscreen = saved.fullscreen || clientFullscreen(window);
            if (!fullscreen) window.unmake_fullscreen();
            if (!saved.maximized) window.unmaximize();
            else if (!window.is_maximized()) window.set_maximize_flags(saved.maximized);
            // A window first configured in Mobile has no earlier windowed
            // rectangle. Let Mutter/client defaults restore it on Desktop.
            if (!fullscreen && !saved.maximized && saved.rect.width > 0 && saved.rect.height > 0)
                window.move_resize_frame(false, saved.rect.x, saved.rect.y,
                    saved.rect.width, saved.rect.height);
        }
        this._windows.clear();
        for (const window of this._homeMinimized) {
            if (window.get_compositor_private()) window.unminimize();
        }
        this._homeMinimized.clear();
        this._reservePanelBox(true);
        Main.layoutManager.setChromeHidden(Main.layoutManager.panelBox, false);
        Main.shelf?._sync();
    }

    _queueKeep(window) {
        const saved = this._windows.get(window);
        if (!saved || saved.keepSource) return;
        saved.keepSource = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            saved.keepSource = 0;
            if (!this._destroyed && this.mode !== 'desktop' && !Main.sessionMode.isLocked &&
                this._windows.has(window) && !window.minimized && window.get_compositor_private())
                this._manage(window);
            return GLib.SOURCE_REMOVE;
        });
    }

    // Mobile and Tablet resize applications above the on-screen keyboard
    // (Android's adjustResize) rather than sliding them under it; Desktop,
    // the lock screen and the greeter keep the platform behaviour.
    keyboardResizesWindows() {
        return this.mode !== 'desktop' && !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
    }

    // Logical pixels the on-screen keyboard keeps clear below its keys: the
    // home gesture, which stays above it, and on a phone held upright the
    // thumb gap. The lock screen and greeter have no home gesture but keep
    // the thumb gap; Desktop keeps nothing.
    keyboardInset() {
        const monitor = Main.layoutManager.keyboardMonitor;
        if (!monitor)
            return 0;
        // The display profile describes the primary (built-in) panel only.
        // Insets are logical pixels; the layout monitor is in stage pixels.
        const profile = monitor === Main.layoutManager.primaryMonitor ? this._displayGeometry : null;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const corner = bottomCornerClearance(profile,
            {width: monitor.width / scale, height: monitor.height / scale});
        if (this.mode === 'desktop')
            return corner;
        const locked = Main.sessionMode.isLocked || Main.sessionMode.isGreeter;
        return bottomInset(monitor, this.mode === 'mobile', locked ? 0 : GESTURE_HEIGHT,
            corner);
    }

    _watchInitialConfigure(window) {
        if (this.mode !== 'mobile' || Main.sessionMode.isLocked || Main.sessionMode.isGreeter)
            return;
        const stop = () => {
            for (const id of this._initialWindows.get(window) ?? []) window.disconnect(id);
            this._initialWindows.delete(window);
        };
        this._initialWindows.set(window, [
            window.connect('configure', (_window, config) => {
                if (!config.get_is_initial()) return;
                this._configureMobileWindow(window, config);
                stop();
            }),
            window.connect('unmanaged', stop),
        ]);
    }

    _configureMobileWindow(window, config) {
        if (this.mode !== 'mobile' || Main.sessionMode.isLocked || Main.sessionMode.isGreeter ||
            window.get_transient_for() || !this._manage(window))
            return;
        const monitor = Main.layoutManager.monitors[window.get_monitor()] ?? Main.layoutManager.primaryMonitor;
        if (!monitor) return;
        // The client must draw its first buffer at its real size. Changing it
        // at map is already too late: GTK has painted its remembered windowed
        // size and will expose it before the resize reply. An application
        // that maps already asking for fullscreen gets the whole monitor.
        if (this._placesInWorkArea(window) && !clientFullscreen(window)) {
            const area = Main.layoutManager.getWorkAreaForMonitor(monitor.index);
            config.set_position(area.x, area.y);
            config.set_size(area.width, area.height);
            return;
        }
        config.set_is_fullscreen(true);
        config.set_position(monitor.x, monitor.y);
        config.set_size(monitor.width, monitor.height);
    }

    _manage(window) {
        if (window.get_window_type() !== Meta.WindowType.NORMAL || window.is_override_redirect() ||
            window.is_skip_taskbar())
            return false;
        if (!this._windows.has(window)) {
            this._windows.set(window, {fullscreen: window.is_fullscreen(),
                maximized: window.get_maximize_flags(), rect: window.get_frame_rect()});
            const unmanagedId = window.connect('unmanaged', () => {
                window.disconnect(this._windows.get(window).identityId);
                const kept = this._windows.get(window);
                kept.keepIds?.forEach(id => window.disconnect(id));
                if (kept.keepSource) GLib.source_remove(kept.keepSource);
                this._tasks.unmanaged(window);
                this._windows.delete(window);
                this._homeMinimized.delete(window);
                GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                    if (!this._destroyed && !this._tasks?._switcherPopup && this.mode !== 'desktop' && !Main.sessionMode.isLocked &&
                        !global.get_window_actors().some(actor => actor.meta_window.get_window_type() ===
                            Meta.WindowType.NORMAL && !actor.meta_window.minimized &&
                            actor.meta_window.showing_on_its_workspace()))
                        this._home.show();
                    return GLib.SOURCE_REMOVE;
                });
            });
            this._windows.get(window).unmanagedId = unmanagedId;
            this._windows.get(window).identityId = window.connect('notify::gtk-application-id', () => {
                if (this._tasks.pending) this._tasks.manage(window);
            });
            // Handheld windows are placed by the Shell. A window that leaves
            // its place (a client or a stray move unfullscreens or
            // unmaximizes it) is put back.
            this._windows.get(window).keepIds = ['notify::fullscreen', 'notify::maximized-horizontally',
                'notify::maximized-vertically'].map(signal => window.connect(signal, () => this._queueKeep(window)));
            for (const signal of ['notify::gtk-unique-bus-name', 'notify::gtk-window-object-path'])
                this._windows.get(window).keepIds.push(window.connect(signal, () => this._watchToolkit(window)));
            this._watchToolkit(window);
            // An application that asks for fullscreen in a side-by-side pair
            // takes the whole screen.
            if (typeof window.get_client_fullscreen === 'function') {
                this._windows.get(window).keepIds.push(window.connect('notify::client-fullscreen', () => {
                    if (clientFullscreen(window) && this._tasks.groupFor(window)) this._tasks.fill(window);
                }));
            }
        }
        if (!this._tasks.manage(window)) this._placeHandheldWindow(window);
        return true;
    }

    // A handheld window the side-by-side tasks do not place.
    _placeHandheldWindow(window) {
        if (this._placesInWorkArea(window)) {
            // The status bar reserves the top edge in Mobile, so the work area
            // starts below it; in Tablet nothing is reserved and the work area
            // is the whole screen, under the status bar. The transparent
            // gesture strip floats over the bottom of the window. The Shell
            // maximizes rather than fullscreens, so a client sees fullscreen
            // only when it asked for it: a window whose application asked
            // (a video, a game) keeps it, and the bars step aside
            // (_barsStepAside). Fullscreen the Shell gave a window earlier,
            // before this rule, becomes the work area; fullscreen the Shell
            // took from a window that asked is given back.
            if (clientFullscreen(window)) {
                if (!window.is_fullscreen())
                    window.make_fullscreen();
                return;
            }
            if (window.is_fullscreen() && typeof window.get_client_fullscreen === 'function')
                window.unmake_fullscreen();
            if (!window.is_fullscreen() && !window.is_maximized())
                window.maximize();
        } else {
            window.make_fullscreen();
            // An earlier toolkit drops its status inset while maximized, also
            // under fullscreen.
            if (this._windows.get(window)?.earlierToolkit && window.is_maximized())
                window.unmaximize();
        }
    }

    // LumaUI windows say that they keep their status inset when Tablet
    // maximizes them (the luma-tablet-maximized action). One that has only
    // luma-status-ink comes from an earlier toolkit, which takes a maximized
    // handheld window for one placed below the status bar: Tablet keeps it
    // fullscreen, as before, and the bars stay (it did not ask).
    _watchToolkit(window) {
        const saved = this._windows.get(window);
        const name = window.get_gtk_unique_bus_name?.(), path = window.get_gtk_window_object_path?.();
        if (!saved || !name || !path || saved.toolkitPath === path) return;
        saved.toolkitPath = path;
        Gio.DBus.session.call(name, path, 'org.gtk.Actions', 'List', null, new GLib.VariantType('(as)'),
            Gio.DBusCallFlags.NONE, -1, this._cancellable, (bus, result) => {
                try {
                    const [actions] = bus.call_finish(result).deepUnpack();
                    if (this._windows.get(window) !== saved) return;
                    saved.earlierToolkit = earlierToolkit(actions);
                    if (saved.earlierToolkit) this._queueKeep(window);
                } catch (_error) { /* No actions: not a LumaUI window. */ }
            });
    }

    // Tablet and Mobile maximize ordinary clients into the work area. Only
    // Android task windows, which inset themselves from bars.json, are kept
    // full screen. Fullscreen is the client's own state: LumaUI drops its
    // frame and safe areas for it, browsers and players hide their chrome.
    _placesInWorkArea(window) {
        if (isAndroidTaskWindow(window)) return false;
        return this.mode === 'mobile' || this.mode === 'tablet' && !this._windows.get(window)?.earlierToolkit;
    }

    // Applications that draw nothing special for the Shell's status bar would
    // put their own top controls under it, where its pull takes every touch.
    // In Mobile the status bar reserves the top edge as a strut instead. The
    // gesture strip is drawn transparent and takes no taps in Mobile (the
    // swipe is a global gesture), so it reserves nothing and windows reach
    // the bottom edge.
    _reserveStatusBar(reserve) {
        if (this._statusReserved === reserve)
            return;
        this._statusReserved = reserve;
        Main.layoutManager.untrackChrome(this._status);
        Main.layoutManager.trackChrome(this._status, {affectsStruts: reserve, trackFullscreen: false});
    }

    // The hidden top panel's box keeps the strut it was added with: in
    // Tablet it moved the work area 34 px down, so a side-by-side pair (the
    // only windows Tablet does not make fullscreen) started under the status
    // bar with wallpaper above it, and below the inset its apps keep for the
    // bar themselves. Handheld modes release it; Desktop gets it back.
    _reservePanelBox(reserve) {
        const box = Main.layoutManager.panelBox;
        if (this._panelBoxReserved === reserve || !box)
            return;
        this._panelBoxReserved = reserve;
        Main.layoutManager.untrackChrome(box);
        Main.layoutManager.trackChrome(box, {affectsStruts: reserve, trackFullscreen: true});
    }

    // Tablet and Mobile give the screen to an application that asked for
    // fullscreen itself (a game, a video): the status bar and the home gesture
    // bar step aside until it leaves fullscreen or Home opens. A pull from the
    // top edge (StatusPulls) or the bottom edge (the home pan) peeks them;
    // Quick Options, the calendar or notifications open over it keep them.
    _barsStepAside(peek = this._barsPeek) {
        const menus = Main.panel.statusArea;
        return barsStepAside(this.mode, {clientFullscreen: clientFullscreen(this._statusWindow),
            home: this._home.visible, peek: Boolean(peek),
            menus: Boolean(menus.quickSettings?.menu.isOpen || menus.dateMenu?.menu.isOpen ||
                this._handheldOptions?.isOpen || peekNotificationLip()?.isOpen)});
    }

    _syncBars() {
        if (this._destroyed) return;
        const unlocked = !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
        const wasVisible = this._status.visible;
        this._status.visible = this.mode !== 'desktop' && unlocked && !this._barsStepAside();
        this._syncGestureVisibility();
        this._tasks?.sync();
        this._syncClockText();
        this._syncEdgeGuards();
        // Peeked over a fullscreen application, the bars slide in from their
        // edges; the application's own content does not move.
        if (this._status.visible && !wasVisible && clientFullscreen(this._statusWindow))
            this._slideInBars();
    }

    // Peeked bars stay while the pull lasts (holding) and PEEK_MS after it,
    // longer while something opened from them is open.
    peekBars(holding) {
        if (this._peekSource) GLib.source_remove(this._peekSource);
        this._peekSource = 0;
        this._barsPeek = true;
        if (!holding) {
            this._peekSource = GLib.timeout_add(GLib.PRIORITY_DEFAULT, PEEK_MS, () => {
                const menus = Main.panel.statusArea;
                if (menus.quickSettings.menu.isOpen || menus.dateMenu.menu.isOpen || this._statusPulls?.owner ||
                    this._handheldOptions?.isOpen || peekNotificationLip()?.isOpen)
                    return GLib.SOURCE_CONTINUE;
                this._peekSource = 0;
                this._barsPeek = false;
                this._syncBars();
                return GLib.SOURCE_REMOVE;
            });
        }
        this._syncBars();
    }

    _endPeek() {
        if (this._peekSource) GLib.source_remove(this._peekSource);
        this._peekSource = 0;
        this._barsPeek = false;
    }

    _syncStatusCompositing() {
        // Fullscreen scanout can bypass shell chrome on the physical output
        // even when a compositor screenshot includes it. Like notifications,
        // the persistent status overlay owns one balanced compositing hold.
        const visible = this._status.visible && this.mode !== 'desktop' &&
            !this._destroyed && !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
        if (visible === Boolean(this._statusComposited)) return;
        if (visible) global.compositor.disable_unredirect();
        else global.compositor.enable_unredirect();
        this._statusComposited = visible;
    }

    // The status clock adds the date while it shows over a fullscreen
    // application, where nothing else on screen tells it.
    _syncClockText() {
        if (!this._time || !this._clock) return;
        const time = this._clock.clock.trim();
        if (this.mode === 'desktop' || !clientFullscreen(this._statusWindow)) {
            this._time.text = time;
            return;
        }
        const date = new Date().toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short'});
        this._time.text = `${date}  ${time}`;
    }

    _syncEdgeGuards() {
        const guard = !this._status.visible && this._barsStepAside() &&
            !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
        const band = PEEK_EDGE * (this._scale ?? 1);
        const [top, bottom] = this._edgeGuards;
        top.set_position(this._status.x, this._status.y);
        top.set_size(this._status.width, band);
        bottom.set_position(this._gestureBar.x, this._gestureBar.y + this._gestureBar.height - band);
        bottom.set_size(this._gestureBar.width, band);
        top.visible = bottom.visible = guard;
    }

    _slideInBars() {
        for (const [actor, from] of [[this._status, -this._status.height],
            [this._gestureBar, this._gestureBar.height]]) {
            if (!actor.visible) continue;
            actor.remove_transition('translation-y');
            actor.translation_y = from;
            actor.ease({translation_y: 0, duration: PEEK_SLIDE_MS, mode: Clutter.AnimationMode.EASE_OUT_CUBIC});
        }
    }

    _restoreMobileLockPanel() {
        if (!this._mobileLockPanel) return;
        Main.panel.visible = this._mobileLockPanel.visible;
        this._mobileLockPanel = null;
    }

    _queueVisibilitySync() {
        if (this._destroyed || this._visibilitySource) return;
        // Session-mode listeners and the screen shield finish their transition
        // in the same main-loop turn. Restore borrowed status actors afterwards.
        this._visibilitySource = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._visibilitySource = 0;
            if (!this._destroyed) this._syncVisibility();
            return GLib.SOURCE_REMOVE;
        });
    }

    _syncVisibility() {
        const unlocked = !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
        const mobileLock = this.mode === 'mobile' && Main.sessionMode.isLocked && !Main.sessionMode.isGreeter;
        if (!mobileLock) this._restoreMobileLockPanel();
        else {
            this._mobileLockPanel ??= {visible: Main.panel.visible};
            Main.panel.hide();
        }
        if (!unlocked && !this._lockSnapshot && this.mode !== 'desktop') {
            this._lockSnapshot = {home: this._home.visible,
                minimized: [...this._windows.keys()].filter(window => window.minimized)};
        }
        if (unlocked && this._lockSnapshot) {
            const saved = this._lockSnapshot;
            this._lockSnapshot = null;
            if (this.mode !== 'desktop') {
                // Mapping is deliberately ignored behind the lock screen.
                // Adopt those clients now, before restoring the visible Home.
                for (const actor of global.get_window_actors()) {
                    const window = actor.meta_window;
                    if (!this._windows.has(window) && this._manage(window) && saved.home) {
                        window.minimize();
                        this._homeMinimized.add(window);
                    }
                }
                for (const window of saved.minimized)
                    if (window.get_compositor_private()) window.minimize();
                const hasVisibleWindow = [...this._windows.keys()].some(window =>
                    window.get_compositor_private() && !window.minimized &&
                    window.showing_on_its_workspace());
                if (saved.home || !hasVisibleWindow) {
                    this._home.show();
                    this._home.grab_key_focus();
                }
            }
        }
        if (this.mode !== 'desktop') {
            if (unlocked) this._loanStatus();
            else {
                try {
                    this._releaseStatus();
                } catch (error) {
                    logError(error, 'Failed to return handheld status actors');
                }
            }
        }
        this._status.visible = this.mode !== 'desktop' && unlocked && !this._barsStepAside();
        this._syncGestureVisibility();
        if (!unlocked) { this._home.hide(); this._handheldOptions.close(); }
        if (!unlocked) this._editor.setEditing(false);
        this._editor.syncVisibility();
        this._tasks.setMode();
    }

    _syncGestureVisibility() {
        this._gestureBar.reactive = this.mode !== 'mobile';
        this._gestureBar.visible = !this._destroyed && this.mode !== 'desktop' &&
            !Main.sessionMode.isLocked && !Main.sessionMode.isGreeter && !this._barsStepAside() &&
            !Main.panel.statusArea.quickSettings.menu.isOpen && !peekNotificationLip()?.isOpen;
        // The home gesture stays reachable above the on-screen keyboard,
        // which keeps keyboardInset() clear for it.
        if (this._gestureBar.visible && this._gestureBar.get_parent() === Main.layoutManager.keyboardBox.get_parent())
            this._gestureBar.get_parent().set_child_above_sibling(this._gestureBar, Main.layoutManager.keyboardBox);
    }

    _setStatusWindow(window) {
        window = window?.get_transient_for() ?? window;
        if (window === this._statusWindow) {
            this._updateStatusStyle();
            return;
        }
        for (const [object, id] of this._statusWindowSignals) object.disconnect(id);
        this._statusWindowSignals = [];
        this._statusWindow = window;
        const bind = () => {
            for (const [object, id] of this._statusActionSignals) object.disconnect(id);
            this._statusActionSignals = [];
            this._statusActions = null;
            const name = window?.get_gtk_unique_bus_name();
            const path = window?.get_gtk_window_object_path();
            if (name && path) {
                const actions = Gio.DBusActionGroup.get(Gio.DBus.session, name, path);
                this._statusActions = actions;
                for (const signal of ['action-added', 'action-removed', 'action-state-changed'])
                    this._statusActionSignals.push([actions, actions.connect(signal, () => this._updateStatusStyle())]);
            }
            this._updateStatusStyle();
        };
        if (window) {
            for (const signal of ['notify::gtk-unique-bus-name', 'notify::gtk-window-object-path'])
                this._statusWindowSignals.push([window, window.connect(signal, bind)]);
            this._statusWindowSignals.push([window, window.connect('unmanaged', () => this._setStatusWindow(null))]);
            if (typeof window.get_client_fullscreen === 'function')
                this._statusWindowSignals.push([window, window.connect('notify::client-fullscreen', () => this._syncBars())]);
        }
        bind();
        this._syncBars();
    }

    _updateStatusStyle() {
        if (!this._status) return;
        const hint = this._statusActions?.get_action_state('luma-status-ink')?.deep_unpack();
        const treatment = this._settings.get_user_value('surface-treatment')?.deep_unpack();
        const darkSurface = treatment ? treatment === 'dark' : this._state?.appearance === 'prefer-dark';
        const tint = this._home.visible ? null : this._statusTint;
        this._statusInk = this._home.visible ? 'light' :
            ['light', 'dark'].includes(hint) ? hint : this._sampledInk?.all ?? (darkSurface ? 'light' : 'dark');
        this._status.set_style(`padding: 0 ${this._safeStatus?.right ?? this._statusInset ?? 24}px 0 ${this._safeStatus?.left ?? this._statusInset ?? 24}px;` +
            `color: ${this._statusInk === 'light' ? '#ffffff' : '#191b1f'};` +
            (tint ? `background-color: rgb(${tint.red}, ${tint.green}, ${tint.blue});` : ''));
        this._tasks?.updateInk();
    }

    _queueInkSample() {
        if (this._inkSampling || this._home.visible || !this._statusWindow || !this._status.visible ||
            this.mode === 'desktop' || Main.sessionMode.isLocked || Main.sessionMode.isGreeter)
            return;
        // Sample once the stage has settled. Every pick repaints the stage off
        // screen and reads it back on the compositor thread, about a frame
        // each, so sampling while content moves (a scroll, an animation)
        // dropped a run of frames every INK_SAMPLE_MS. Content that never
        // stops painting is still sampled every INK_SETTLE_MAX_MS.
        const now = GLib.get_monotonic_time() / 1000;
        this._inkSampleLastPaintAt = now;
        if (this._inkSampleSource) return;
        this._inkSampleQueuedAt = now;
        const sampleWhenDue = () => {
            const current = GLib.get_monotonic_time() / 1000;
            const due = Math.min(this._inkSampleLastPaintAt + INK_SAMPLE_MS,
                this._inkSampleQueuedAt + INK_SETTLE_MAX_MS);
            if (current < due) {
                this._inkSampleSource = GLib.timeout_add(GLib.PRIORITY_LOW,
                    Math.ceil(due - current), sampleWhenDue);
                return GLib.SOURCE_REMOVE;
            }
            this._inkSampleSource = 0;
            this._sampleInk();
            return GLib.SOURCE_REMOVE;
        };
        this._inkSampleSource = GLib.timeout_add(GLib.PRIORITY_LOW, INK_SAMPLE_MS, sampleWhenDue);
    }

    // Applications without an explicit hint (Android, X11, other toolkits)
    // get ink for the colour under the bar: its top pixel row, clear of the
    // clock, indicators and the centred island. The gesture handle follows
    // the bottom row beside it.
    // An ordinary application placed below the status bar and filling the
    // screen (Mobile) lends the bar its top colour, as a phone's status bar
    // takes the app's: the bar paints that colour and its ink follows it.
    // Android task windows already draw under the bar, a client fullscreen
    // has no bar, and Home and the app switcher show the wallpaper. In Tablet
    // every window reaches the top edge and draws its own background there,
    // one or two of them side by side: a band in one colour would cover it.
    _tintsStatus(window) {
        if (this.mode !== 'mobile' || !window || this._home.visible || this._tasks?._switcherPopup ||
            !this._status.visible || !this._placesInWorkArea(window) || clientFullscreen(window) || window.minimized)
            return false;
        const work = Main.layoutManager.getWorkAreaForMonitor(window.get_monitor());
        const frame = window.get_frame_rect();
        return frame.x <= work.x && frame.y <= work.y && frame.x + frame.width >= work.x + work.width;
    }

    // The bar's colour from the app's top row: the colour most of the four
    // samples share.
    _tintFrom(colors) {
        const near = (a, b) => Math.abs(a.red - b.red) + Math.abs(a.green - b.green) + Math.abs(a.blue - b.blue) <= 24;
        let best = [];
        for (const color of colors) {
            const group = colors.filter(other => near(color, other));
            if (group.length > best.length) best = group;
        }
        const mean = key => Math.round(best.reduce((sum, color) => sum + color[key], 0) / best.length);
        return {red: mean('red'), green: mean('green'), blue: mean('blue')};
    }

    _sampleInk() {
        const display = Main.layoutManager.primaryMonitor;
        if (!display || this._home.visible || !this._statusWindow || this.mode === 'desktop') return;
        this._inkSampling = true;
        try {
            this._screenshot ??= new Shell.Screenshot();
            const edge = Math.round(this._scale ?? 1);
            const point = (fraction, y) => [display.x + Math.round(display.width * fraction), y];
            const tints = this._tintsStatus(this._statusWindow);
            // Tinting reads the app's own top row, just under the bar;
            // otherwise the row under the bar itself.
            const topRow = tints ? Math.round(this._status.y + this._status.height) + edge : display.y + edge;
            const points = [0.06, 0.3, 0.7, 0.94].map(fraction => point(fraction, topRow));
            points.push(...[0.06, 0.94].map(fraction => point(fraction,
                display.y + display.height - 1 - edge)));
            const pixels = this._screenshot.pick_colors(new GLib.Variant('a(ii)', points))?.deep_unpack();
            if (pixels?.length !== points.length) throw Error('Status ink capture failed');
            const colors = pixels.slice(0, 4).map(([red, green, blue]) => ({red, green, blue}));
            const bottom = pixels.slice(4).map(([red, green, blue]) => ({red, green, blue}));
            const tint = tints ? this._tintFrom(colors) : null;
            const ink = tint ? inkFor([tint]) : null;
            const sampled = tint
                ? {all: ink, left: ink, right: ink, bottom: inkFor(bottom)}
                : {all: inkFor(colors), left: inkFor(colors.slice(0, 2)), right: inkFor(colors.slice(2)), bottom: inkFor(bottom)};
            if (!this._destroyed && (JSON.stringify(sampled) !== JSON.stringify(this._sampledInk) ||
                JSON.stringify(tint) !== JSON.stringify(this._statusTint ?? null))) {
                this._sampledInk = sampled;
                this._statusTint = tint;
                this._updateStatusStyle();
            }
        } catch (error) {
            if (!this._destroyed) console.warn(`Status ink sample failed: ${error.message}`);
        } finally {
            this._inkSampling = false;
        }
    }

    // Applications that draw under Shell chrome (Android's status and
    // navigation bar insets) read the chrome's logical heights here.
    _publishBars(top, bottom) {
        // clientFullscreen: in Tablet and Mobile a window is fullscreen only
        // when its application asked. LumaUI drops its frame on that word; a
        // Shell that makes every window fullscreen does not say it.
        const clientFullscreen = typeof Meta.Window.prototype.get_client_fullscreen === 'function';
        const text = `${JSON.stringify({schema: 1, mode: this.mode, top, bottom, clientFullscreen})}\n`;
        if (text === this._publishedBars) return;
        try {
            const directory = GLib.build_filenamev([GLib.get_user_runtime_dir(), 'luma-shell']);
            GLib.mkdir_with_parents(directory, 0o700);
            GLib.file_set_contents(GLib.build_filenamev([directory, 'bars.json']), text);
            this._publishedBars = text;
        } catch (error) {
            console.warn(`Unable to publish bar heights: ${error.message}`);
        }
    }

    _syncAccessibilityStyles() {
        const highContrast = St.Settings.get().high_contrast;
        const opaque = highContrast || this._settings.get_boolean('reduce-transparency');
        for (const actor of [this._home, this._options, peekNotificationLip()].filter(Boolean)) {
            if (highContrast) actor.add_style_class_name('high-contrast');
            else actor.remove_style_class_name('high-contrast');
        }
        if (opaque) this._home.add_style_class_name('opaque');
        else this._home.remove_style_class_name('opaque');
        this._handheldOptions?.syncAccessibility();
        this._queueRebuild();
    }

    showHome() {
        if (this.mode === 'desktop' || Main.sessionMode.isLocked || Main.sessionMode.isGreeter)
            return;
        this._syncVisibility();
        this._tasks.beginLift();
        this._tasks.beforeHome();
        // State, app and monitor signals keep Home current while hidden. Reuse
        // its actors on return instead of rebuilding every icon and widget on
        // the same frame as the navigation animation.
        const rect = this._tasks.homeRect() ?? Main.layoutManager.primaryMonitor;
        if (rect && (!this._layout || this._home.x !== rect.x || this._home.y !== rect.y ||
            this._home.width !== rect.width || this._home.height !== rect.height))
            this._rebuild();
        for (const actor of global.get_window_actors()) {
            const window = actor.meta_window;
            if (window.get_window_type() === Meta.WindowType.NORMAL && !window.minimized) {
                this._homeMinimized.add(window);
                Main.wm.skipNextEffect(actor);
                window.minimize();
            }
        }
        this._home.show();
        this._tasks.finishLift(true);
        this._home.grab_key_focus();
        this._tasks.sync();
    }

    _catalog() {
        return this._appSystem.get_installed().filter(info => {
            if (!(info instanceof GioUnix.DesktopAppInfo) || !info.should_show() || info.get_boolean('Terminal'))
                return false;
            return info.get_string('Type') === 'Application' &&
                !hiddenFromHome(info.get_id(), info.get_display_name());
        }).sort((a, b) => a.get_display_name().localeCompare(b.get_display_name()));
    }

    _launch(info) {
        this._editor.setEditing(false);
        if (this._tasks.launchFromHome(info)) return;
        this._tasks.closeOverlay();
        const app = this._appSystem.lookup_app(info.get_id());
        try {
            if (app) app.activate();
            else info.launch([], global.create_app_launch_context(0, -1));
            // The map/focus handlers replace Home when the app has a buffer.
            // Hiding it at dispatch exposed bare wallpaper throughout startup.
        } catch (error) { Main.notifyError(_('Unable to open application'), error.message); }
    }

    _appButton(info, dock = false) {
        const result = button(info.get_display_name(), () => {
            if (this._editor.editing && !dock) this._editor.select(info.get_id());
            else this._launch(info);
        },
            dock ? 'luma-converged-dock-app' : 'luma-converged-app');
        const box = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL,
            x_align: Clutter.ActorAlign.CENTER, style_class: 'luma-converged-app-content'});
        box.add_child(new St.Icon({gicon: info.get_icon(), icon_size: this._homeIconSize ?? 60,
            x_align: Clutter.ActorAlign.CENTER}));
        if (!dock && this._homePreferences().showLabels) {
            const caption = new St.Label({text: info.get_display_name(),
                style_class: 'luma-converged-app-label', x_align: Clutter.ActorAlign.CENTER});
            caption.clutter_text.ellipsize = Pango.EllipsizeMode.END;
            box.add_child(caption);
        }
        if (this._layout?.compact) {
            box.set_style('spacing: 3px;');
            box.x_align = Clutter.ActorAlign.FILL;
            for (const child of box.get_children()) {
                if (child instanceof St.Label) child.set_style(`font-size: ${this._layout.labelSize ?? 10}px;`);
            }
            result.set_style('padding: 2px; min-width: 0; min-height: 0;');
            result.clip_to_allocation = true;
        }
        result.set_child(box);
        return result;
    }

    _queueRebuild() {
        if (this._rebuildSource) return;
        this._rebuildSource = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 150, () => {
            if (this._editor.dragging || this._editor.resizing || this._editor.savingResize || this._editor.reflowing) return GLib.SOURCE_CONTINUE;
            this._rebuildSource = 0;
            this._rebuild();
            return GLib.SOURCE_REMOVE;
        });
    }

    _rebuild() {
        Main.foldScreens?.moved();
        if (this.mode === 'desktop') return;
        if (this._editor.dragging || this._editor.resizing || this._editor.savingResize || this._editor.reflowing) { this._queueRebuild(); return; }
        const display = Main.layoutManager.primaryMonitor;
        if (!display) return;
        const monitor = this._tasks.homeRect() ?? display;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        this._scale = scale;
        this._pageSwipe.enabled = false;
        this._editor.resetItems();
        this._dots = null;
        this._home.destroy_all_children();
        this._home.set_position(monitor.x, monitor.y);
        this._home.set_size(monitor.width, monitor.height);
        this._status.set_position(display.x, display.y);
        this._status.set_size(display.width, STATUS_HEIGHT * scale);
        if (display.width / scale < 360) this._status.add_style_class_name('narrow');
        else this._status.remove_style_class_name('narrow');
        const lip = peekNotificationLip();
        if (lip && lip !== this._gestureLip) {
            this._gestureLip = lip;
            this._connect(lip, 'notify::height', () => this._syncGestureVisibility());
        }
        if (lip?.get_parent() === Main.uiGroup) {
            Main.uiGroup.set_child_above_sibling(lip, this._status);
            lip._place();
        }
        this._setHandheldQuickOptions(true);
        this._gestureBar.set_position(display.x, display.y + display.height - GESTURE_HEIGHT * scale);
        this._gestureBar.set_size(display.width, GESTURE_HEIGHT * scale);
        this._publishBars(STATUS_HEIGHT, GESTURE_HEIGHT);
        this._apps = this._catalog();
        this._layout = homeLayout(monitor.width / scale, monitor.height / scale,
            this.mode, this._apps.length, {}, this._homePreferences(), this._density);
        this._homeIconSize = this._layout.iconSize ?? 60;
        if (this._layout.compact) this._home.add_style_class_name('compact-home');
        else this._home.remove_style_class_name('compact-home');
        // A dense compact grid keeps fixed widget text; a roomy one sizes its
        // values from the layout (widgetFontSize) on each widget below and
        // keeps its text roles on the type scale (roomy-home).
        if (this._layout.compact && !this._layout.widgetFontSize) this._home.add_style_class_name('dense-home');
        else this._home.remove_style_class_name('dense-home');
        if (this._layout.compact && this._layout.widgetFontSize) this._home.add_style_class_name('roomy-home');
        else this._home.remove_style_class_name('roomy-home');
        let metrics = {};
        if (this._apps.length) {
            const probe = this._appButton(this._apps[0]);
            this._home.add_child(probe);
            metrics = {cellHeight: Math.ceil(probe.get_preferred_height(-1)[1] / scale),
                minimumCellWidth: Math.ceil(probe.get_preferred_width(-1)[0] / scale) + 16};
            probe.destroy();
        }
        this._statusInset = this.mode === 'tablet' ? tabletFrame.edge :
            homeLayout(display.width / scale, display.height / scale, this.mode, this._apps.length, metrics,
                this._homePreferences(), this._density).inset;
        const layout = homeLayout(monitor.width / scale, monitor.height / scale,
            this.mode, this._apps.length, metrics, this._homePreferences(), this._density);
        this._layout = layout;
        this._homeIconSize = layout.iconSize ?? 60;
        const safe = statusInsets(this._displayGeometry, display, STATUS_HEIGHT * scale,
            (layout.compact ? 12 : this._statusInset) * scale, 8 * scale);
        this._safeStatus = {left: safe.left / scale, right: safe.right / scale};
        this._status.set_style(`padding: 0 ${safe.right / scale}px 0 ${safe.left / scale}px;` +
            `color: ${this._statusInk === 'light' ? '#ffffff' : '#191b1f'};`);
        const definitions = [...this._widgetHosts.values()].map((widget, index) => ({id: widget.id,
            kind: 'widget', w: layout.compact ? (index % 2 ? layout.columns - layout.widgetColumns : layout.widgetColumns) : widget.columns ?? 2, h: widget.rows ?? 2,
            minW: widget.minColumns ?? widget.columns ?? 2, minH: widget.minRows ?? widget.rows ?? 2,
            maxW: widget.maxColumns, maxH: widget.maxRows}));
        definitions.push(...this._apps.map(info => ({id: info.get_id(), kind: 'app', w: layout.appColumns ?? 1, h: 1})));
        const columns = Math.min(32, layout.columns);
        const rows = Math.min(32, Math.max(1, layout.otherRows));
        layout.columns = columns;
        this._gridKey = `${this.mode}:${columns}x${rows}`;
        const layouts = this._state?.home_layouts ?? {};
        const saved = layouts[this._gridKey] ?? Object.entries(layouts)
            .filter(([key]) => key.startsWith(`${this.mode}:`))
            .sort((a, b) => Math.abs(a[1].columns - columns) + Math.abs(a[1].rows - rows) -
                Math.abs(b[1].columns - columns) - Math.abs(b[1].rows - rows))[0]?.[1];
        this._grid = reconcileGrid(saved, definitions, columns, rows);
        layout.pages = this._grid.pages.length;
        this._updateStatusStyle();
        this._page = Math.min(this._page, layout.pages - 1);
        const viewport = new St.Widget({clip_to_allocation: true,
            width: monitor.width, height: monitor.height - (layout.compact ? layout.bottom : 120) * scale});
        this._home.add_child(viewport);
        this._strip = new St.Widget({width: monitor.width * layout.pages,
            height: monitor.height - (layout.compact ? layout.bottom : 120) * scale});
        viewport.add_child(this._strip);
        this._pageViews = [];
        const cellWidth = layout.contentWidth / layout.columns;
        const rtl = Clutter.get_default_text_direction() === Clutter.TextDirection.RTL;
        for (let page = 0; page < layout.pages; page++) {
            const pageView = new St.Widget({width: monitor.width, height: monitor.height - (layout.compact ? layout.bottom : 120) * scale,
                visible: page === this._page});
            pageView.set_position((rtl ? layout.pages - 1 - page : page) * monitor.width, 0);
            this._pageViews.push(pageView);
            this._strip.add_child(pageView);
            const gridTop = layout.top;
            for (const record of this._grid.pages[page]) {
                const info = this._apps.find(app => app.get_id() === record.id);
                const host = this._widgetHosts.get(record.id);
                const item = record.kind === 'app' ? this._appButton(info) : host.createActor();
                item.clip_to_allocation = true;
                // The widget sheet's em sizes follow this base.
                if (record.kind === 'widget' && layout.widgetFontSize)
                    item.set_style(`font-size: ${layout.widgetFontSize}px;`);
                pageView.add_child(item);
                const inset = record.kind === 'widget' ? (layout.compact ? 3 : (host.gap ?? 12) / 2) : 0;
                item.set_position((layout.inset + (rtl ? layout.columns - record.x - record.w : record.x) * cellWidth + inset) * scale,
                    (gridTop + record.y * layout.rowHeight + inset) * scale);
                item.set_size((cellWidth * record.w - inset * 2) * scale,
                    (layout.rowHeight * record.h - 8 - inset * 2) * scale);
                if (!this._tasks.pickerSide) this._editor.attach(item, record, () => record.kind === 'app'
                    ? new St.Icon({gicon: info.get_icon(), icon_size: this._homeIconSize ?? 60})
                    : new Clutter.Clone({source: item}));
            }
        }
        this._pageVisibilityKey = null;
        this._strip.connect('notify::translation-x', () => this._syncPageViews(this._paintedPage()));
        this._strip.translation_x = this._pageOffset(this._page);
        this._syncPageViews(this._page);
        this._buildDock({...monitor, x: 0, y: 0});
        this._buildPageIndicators(monitor);
        this._pageSwipe.enabled = this._home.visible && layout.pages > 1;
        this._editor.setEditing(this._editor.editing);
        if (this._editor.picked)
            this._editor.items.get(this._editor.picked)?.actor.grab_key_focus();
        if (this._tasks.active) this._tasks.layout();
    }

    _buildPageIndicators(monitor) {
        this._dots?.destroy();
        this._dots = null;
        if (this._layout.pages > 1) {
            const dots = new St.BoxLayout({style_class: 'luma-converged-pages'});
            const spacing = 14;
            const count = Math.min(this._layout.pages,
                Math.max(1, Math.floor((monitor.width / this._scale - 24) / spacing)), 7);
            const start = Math.clamp(this._page - Math.floor(count / 2), 0, this._layout.pages - count);
            for (let index = start; index < start + count; index++) {
                const dot = button(_('Home page %d of %d').format(index + 1, this._layout.pages), () => {
                    this._settlePage(index, 180);
                }, `luma-converged-page${index === this._page ? ' selected' : ''}`);
                dot.set_child(new St.Widget({style_class: 'luma-converged-page-dot'}));
                dots.add_child(dot);
            }
            this._home.add_child(dots);
            const width = count * spacing * this._scale;
            const compact = this._layout.compact;
            const dotHeight = compact ? this._layout.dotsHeight : 44;
            dots.set_position((monitor.width - width) / 2, monitor.height -
                (compact ? this._layout.dockBottom + this._layout.dockHeight + dotHeight : 156) * this._scale);
            dots.set_size(width, dotHeight * this._scale);
            for (const child of dots.get_children())
                child.set_style(`width: ${spacing}px; height: ${dotHeight}px; padding: 0; min-width: 0;`);
            this._dots = dots;
        }
    }

    _saveHomeGrid(grid, saved = null, failed = null) {
        if (!this._proxy?.g_name_owner) throw new Error(_('Home layout service is unavailable'));
        this._call('SetHomeLayout', new GLib.Variant('(ss)', [this._gridKey, JSON.stringify(grid)]),
            () => { saved?.(); this._refresh(); }, error => {
                failed?.(error);
                Main.notifyError(_('Unable to save Home layout'), error.message);
                if (!failed) this._queueRebuild();
            });
    }

    _appendHomePage() {
        const monitor = {width: this._home.width, height: this._home.height};
        const view = new St.Widget({width: monitor.width, height: monitor.height - (this._layout.compact ? this._layout.bottom : 120) * this._scale});
        this._strip.add_child(view);
        this._pageViews.push(view);
        this._layout.pages = this._pageViews.length;
        this._strip.width = monitor.width * this._layout.pages;
        this._buildPageIndicators(monitor);
        const rtl = Clutter.get_default_text_direction() === Clutter.TextDirection.RTL;
        this._pageViews.forEach((page, index) =>
            page.set_position((rtl ? this._layout.pages - 1 - index : index) * monitor.width, 0));
    }

    _buildDock(monitor, host = this._home, draggable = false) {
        const scale = this._scale;
        const ids = this._state?.favorites ?? [];
        const available = Math.max(46, monitor.width / scale - 40);
        // Keep targets at least 44px on narrow devices. Extra favorites remain
        // available on Home; every visible tile has the same surrounding gap.
        const slots = Math.max(1, Math.min(5, Math.floor((available - 8) / 52)));
        const favorites = ids.map(id => this._apps.find(info => info.get_id() === id)).filter(Boolean).slice(0, slots - 1);
        const count = favorites.length + 1;
        const compact = this._layout?.compact;
        const gap = compact ? 6 : Math.min(14, Math.max(0, (available - 44 * count) / (count + 1)));
        // Dock icons match Home's icons; buttons shrink only when the row is full.
        const iconSize = this._homeIconSize ?? 60;
        const size = Math.min(compact ? iconSize + 4 : iconSize, Math.floor((available - gap * (count + 1)) / count));
        const width = count * size + (count + 1) * gap;
        const height = size + 2 * gap;
        const dock = new St.BoxLayout({style_class: 'luma-converged-dock',
            x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER,
            style: `padding: ${Math.max(0, gap - 1)}px; spacing: ${gap}px;`});
        for (const info of favorites) {
            const item = this._appButton(info, true);
            item.get_child().get_first_child().icon_size = compact ? size - 4 : size;
            item.set_size(size * scale, size * scale);
            dock.add_child(item);
            if (draggable) this._tasks.attachDrag(item, info);
        }
        const search = button(_('Search'), () => Main.lumaSearch?.open(), 'luma-converged-dock-search');
        search.set_style(`width: ${size}px; height: ${size}px; border-radius: ${size * 16 / 60}px;`);
        search.set_size(size * scale, size * scale);
        search.set_child(new St.Icon({icon_name: 'system-search-symbolic', icon_size: Math.round(size * 28 / 60)}));
        dock.add_child(search);
        host.add_child(dock);
        dock.set_size(width * scale, height * scale);
        dock.set_position((monitor.width - width * scale) / 2, monitor.height - (height + (compact ? this._layout.dockBottom : 20)) * scale);
    }

    _changePage(delta) {
        this._settlePage(this._page + delta, 180);
    }

    _pageOffset(progress) {
        const rtl = Clutter.get_default_text_direction() === Clutter.TextDirection.RTL;
        return (rtl ? progress - (this._layout.pages - 1) : -progress) *
            this._home.width;
    }

    _paintedPage() {
        return pageProgress(this._strip.translation_x, this._home.width, this._layout.pages,
            Clutter.get_default_text_direction() === Clutter.TextDirection.RTL);
    }

    _syncPageViews(progress) {
        const [first, last] = visiblePageRange(progress, this._pageViews.length);
        const key = `${first}:${last}`;
        if (key === this._pageVisibilityKey) return;
        this._pageVisibilityKey = key;
        this._pageViews.forEach((view, index) => {
            const visible = index >= first && index <= last;
            // Moving an unchanged page composites one cached layer rather than
            // traversing every icon mask, label and widget for every frame.
            // Hidden pages release their cache; model updates invalidate it.
            view.set_offscreen_redirect(visible ? Clutter.OffscreenRedirect.ALWAYS :
                Clutter.OffscreenRedirect.AUTOMATIC_FOR_OPACITY);
            view.visible = visible;
        });
    }

    _settlePage(page, duration) {
        if (!this._strip || !this._layout) return;
        this._page = Math.clamp(page, 0, this._layout.pages - 1);
        this._syncPageViews(this._paintedPage());
        this._strip.ease({translation_x: this._pageOffset(this._page),
            duration: St.Settings.get().enable_animations ? duration : 0,
            mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
            onComplete: () => {
                this._syncPageViews(this._page);
            }});
        this._buildPageIndicators({width: this._home.width, height: this._home.height});
    }

    destroy() {
        this._destroyed = true;
        for (const [window, ids] of this._initialWindows)
            ids.forEach(id => window.disconnect(id));
        this._initialWindows.clear();
        global.stage.remove_action(this._homePan);
        this._backNavigation.destroy();
        this._tv.destroy();
        this._liveWidgets?.destroy();
        this._callTakeover.destroy();
        this._motion.destroy();
        this._cancellable.cancel();
        this.mode = 'desktop';
        Main.shelf?.setPresentationMode?.('desktop');
        this._leaveHandheld();
        this._statusPulls.destroy();
        this._handheldOptions.destroy();
        this._gridDrag.destroy();
        this._tasks.destroy();
        this._tasks = null;
        if (this._rebuildSource) GLib.source_remove(this._rebuildSource);
        if (this._inkSampleSource) GLib.source_remove(this._inkSampleSource);
        if (this._visibilitySource) GLib.source_remove(this._visibilitySource);
        this._endPeek();
        for (const [object, id] of this._signals) object.disconnect(id);
        this._editor.destroy();
        this._pageSwipe.destroy();
        if (this._optionsInstallIdle) GLib.source_remove(this._optionsInstallIdle);
        if (this._modeTilingRow) {
            const row = this._modeTilingRow;
            const utilities = Main.panel.statusArea.quickSettings.menu._studioUtilities;
            const index = utilities.get_children().indexOf(this._modeUtilityRow);
            this._modeUtilityRow.remove_child(row);
            utilities.insert_child_at_index(row, index);
        }
        this._options.menu.destroy();
        this._options.destroy();
        this._modeUtilityRow?.destroy();
        Main.layoutManager.removeChrome(this._status);
        Main.layoutManager.removeChrome(this._gestureBar);
        this._edgeGuards.forEach(guard => {
            Main.layoutManager.removeChrome(guard);
            guard.destroy();
        });
        Main.layoutManager.removeChrome(this._home);
        this._status.destroy();
        this._gestureBar.destroy();
        this._home.destroy();
        this._clock.run_dispose();
        if (this._stylesheet)
            St.ThemeContext.get_for_stage(global.stage).get_theme().unload_stylesheet(this._stylesheet);
    }
}
