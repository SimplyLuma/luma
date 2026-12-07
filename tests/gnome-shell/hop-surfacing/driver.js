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
const edgesOnly = GLib.getenv('HOP_EDGES') === '1';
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
// Quick Options at right/bottom 16 px (hop.css .hp-qs), the banner centred at
// the top (.hp-ban).
function specSpot(state, w, h) {
    const mon = Main.layoutManager.primaryMonitor;
    if (posture === 'phone')
        return null;
    if (state === 'devices')
        return [mon.width - 16 - w, mon.height - 16 - h];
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
    // The phone drawer's modal grab is on its shade (the sheet's parent), not on a menu.
    const drawer = Main.lumaHop?._indicator?.quickSettingsItems[0]?.drawer;
    const grabbed = drawer?.actor?.get_parent() ?? Main.panel.menuManager.activeMenu?.actor ?? global.stage;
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
    // A phone's list is Continue's drawer (hop.js PHONE: the Dell open, no TV); Quick Options closes.
    const phone = posture === 'phone';
    const open = () => phone ? !!toggle.drawer?.actor : qs.menu.isOpen && toggle.menu.isOpen;
    const openWhat = () => phone ? `drawer ${!!toggle.drawer} qs ${qs.menu.isOpen}` : `qs ${qs.menu.isOpen} page ${toggle.menu.isOpen}`;
    if (phone)
        check('phone: the list is the drawer', !!toggle.drawer?.actor && !qs.menu.isOpen && !toggle.menu.isOpen, openWhat());
    const items = [...toggle._items.values()];
    check('page: four devices (revoked and this one left out)', items.length === 4,
        items.map(i => i.device.name).join(', '));
    const first = toggle._items.get(phone ? 'dell' : 'surface');
    check('page: first reachable row opens', first?._open === true);
    const verbs = first?._verbs.get_children().map(b => b.accessible_name) ?? [];
    const expected = phone ? ['Hop in Dell XPS 14', 'Beam to Dell XPS 14']
        : ['Hop in Surface Pro 11', 'Glide Surface Pro 11', 'Beam to Surface Pro 11'];
    check('page: verbs in order', JSON.stringify(verbs) === JSON.stringify(expected), verbs.join(' | '));
    const fold = toggle._items.get('fold');
    check('page: remote line', fold?.device.line === 'Over the internet', fold?.device.line);
    check('page: remote cloud glyph', fold?._net.visible === true);
    const thinkpad = toggle._items.get('thinkpad');
    check('page: offline line', thinkpad?.device.line === 'Offline · seen yesterday', thinkpad?.device.line);
    check('page: offline row dimmed, not reactive', thinkpad?.opacity === 115 && !thinkpad?.reactive);
    const surfaceOf = () => phone ? toggle.drawer?.actor : qs.menu.box;
    await capture('devices', surfaceOf(), 16, P('devices'));
    toggle.openRow('fold');
    await capture('devices-fold', surfaceOf(), 16);
    check('page: one row open at a time', first?._open === false && fold?._open === true);
    toggle.openRow('surface');
    const surface = toggle._items.get('surface');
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
    check('tap: page stays open after tapping another row', open(), openWhat());
    check('tap: tapped row opens, the other closes', fold?._open === true && surface?._open === false,
        `fold ${fold?._open} surface ${surface?._open}`);
    await tap(fold);
    check('tap: page stays open after closing the row', open(), openWhat());
    check('tap: open row closes again', fold?._open === false, `fold ${fold?._open}`);
    await tap(surface);
    check('tap: page stays open after tapping a third time', open() && surface?._open === true,
        `${openWhat()} surface ${surface?._open}`);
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
        check('tap: verb button present', phone, 'no Glide verb');
        // A phone's verb (Beam to here) closes the drawer.
        const beamButton = surface?._verbs.get_children().find(b => b.accessible_name.startsWith('Beam to'));
        const beamTo = toggle._hop.beamTo;
        toggle._hop.beamTo = () => {};
        await tap(beamButton);
        toggle._hop.beamTo = beamTo;
        check('tap: verb runs (Beam to the open device)', JSON.stringify(acted) === '["beam:surface"]', JSON.stringify(acted));
        check('tap: verb closes the drawer', !toggle.drawer, openWhat());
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

// Hop in starts the viewer (run.sh's stand-in logs it as 'spawn'); the viewer
// connects and asks for the password itself, the Shell draws no box.
const spawns = () => mockCalls('spawn');
async function hopIn(hop) {
    hop.act('hop', 'surface');
    await waitFor('hop in: viewer started', () => spawns().length === 1);
    check('hop in: luma-hop-viewer --device surface', JSON.stringify(spawns()[0]?.args) === '["--device","surface"]',
        JSON.stringify(spawns()[0]?.args));
    check('hop in: the Shell does not connect', mockCalls('Connect').length === 0, mockCalls('Connect').length);
    check('hop in: no box in the Shell', !('_dialog' in hop) && !Main.modalCount, Main.modalCount);
}

// The phone card's pixel pass: only the card and the background show (no home
// widgets, no status bar), as the spec's bare phone screen (continue-banner's isolate). Returns undo.
function isolate(card) {
    const keep = new Set();
    for (const end of [card, Main.layoutManager._backgroundGroup]) {
        for (let a = end; a; a = a.get_parent())
            keep.add(a);
    }
    const hidden = [];
    const walk = actor => {
        for (const child of actor.get_children()) {
            if (child === card || child === Main.layoutManager._backgroundGroup)
                continue;
            if (keep.has(child)) {
                walk(child);
            } else if (child.visible) {
                child.hide();
                hidden.push(child);
            }
        }
    };
    walk(global.stage);
    return () => hidden.forEach(actor => actor.show());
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
    if (tab) {
        // A tap on the tab brings the card back (the phone's reference state).
        status.emit('clicked', 1);
        await waitFor('host: a tap on the tab shows the card', () => lip._status?.className === 'luma-glide-lip-card');
        await sleep(300);
    }
    const undo = posture === 'phone' ? isolate(lip) : null;
    await capture('host', lip, 30, P('host'), lip._statusChild ?? lip);
    undo?.();
    check('host: Stop in the indicator', !!measure(lip._statusChild).find(p => p.text === 'Stop'));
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
    await waitFor('search: Enter starts the viewer', () => spawns().length === 2);
    check('search: viewer for the Surface', JSON.stringify(spawns()[1]?.args) === '["--device","surface"]',
        JSON.stringify(spawns()[1]?.args));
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
    // The conform crop is the card itself (gl.css .gl-card); its fillets sit outside it, as the reference's.
    await capture('edge', picker._box ?? picker._surface, 30, P('edge'), picker._surface);
    picker._onKey(key(Clutter.KEY_Right));
    check('glide card: → reaches Hop in', picker._hopFocus === true);
    await capture('edge-hop', picker._box ?? picker._surface, 30);
    picker._onKey(key(Clutter.KEY_Left));
    check('glide card: ← back to Glide', picker._hopFocus === false);
    picker._onKey(key(Clutter.KEY_Right));
    picker._onKey(key(Clutter.KEY_Return));
    await waitFor('glide card: Enter on Hop in starts the viewer', () => spawns().length === 3);
    check('glide card: viewer for the row\'s device',
        JSON.stringify(spawns()[2]?.args) === JSON.stringify(['--device', picker._rows[0].peer.device]),
        JSON.stringify(spawns()[2]?.args));
    check('glide card: no Glide started by Hop in', mockCalls('Start').length === 0);
    // Glide from Devices: the right edge, crossing as a pick would.
    hop.act('glide', 'surface');
    await waitFor('devices: Glide starts', () => mockCalls('Start').length === 1);
    check('devices: Glide to the right edge', JSON.stringify(mockCalls('Start')[0]?.args) === '["surface","right"]',
        JSON.stringify(mockCalls('Start')[0]?.args));
    await Gio.DBus.session.call('org.projectluma.Glide1', '/org/projectluma/Glide1', 'org.projectluma.Glide1',
        'Stop', null, null, Gio.DBusCallFlags.NONE, 5000, null);
    await waitFor('glide: idle again', () => g._session.state === 'idle' && g._barriers.length > 0);
    await glideWhileHosting(hop, g);
}

// One of the Glide peers has Hopped into this device (patch 0424): its pointer
// at an edge here must not pop Glide's picker, nor be offered back to it.
async function glideWhileHosting(hop, g) {
    const right = g._barriers.find(b => b.edge.side === 'right')?.edge;
    g._pop(right, right.from + (right.to - right.from) / 2);
    await sleep(300);
    check('hosting: a picker is open before the session', !!g._picker);
    const starts = mockCalls('Start').length;
    await hopCall('MockSetHosting', '(s)', [JSON.stringify([{id: 'h2', direction: 'incoming', device: 'surface',
        name: 'Surface Pro 11', state: 'active', route: 'local', started: Date.now() * 1000}])]);
    await waitFor('hosting: Hop reports the viewer', () => hop.hosting.length === 1);
    await sleep(300);
    check('hosting: the open picker closes', !g._picker);
    check('hosting: no edge barriers', g._barriers.length === 0, g._barriers.length);
    check('hosting: Glide offers no device', g.peers.length === 0, JSON.stringify(g.peers.map(p => p.device)));
    g._pop(right, right.from + (right.to - right.from) / 2);
    await sleep(300);
    check('hosting: the edge push pops nothing', !g._picker);
    check('hosting: no Glide verb for the viewer', hop.find('surface')?.canGlide === false,
        String(hop.find('surface')?.canGlide));
    await g.glideTo('surface');
    await sleep(300);
    check('hosting: Glide to the viewer does not start', mockCalls('Start').length === starts,
        mockCalls('Start').length);
    await hopCall('MockSetHosting', '(s)', ['[]']);
    await waitFor('hosting: ended', () => hop.hosting.length === 0);
    await sleep(300);
    check('hosting over: barriers back', g._barriers.length > 0, g._barriers.length);
    check('hosting over: peers back', g.peers.length === 2, g.peers.length);
    check('hosting over: Glide verb back', hop.find('surface')?.canGlide === true);
}

// Glide's edges on three monitors (run.sh EDGES=1: virtual monitors 1920x1200,
// 2560x1440 and 2880x1800): left external, middle external (primary), right
// the laptop panel, at mixed scales, offset so no two tops or bottoms line
// up. Every monitor's top and bottom, the left one's left and the right one's
// right are edges, and the shared sides are not. Before 0427 only edges on
// the layout's bounding box were (the A16: the left monitor's top, left and
// bottom, the panel's right, nothing on the middle one).
const EDGE_LAYOUTS = [
    {scales: '1.0 / 1.0 / 2.0', monitors: [
        {mode: '1920x1200', x: 0, y: 120, scale: 1},
        {mode: '2560x1440', x: 1920, y: 0, scale: 1, primary: true},
        {mode: '2880x1800', x: 4480, y: 270, scale: 2},
    ]},
    {scales: '1.0 / 1.25 / 1.5', monitors: [
        {mode: '1920x1200', x: 0, y: 0, scale: 1},
        {mode: '2560x1440', x: 1920, y: 24, scale: 1.25, primary: true},
        {mode: '2880x1800', x: 3968, y: 60, scale: 1.5},
    ]},
];

function displayCall(method, args, sig) {
    return new Promise((resolve, reject) => Gio.DBus.session.call('org.gnome.Mutter.DisplayConfig',
        '/org/gnome/Mutter/DisplayConfig', 'org.gnome.Mutter.DisplayConfig', method,
        args ? new GLib.Variant(sig, args) : null, null, Gio.DBusCallFlags.NONE, 10000, null,
        (conn, res) => {
            try {
                resolve(conn.call_finish(res).deepUnpack());
            } catch (e) {
                reject(e);
            }
        }));
}

async function applyLayout(layout) {
    const [serial, monitors] = await displayCall('GetCurrentState');
    const logical = [];
    for (const want of layout.monitors) {
        const [[connector], modes] = monitors.find(([, ms]) => ms.some(m => m[0].startsWith(`${want.mode}@`)));
        const mode = modes.find(m => m[0].startsWith(`${want.mode}@`));
        const scale = mode[5].find(s => Math.abs(s - want.scale) < 0.01);
        if (scale === undefined) {
            check(`edges ${layout.scales}: ${want.mode} offers scale ${want.scale}`, false, JSON.stringify(mode[5]));
            return false;
        }
        logical.push([want.x, want.y, scale, 0, !!want.primary, [[connector, mode[0], {}]]]);
    }
    const changed = new Promise(resolve => {
        const id = Main.layoutManager.connect('monitors-changed', () => {
            Main.layoutManager.disconnect(id);
            resolve();
        });
    });
    await displayCall('ApplyMonitorsConfig', [serial, 1, logical, {}], '(uua(iiduba(ssa{sv}))a{sv})');
    await changed;
    await sleep(500);
    return true;
}

async function edges() {
    const g = Main.lumaGlide;
    await waitFor('edges: peers', () => g.peers.length === 2);
    for (const layout of EDGE_LAYOUTS) {
        // eslint-disable-next-line no-await-in-loop
        if (!await applyLayout(layout))
            continue;
        const ms = Main.layoutManager.monitors;
        const sizes = layout.monitors.map(want => {
            const [w, h] = want.mode.split('x').map(Number);
            return [want.x, want.y, Math.round(w / want.scale), Math.round(h / want.scale)];
        });
        const index = m => sizes.findIndex(([x, y, w, h]) => m.x === x && m.y === y && m.width === w && m.height === h);
        check(`edges ${layout.scales}: the layout applied`, ms.length === 3 && ms.every(m => index(m) >= 0),
            JSON.stringify(ms.map(m => [m.x, m.y, m.width, m.height])));
        const got = g._barriers.map(({barrier, edge}) => ({name: `${index(edge.monitor)}:${edge.side}`, barrier, edge}));
        const names = got.map(b => b.name).sort().join(' ');
        check(`edges ${layout.scales}: every outer edge has a barrier, no shared one does`,
            names === '0:bottom 0:left 0:top 1:bottom 1:top 2:bottom 2:right 2:top', names);
        for (const {name, barrier, edge} of got) {
            const m = edge.monitor;
            const vertical = edge.side === 'left' || edge.side === 'right';
            const line = {left: m.x, right: m.x + m.width, top: m.y, bottom: m.y + m.height}[edge.side];
            const [from, last] = vertical ? [m.y, m.y + m.height - 1] : [m.x, m.x + m.width - 1];
            const ok = vertical
                ? barrier.x1 === line && barrier.x2 === line && barrier.y1 === from && barrier.y2 === last
                : barrier.y1 === line && barrier.y2 === line && barrier.x1 === from && barrier.x2 === last;
            check(`edges ${layout.scales}: ${name} lies on its own monitor`, ok,
                JSON.stringify([barrier.x1, barrier.y1, barrier.x2, barrier.y2]));
        }
    }
}

function syncCall(method, sig, args) {
    return Gio.DBus.session.call('org.projectluma.ConnectSync1', '/org/projectluma/ConnectSync1',
        'org.projectluma.ConnectSync1', method, new GLib.Variant(sig, args), null, Gio.DBusCallFlags.NONE, 5000, null);
}

// The Hub paused this device (the Dell, 4 Dec): ListDevices and GlidePeers
// fail with RateLimited. Devices keeps its list and says why Sync waits.
async function paused(hop) {
    const toggle = hop._indicator.quickSettingsItems[0];
    await syncCall('MockSyncPaused', '(b)', [true]);
    await waitFor('paused: Devices says Sync waits', () => toggle.subtitle === 'Sync paused until 14:29');
    check('paused: Devices keeps its list', toggle.visible && hop.devices.length === 4,
        `visible ${toggle.visible}, ${hop.devices.length} devices`);
    await syncCall('MockSyncPaused', '(b)', [false]);
    await waitFor('paused: back to the usual line', () => toggle.subtitle === '2 nearby');
}

async function surfaces() {
    if (posture === 'phone') {
        // The phone posture holds for the whole run: a later snapshot from the
        // rig's presentation service (no real device behind it) says desktop.
        const p = Main.presentation;
        const snapshot = p._snapshot.bind(p);
        p._snapshot = state => snapshot({...(state ?? {}), presentation: {...(state?.presentation ?? {}),
            effective: 'mobile', selected: 'mobile'}});
        p._snapshot(p._state);
        await sleep(1500);
        check('phone: presentation', p.mode === 'mobile', p.mode);
    }
    const hop = Main.lumaHop;
    check('hop: started', !!hop);
    await waitFor('hop: devices merged', () => hop.devices.length === 4 && hop.devices.some(d => d.canHop));
    await devices(hop);
    await paused(hop);
    hop.beamTo(hop.devices.find(d => d.device === 'surface'));
    await waitFor('beam: Cast to the Surface\'s screen', () => mockCalls('Cast').length === 1);
    check('beam: Cast(screen, mirror)', JSON.stringify(mockCalls('Cast')[0]?.args.slice(0, 2)) ===
        '["scr-0000000000000001","mirror"]', JSON.stringify(mockCalls('Cast')[0]?.args));
    await hopIn(hop);
    if (posture === 'desktop')
        await backdrop('surface-desk.jpg');
    await host(hop);
    await backdrop(mode === 'dark' ? 'prism.png' : 'meadow.png');
    if (posture === 'desktop') {
        await search(hop);
        await glide(hop);
    }
}

async function main() {
    try {
        if (edgesOnly)
            await edges();
        else
            await surfaces();
    } catch (e) {
        check('driver: no exception', false, `${e.message}\n${e.stack}`);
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
