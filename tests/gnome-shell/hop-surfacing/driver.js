// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for Hop's Shell surfaces (run.sh), against
// mock-services.py. Every surface of the reference (Design Center
// mockups/hop/hop.html) is shown in the real Shell, captured and measured,
// and every behaviour is checked against what the mock services received:
// checks.json holds {name, ok, detail}; <surface>-<mode>-<posture>.png and
// geometry.json the pictures and the actor trees.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {peekNotificationLip} from 'resource:///org/gnome/shell/ui/lumaNotificationBeacon.js';

// The stage's content composited to PNG: headless software rendering has no
// screenshot_area frame to read back (it answers false).
Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
Gio._promisify(Shell.Screenshot, 'composite_to_stream');

const out = GLib.getenv('HOP_OUT');
const mode = GLib.getenv('HOP_MODE') || 'dark';
const posture = GLib.getenv('HOP_POSTURE') || 'desktop';
const mockLog = GLib.getenv('HOP_MOCK_LOG');
const backdrops = GLib.getenv('HOP_BACKDROPS') || '';
const checks = [];
const geometry = [];
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
// A conform state's name: the phone's own states are phone-<name>.
const P = s => posture === 'phone' ? `phone-${s}` : s;
const check = (name, ok, detail = '') => checks.push({name, ok: !!ok, detail: String(detail)});

function measure(actor, depth = 0, list = []) {
    if (!actor?.visible)
        return list;
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    list.push({depth, style: actor.style_class ?? '', type: actor.constructor.name,
        text: actor.text ?? actor.label ?? '', x: Math.round(x), y: Math.round(y),
        width: Math.round(w), height: Math.round(h)});
    for (const child of actor.get_children())
        measure(child, depth + 1, list);
    return list;
}

// One crop of the stage, in stage pixels, to PNG.
async function shot(path, x0, y0, x1, y1) {
    const file = Gio.File.new_for_path(path);
    const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
    try {
        const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
        await Shell.Screenshot.composite_to_stream(content.get_texture(), Math.round(x0 * scale),
            Math.round(y0 * scale), Math.round((x1 - x0) * scale), Math.round((y1 - y0) * scale), scale,
            null, 0, 0, 1, stream);
    } catch (e) {
        check(`${path}: screenshot`, false, e.message);
    }
    stream.close(null);
}

// The reference draws each surface over a picture (hop.css .hp-scr, cover =
// 'zoom'): the host's pill and banner over hop/img/surface-desk.jpg, everything
// else over the mode's wallpaper (run.sh sets that one first). Translucent
// surfaces only compare over the same backdrop.
async function backdrop(file) {
    if (!backdrops)
        return;
    const settings = new Gio.Settings({schema_id: 'org.gnome.desktop.background'});
    const uri = Gio.File.new_for_path(`${backdrops}/${file}`).get_uri();
    if (settings.get_string('picture-uri') === uri)
        return;
    const manager = Main.layoutManager._bgManagers[0];
    let id = 0;
    const changed = new Promise(resolve => (id = manager.connect('changed', resolve)));
    settings.delay();
    settings.set_string('picture-uri', uri);
    settings.set_string('picture-uri-dark', uri);
    settings.apply();
    const swapped = await Promise.race([changed.then(() => true), sleep(8000).then(() => false)]);
    manager.disconnect(id);
    check(`backdrop: ${file}`, swapped);
    await sleep(500);
}

// The reference's spot for a state's surface where it differs from the Shell's
// (only for the conform crop, so the same part of the backdrop is behind it):
// Quick Options at right/bottom 16 px (hop.css .hp-qs), the auth box centred
// (viewer.css .lk .hp-auth), the banner centred at the top (.hp-ban).
function specSpot(state, w, h) {
    const mon = Main.layoutManager.primaryMonitor;
    if (posture === 'phone')
        return null;
    if (state === 'devices')
        return [mon.width - 16 - w, mon.height - 16 - h];
    if (state.startsWith('auth'))
        return [Math.round((mon.width - w) / 2), Math.round((mon.height - h) / 2)];
    if (state === 'host-banner')
        return [Math.round(mon.width / 2) - 196, 0];
    // Glide's card at the right edge, centred on the pointer's y (430) within 16 px (gl.js cardTop).
    if (state === 'edge')
        return [mon.width - w, Math.max(16, Math.min(mon.height - 16 - h, Math.round(430 - h / 2)))];
    return null;
}

// <name>-<mode>-<posture>.png with a margin; with state, also the actor's own box at 1x as
// conform/<mode>[-phone]/<state>.png for lumaui-conform pixel mode (scenario hop-surfacing).
async function capture(name, actor, pad = 24, state = null, part = actor, root = actor) {
    await sleep(700);
    if (!actor?.visible) {
        check(`${name}: visible`, false, 'no actor');
        return;
    }
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    geometry.push({name, mode, posture, box: {x, y, width: w, height: h}, parts: measure(actor)});
    const stage = global.stage;
    await shot(`${out}/${name}-${mode}-${posture}.png`, Math.max(0, Math.floor(x - pad)), Math.max(0, Math.floor(y - pad)),
        Math.min(stage.width, Math.ceil(x + w + pad)), Math.min(stage.height, Math.ceil(y + h + pad)));
    if (!state || !part?.visible)
        return;
    let [px, py] = part.get_transformed_position();
    const [pw, ph] = part.get_transformed_size();
    const spot = specSpot(state, Math.round(pw), Math.round(ph));
    if (spot) {
        root.translation_x = spot[0] - Math.round(px);
        root.translation_y = spot[1] - Math.round(py);
        await sleep(500);
        [px, py] = part.get_transformed_position();
    }
    const dir = `${out}/conform/${mode}${posture === 'phone' ? '-phone' : ''}`;
    GLib.mkdir_with_parents(dir, 0o755);
    await shot(`${dir}/${state}.png`, Math.round(px), Math.round(py), Math.round(px + pw), Math.round(py + ph));
    if (spot) {
        root.translation_x = 0;
        root.translation_y = 0;
        await sleep(300);
    }
}

function mockCalls(method) {
    try {
        const [, bytes] = GLib.file_get_contents(mockLog);
        return new TextDecoder().decode(bytes).trim().split('\n').filter(Boolean).map(l => JSON.parse(l))
            .filter(e => e.method === method);
    } catch {
        return [];
    }
}

function hopCall(method, sig, args) {
    return Gio.DBus.session.call('org.projectluma.Hop1', '/org/projectluma/Hop1', 'org.projectluma.Hop1',
        method, new GLib.Variant(sig, args), null, Gio.DBusCallFlags.NONE, 5000, null);
}

async function nameOwned(name) {
    const reply = await Gio.DBus.session.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
        'NameHasOwner', new GLib.Variant('(s)', [name]), null, Gio.DBusCallFlags.NONE, 5000, null);
    return reply.deep_unpack()[0];
}

const key = symbol => ({get_key_symbol: () => symbol, get_state: () => 0});

// A real tap: a finger down and up at the actor's centre, through the seat's virtual touchscreen (the
// pointer is not used: in the headless rig Glide's edge holds a virtual pointer at x = 0). The row's
// gesture, the menu's captured-event handler and everything around them see what a person's tap makes them see.
let finger = null;
const taps = [];
async function tap(actor) {
    finger ??= Clutter.get_default_backend().get_default_seat().create_virtual_device(Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    const [cx, cy] = [x + w / 2, y + h / 2];
    const t = () => GLib.get_monotonic_time();
    const grabbed = Main.panel.menuManager.activeMenu?.actor ?? global.stage;
    let target = null;
    const seen = grabbed.connect('captured-event', (_s, e) => {
        if (e.type() === Clutter.EventType.TOUCH_BEGIN)
            target = global.stage.get_event_actor(e);
        return Clutter.EVENT_PROPAGATE;
    });
    finger.notify_touch_down(t(), 0, cx, cy);
    await sleep(80);
    finger.notify_touch_up(t(), 0);
    grabbed.disconnect(seen);
    let inside = target;
    while (inside && inside !== actor)
        inside = inside.get_parent();
    taps.push(`${actor.constructor.name}@${Math.round(cx)},${Math.round(cy)} -> ${target?.constructor.name}.${target?.style_class ?? ''}` +
        `${inside ? '' : ' (outside)'}`);
    await sleep(500);
}

async function waitFor(what, test, ms = 8000) {
    for (let t = 0; t < ms; t += 100) {
        if (test())
            return true;
        // eslint-disable-next-line no-await-in-loop
        await sleep(100);
    }
    check(`${what}: in time`, false, `${ms} ms`);
    return false;
}

async function devices(hop) {
    const qs = Main.panel.statusArea.quickSettings;
    const toggle = hop._indicator.quickSettingsItems[0];
    check('pill: visible with other devices', toggle.visible);
    check('pill: subtitle', toggle.subtitle === '2 nearby', toggle.subtitle);
    qs.menu.open();
    await sleep(600);
    toggle.menu.open();
    await sleep(600);
    const items = [...toggle._items.values()];
    check('page: four devices (revoked and this one left out)', items.length === 4,
        items.map(i => i.device.name).join(', '));
    const surface = toggle._items.get('surface');
    check('page: first reachable row opens', surface?._open === true);
    const verbs = surface?._verbs.get_children().map(b => b.accessible_name) ?? [];
    const expected = posture === 'phone' ? ['Hop in Surface Pro 11', 'Beam to Surface Pro 11']
        : ['Hop in Surface Pro 11', 'Glide Surface Pro 11', 'Beam to Surface Pro 11'];
    check('page: verbs in order', JSON.stringify(verbs) === JSON.stringify(expected), verbs.join(' | '));
    const fold = toggle._items.get('fold');
    check('page: remote line', fold?.device.line === 'Over the internet', fold?.device.line);
    check('page: remote cloud glyph', fold?._net.visible === true);
    const thinkpad = toggle._items.get('thinkpad');
    check('page: offline line', thinkpad?.device.line === 'Offline · seen yesterday', thinkpad?.device.line);
    check('page: offline row dimmed, not reactive', thinkpad?.opacity === 115 && !thinkpad?.reactive);
    await capture('devices', qs.menu.box, 16, P('devices'));
    toggle.openRow('fold');
    await capture('devices-fold', qs.menu.box, 16);
    check('page: one row open at a time', surface?._open === false && fold?._open === true);
    toggle.openRow('surface');
    await sleep(400);

    // Who closes what, while the taps run (a stack in the failing check's detail).
    const closers = [];
    const spy = (menu, what) => {
        const close = menu.close;
        menu.close = function (...args) {
            closers.push(`${what}: ${new Error().stack.split('\n').slice(1, 7).join(' < ')}`);
            return close.apply(this, args);
        };
        return () => (menu.close = close);
    };
    const unspy = [spy(qs.menu, 'qs'), spy(toggle.menu, 'page')];
    // Taps, as a person makes them: another row opens in place and the page stays; tapping the open row closes
    // it and the page stays; a verb runs (Glide here) and closes Quick Options.
    await tap(fold);
    check('tap: page stays open after tapping another row', qs.menu.isOpen && toggle.menu.isOpen,
        `qs ${qs.menu.isOpen} page ${toggle.menu.isOpen}`);
    check('tap: tapped row opens, the other closes', fold?._open === true && surface?._open === false,
        `fold ${fold?._open} surface ${surface?._open}`);
    await tap(fold);
    check('tap: page stays open after closing the row', qs.menu.isOpen && toggle.menu.isOpen,
        `qs ${qs.menu.isOpen} page ${toggle.menu.isOpen}`);
    check('tap: open row closes again', fold?._open === false, `fold ${fold?._open}`);
    await tap(surface);
    check('tap: page stays open after tapping a third time', qs.menu.isOpen && toggle.menu.isOpen && surface?._open === true,
        `qs ${qs.menu.isOpen} page ${toggle.menu.isOpen} surface ${surface?._open}`);
    // The verb: recorded on its way to Hop's act(), which then runs it as usual.
    const acted = [];
    const act = toggle.act;
    toggle.act = (verb, device) => {
        acted.push(`${verb}:${device}`);
        act.call(toggle, verb, device);
    };
    const glideButton = surface?._verbs.get_children().find(b => b.accessible_name.startsWith('Glide'));
    // Glide itself is not run here (the glide checks below need it idle).
    const glider = Main.lumaGlide;
    const glideTo = glider?.glideTo;
    if (glider)
        glider.glideTo = () => {};
    if (glideButton) {
        await tap(glideButton);
        check('tap: verb runs (Glide to the open device)', JSON.stringify(acted) === '["glide:surface"]', JSON.stringify(acted));
        check('tap: verb closes Quick Options', !qs.menu.isOpen, `qs ${qs.menu.isOpen}`);
    } else {
        check('tap: verb button present', posture === 'phone', 'no Glide verb');
    }
    toggle.act = act;
    if (glider)
        glider.glideTo = glideTo;
    check('tap: every tap landed on its target', !taps.some(t => t.includes('(outside)')), taps.join(' | '));
    unspy.forEach(f => f());
    check('tap: nothing closed the page before the verb', closers.length <= 2, closers.join(' || '));
    qs.menu.close();
    await sleep(500);
}

async function auth(hop) {
    hop.act('hop', 'surface');
    await waitFor('auth: box opens', () => hop._dialog?.info?.state === 'auth');
    const d = hop._dialog;
    check('auth: title', d?._title.text === 'Hop into Surface Pro 11', d?._title.text);
    check('auth: no approval instead of the password (A-1)', d && !('_ask' in d));
    check('auth: submit waits for text', d?._submitButton.reactive === false);
    await capture('auth', d._card, 40);
    d._entry.text = 'wrong';
    check('auth: submit with text', d._submitButton.reactive === true);
    await d._submit();
    check('auth: field cleared on send', d._entry.text === '');
    await waitFor('auth: wrong password said', () => d.info.error === 'auth-wrong-password');
    check('auth: tries left', d._status.text === 'Wrong password. 2 tries left.', d._status.text);
    const sent = mockCalls('Authenticate').at(-1);
    check('auth: password reached luma-hop once', sent?.args?.[1] === '<5 chars>', JSON.stringify(sent));
    await capture('auth-wrong', d._card, 40);
    d._entry.text = 'correct horse';
    await d._submit();
    await waitFor('auth: opens and closes', () => hop._dialog === null);
    check('auth: closed on open', hop._dialog === null);

    // A locked target, cancelled with Esc.
    hop.act('hop', 'fold');
    await waitFor('locked: box opens', () => hop._dialog?.info?.state === 'auth');
    const l = hop._dialog;
    check('locked: title', l?._title.text === 'Pixel 9 Pro Fold is locked', l?._title.text);
    await capture('auth-locked', l._card, 40);
    l.vfunc_key_press_event(key(Clutter.KEY_Escape));
    await sleep(400);
    check('locked: Esc stops the session at luma-hop', mockCalls('Stop').length >= 1);
    check('locked: box gone', hop._dialog === null);

    // The sign-in screen: no one to ask.
    hop.act('hop', 'tv');
    await waitFor('login: box opens', () => hop._dialog?.info?.state === 'auth');
    const g = hop._dialog;
    await hopCall('MockSession', '(ss)', [g.session, JSON.stringify({target: 'login', state: 'authenticating'})]);
    await sleep(300);
    check('login: title', g._title.text === 'Sign in to Living room TV', g._title.text);
    await capture('auth-login', g._card, 40);
    // The right password with someone at the target: they are asked as well (A-1), never instead.
    await hopCall('MockSession', '(ss)', [g.session, JSON.stringify({target: 'unlocked', state: 'authenticating'})]);
    await sleep(200);
    g._entry.text = 'correct horse';
    await g._submit();
    await waitFor('approval: waiting said', () => g.info.state === 'approval');
    check('approval: words', g._status.text === 'Waiting for someone at Living room TV to allow it…', g._status.text);
    await capture('auth-approval', g._card, 40);
    await hopCall('MockEnd', '(ss)', [g.session, 'denied']);
    await waitFor('approval: no said', () => g.info.error === 'auth-denied');
    check('approval: denied words', g._status.text === 'Someone at Living room TV said no.', g._status.text);
    // Three wrong passwords end the connection; luma-hop-auth then locks this device out.
    for (const pw of ['a', 'b', 'c']) {
        g._entry.text = pw;
        // eslint-disable-next-line no-await-in-loop
        await g._submit();
        // eslint-disable-next-line no-await-in-loop
        await sleep(500);
    }
    check('wrong x3: connection ended', g.session === null && g.info.error === 'auth-wrong-password',
        `${g.session} ${g.info.error}`);
    check('wrong x3: words', g._status.text === 'Wrong password.', g._status.text);
    g._entry.text = 'd';
    await g._submit();
    await waitFor('lockout: said', () => g.info.error === 'auth-locked-out' && g.session === null);
    check('lockout: words', g._status.text === 'Too many tries. Try again in 5 minutes.', g._status.text);
    check('lockout: session ended at luma-hop', g.session === null);
    check('lockout: field closed', g._entry.reactive === false);
    await capture('auth-lockout', g._card, 40);
    g.cancel();
    await sleep(400);
}

// The reference's two boxes (mockups/hop auth&f=locked|out): Surface Pro 11, 8 characters typed.
async function conformAuth(hop) {
    for (const [target, state] of [['locked', 'auth-locked'], ['login', 'auth-out']]) {
        hop.act('hop', 'surface');
        // eslint-disable-next-line no-await-in-loop
        await waitFor(`${state}: box opens`, () => hop._dialog?.info?.state === 'auth');
        const d = hop._dialog;
        // eslint-disable-next-line no-await-in-loop
        await hopCall('MockSession', '(ss)', [d.session, JSON.stringify({target, state: 'authenticating'})]);
        d._entry.text = 'abcdefgh';
        // eslint-disable-next-line no-await-in-loop
        await capture(`conform-${state}`, d._card, 40, P(state));
        d.cancel();
        // eslint-disable-next-line no-await-in-loop
        await sleep(400);
    }
}

async function host(hop) {
    const since = Math.floor(Date.now() / 1000) - 60;
    await hopCall('MockSetHosting', '(s)', [JSON.stringify([{id: 'h1', direction: 'incoming', device: 'dell',
        name: 'Dell XPS 14', state: 'active', route: 'local', started: since * 1e6}])]);
    await waitFor('host: indicator', () => hop.hosting.length === 1);
    const lip = peekNotificationLip();
    // The notification takes the lip first; the indicator rests there after it.
    await sleep(600);
    await capture('host-banner', lip, 30, P('host-banner'));
    await waitFor('host: indicator rests in the lip', () => lip._statusShown, 20000);
    const status = lip?._statusChild;
    const text = status ? measure(status).map(p => p.text).filter(Boolean).join(' ') : '';
    // A phone's card rests as a tab (eye and name) after a few seconds, as Glide's does.
    const tab = lip._status?.className === 'luma-glide-lip-tab';
    check('host: lip says it', tab ? text.includes('Dell XPS 14') : text.includes('Being viewed from Dell XPS 14'), text);
    check('host: notification', hop._hostNotes?.size === 1);
    const note = [...hop._hostNotes?.values() ?? []][0];
    check('host: notification words', note?.title === 'Dell XPS 14 is viewing this screen', note?.title);
    check('host: notification Stop', note?.actions?.some?.(a => a.label === 'Stop'));
    await capture('host', lip, 30, P('host'), lip._statusChild ?? lip);
    check('host: Stop in the indicator', tab || !!measure(status).find(p => p.text === 'Stop'));
    // Glide's own status underneath does not hide it.
    lip.setStatus({className: 'luma-glide-lip-pill', build: () => new Clutter.Actor()});
    check('host: outranks Glide', lip._status?.priority === 10);
    lip.setStatus(null);
    hop.hosting.forEach(h => hop.stopHosting(h.id));
    await waitFor('host: ended', () => hop.hosting.length === 0);
    check('host: Stop reached luma-hop', JSON.stringify(mockCalls('Stop').at(-1)?.args) === '["h1"]',
        JSON.stringify(mockCalls('Stop').at(-1)));
    check('host: indicator name owned', await nameOwned('org.projectluma.HopIndicator'));
    // Someone at this device is asked first: Allow and Deny.
    await hopCall('MockApproval', '(ss)', ['r1', 'Dell XPS 14']);
    await waitFor('approval card', () => hop._approvals.size === 1);
    const card = [...hop._approvals.values()][0];
    check('approval: words', card?.title === 'Dell XPS 14 wants to Hop in', card?.title);
    card?.actions?.find(a => a.label === 'Allow')?.activate();
    await sleep(300);
    check('approval: Approve(r1, true)', JSON.stringify(mockCalls('Approve').at(-1)?.args) === '["r1",true]',
        JSON.stringify(mockCalls('Approve').at(-1)));
    check('host: indicator gone', !lip._statuses?.has('hop-host'));
    check('host: notification gone', hop._hostNotes.size === 0);
}

async function search(hop) {
    const p = hop._search;
    const surf = await p.getInitialResultSet(['surf']);
    check('search: surf', JSON.stringify(surf) === '["surface"]', JSON.stringify(surf));
    const pixel = await p.getInitialResultSet(['fold']);
    check('search: word inside the name', JSON.stringify(pixel) === '["fold"]', JSON.stringify(pixel));
    const all = await p.getInitialResultSet(['hop']);
    check('search: hop lists every device you can hop into', all.length === 3, JSON.stringify(all));
    const none = await p.getInitialResultSet(['thinkpad']);
    check('search: offline device not offered', none.length === 0, JSON.stringify(none));
    const [meta] = await p.getResultMetas(['surface']);
    check('search: meta', meta.name === 'Surface Pro 11' && meta.description === 'Hop in · Nearby', meta.description);
    p.activateResult('surface');
    await waitFor('search: Enter hops in', () => hop._dialog?.info?.device === 'surface');
    hop._dialog?.cancel();
    await sleep(400);
}

async function glide(hop) {
    const g = Main.lumaGlide;
    await waitFor('glide: peers', () => g.peers.length === 2);
    const right = g._barriers.find(b => b.edge.side === 'right')?.edge;
    if (!right) {
        check('glide: right edge barrier', false);
        return;
    }
    g._pop(right, right.from + (right.to - right.from) / 2);
    await sleep(300);
    const picker = g._picker;
    const hops = picker?._rows.map(r => !!r.hop) ?? [];
    check('glide card: Hop in on every row that allows it', JSON.stringify(hops) === '[true,true]', JSON.stringify(hops));
    check('glide card: wider for Hop in', picker?._surface.width === 330, picker?._surface.width);
    await capture('edge', picker._box ?? picker._surface, 30, P('edge'));
    picker._onKey(key(Clutter.KEY_Right));
    check('glide card: → reaches Hop in', picker._hopFocus === true);
    await capture('edge-hop', picker._box ?? picker._surface, 30);
    picker._onKey(key(Clutter.KEY_Left));
    check('glide card: ← back to Glide', picker._hopFocus === false);
    picker._onKey(key(Clutter.KEY_Right));
    picker._onKey(key(Clutter.KEY_Return));
    await waitFor('glide card: Enter on Hop in hops', () => hop._dialog?.info?.device === picker._rows[0].peer.device);
    check('glide card: no Glide started by Hop in', mockCalls('Start').length === 0);
    hop._dialog?.cancel();
    await sleep(400);
    // Glide from Devices: the right edge, crossing as a pick would.
    hop.act('glide', 'surface');
    await waitFor('devices: Glide starts', () => mockCalls('Start').length === 1);
    check('devices: Glide to the right edge', JSON.stringify(mockCalls('Start')[0]?.args) === '["surface","right"]',
        JSON.stringify(mockCalls('Start')[0]?.args));
    await Gio.DBus.session.call('org.projectluma.Glide1', '/org/projectluma/Glide1', 'org.projectluma.Glide1',
        'Stop', null, null, Gio.DBusCallFlags.NONE, 5000, null);
}

async function main() {
    try {
        if (posture === 'phone') {
            const p = Main.presentation;
            p._snapshot({...(p._state ?? {}), presentation: {...(p._state?.presentation ?? {}),
                effective: 'mobile', selected: 'mobile'}});
            await sleep(1500);
            check('phone: presentation', p.mode === 'mobile', p.mode);
        }
        const hop = Main.lumaHop;
        check('hop: started', !!hop);
        await waitFor('hop: devices merged', () => hop.devices.length === 4 && hop.devices.some(d => d.canHop));
        await devices(hop);
        hop.beamTo(hop.devices.find(d => d.device === 'surface'));
        await waitFor('beam: Cast to the Surface\'s screen', () => mockCalls('Cast').length === 1);
        check('beam: Cast(screen, mirror)', JSON.stringify(mockCalls('Cast')[0]?.args.slice(0, 2)) ===
            '["scr-0000000000000001","mirror"]', JSON.stringify(mockCalls('Cast')[0]?.args));
        await auth(hop);
        await conformAuth(hop);
        if (posture === 'desktop')
            await backdrop('surface-desk.jpg');
        await host(hop);
        await backdrop(mode === 'dark' ? 'prism.png' : 'meadow.png');
        if (posture === 'desktop') {
            await search(hop);
            await glide(hop);
        }
    } catch (e) {
        check('driver: no exception', false, e.stack);
    }
    GLib.file_set_contents(`${out}/checks-${mode}-${posture}.json`, JSON.stringify(checks, null, 1));
    GLib.file_set_contents(`${out}/geometry-${mode}-${posture}.json`, JSON.stringify(geometry, null, 1));
    global.context.terminate();
}

export function init() {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
        main();
        return GLib.SOURCE_REMOVE;
    });
}

export async function run() {
    await new Promise(() => {});
}
