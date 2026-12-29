// SPDX-License-Identifier: GPL-2.0-or-later
// Holding, throwing and catching (0484, js/ui/lumaFlick.js): made-up hands move
// the screenshot preview, and each has to end where a person would expect.
// The hands are curved and uneven, at 60, 120 and 1000 events a second, some
// with events missing, most as the compositor hands them on (once a frame), by mouse and by finger, at 100 to 200 percent, on one
// monitor, two monitors and a phone. The rule before 0484 is asked too, for the
// table `--compare` prints; it isn't judged.
// Run: gjs -m flick.js js/ui/lumaFlick.js [FILE...] [--compare]   (node works as well)
// Each further FILE moves something with a Clutter.PanGesture: it may not take
// the gesture's speed for pixels per second.
const args = globalThis.ARGV ?? globalThis.process.argv.slice(2);
const say = globalThis.print ?? console.log;
const compare = args.includes('--compare');
const [path, ...users] = args.filter(a => !a.startsWith('--'));
const base = path.startsWith('/') ? path
    : `${globalThis.process?.cwd() ?? globalThis.imports.gi.GLib.get_current_dir()}/${path}`;
const Flick = await import(`file://${base}`);

let failures = 0;
function check(good, message) {
    if (!good) {
        failures++;
        say(`FAIL - ${message}`);
    }
}

// The same hands in every run.
let seed = 20261228;
function random(low = 0, high = 1) {
    seed = seed + 0x6D2B79F5 | 0;
    let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return low + ((t ^ t >>> 14) >>> 0) / 4294967296 * (high - low);
}
const pick = list => list[Math.floor(random(0, list.length))];

// ── The places ─────────────────────────────────────────────────────────────

const place = (width, height, more = []) => {
    const screens = [{x: 0, y: 0, width, height}, ...more];
    return {screens, home: {x: width - 212 - 12, y: height - 184 - 84, width: 212, height: 184}};
};
const DESKTOP = place(1600, 1000);
const WIDE = place(2560, 1440);
const TWO = place(1920, 1080, [{x: 1920, y: 0, width: 1920, height: 1080}]);
const PHONE = {screens: [{x: 0, y: 0, width: 412, height: 915}],
    home: {x: 188, y: 640, width: 212, height: 184}};
const scaled = ({screens, home}, s) => {
    const by = r => ({x: r.x * s, y: r.y * s, width: r.width * s, height: r.height * s});
    return {screens: screens.map(by), home: by(home), scale: s};
};

// ── The hands ──────────────────────────────────────────────────────────────

const inside = (screens, x, y) => {
    let best = null;
    for (const s of screens) {
        const px = Math.min(Math.max(x, s.x), s.x + s.width - 1);
        const py = Math.min(Math.max(y, s.y), s.y + s.height - 1);
        const far = Math.hypot(px - x, py - y);
        if (!best || far < best.far)
            best = {far, x: px, y: py};
    }
    return best;
};

// One hand. `way(ms)` is where the hand is, in logical px from the press, for
// `moving` ms; then it rests for `rest` ms and lets go.
function hand({where = DESKTOP, scale = 1, hz = 60, touch = false, relative = !touch, moving, rest = 0,
    drop = 0, tremble = 0.4, grab = null, pause = 0, frames = false, way}) {
    const world = scaled(where, scale);
    const at = grab ?? {x: random(0.2, 0.8), y: random(0.2, 0.7)};
    const from = {x: world.home.x + world.home.width * at.x, y: world.home.y + world.home.height * at.y};
    const t0 = 1000 + random(0, 16);
    moving += pause;
    const events = [];
    let hx = from.x, hy = from.y;
    let pointer = {...from};
    const step = 1000 / hz;
    const latency = random(0.2, 1) * step;
    // The device reports once more after the hand has stopped.
    for (let ms = pause + latency; ms <= moving + (rest > step ? step : 0); ms += step) {
        const [wx, wy] = way(Math.min(ms, moving) - pause);
        const nx = from.x + (wx + random(-tremble, tremble)) * scale;
        const ny = from.y + (wy + random(-tremble, tremble)) * scale;
        if (random() < drop && events.length && ms < moving)
            continue;   // the next one makes up for it
        const relX = nx - hx, relY = ny - hy;
        [hx, hy] = [nx, ny];
        // A mouse pushes its pointer along; a finger is where it is, and is
        // gone once it leaves the glass.
        const next = relative ? inside(world.screens, pointer.x + relX, pointer.y + relY)
            : inside(world.screens, nx, ny);
        pointer = {x: next.x, y: next.y};
        const gone = touch && next.far > 6;
        events.push({t: t0 + ms + random(-0.6, 0.6), ...pointer});
        if (gone)
            break;
    }
    const last = events.at(-1)?.t ?? t0 + moving;
    // A button says where the mouse is, also when the last movements were lost.
    let up = null;
    if (relative) {
        const [wx, wy] = way(moving - pause);
        const {x, y} = inside(world.screens, pointer.x + from.x + wx * scale - hx, pointer.y + from.y + wy * scale - hy);
        up = {x, y};
    }
    const end = touch ? last + random(1, step) + rest : Math.max(last, t0 + moving) + rest;
    return {world, from, t0, events: frames ? eachFrame(events, end) : events, end, up, touch};
}

// The compositor hands on the last movement of each frame, not every one.
function eachFrame(events, end) {
    const phase = random(0, 16.7);
    const frame = t => Math.floor((t + phase) / 16.7);
    return events.filter((e, i) => i === events.length - 1 || frame(events[i + 1].t) !== frame(e.t) || e.t > end);
}

// A flick: the hand speeds up to `speed` within its first half and lets go at
// `keep` of that. `angle` in degrees, 0 is right, 90 is down; `bend` turns it.
function flick({speed, length, angle, bend = 0, keep = random(0.75, 1), ...more}) {
    const samples = [[0, 0, 0]];
    let s = 0, ms = 0, x = 0, y = 0;
    while (s < length && ms < 600) {
        const u = s / length;
        const v = u < 0.45 ? speed * (0.25 + 0.75 * u / 0.45) : speed * (1 - (1 - keep) * (u - 0.45) / 0.55);
        const a = (angle + bend * (u - 0.5)) * Math.PI / 180;
        x += Math.cos(a) * v;
        y += Math.sin(a) * v;
        s += v;
        ms++;
        samples.push([ms, x, y]);
    }
    return hand({...more, moving: ms, way: t => samples[Math.min(ms, Math.round(t))].slice(1)});
}

// A drag to a place: gently away, gently there (least jerk), then a rest.
function drag({to: [tx, ty], time, bow = 0, ...more}) {
    const far = Math.hypot(tx, ty) || 1;
    return hand({...more, moving: time, way: ms => {
        const u = Math.min(1, ms / time);
        const p = u ** 3 * (10 - 15 * u + 6 * u * u);
        const side = Math.sin(Math.PI * p) * bow;
        return [tx * p - ty / far * side, ty * p + tx / far * side];
    }});
}

// ── The two rules ──────────────────────────────────────────────────────────

function now(trace, window) {
    const {world, from, t0, events, end, up, touch} = trace;
    const h = new Flick.FlickHand({screens: () => world.screens, scale: world.scale});
    h.press({t: t0, ...from, rect: world.home, touch});
    let offered = false;
    let worst = 0;
    const over = p => window && p.x >= window.x && p.x < window.x + window.width &&
        p.y >= window.y && p.y < window.y + window.height;
    const home = Flick.withEdges(world.home, world.screens[0]);
    for (const e of events) {
        const moved = h.move(e);
        // Under the hand, exactly.
        worst = Math.max(worst, Math.hypot(moved.dx - (e.x - from.x), moved.dy - (e.y - from.y)));
        offered = over(e) && h.aiming(e.t, {home, offered});
    }
    // It asks again while the hand rests.
    for (let t = (events.at(-1)?.t ?? t0) + 16; t < end && events.length; t += 16)
        offered = over(events.at(-1)) && h.aiming(t, {home, offered});
    const verdict = h.release({t: end, ...up ?? {}});
    return {...verdict, outcome: offered ? 'drop' : verdict.outcome, worst};
}

// 0162: a drag by a helper window (8 px before it began), sampled every 8 ms.
function before(trace, window) {
    const {world, from, t0, events, end, touch} = trace;
    const {scale} = world;
    const last = events.at(-1);
    if (!events.some(e => Math.hypot(e.x - from.x, e.y - from.y) > 8 * scale))
        return 'click';
    if (window && last.x >= window.x && last.x < window.x + window.width &&
        last.y >= window.y && last.y < window.y + window.height)
        return 'drop';
    // It asked where the mouse is, so a finger never threw anything.
    if (touch)
        return 'home';
    const samples = [];
    let i = -1;
    for (let t = t0; t < end; t += 8) {
        while (i + 1 < events.length && events[i + 1].t <= t)
            i++;
        const p = i < 0 ? from : events[i];
        samples.push({t: t * 1000, x: p.x, y: p.y});
    }
    const right = world.screens[0].x + world.screens[0].width;
    const at = samples.at(-1);
    const dx = (at.x - from.x) / scale, dy = (at.y - from.y) / scale;
    let moved = samples.length - 1;
    while (moved > 0 && Math.abs(samples[moved].x - samples[moved - 1].x) < 0.5 &&
        Math.abs(samples[moved].y - samples[moved - 1].y) < 0.5)
        moved--;
    let speed = 0;
    for (let a = moved; a > 0 && samples[moved].t - samples[a].t <= 150000; a--) {
        let b = a - 1;
        while (b > 0 && samples[a].t - samples[b].t < 24000)
            b--;
        speed = Math.max(speed, (samples[a].x - samples[b].x) / scale / ((samples[a].t - samples[b].t) / 1000));
    }
    const rest = end * 1000 - samples[moved].t;
    return dx >= 40 && Math.abs(dy) <= dx * 0.8 && speed >= 0.6 &&
        rest <= (at.x >= right - 2 ? 250000 : 100000) ? 'away' : 'home';
}

// ── The cases ──────────────────────────────────────────────────────────────

const reported = ({world, from, events, up}) =>
    Math.max(0, ...[...events, up ?? from].map(e => Math.hypot(e.x - from.x, e.y - from.y))) / world.scale;
const HZ = [60, 120, 1000], SCALES = [1, 1.25, 1.5, 2];
const table = new Map();
function expect(kind, wanted, count, make) {
    const row = {kind, wanted, count: 0, now: 0, before: 0};
    table.set(kind, row);
    for (let i = 0; i < count; i++) {
        const shared = {hz: HZ[i % 3], scale: SCALES[i % 4], touch: i % 5 === 4,
            drop: i % 4 === 3 ? 0.2 : 0, frames: i % 7 < 4, pause: i % 3 ? 0 : random(0, 160)};
        // A flick between two reports of the glass was never seen: another one.
        let {trace, window = null} = make(i, shared);
        while (wanted === 'away' && reported(trace) < 8)
            ({trace, window = null} = make(i, shared));
        const got = now(trace, window);
        row.count++;
        row.now += got.outcome === wanted;
        row.before += before(trace, window) === wanted;
        const v = got.velocity;
        check(got.outcome === wanted, `${kind} ${i} (${shared.hz} Hz, ${shared.scale * 100} %${shared.touch
            ? ', finger' : ''}): ${got.outcome}, not ${wanted}; speed ${v.x.toFixed(2)}, ${v.y.toFixed(2)}, rest ${got.restMs} ms`);
        check(got.worst < 0.01, `${kind} ${i}: ${got.worst.toFixed(2)} px away from the hand`);
    }
}

expect('thrown right', 'away', 36, (i, s) => ({trace: flick({...s, where: pick([DESKTOP, WIDE, TWO]),
    speed: random(0.9, 6), length: random(35, 200), angle: random(-20, 20), bend: random(-40, 40)})}));
expect('thrown down', 'away', 24, (i, s) => ({trace: flick({...s, speed: random(0.8, 5),
    length: random(35, 160), angle: random(65, 115), bend: random(-40, 40)})}));
expect('thrown up', 'away', 24, (i, s) => ({trace: flick({...s, where: pick([DESKTOP, WIDE]),
    speed: random(0.8, 5), length: random(45, 300), angle: random(-115, -65), bend: random(-50, 50)})}));
expect('thrown aslant', 'away', 32, (i, s) => ({trace: flick({...s, speed: random(0.8, 5),
    length: random(40, 220), angle: pick([-45, 45, 135, -135]) + random(-18, 18), bend: random(-50, 50)})}));
expect('thrown left, along the edge', 'away', 24, (i, s) => ({trace: flick({...s, where: pick([DESKTOP, WIDE, TWO]),
    speed: random(0.9, 6), length: random(45, 400), angle: 180 + random(-15, 15), bend: random(-30, 30)})}));
// The wrist turns the other way, and the start is slower.
expect('thrown by a left hand', 'away', 16, (i, s) => ({trace: flick({...s, speed: random(0.8, 3.5), keep: random(0.6, 0.9),
    length: random(50, 260), angle: pick([-150, -30, 30, 0]) + random(-10, 10), bend: random(40, 80)})}));
expect('a tiny flick', 'away', 24, (i, s) => ({trace: flick({...s, speed: random(0.8, 2.2), keep: random(0.85, 1),
    length: random(s.touch ? 18 : 14, 34), angle: pick([0, -30, 90, 45, -90]) + random(-10, 10)})}));
expect('thrown, the hand stops before it lets go', 'away', 20, (i, s) => ({trace: flick({...s, touch: false,
    speed: random(2, 6), length: random(70, 110), angle: pick([0, -45, 180, -90, 90]) + random(-10, 10),
    rest: random(30, 90)})}));
expect('thrown into the edge, resting there', 'away', 20, (i, s) => ({trace: flick({...s, touch: false,
    relative: i % 2 === 0, speed: random(1.5, 5), length: random(230, 420), angle: random(-12, 12), rest: random(60, 260)})}));
expect('on a phone', 'away', 20, (i, s) => ({trace: flick({...s, hz: pick([60, 120]), touch: true, where: PHONE,
    speed: random(0.8, 4), length: random(30, 150), angle: pick([0, 20, -20, 180, -90, 90]) + random(-10, 10), bend: random(-40, 40)})}));

expect('a slow drag, let go', 'home', 28, (i, s) => ({trace: drag({...s, to: pick([[-300, -40], [-120, -200], [-60, 10],
    [-500, -300], [-30, -420], [20, -60]]), time: random(500, 1600), bow: random(-40, 40), rest: random(0, 400)})}));
expect('fast, then held for a while', 'home', 16, (i, s) => ({trace: drag({...s, to: pick([[-400, -100], [-200, -350], [-700, -80]]),
    time: random(160, 260), rest: random(350, 1500)})}));
expect('taken out and put back', 'home', 12, (i, s) => ({trace: hand({...s, moving: 1400, rest: random(20, 200),
    way: ms => {
        const p = Math.sin(Math.PI * Math.min(1, ms / 1400)) ** 2;
        return [-260 * p, -120 * p];
    }})}));
expect('pushed a little over the edge', 'home', 12, (i, s) => ({trace: drag({...s, relative: false,
    grab: {x: 0.6, y: 0.4}, to: pick([[60, 0], [75, -20], [40, 10]]), time: random(500, 1200), rest: random(50, 300)})}));
expect('slowly more than half over an edge', 'away', 20, (i, s) => ({trace: drag({...s, relative: false,
    grab: i % 2 ? {x: 0.2, y: 0.4} : {x: 0.5, y: 0.1}, to: i % 2 ? [random(135, 165), random(-30, 30)] : [random(-30, 30), random(195, 240)],
    time: random(700, 1600), rest: random(60, 500)})}));
expect('to the other monitor', 'home', 8, (i, s) => ({trace: drag({...s, touch: false, where: TWO, to: [random(500, 1200), -200],
    time: random(700, 1500), rest: random(60, 300)})}));

expect('a trembling click', 'click', 24, (i, s) => ({trace: hand({...s, moving: random(50, 260), tremble: 0.3,
    way: ms => [Math.sin(ms / 17 + i) * random(0.5, s.touch ? 3.5 : 1.6), Math.cos(ms / 23) * random(0.5, s.touch ? 3.5 : 1.6)]})}));

const WINDOW = s => ({x: 100 * s, y: 80 * s, width: 1000 * s, height: 700 * s});
expect('brought into a window', 'drop', 32, (i, s) => ({window: WINDOW(s.scale), trace: drag({...s,
    to: [random(-1100, -500), random(-500, -150)], time: random(450, 1500), bow: random(-80, 80), rest: random(0, 500)})}));
const FULL = s => ({x: 0, y: 0, width: 1600 * s, height: 1000 * s});
expect('a little way into a window that fills the screen', 'drop', 12, (i, s) => ({window: FULL(s.scale), trace: drag({...s,
    to: [random(-420, -260), random(-160, 20)], time: random(400, 1100), rest: random(0, 300)})}));
expect('thrown across a window', 'away', 24, (i, s) => ({window: FULL(s.scale), trace: flick({...s, speed: random(1.2, 6),
    length: random(60, 500), angle: pick([180, -135, -90, 0, -30]) + random(-15, 15), bend: random(-30, 30)})}));
expect('nudged over a window that fills the screen', 'home', 12, (i, s) => ({window: FULL(s.scale), trace: drag({...s,
    grab: {x: 0.5, y: 0.4}, to: pick([[-40, 10], [30, -30], [25, 12], [-15, -40]]), time: random(300, 900), rest: random(0, 300)})}));

// ── After it is let go ─────────────────────────────────────────────────────

for (let i = 0; i < 300; i++) {
    const {screens, home} = pick([DESKTOP, WIDE, TWO, PHONE]);
    const rect = {...home, x: home.x + random(-200, 100), y: home.y + random(-200, 80)};
    const angle = random(0, 2 * Math.PI), speed = random(0.5, 7);
    const velocity = {x: Math.cos(angle) * speed, y: Math.sin(angle) * speed};
    if (!Flick.thrownAway({rect, velocity, screens}))
        continue;
    const flight = new Flick.Flight({rect, velocity, screens});
    const first = flight.at(0), end = flight.at(flight.duration);
    check(first.dx === 0 && first.dy === 0 && first.opacity === 1, 'a flight begins where the hand let go');
    check(Math.abs(first.vx - velocity.x) < 1e-6 && Math.abs(first.vy - velocity.y) < 1e-6,
        `a flight begins at the hand's speed: ${first.vx}, ${velocity.x}`);
    check(Flick.shareOnScreens({...rect, x: rect.x + end.dx, y: rect.y + end.dy}, screens) === 0 && end.done,
        'a flight ends off every screen');
    check(flight.duration <= 700, 'a flight is short');
    let last = first;
    for (let t = 8; t <= flight.duration; t += 8) {
        const p = flight.at(t);
        check(Math.hypot(p.vx, p.vy) >= Math.hypot(last.vx, last.vy) - 1e-9, 'a flight never slows down');
        check(t > flight.duration * 0.75 || p.opacity === 1, 'a flight fades only at its end');
        last = p;
    }
}
for (const rect of [{x: 1480, y: 700, width: 212, height: 184}, {x: 1300, y: 920, width: 212, height: 184}]) {
    const {way} = new Flick.Flight({rect, velocity: {x: 0, y: 0}, screens: DESKTOP.screens});
    check(rect.x > 1400 ? way.x > 0.9 : way.y > 0.9, `let go over an edge it leaves over that edge: ${JSON.stringify(way)}`);
}
for (let i = 0; i < 200; i++) {
    const from = {dx: random(-600, 200), dy: random(-600, 100)};
    const velocity = {x: random(-2, 2), y: random(-2, 2)};
    const spring = new Flick.Spring({...from, velocity});
    const first = spring.at(0);
    check(Math.abs(first.dx - from.dx) < 1e-6 && Math.abs(first.vx - velocity.x) < 1e-6 &&
        Math.abs(first.vy - velocity.y) < 1e-6, 'a spring begins with the hand\'s place and speed');
    const a = spring.at(50), b = spring.at(50.001);
    check(Math.abs((b.dx - a.dx) / 0.001 - a.vx) < 1e-2, 'a spring\'s speed is the slope of its way');
    check(spring.at(900).done, `a spring is home soon: ${JSON.stringify(spring.at(900))}`);
}

// Caught in the air: under the hand again at once, and letting go isn't a click.
{
    const h = new Flick.FlickHand({screens: () => DESKTOP.screens});
    h.press({t: 0, x: 900, y: 400, rect: {x: 800, y: 300, width: 212, height: 184}, caught: true});
    check(h.release({t: 300}).outcome === 'home', 'caught and let go, it goes home');
}

// A card thrown upwards, a drawer thrown downwards (FlickAway), from the events
// a Clutter.PanGesture hands on.
const CARD = {way: -1, screens: [{x: 0, y: 0, width: 1600, height: 1000}], rect: {x: 600, y: 330, width: 400, height: 300}};
const DRAWER = {way: 1, screens: [{x: 0, y: 0, width: 412, height: 915}], rect: {x: 0, y: 455, width: 412, height: 460}};
function thrownOut({way, screens, rect}, {speed, length, across = 0, rest = 0, hz = 120, scale = 1}) {
    const by = r => ({x: r.x * scale, y: r.y * scale, width: r.width * scale, height: r.height * scale});
    const event = (ms, along) => ({
        get_time_us: () => 5e9 + ms * 1000,
        get_coords: () => [(rect.x + rect.width / 2 + across * along) * scale, (rect.y + 60 + along) * scale],
    });
    const pan = new Flick.FlickAway({way, screens: () => screens.map(by), scale});
    pan.begin(event(0, 0), by(rect));
    const time = length / Math.abs(speed), far = Math.sign(speed) * length;
    for (let ms = 1000 / hz; ms < time; ms += 1000 / hz)
        pan.move(event(ms, speed * ms));
    pan.move(event(time, far));
    return pan.end(event(time + rest, far));
}
for (const [what, thing] of [['a card', CARD], ['a drawer', DRAWER]]) {
    const {way} = thing;
    for (const scale of SCALES) {
        for (const hz of [60, 120, 1000]) {
            const at = `${what} at ${scale * 100} %, ${hz} Hz`;
            for (const speed of [1, 1.6, 4]) {
                check(thrownOut(thing, {speed: way * speed, length: 60, scale, hz}), `${at}: thrown at ${speed} px/ms, it stays`);
                check(!thrownOut(thing, {speed: -way * speed, length: 60, scale, hz}), `${at}: thrown the other way, it goes`);
                check(!thrownOut(thing, {speed: way * speed, length: 60, rest: 500, scale, hz}), `${at}: stopped and let go, it goes`);
            }
            check(thrownOut(thing, {speed: way * 1.6, length: 60, across: 0.8, scale, hz}), `${at}: thrown aslant, it stays`);
            check(!thrownOut(thing, {speed: way * 0.2, length: 70, scale, hz}), `${at}: moved slowly, it goes`);
            check(!thrownOut(thing, {speed: way * 0.05, length: 30, across: 60, scale, hz}), `${at}: moved across, it goes`);
        }
    }
}

// Clutter's PanGesture gives its speed in pixels per millisecond.
if (users.length) {
    const read = globalThis.process ? (await import('node:fs')).readFileSync
        : file => new TextDecoder().decode(globalThis.imports.gi.GLib.file_get_contents(file)[1]);
    for (const user of users) {
        const [wrong] = String(read(user, 'utf8')).match(/get_velocity\(\)[^;{]*?[<>]=?\s*-?\d{2,}.*/) ?? [];
        check(!wrong, `${user}: this speed is px/ms and is never reached: ${wrong}`);
    }
}

const rows = [...table.values()];
const total = key => rows.reduce((sum, row) => sum + row[key], 0);
if (compare) {
    say('case | expected | hands | before | now');
    for (const r of rows)
        say(`${r.kind} | ${r.wanted} | ${r.count} | ${r.before} | ${r.now}`);
    say(`all | | ${total('count')} | ${total('before')} | ${total('now')}`);
}
if (failures)
    throw new Error(`${failures} of the flick checks failed`);
say(`flick: all good (${total('count')} hands)`);
