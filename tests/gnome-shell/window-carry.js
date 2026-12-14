// SPDX-License-Identifier: Apache-2.0
// gjs -m tests/gnome-shell/window-carry.js [windowCarryModel.js]
// A window pushed against the edge goes to the next desktop; one thrown at the edge to tile it stays.
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import system from 'system';

const here = Gio.File.new_for_uri(import.meta.url).get_parent();
const model = system.programArgs[0]
    ? Gio.File.new_for_commandline_arg(system.programArgs[0])
    : here.resolve_relative_path('../../src/luma-shell-presentation/windowCarryModel.js');
const {DWELL, PUSH, EdgePush, ExtraFingers, outerEdge, outerSpans} = await import(model.get_uri());

let failed = 0;
function check(ok, what) {
    print(`${ok ? 'ok' : 'FAIL'} ${what}`);
    failed += ok ? 0 : 1;
}

// A drag to the right edge at `speed` px/ms that slows down over `brake` ms once the edge is reached, as a
// hand does, then rests. Reports the most it got to.
function thrown(speed, brake, rest = 1500) {
    const push = new EdgePush();
    let most = 0;
    for (let t = 0; t <= brake + rest; t += 8) {
        const past = t < brake ? speed * 8 * (1 - t / brake) ** 2 : 0;
        push.motion(t, {edge: 'RIGHT', touching: true, past, along: 400});
        most = Math.max(most, push.progress(t));
    }
    return most;
}

// Pushing on at `speed` px/ms after landing. Returns when it went, or null.
function pushed(speed, lasting = 3000, push = new EdgePush(), from = 0) {
    for (let t = from; t < from + lasting; t += 8) {
        push.motion(t, {edge: 'RIGHT', touching: true, past: speed * 8, along: 400});
        if (push.progress(t) >= 1)
            return t - from;
    }
    return null;
}

// Measured with a virtual mouse: a throw goes on for 60 to 280 ms past the edge, up to 20 px/ms.
for (const [name, speed, brake] of [['slow', 0.8, 400], ['normal', 7, 280], ['fast', 20, 120], ['violent', 30, 200]])
    check(thrown(speed, brake) === 0, `a ${name} throw to the edge shows nothing (${thrown(speed, brake).toFixed(2)})`);
check(thrown(1.7, 680) < 0.3, 'a slow overshoot of 500 px hardly moves the desktops');

// The same push on a computer that draws two frames a second.
{
    const push = new EdgePush();
    let went = null;
    for (let frame = 600; frame <= 2400 && went === null; frame += 600) {
        for (let t = frame - 600; t < frame; t += 8)
            push.motion(t, {edge: 'RIGHT', touching: true, past: 8, along: 400});
        if (push.progress(frame) >= 1)
            went = frame;
    }
    check(went !== null && went <= 1200, `slow frames are no pause (${went} ms)`);
}

const hard = pushed(2), firm = pushed(1), light = pushed(0.4);
check(hard !== null && hard < 450, `a hard push goes at once (${hard} ms)`);
check(firm !== null && firm > hard && firm < 750, `a firm push goes (${firm} ms)`);
check(light !== null && light > 900, `a light push has to last (${light} ms)`);
check(pushed(0.1) === null, 'leaning on the edge never goes');

{
    const push = new EdgePush();
    const first = pushed(2, 3000, push);
    push.jumped(first);
    check(pushed(2, 3000, push, first + 8) === null, 'pushing on after a jump does not jump again');
    const push2 = new EdgePush();
    push2.motion(0, {edge: 'RIGHT', touching: true, past: 4});
    push2.jumped(400);
    check(pushed(2, 3000, push2, 400 + PUSH.PAUSE + 8) !== null, 'after a pause it does');
    const push3 = new EdgePush();
    push3.motion(0, {edge: 'RIGHT', touching: true, past: 4});
    push3.jumped(400);
    push3.motion(420, {edge: null, touching: false});
    check(pushed(2, 3000, push3, 440) !== null, 'after leaving the edge it does');
}
{
    const push = new EdgePush();
    for (let t = 0; t < 400; t += 8)
        push.motion(t, {edge: 'RIGHT', touching: true, past: 10, along: 400});
    const shown = push.progress(400);
    push.motion(408, {edge: 'RIGHT', touching: true, past: -60, along: 400});
    check(shown > 0 && push.progress(408) === 0, 'pulling back takes the hint away');
}
{
    const push = new EdgePush();
    push.motion(0, {edge: 'LEFT', touching: false, past: 50});
    check(push.edge === null, 'near the edge is not at the edge');
}
{
    const finger = {edge: 'RIGHT', touching: true, dwells: true, along: 300};
    const push = new EdgePush();
    push.motion(0, finger);
    check(push.progress(DWELL.HINT - 1) === 0 && push.progress(DWELL.HINT + 200) > 0, 'a finger resting at the edge gets the hint after a moment');
    check(push.progress(DWELL.JUMP) === 1, 'and goes after a second');
    push.jumped(DWELL.JUMP);
    push.motion(5000, finger);
    check(push.progress(9000) === 0, 'it goes once while the finger stays');
    push.motion(9100, {edge: null, touching: false, dwells: true});
    push.motion(9200, finger);
    check(push.progress(9200 + DWELL.JUMP) === 1, 'and again after leaving the edge');
    const moving = new EdgePush();
    moving.motion(0, finger);
    moving.motion(900, {...finger, along: 300 + DWELL.WANDER + 1});
    check(moving.progress(DWELL.JUMP) === 0, 'a finger sliding along the edge is not waiting');
}
{
    const left = {x: 0, y: 0, width: 1920, height: 1080}, right = {x: 1920, y: 200, width: 1280, height: 800};
    const both = [left, right], edge = (x, y, m, vertical = false) => outerEdge({x, y}, m, both, vertical);
    check(edge(0, 500, left).side === 'LEFT' && edge(0, 500, left).distance === 0, 'the outer left edge');
    check(edge(1919, 500, left).side === null, 'no edge where another monitor goes on');
    check(edge(1919, 100, left).side === 'RIGHT', 'an edge where the other monitor does not reach');
    check(edge(3199, 500, right).side === 'RIGHT', 'the outer right edge of the second monitor');
    check(edge(900, 0, left, true).side === 'UP' && edge(900, 1079, left, true).side === 'DOWN',
        'top and bottom when desktops are above each other');
    const spans = (side, m) => JSON.stringify(outerSpans(side, m, both));
    check(spans('RIGHT', left) === '[[0,200],[1000,1080]]', 'only the open parts of a shared side');
    check(spans('LEFT', left) === '[[0,1080]]' && spans('LEFT', right) === '[]', 'a whole side, and none');
}
{
    const fingers = new ExtraFingers();
    check(fingers.down(1, 100, 100) === null && fingers.down(2, 200, 100) === null, 'two more fingers are no swipe');
    check(fingers.down(3, 300, 100)?.type === 'begin', 'three are');
    check(fingers.move(9, 0, 0) === null, 'the finger that holds the window does not count');
    const moved = [1, 2, 3].map(id => fingers.move(id, id * 100 - 60, 100)).reduce((sum, e) => sum + e.dx, 0);
    check(Math.round(moved) === -60, 'the swipe is as long as the fingers move');
    check(fingers.up(2)?.type === 'end' && fingers.move(1, 0, 0) === null, 'it ends with the first finger lifted');
}

if (failed) {
    printerr(`${failed} failed`);
    system.exit(1);
}
print('window carry: all passed');
