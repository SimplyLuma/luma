// SPDX-License-Identifier: Apache-2.0
// Tablet with another display attached. The tablet's own panel keeps the
// Tablet form; every other display is a Desktop one: its windows are ordinary
// windows the handheld machinery neither places nor counts. With one display,
// and in every other mode, `tablet` is the primary monitor, `split` is false
// and every window is on the tablet.
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {fitPlace, matchDisplay, relativePlace, restack, samePlace, tabletIndex, windowedSize} from './displaysModel.js';

// How long a launch from the tablet waits for its window.
const LAUNCH_MS = 15000;
const MOVE_MS = 10000;
// How often, and how many times, a window is asked for its place.
const SETTLE_MS = 100, SETTLE_TRIES = 15;
const CHANGE_MS = 1500;
const PLACE_SIGNALS = ['position-changed', 'size-changed', 'notify::fullscreen',
    'notify::maximized-horizontally', 'notify::maximized-vertically', 'notify::minimized'];

const ordinary = window => Boolean(window?.get_compositor_private()) &&
    window.get_window_type() === Meta.WindowType.NORMAL &&
    !window.is_override_redirect() && !window.is_skip_taskbar();

export class Displays {
    constructor(home) {
        this.home = home;
        this._external = new Map();
        this._settling = new Map();
        this._origins = new Map();
        this._returned = new Map();
        this._launches = [];
        this._asked = new WeakMap(); // window -> its application opened it maximized
        this._bound = new Map(); // window -> {index, at}: the display it is on its way to
        this._reported = null;
        this._used = null;
        this._usedIndex = -1;
        this._beside = false;
        this._missed = false;
        this.refresh();
    }

    refresh() {
        this.list = this._read();
        this._changedAt = Date.now();
        // Counts from when arrange() sees it: under the lock that is much later.
        this._missed = true;
        this._bound.clear();
        this._layout = this._readLayout();
        this._tabletIndex = tabletIndex(this.list, Main.layoutManager.primaryIndex);
    }

    _read() {
        return global.backend.get_monitor_manager().get_logical_monitors().map(logical => {
            const [monitor] = logical.get_monitors();
            return {index: logical.get_number(), builtIn: monitor.is_builtin(), connector: monitor.get_connector(),
                id: [monitor.get_vendor(), monitor.get_product(), monitor.get_serial()].join('|')};
        });
    }

    _readLayout() {
        return Array.from({length: global.display.get_n_monitors()}, (_, index) => {
            const {x, y, width, height} = global.display.get_monitor_geometry(index);
            return [x, y, width, height].join();
        }).join(' ');
    }

    // Mutter moves windows when a display was plugged in or the tablet was
    // turned: before anyone is told, and some answer late. Nobody moved these.
    get _changing() {
        return this._missed || Date.now() - this._changedAt < CHANGE_MS || this._layout !== this._readLayout();
    }

    get split() {
        return this.home.mode === 'tablet' && Main.layoutManager.monitors.length > 1 && this._tabletIndex >= 0;
    }

    get tablet() {
        return this.split ? Main.layoutManager.monitors[this._tabletIndex] : Main.layoutManager.primaryMonitor;
    }

    onTablet(window) {
        if (!this.split) return true;
        const monitor = this._monitorOf(window);
        return monitor === this._tabletIndex || Boolean(this._settling.get(window)?.kept);
    }
    // A Wayland window is on its new display only once its application has
    // answered. Until then it still reports the one it was created on, and
    // filling that one would hold it there. One that never answers, or was
    // moved again meanwhile, counts where it is.
    _monitorOf(window) {
        const bound = this._bound.get(window);
        if (bound && window.get_monitor() !== bound.index && Date.now() - bound.at < MOVE_MS) return bound.index;
        this._bound.delete(window);
        return window?.get_monitor();
    }

    report() {
        const outputs = this.split
            ? this.list.filter(({index}) => index !== this._tabletIndex).map(({connector}) => connector) : [];
        if (JSON.stringify(outputs) === JSON.stringify(this._reported)) return;
        this._reported = outputs;
        this.home._reportDesktopOutputs(outputs, () => { this._reported = null; });
    }
    forgetReport() { this._reported = null; }

    // -- Opening -----------------------------------------------------------

    // An app started from the tablet's Home, dock or library opens there,
    // wherever the pointer is. Mutter alone opens it on the pointer's display,
    // and a finger does not move the pointer.
    launched(id) {
        this._expire();
        if (this.split) this._launches.push({id, at: Date.now()});
    }
    _expire() {
        this._launches = this._launches.filter(({at}) => Date.now() - at < LAUNCH_MS);
    }

    // Anything else opens where it was asked for: the display last in use.
    // Remembered, because starting an app takes the focus away before its
    // window is there. null is Home.
    used(window) {
        if (window && !ordinary(window)) return;
        this._used = window;
        this._usedIndex = this._monitorOf(window) ?? this._tabletIndex;
    }
    created(window) {
        if (!this.split) return;
        // It may have moved since, or be gone.
        if (this._used?.get_compositor_private()) this._usedIndex = this._monitorOf(this._used);
        this._origins.set(window, this._usedIndex);
        const forget = () => {
            window.disconnect(id);
            this._origins.delete(window);
        };
        const id = window.connect('unmanaged', forget);
    }

    target(window) {
        this._expire();
        const id = this.home._tasks._appId(window);
        if (this._launches.some(launch => launch.id === id)) return this._tabletIndex;
        const origin = this._origins.get(window) ?? window.get_monitor();
        return Main.layoutManager.monitors[origin] ? origin : this._tabletIndex;
    }

    opening(window, maximized) {
        this._asked.set(window, maximized);
    }

    // At map, before the first paint.
    place(window) {
        if (!this._origins.has(window)) return;
        const target = this.target(window);
        this._origins.delete(window);
        if (!this.split || !ordinary(window) || window.get_transient_for()) return;
        const id = this.home._tasks._appId(window);
        this._launches = this._launches.filter(launch => launch.id !== id);
        if (window.get_monitor() === target) return;
        // Mutter maximizes a window that covers most of the display it is
        // created on. That was the tablet, not the one it opens on.
        if (target !== this._tabletIndex && window.get_maximize_flags() && this._asked.get(window) === false)
            window.unmaximize();
        this._bound.set(window, {index: target, at: Date.now()});
        const gone = window.connect('unmanaged', () => {
            window.disconnect(gone);
            this._bound.delete(window);
        });
        window.move_to_monitor(target);
    }

    // The app's own window on the tablet, or the one it has on another display.
    windowFor(app) {
        const windows = app?.get_windows().filter(ordinary) ?? [];
        return windows.find(window => this.onTablet(window)) ?? windows[0] ?? null;
    }

    // `then` runs once the window has taken the whole tablet. Half of it at once
    // would leave its shadow on the other display, and it would keep the form
    // it had there.
    bring(window, then = null) {
        if (this.onTablet(window)) {
            then?.();
            return;
        }
        this._forget(window);
        window.unminimize();
        this._bound.delete(window);
        window.move_to_monitor(this._tabletIndex);
        // A Wayland window is there only once its application has answered.
        if (then) {
            const {x, y, width, height} = this.tablet;
            this._settle(window, {x, y, width, height}, {kept: true, whole: true, then});
        }
        this.home._manage(window);
    }

    // -- Keeping track -----------------------------------------------------

    _forget(window) {
        this._stopSettling(window);
        const record = this._external.get(window);
        record?.signals.forEach(id => window.disconnect(id));
        this._external.delete(window);
    }

    _track(window) {
        const display = this.list.find(({index}) => index === window.get_monitor());
        if (!display) return;
        let record = this._external.get(window);
        if (!record) {
            record = {signals: [...PLACE_SIGNALS.map(signal => window.connect(signal, () => this._remember(window))),
                window.connect('unmanaged', () => this._forget(window))]};
            this._external.set(window, record);
        }
        record.display = display;
        record.away = false;
        this._remember(window);
    }

    // Mutter moves the windows of an unplugged display before anyone is told,
    // so only a place on the window's own display is remembered.
    _remember(window) {
        const record = this._external.get(window);
        if (!record || record.away || !this.split || this._settling.has(window) ||
            record.place && this._changing)
            return;
        const now = this._read().find(({index}) => index === window.get_monitor());
        const monitor = Main.layoutManager.monitors[now?.index];
        if (now?.connector !== record.display.connector || !monitor) return;
        const full = window.is_fullscreen(), maximized = window.get_maximize_flags();
        record.place = {full, maximized, minimized: window.minimized,
            rect: full || maximized || window.minimized ? record.place?.rect ?? null
                : relativePlace(window.get_frame_rect(), monitor)};
    }

    // Puts every window under the rules of the display it is on now, and
    // windows whose display came back on that display again. Idempotent, and
    // nothing on a tablet that has had no other display since the last time.
    arrange() {
        const home = this.home;
        if (home.mode !== 'tablet' || Main.sessionMode.isLocked || Main.sessionMode.isGreeter ||
            !Main.layoutManager.primaryMonitor || !this.split && !this._beside)
            return;
        this._beside = this.split || this._settling.size > 0;
        const atHome = home._home.visible && !home._tasks.pickerSide;
        const front = home._statusWindow;
        if (this._missed) this._changedAt = Date.now();
        const changed = this._changing;
        this._missed = false;
        let arrived = false;
        const stacked = () => global.display.sort_windows_by_stacking(
            global.get_window_actors().map(actor => actor.meta_window).filter(ordinary));
        for (const [depth, window] of stacked().entries()) {
            // Not shown yet: place() puts it on its display. One that opened
            // minimized is not mapped.
            if (this._origins.has(window) && !window.minimized) continue;
            this._origins.delete(window);
            if (this._settling.has(window)) continue;
            const record = this._external.get(window);
            const back = record && matchDisplay(this.list, record.display, this._tabletIndex);
            if (record && !back) {
                if (!record.away) record.depth = this._returned.get(window) ?? depth;
                this._returned.delete(window);
                record.away = true;
                if (!this.onTablet(window) || home._windows.has(window)) continue;
                // Unplugged: an ordinary app of the tablet, behind the one in
                // use and in the switcher.
                const minimized = window.minimized;
                home._manage(window);
                if (atHome && !minimized) {
                    home._homeMinimized.add(window);
                    window.minimize();
                }
                arrived ||= !atHome;
            } else if (record?.away) {
                // Plugged back in. A window paired on the tablet since stays.
                if (home._tasks.groupFor(window)) this._forget(window);
                else {
                    this._return(window, record, back);
                    this._returned.set(window, record.depth);
                }
            } else if (changed && this.split && !record && home._windows.has(window)) {
                // Mutter takes a window to the display it was created on when
                // that display appears, and it was created on the pointer's.
                this._keep(window);
            } else if (changed && this.split && record && this.onTablet(window)) {
                this._return(window, record, back);
            } else if (this.onTablet(window)) {
                this._forget(window);
                if (!home._windows.has(window)) home._manage(window);
                // Moved here from another display. Focus came along, so
                // nothing else says that it is the app in front now.
                if (record && window.has_focus()) home._inFront(window);
            } else {
                if (home._windows.has(window)) this._windowed(window, home._release(window));
                const {place} = record ?? {};
                this._track(window);
                if (changed && place?.rect && !place.full && !place.maximized && !place.minimized)
                    this._settle(window, fitPlace(place.rect, Main.layoutManager.monitors[window.get_monitor()]));
            }
        }
        // Showing and maximizing them changes how they overlap.
        if (!this._settling.size && this._returned.size) {
            for (const window of restack(this._returned, stacked())) window.raise();
            this._returned.clear();
        }
        if (arrived && front?.get_compositor_private() && this.onTablet(front) && !front.minimized) {
            const group = home._tasks.groupFor(front);
            if (group) home._tasks.activate(group);
            else Main.activateWindow(front);
        }
        home._homeIfEmpty();
    }

    _return(window, record, display) {
        const {place} = record;
        this.home._release(window);
        record.display = display;
        record.away = false;
        if (window.is_fullscreen()) window.unmake_fullscreen();
        if (!place?.minimized) window.unminimize();
        // Mutter returns a window itself when it remembers the display.
        if (window.get_monitor() !== display.index) window.move_to_monitor(display.index);
        if (!place?.rect) {
            if (place?.maximized) window.set_maximize_flags(place.maximized);
            if (place?.full) window.make_fullscreen();
            return;
        }
        if (window.get_maximize_flags()) window.unmaximize();
        this._settle(window, fitPlace(place.rect, Main.layoutManager.monitors[display.index]), {then: () => {
            if (place.maximized) window.set_maximize_flags(place.maximized);
            if (place.full) window.make_fullscreen();
        }});
    }

    // An application answers each change in its own time, and a late answer to
    // leaving full screen brings the old size or place back. The new place is
    // asked for until the window keeps it; `whole`: with no shadow around it.
    // Its tries count once it is on the display: after a slow wake it may take
    // seconds to get there.
    _settle(window, rect, {then = () => {}, kept = false, whole = false} = {}) {
        this._stopSettling(window);
        let tries = 0, held = 0, waits = 0;
        const on = Main.layoutManager.monitors.findIndex(({x, y, width, height}) =>
            rect.x >= x && rect.x < x + width && rect.y >= y && rect.y < y + height);
        const ask = () => window.move_resize_frame(false, rect.x, rect.y, rect.width, rect.height);
        ask();
        const source = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SETTLE_MS, () => {
            const usable = window.get_compositor_private() && this.split && !global.display.is_grabbed();
            held = usable && samePlace(window.get_frame_rect(), rect) &&
                (!whole || samePlace(window.get_buffer_rect(), rect)) ? held + 1 : 0;
            const coming = usable && window.get_monitor() !== on && ++waits < MOVE_MS / SETTLE_MS;
            if (usable && held < 3 && (coming || ++tries < SETTLE_TRIES)) {
                if (!held) ask();
                return GLib.SOURCE_CONTINUE;
            }
            this._settling.delete(window);
            if (usable) then();
            this.home._queueArrange();
            return GLib.SOURCE_REMOVE;
        });
        this._settling.set(window, {source, kept});
    }
    _stopSettling(window) {
        const settling = this._settling.get(window);
        if (settling) GLib.source_remove(settling.source);
        this._settling.delete(window);
    }

    _keep(window) {
        if (this.home._tasks.groupFor(window)) {
            this.home._tasks.layout();
            return;
        }
        const {x, y, width, height} = this.tablet;
        window.move_to_monitor(this._tabletIndex);
        this._settle(window, {x, y, width, height}, {kept: true});
    }

    // A tablet app that reached a Desktop display: a window again. One whose
    // application asked for fullscreen keeps it.
    _windowed(window, saved) {
        if (window.get_client_fullscreen?.()) return;
        if (window.is_fullscreen()) window.unmake_fullscreen();
        if (window.get_maximize_flags()) window.unmaximize();
        const rect = this.windowedPlace(window.get_monitor(), saved.fullscreen || saved.opened ? null : saved.rect);
        this._settle(window, rect);
    }

    // Where an app goes as a window: the middle of the display.
    windowedPlace(index, saved = null) {
        const monitor = Main.layoutManager.monitors[index];
        const area = Main.layoutManager.getWorkAreaForMonitor(index);
        const size = windowedSize(saved, this.tablet, area);
        return fitPlace({x: area.x - monitor.x + Math.round((area.width - size.width) / 2),
            y: area.y - monitor.y + Math.round((area.height - size.height) / 2), ...size}, monitor);
    }

    // The tiling shortcuts of a window on a Desktop display.
    tile(window, side) {
        const area = Main.layoutManager.getWorkAreaForMonitor(window.get_monitor());
        if (window.get_maximize_flags()) window.unmaximize();
        const width = Math.floor(area.width / 2);
        window.move_resize_frame(true, side === 'left' ? area.x : area.x + area.width - width,
            area.y, width, area.height);
    }

    clear() {
        for (const window of [...this._external.keys()]) this._forget(window);
        for (const window of [...this._settling.keys()]) this._stopSettling(window);
        this._launches = [];
        this._returned.clear();
        this._used = null;
        this._usedIndex = -1;
        this._beside = false;
    }
}
