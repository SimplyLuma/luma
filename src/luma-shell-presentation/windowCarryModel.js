// SPDX-License-Identifier: Apache-2.0
// When a window dragged against the outer edge of the screen goes on to the next desktop.
// No Shell here: times are milliseconds, distances are logical pixels. tests/gnome-shell/window-carry.js.

// A mouse or touchpad keeps reporting motion at the edge, where the pointer itself stops. That motion,
// summed up and fading, is how hard the person pushes.
export const PUSH = Object.freeze({
    // A throw to the edge carries on for a while after it lands; that part is never a push.
    LANDING: 220,
    // The sum fades to a third in this time, so a nudge now and then never adds up.
    FADE: 450,
    // What the sum must reach to show the next desktop, and to go there.
    HINT: 120,
    JUMP: 280,
    // A long, lighter push counts too: the sum needed falls to this between the two times.
    LIGHT_JUMP: 160,
    LIGHT_FROM: 600,
    LIGHT_TO: 1400,
    // After a jump, or a change of mind, this long without pushing starts over.
    PAUSE: 450,
});

// A finger or a pen cannot go past the glass: staying at the edge is the push.
export const DWELL = Object.freeze({
    HINT: 450,
    JUMP: 1050,
    // Moving this far along the edge is looking for a place, not waiting.
    WANDER: 32,
});

// How near the edge counts, and how far away from it ends the attempt.
export const EDGE = Object.freeze({POINTER: 2, TOUCH: 14, LEAVE: 24});

// A finished carry leaves the window where it is dropped: tiling stays out of it until the pointer has
// moved this far.
export const REST = 48;

const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

export class EdgePush {
    constructor() {
        this.reset();
    }

    reset() {
        this._edge = null;
        this._sum = 0;
        this._spent = false;
    }

    get edge() {
        return this._edge;
    }

    // Time alone can still make something happen.
    get waiting() {
        return this._edge !== null && this._dwells && !this._spent;
    }

    /**
     * One motion of the pointer that holds the window.
     *
     * @param {number} time
     * @param {object} at
     * @param {string|null} at.edge the outer edge the pointer is at, null when it is nearer the middle than LEAVE
     * @param {boolean} at.touching at the edge itself, not only near it
     * @param {number} at.past motion past the edge in this event; negative goes back
     * @param {number} at.along position along the edge
     * @param {boolean} at.dwells a finger or a pen
     */
    motion(time, {edge, touching, past = 0, along = 0, dwells = false}) {
        if (edge !== this._edge) {
            this.reset();
            if (!edge || !touching)
                return;
            this._edge = edge;
            this._dwells = dwells;
            this._land(time, along, true);
        }
        if (!this._edge)
            return;

        if (dwells) {
            if (Math.abs(along - this._along) > DWELL.WANDER)
                this._land(time, along, true);
            return;
        }

        this._fade(time);
        if (past < 0) {
            // Going back is a clear no; a pixel or two is a trembling hand.
            this._sum = Math.max(0, this._sum + past * 4);
            return;
        }
        if (past === 0)
            return;
        if (time - this._pushedAt > PUSH.PAUSE) {
            // The pause is what another push, or another jump, starts from. No throw landed here.
            this._land(time, along, false);
            this._spent = false;
        }
        this._pushedAt = time;
        if (!this._spent && time - this._landedAt >= this._landing)
            this._sum += past;
    }

    _land(time, along, thrown) {
        this._landedAt = time;
        this._fadedAt = time;
        this._pushedAt = time;
        this._landing = thrown ? PUSH.LANDING : 0;
        this._along = along;
        this._sum = 0;
    }

    _fade(time) {
        // After a slow frame the motions that waited are older than the frame that was drawn.
        if (time <= this._fadedAt)
            return;
        this._sum *= Math.exp(-(time - this._fadedAt) / PUSH.FADE);
        this._fadedAt = time;
    }

    /**
     * @param {number} time
     * @returns {number} 0: nothing, between: how much of the next desktop to show, 1: go there
     */
    progress(time) {
        if (!this._edge || this._spent)
            return 0;
        const held = time - this._landedAt;
        if (this._dwells)
            return clamp((held - DWELL.HINT) / (DWELL.JUMP - DWELL.HINT), 0, 1);
        this._fade(time);
        const light = clamp((held - PUSH.LIGHT_FROM) / (PUSH.LIGHT_TO - PUSH.LIGHT_FROM), 0, 1);
        const jump = PUSH.JUMP + (PUSH.LIGHT_JUMP - PUSH.JUMP) * light;
        return clamp((this._sum - PUSH.HINT) / (jump - PUSH.HINT), 0, 1);
    }

    // One jump per push: a finger has to leave the edge, a pointer has to leave it or pause.
    jumped(time) {
        this._spent = true;
        this._sum = 0;
        this._pushedAt = time;
    }
}

/**
 * Where a monitor's side is the outer edge of the screen: the stretches with no monitor beyond them.
 *
 * @param {string} side LEFT, RIGHT, UP or DOWN
 * @param {object} monitor
 * @param {object[]} monitors
 * @returns {number[][]} [from, to] along the side
 */
export function outerSpans(side, monitor, monitors) {
    const upright = side === 'LEFT' || side === 'RIGHT';
    const [start, length] = upright ? [monitor.y, monitor.height] : [monitor.x, monitor.width];
    const line = {LEFT: monitor.x, RIGHT: monitor.x + monitor.width, UP: monitor.y, DOWN: monitor.y + monitor.height}[side];
    const beyond = monitors.filter(m => m !== monitor && {
        LEFT: m.x + m.width === line, RIGHT: m.x === line, UP: m.y + m.height === line, DOWN: m.y === line,
    }[side]).map(m => upright ? [m.y, m.y + m.height] : [m.x, m.x + m.width]).sort((x, y) => x[0] - y[0]);
    const spans = [];
    let from = start;
    for (const [low, high] of beyond) {
        if (low > from)
            spans.push([from, Math.min(low, start + length)]);
        from = Math.max(from, high);
    }
    if (from < start + length)
        spans.push([from, start + length]);
    return spans.filter(([low, high]) => high > low);
}

/**
 * The outer edge a point is at, along the way desktops are arranged.
 *
 * @param {object} point
 * @param {object} monitor the monitor the point is on
 * @param {object[]} monitors
 * @param {boolean} vertical desktops are above and below each other
 * @returns {object} side: LEFT, RIGHT, UP, DOWN or null; distance: how far the point is from it
 */
export function outerEdge(point, monitor, monitors, vertical) {
    const along = vertical ? point.x : point.y;
    const sides = vertical
        ? [['UP', point.y - monitor.y], ['DOWN', monitor.y + monitor.height - point.y]]
        : [['LEFT', point.x - monitor.x], ['RIGHT', monitor.x + monitor.width - point.x]];
    const [side, distance] = sides.sort((a, b) => a[1] - b[1])[0];
    const outer = outerSpans(side, monitor, monitors).some(([from, to]) => along >= from && along < to);
    return outer ? {side, distance} : {side: null, distance: Infinity};
}

// Three more fingers beside the one that holds the window: their middle is the swipe.
export class ExtraFingers {
    constructor(count = 3) {
        this._count = count;
        this._points = new Map();
        this._middle = null;
    }

    get swiping() {
        return this._middle !== null;
    }

    has(id) {
        return this._points.has(id);
    }

    _centre() {
        const points = [...this._points.values()];
        return {
            x: points.reduce((sum, p) => sum + p.x, 0) / points.length,
            y: points.reduce((sum, p) => sum + p.y, 0) / points.length,
        };
    }

    // Each returns what happened to the swipe: null, or {type: 'begin' | 'update' | 'end', x, y, dx, dy}.
    down(id, x, y) {
        this._points.set(id, {x, y});
        if (this._points.size !== this._count || this._middle)
            return null;
        this._middle = this._centre();
        return {type: 'begin', ...this._middle, dx: 0, dy: 0};
    }

    move(id, x, y) {
        if (!this._points.has(id))
            return null;
        this._points.set(id, {x, y});
        if (!this._middle)
            return null;
        const now = this._centre(), before = this._middle;
        this._middle = now;
        return {type: 'update', ...now, dx: now.x - before.x, dy: now.y - before.y};
    }

    up(id) {
        if (!this._points.delete(id) || !this._middle)
            return null;
        const at = this._middle;
        this._middle = null;
        return {type: 'end', ...at, dx: 0, dy: 0};
    }
}
