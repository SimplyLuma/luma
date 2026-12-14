// SPDX-License-Identifier: Apache-2.0
// A held window goes along to another desktop: while the person swipes to it, switches with a shortcut,
// or pushes the window against the outer edge of the screen. A minimized window comes back where they are.
//
// Mutter's window drag holds a grab, so nothing on the stage sees a swipe, a shortcut or more fingers while
// a window is held. An event filter runs before every grab; it is there only during a drag and hands those
// events on. Mutter's drag keeps every event it had, so the window stays under the pointer throughout.
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from '../main.js';
import {EDGE, REST, EdgePush, ExtraFingers, outerEdge, outerSpans} from './windowCarryModel.js';

// How much of the next desktop comes in before the window goes there, past the gap between the two.
const PEEK = 64;
// The desktops follow the push with this much give.
const GIVE = 70;
// The height of a title row. A button held down on it holds the window, moved or not.
const TITLE_ROW = 48;
// Three more fingers on a touchpad end a tap-and-drag just before they start to swipe.
const LET_GO = 350;

const SHORTCUTS = new Map();
for (const target of ['LEFT', 'RIGHT', 'UP', 'DOWN', 'LAST', ...Array(12).keys()].map(t => typeof t === 'number' ? `${t + 1}` : t)) {
    for (const name of [`WORKSPACE_${target}`, `MOVE_TO_WORKSPACE_${target}`]) {
        const action = Meta.KeyBindingAction[name];
        if (action !== undefined)
            SHORTCUTS.set(action, target.toLowerCase());
    }
}

const onDesktop = () => Main.sessionMode.hasWorkspaces && (Main.presentation?.mode ?? 'desktop') === 'desktop';
const now = () => GLib.get_monotonic_time() / 1000;
// When an event happened. After a slow frame several arrive at once, which is neither a pause nor a burst.
const moment = time => {
    const t = now(), late = (Math.floor(t) - time) >>> 0;
    return late < 5000 ? t - late : t;
};

export class WindowCarry {
    constructor(wm, animation) {
        this._wm = wm;
        this._animation = animation;
        this._window = null;
        this._filterId = 0;
        this._barriers = [];
        this._swiping = false;
        this._rest = null;
        this._shown = 0;
        this._push = new EdgePush();
        this._fingers = new ExtraFingers();
        global.display.connect('grab-op-begin', (_display, window, op) => this._begin(window, op));
        global.display.connect('grab-op-end', () => this._end());
    }

    // While desktops move under a held window, and until the pointer moves on afterwards, a drop puts the
    // window down where it is: the tiler reads this.
    get restsTiling() {
        return this._rest !== null || this._swiping || this._animation.peeking;
    }

    _begin(window, op) {
        const kind = op & ~Meta.GrabOp.MOVING_UNCONSTRAINED | Meta.GrabOp.MOVING;
        this._rest = null;
        if (!onDesktop() || (op & Meta.GrabOp.MOVING) === 0 ||
            (kind !== Meta.GrabOp.MOVING && kind !== Meta.GrabOp.KEYBOARD_MOVING))
            return;
        this._window = window;
        this._byKeyboard = kind === Meta.GrabOp.KEYBOARD_MOVING;
        this._animation.heldWindow = window;
        this._push.reset();
        this._fingers = new ExtraFingers();
        this._pointer = null;
        if (!this._byKeyboard)
            this._raiseBarriers();
        this._filterId ||= Clutter.Event.add_filter(null, event => this._onEvent(event));
    }

    _end() {
        if (this._window && !this._byKeyboard)
            this._letGo = {window: this._window, time: now(), at: global.get_pointer()};
        this._window = null;
        this._barriers.splice(0).forEach(barrier => barrier.destroy());
        this._animation.heldWindow = null;
        this._push.reset();
        this._dropFilter();
    }

    /**
     * A swipe between desktops begins on the stage, so no window is being dragged. It may be held all the
     * same: a button is down on its title row but the pointer has not moved yet, or the swiping fingers
     * themselves just ended the drag.
     */
    takeHold() {
        if (this._window || !onDesktop())
            return;
        const [x, y, state] = global.get_pointer(), letGo = this._letGo;
        this._letGo = null;
        if (state & Clutter.ModifierType.BUTTON1_MASK) {
            const window = global.display.focus_window, rect = window?.get_frame_rect();
            if (!window?.allows_move() || window.is_on_all_workspaces() || x < rect.x || x >= rect.x + rect.width ||
                y < rect.y || y >= rect.y + TITLE_ROW)
                return;
            const sprite = global.stage.get_context().get_backend().get_pointer_sprite(global.stage);
            window.begin_grab_op(Meta.GrabOp.MOVING, sprite, global.get_current_time(), null);
            this._swiping = this._window !== null;
        } else if (letGo?.window.get_compositor_private() && now() - letGo.time < LET_GO &&
            Math.hypot(x - letGo.at[0], y - letGo.at[1]) < 4 && !letGo.window.is_on_all_workspaces()) {
            this._animation.heldWindow = letGo.window;
        }
    }

    // Kept while a swipe that began with the window goes on without it. Never removed from inside the filter.
    _dropFilter() {
        if (!this._filterId || this._dropId)
            return;
        this._dropId = GLib.idle_add_once(GLib.PRIORITY_DEFAULT, () => {
            this._dropId = 0;
            if (this._window || this._swiping || !this._filterId)
                return;
            Clutter.Event.remove_filter(this._filterId);
            this._filterId = 0;
        });
    }

    _onEvent(event) {
        switch (event.type()) {
        case Clutter.EventType.TOUCHPAD_SWIPE:
            return this._onTouchpadSwipe(event);
        case Clutter.EventType.KEY_PRESS:
            return this._onKey(event);
        case Clutter.EventType.MOTION:
            this._onHeld(event, event.get_device_tool() !== null);
            break;
        case Clutter.EventType.TOUCH_BEGIN:
        case Clutter.EventType.TOUCH_UPDATE:
        case Clutter.EventType.TOUCH_END:
        case Clutter.EventType.TOUCH_CANCEL:
            this._onTouch(event);
            break;
        }
        return Clutter.EVENT_PROPAGATE;
    }

    _onTouchpadSwipe(event) {
        const phase = event.get_gesture_phase();
        if (phase === Clutter.TouchpadGesturePhase.BEGIN) {
            if (!this._window)
                return Clutter.EVENT_PROPAGATE;
            this._beginSwipe();
        }
        if (!this._swiping)
            return Clutter.EVENT_PROPAGATE;
        this._animation.feedTouchpadSwipe(event);
        if (phase === Clutter.TouchpadGesturePhase.END || phase === Clutter.TouchpadGesturePhase.CANCEL)
            this._endSwipe();
        return Clutter.EVENT_STOP;
    }

    _onTouch(event) {
        const id = event.get_event_sequence()?.get_slot() ?? -1, [x, y] = event.get_coords();
        let step = null;
        switch (event.type()) {
        case Clutter.EventType.TOUCH_BEGIN:
            step = this._window || this._swiping ? this._fingers.down(id, x, y) : null;
            break;
        case Clutter.EventType.TOUCH_UPDATE:
            // The finger that was there before the drag is the one that holds the window.
            if (!this._fingers.has(id)) {
                this._onHeld(event, true);
                return;
            }
            step = this._fingers.move(id, x, y);
            break;
        default:
            step = this._fingers.up(id);
        }
        if (!step)
            return;
        if (step.type === 'begin')
            this._beginSwipe();
        this._animation.feedTouchSwipe(step, event.get_time());
        if (step.type === 'end')
            this._endSwipe();
    }

    _beginSwipe() {
        this._swiping = true;
        this._shown = 0;
        this._push.reset();
    }

    _endSwipe() {
        this._swiping = false;
        this._settleDown();
        if (!this._window)
            this._dropFilter();
    }

    _onKey(event) {
        if (!this._window)
            return Clutter.EVENT_PROPAGATE;
        const modifiers = event.get_state();
        const target = SHORTCUTS.get(global.display.get_keybinding_action(event.get_key_code(), modifiers));
        if (!target)
            return Clutter.EVENT_PROPAGATE;
        const action = this._window.is_on_all_workspaces() ? 'switch' : 'move';
        this._stopPeek();
        this._wm._showWorkspaceSwitcher(global.display, this._window, event,
            {get_name: () => `${action}-to-workspace-${target}`, get_mask: () => modifiers});
        this._settleDown();
        return Clutter.EVENT_STOP;
    }

    _settleDown() {
        const [x, y] = global.get_pointer();
        this._rest = this._pointer ?? {x, y};
    }

    // The pointer, finger or pen that holds the window moved, or tried to.
    _onHeld(event, dwells) {
        if (!this._window || this._byKeyboard)
            return;
        const [x, y] = event.get_coords(), point = {x, y};
        this._pointer = point;
        if (this._rest && Math.hypot(x - this._rest.x, y - this._rest.y) > REST && !this._push.edge)
            this._rest = null;
        if (this._swiping || this._animation.busy || this._window.is_on_all_workspaces())
            return;

        const vertical = global.workspace_manager.layout_rows === -1;
        const monitor = this._monitors().find(m => x >= m.x && x < m.x + m.width && y >= m.y && y < m.y + m.height);
        let {side, distance} = monitor
            ? outerEdge(point, monitor, Main.layoutManager.monitors, vertical) : {side: null, distance: Infinity};
        if (distance > EDGE.LEAVE || side && !this._neighbour(side))
            side = null;
        const touching = side !== null && distance <= (dwells ? EDGE.TOUCH : EDGE.POINTER);
        this._push.motion(moment(event.get_time()), {edge: side, touching, past: touching ? 0 : -distance, along: vertical ? x : y, dwells});
        if (this._push.edge)
            this._follow();
    }

    _monitors() {
        const {monitors, primaryMonitor} = Main.layoutManager;
        return Meta.prefs_get_workspaces_only_on_primary() ? [primaryMonitor].filter(m => m) : monitors;
    }

    // Where the pointer stops at the outer edge, a barrier tells how far it would have gone on.
    _raiseBarriers() {
        const vertical = global.workspace_manager.layout_rows === -1, {monitors} = Main.layoutManager;
        const {POSITIVE_X, NEGATIVE_X, POSITIVE_Y, NEGATIVE_Y} = Meta.BarrierDirection;
        for (const m of this._monitors()) {
            for (const side of vertical ? ['UP', 'DOWN'] : ['LEFT', 'RIGHT']) {
                const at = {LEFT: m.x, RIGHT: m.x + m.width, UP: m.y, DOWN: m.y + m.height}[side];
                const directions = {LEFT: POSITIVE_X, RIGHT: NEGATIVE_X, UP: POSITIVE_Y, DOWN: NEGATIVE_Y}[side];
                for (const [from, to] of outerSpans(side, m, monitors)) {
                    const barrier = new Meta.Barrier({
                        backend: global.backend,
                        directions,
                        ...vertical ? {x1: from, x2: to, y1: at, y2: at} : {x1: at, x2: at, y1: from, y2: to},
                    });
                    barrier.connect('hit', (_barrier, event) => this._onHit(side, event));
                    this._barriers.push(barrier);
                }
            }
        }
    }

    _onHit(side, {dx, dy, x, y, time}) {
        if (this._push.edge !== side || this._swiping || this._animation.busy)
            return;
        const past = {LEFT: -dx, RIGHT: dx, UP: -dy, DOWN: dy}[side];
        this._push.motion(moment(time), {
            edge: side, touching: true, past: Math.max(0, past), along: side === 'LEFT' || side === 'RIGHT' ? y : x,
        });
        this._follow();
    }

    _neighbour(edge) {
        const active = global.workspace_manager.get_active_workspace();
        const next = active.get_neighbor(Meta.MotionDirection[edge]);
        return next && next !== active ? next : null;
    }

    // While the window is pushed the desktops give way a little, frame by frame, and come back the same way.
    _follow() {
        if (this._timeline)
            return;
        this._frameAt = now();
        this._timeline = new Clutter.Timeline({actor: global.stage, duration: 1000, repeat_count: -1});
        this._timeline.connect('new-frame', () => this._onFrame());
        this._timeline.start();
    }

    _onFrame() {
        const time = now(), elapsed = time - this._frameAt;
        this._frameAt = time;
        const progress = this._window && !this._swiping && !this._animation.busy ? this._push.progress(time) : 0;
        if (progress >= 1) {
            this._jump(time);
            return;
        }
        if (progress > 0)
            this._direction = this._push.edge;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const target = progress > 0 ? (this._animation.gap + PEEK * scale) * (1 - (1 - progress) ** 1.6) : 0;
        if (!St.Settings.get().enable_animations)
            this._shown = target;
        else
            this._shown += (target - this._shown) * (1 - Math.exp(-elapsed / GIVE));
        if (target === 0 && this._shown < 1) {
            this._stopPeek();
            if (!this._push.waiting)
                this._stopFollowing();
            return;
        }
        if (!this._animation.peek(Meta.MotionDirection[this._direction], this._shown))
            this._shown = 0;
    }

    _stopFollowing() {
        this._timeline?.stop();
        this._timeline = null;
    }

    _stopPeek() {
        this._shown = 0;
        this._animation.endPeek();
    }

    _jump(time) {
        const next = this._neighbour(this._push.edge), window = this._window;
        this._push.jumped(time);
        this._shown = 0;
        this._stopFollowing();
        if (!next)
            return;
        this._settleDown();
        this._animation.carryOver(window, next);
    }
}

/**
 * Opening a minimized window brings it to the desktop the person is on, its dialogs with it. A window that
 * shows on another desktop, or on all of them, is left where it is.
 *
 * @param {Meta.Window?} window
 */
export function bringHere(window) {
    if (!window || !onDesktop() || window.showing_on_its_workspace() || window.is_on_all_workspaces())
        return;
    const active = global.workspace_manager.get_active_workspace();
    if (window.get_workspace() !== active)
        window.change_workspace(active);
}

// Every way to a minimized window: what the Shell opens goes through Shell.App or Main.activateWindow,
// an application that raises its own window (a notification, a second launch) through Mutter, which
// restores the window before it looks where it is.
export function watchMinimized() {
    for (const method of ['activate', 'activate_full', 'activate_window']) {
        const activate = Shell.App.prototype[method];
        Shell.App.prototype[method] = function (...args) {
            const [first] = args;
            if (this.state === Shell.AppState.RUNNING)
                bringHere(first instanceof Meta.Window ? first : this.get_windows()[0]);
            return activate.apply(this, args);
        };
    }
    const watch = window => window.connect('notify::minimized', () => {
        if (window.minimized || !onDesktop() || window.is_on_all_workspaces() || window.located_on_workspace(global.workspace_manager.get_active_workspace()))
            return;
        // Only opening a window sets its time to the latest there is. Coming back from another mode, or
        // with the rest of a desktop, does not.
        if (Main.presentation?._homeMinimized?.has(window) || window.get_user_time() < global.display.get_last_user_time())
            return;
        window.change_workspace(global.workspace_manager.get_active_workspace());
    });
    global.display.connect('window-created', (_display, window) => watch(window));
}
