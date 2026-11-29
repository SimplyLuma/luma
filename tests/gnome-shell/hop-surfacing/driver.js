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
const checks = [];
const geometry = [];
const sleep = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));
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

async function capture(name, actor, pad = 24) {
    await sleep(700);
    if (!actor?.visible) {
        check(`${name}: visible`, false, 'no actor');
        return;
    }
    const [x, y] = actor.get_transformed_position();
    const [w, h] = actor.get_transformed_size();
    geometry.push({name, mode, posture, box: {x, y, width: w, height: h}, parts: measure(actor)});
    const stage = global.stage;
    const x0 = Math.max(0, Math.floor(x - pad)), y0 = Math.max(0, Math.floor(y - pad));
    const x1 = Math.min(stage.width, Math.ceil(x + w + pad)), y1 = Math.min(stage.height, Math.ceil(y + h + pad));
    const file = Gio.File.new_for_path(`${out}/${name}-${mode}-${posture}.png`);
    const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
    try {
        const [content, scale] = await new Shell.Screenshot().screenshot_stage_to_content();
        await Shell.Screenshot.composite_to_stream(content.get_texture(), Math.round(x0 * scale),
            Math.round(y0 * scale), Math.round((x1 - x0) * scale), Math.round((y1 - y0) * scale), scale,
            null, 0, 0, 1, stream);
    } catch (e) {
        check(`${name}: screenshot`, false, e.message);
    }
    stream.close(null);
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
        : ['Hop in Surface Pro 11', 'Glide Surface Pro 11'];
    // Beam to shows only once Beam1 offers BeamTo (not mocked here).
    check('page: verbs in order', JSON.stringify(verbs) === JSON.stringify(expected.filter(v => !v.startsWith('Beam'))),
        verbs.join(' | '));
    const fold = toggle._items.get('fold');
    check('page: remote line', fold?.device.line === 'Over the internet · locked', fold?.device.line);
    check('page: remote cloud glyph', fold?._net.visible === true);
    const thinkpad = toggle._items.get('thinkpad');
    check('page: offline line', thinkpad?.device.line === 'Offline · seen yesterday', thinkpad?.device.line);
    check('page: offline row dimmed, not reactive', thinkpad?.opacity === 115 && !thinkpad?.reactive);
    await capture('devices', qs.menu.box, 16);
    toggle.openRow('fold');
    await capture('devices-fold', qs.menu.box, 16);
    check('page: one row open at a time', surface?._open === false && fold?._open === true);
    toggle.openRow('surface');
    qs.menu.close();
    await sleep(500);
}

async function auth(hop) {
    hop.act('hop', 'surface');
    await waitFor('auth: box opens', () => hop._dialog?.info?.state === 'auth');
    const d = hop._dialog;
    check('auth: title', d?._title.text === 'Hop into Surface Pro 11', d?._title.text);
    check('auth: ask offered', d?._ask.visible && d._ask.label === 'Ask someone at the Surface instead', d?._ask.label);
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
    check('login: no ask', g._ask.visible === false);
    await capture('auth-login', g._card, 40);
    // Asking instead, then lockout after three wrong.
    await hopCall('MockSession', '(ss)', [g.session, JSON.stringify({target: 'unlocked', state: 'authenticating'})]);
    await sleep(200);
    await g._askApproval();
    await waitFor('approval: waiting said', () => g.info.state === 'approval');
    check('approval: words', g._status.text === 'Waiting for someone at Living room TV to allow it…', g._status.text);
    await capture('auth-approval', g._card, 40);
    await hopCall('MockSession', '(ss)', [g.session, JSON.stringify({state: 'authenticating'})]);
    await sleep(200);
    for (const pw of ['a', 'b', 'c']) {
        g._entry.text = pw;
        // eslint-disable-next-line no-await-in-loop
        await g._submit();
        // eslint-disable-next-line no-await-in-loop
        await sleep(350);
    }
    check('lockout: said', g._status.text === 'Too many tries. Try again later.', g._status.text);
    check('lockout: session ended at luma-hop', g.session === null);
    check('lockout: field closed', g._entry.reactive === false);
    await capture('auth-lockout', g._card, 40);
    g.cancel();
    await sleep(400);
}

async function host(hop) {
    const since = Math.floor(Date.now() / 1000) - 60;
    await hopCall('MockSetHosting', '(s)', [JSON.stringify([{id: 'h1', direction: 'incoming', device: 'dell',
        name: 'Dell XPS 14', state: 'active', route: 'local', started: since * 1e6}])]);
    await waitFor('host: indicator', () => hop.hosting.length === 1);
    const lip = peekNotificationLip();
    // The notification takes the lip first; the indicator rests there after it.
    await sleep(600);
    await capture('host-banner', lip, 30);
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
    await capture('host', lip, 30);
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
    await capture('edge', picker._box ?? picker._surface, 30);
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
        await auth(hop);
        await host(hop);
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
