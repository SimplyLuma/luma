// SPDX-License-Identifier: Apache-2.0
// gnome-shell --automation-script for Nearby's Shell surfaces (run.sh), against
// mock-hand.py. Each surface of the reference (Design Center mockups/nearby/
// nearby.html ?state=qo|receive|progress) is shown in the real Shell, captured
// and measured, and each behaviour is checked against what the mock received:
// checks-<mode>-<posture>.json holds {name, ok, detail}; <surface>-<mode>-
// <posture>.png and geometry-<mode>-<posture>.json the pictures and actor trees;
// conform/<mode>[-phone]/<state>.png the bare surfaces for lumaui-conform.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {peekNotificationLip} from 'resource:///org/gnome/shell/ui/lumaNotificationBeacon.js';

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_stage_to_content');
Gio._promisify(Shell.Screenshot, 'composite_to_stream');

const out = GLib.getenv('NEARBY_OUT');
const mode = GLib.getenv('NEARBY_MODE') || 'dark';
const posture = GLib.getenv('NEARBY_POSTURE') || 'desktop';
const mockLog = GLib.getenv('NEARBY_MOCK_LOG');
const thumbs = GLib.getenv('NEARBY_THUMBS') || '';
const backdrops = GLib.getenv('NEARBY_BACKDROPS') || '';
const checks = [];
const geometry = [];
const MB = 1000 * 1000;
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

// The reference draws each surface over a picture (nearby.css .nb-scr, cover =
// 'zoom'): on the desktop the receive card, pill and banner over hop/img/
// dell-desk.jpg, everything else over the mode's wallpaper (run.sh sets that
// one first). Translucent surfaces only compare over the same backdrop.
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

// The reference's spot for a state's surface, where it differs from the Shell's
// (only for the conform crop, so the same part of the backdrop is behind it):
// Quick Options at right/bottom 16 px (nearby.css .nb-qs), the desktop card at
// top 16 px (.nb-scr > .nb-appr).
function specSpot(state, w, h) {
    const mon = Main.layoutManager.primaryMonitor;
    if (state.startsWith('qo') && posture !== 'phone')
        return [mon.width - 16 - w, mon.height - 16 - h];
    if (state.startsWith('receive') && posture !== 'phone')
        return [Math.round((mon.width - w) / 2), 16];
    return null;
}

// The phone reference draws its surfaces over the bare wallpaper (nearby.css
// .nb-scr.phone: no status bar, no home): for the conform crop only, every
// actor beside the surface's ancestors and the background goes transparent
// (opacity, so nothing is laid out again).
function wallpaperOnly(root) {
    const bg = Main.layoutManager._backgroundGroup;
    const keep = new Set();
    for (const leaf of [root, bg])
        for (let a = leaf; a; a = a.get_parent())
            keep.add(a);
    const faded = [];
    for (const a of keep) {
        if (a === root || a === bg)
            continue;
        for (const c of a.get_children()) {
            if (!keep.has(c) && c.opacity > 0) {
                faded.push([c, c.opacity]);
                c.opacity = 0;
            }
        }
    }
    return () => faded.forEach(([c, o]) => (c.opacity = o));
}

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
    const restore = posture === 'phone' ? wallpaperOnly(root) : null;
    if (restore)
        await sleep(300);
    const dir = `${out}/conform/${mode}${posture === 'phone' ? '-phone' : ''}`;
    GLib.mkdir_with_parents(dir, 0o755);
    await shot(`${dir}/${state}.png`, Math.round(px), Math.round(py), Math.round(px + pw), Math.round(py + ph));
    restore?.();
    if (spot) {
        root.translation_x = 0;
        root.translation_y = 0;
        await sleep(300);
    }
}

function calls(method) {
    try {
        const [, bytes] = GLib.file_get_contents(mockLog);
        return new TextDecoder().decode(bytes).trim().split('\n').filter(Boolean).map(l => JSON.parse(l))
            .filter(e => e.method === method);
    } catch {
        return [];
    }
}

function mock(method, sig = null, args = null) {
    return Gio.DBus.session.call('org.projectluma.Nearby1.Hand', '/org/projectluma/Nearby1',
        'org.projectluma.Nearby1.Hand', method, sig ? new GLib.Variant(sig, args) : null, null,
        Gio.DBusCallFlags.NONE, 5000, null);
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

const PRIYA = {id: 'priya', name: 'Priya Raman', kind: 'phone', trust: 'contact', verified: true, device: 'Pixel 9',
    route: 'hand'};
const ALEX = {id: 'alex', name: 'Alex’s phone', kind: 'phone', trust: 'everyone', verified: false, route: 'quickshare'};
const PHOTOS = ['life-hero-writing', 'life-sync-terrace', 'life-ari-street'].map((n, i) => ({
    name: `IMG_20${i}.jpg`, mime: 'image/jpeg', size: [4.2, 5.1, 4.7][i] * MB,
    thumbnail: thumbs ? `${thumbs}/${n}.jpg` : '',
}));
const offer = (id, peer, extra = {}) => mock('MockOffer', '(s)', [JSON.stringify({
    id, peer, items: PHOTOS, total: 14 * MB, count: 3, preview: '', ...extra})]);

async function quickOptions(nearby) {
    const qs = Main.panel.statusArea.quickSettings;
    const toggle = nearby._indicator.quickSettingsItems[0];
    check('tile: visible with the service', toggle.visible);
    check('tile: says Nearby, the reach under it', toggle.title === 'Nearby' && toggle.subtitle === 'Contacts',
        `${toggle.title} / ${toggle.subtitle}`);
    
    check('tile: lit unless Nobody', toggle.checked === true);
    qs.menu.open();
    await sleep(600);
    await capture('tile', qs.menu.box, 16);
    check('tile: a round control on the main page', toggle.has_style_class_name('lumaui-round-toggle') && toggle.mapped);
    toggle.menu.open();
    await sleep(600);
    const rows = toggle._reachItems;
    check('page: four choices', rows.length === 4, rows.map(r => r._titleLabel.text).join(' | '));
    check('page: current is Contacts', rows.filter(r => r.current).map(r => r.reach).join() === 'contacts');
    check('page: Ask before receiving on', toggle._ask.state === true && toggle._askNote.text ===
        'From contacts. Your own devices never ask, strangers always do.', toggle._askNote.text);
    check('page: names the device', toggle._heading.text === (posture === 'phone' ? 'Who can see this phone'
        : 'Who can see Dell XPS 14'), toggle._heading.text);
    check('page: only saved devices count', rows.slice(1, 3).map(r => r._stateLabel.text).join('|') ===
        'Only devices you saved as yours|Only devices you saved, yours and other people’s',
    rows.map(r => r._stateLabel.text).join('|'));
    const texts = () => measure(qs.menu.box).map(part => part.text).filter(Boolean);
    check('page: no code while none can be typed', !texts().includes('Use a code'), texts().join('|'));
    check('page: no note', !toggle._notes.visible, toggle._note.text);
    // Nothing is cut off: every line is as wide and tall as its text needs.
    const whole = (what, labels) => {
        for (const label of labels) {
            const layout = label.clutter_text.get_layout();
            check(`${what}: "${label.text}" is whole`, !layout.is_ellipsized() &&
                layout.get_pixel_size()[1] <= label.clutter_text.height + 1, `${label.width}x${label.height}`);
        }
    };
    whole('page', [...rows.map(r => r._stateLabel), toggle._askNote]);
    await capture('qo', qs.menu.box, 16, 'qo', qs.menu.box, qs.menu.actor);

    rows[3].activate(null);
    await waitFor('page: Everyone chosen', () => toggle.title === 'Nearby' && /^Everyone · 9:4\d$/.test(toggle.subtitle));
    check('page: SetReach everyone', calls('SetReach').at(-1)?.args[0] === 'everyone');
    check('page: countdown line', /^9:4\d left · then it goes back$/.test(rows[3]._stateLabel.text),
        rows[3]._stateLabel.text);
    toggle._ask.toggle();
    await new Promise(r => GLib.idle_add(GLib.PRIORITY_DEFAULT, () => r() ?? GLib.SOURCE_REMOVE));
    check('page: ask is always on for everyone', toggle._ask.state === true && calls('SetAskFirst').length === 0);
    await capture('qo-everyone', qs.menu.box, 16, 'qo-everyone', qs.menu.box, qs.menu.actor);

    rows[2].activate(null);
    await waitFor('page: back to Contacts', () => toggle.subtitle === 'Contacts');
    toggle._ask.toggle();
    await waitFor('page: SetAskFirst false', () => calls('SetAskFirst').at(-1)?.args[0] === false);
    toggle._ask.toggle();
    await waitFor('page: SetAskFirst true', () => calls('SetAskFirst').at(-1)?.args[0] === true);

    // Nobody, with Beam opened on its own page and no device saved: both are said.
    rows[0].activate(null);
    await waitFor('page: Nobody chosen', () => toggle.subtitle === 'Nobody' && !toggle.checked);
    check('page: Nobody', rows[0]._stateLabel.text === (posture === 'phone' ? 'This phone can’t be seen'
        : 'Dell XPS 14 can’t be seen'), rows[0]._stateLabel.text);
    await capture('qo-nobody', qs.menu.box, 16);
    await mock('MockSet', '(s)', ['{"BeamOpen": true, "Saved": 0}']);
    await waitFor('page: the notes', () => toggle._notes.visible);
    check('page: Beam is said', rows[0]._stateLabel.text === 'Nobody can send you anything' && toggle._note.text ===
        'It can still be found with Beam. Change that in Displays, under Beam.\n' +
        'For now, others can send you something only with Everyone', toggle._note.text);
    await sleep(300);
    whole('notes', [rows[0]._stateLabel, toggle._note]);
    await capture('qo-notes', qs.menu.box, 16);
    await mock('MockSet', '(s)', ['{"BeamOpen": false, "Saved": 2}']);
    rows[2].activate(null);
    await waitFor('page: Contacts again', () => toggle.subtitle === 'Contacts');
    qs.menu.close();
    await sleep(500);
}

function cardBox(card) {
    const [x, y] = card.actor.get_transformed_position();
    const [w, h] = card.actor.get_transformed_size();
    return {x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h)};
}

async function receive(nearby) {
    if (posture !== 'phone')
        await backdrop('dell-desk.jpg');
    await offer('o1', PRIYA);
    await waitFor('card: shows', () => nearby.card?.offer.id === 'o1');
    const card = nearby.card;
    await sleep(500);
    check('card: title', card.title === 'Priya Raman wants to send 3 photos', card.title);
    check('card: verified line', card.trust.ok && card.trust.text === 'A device you saved · Pixel 9', card.trust.text);
    check('card: Block names them', card.block.accessible_name === 'Block Priya', card.block.accessible_name);
    const [d, a] = card.buttons;
    check('card: Decline and Accept equal width', d.width === a.width && d.label === 'Decline' && a.label === 'Accept',
        `${d.width} ${a.width}`);
    const thumbsShown = card.actor.get_children()[2].get_children().length;
    check('card: preview and size', thumbsShown === (thumbs ? 4 : 1), thumbsShown);
    const b = cardBox(card);
    const mon = Main.layoutManager.primaryMonitor;
    if (posture === 'phone')
        check('card: phone bottom sheet', b.x === mon.x && b.w === mon.width && b.y + b.h === mon.y + mon.height, JSON.stringify(b));
    else
        check('card: top centre under the lip', Math.abs(b.x + b.w / 2 - mon.width / 2) <= 1 && b.y === 72 && b.w === 400,
            JSON.stringify(b));
    await capture('receive', card.actor, 30, 'receive');
    await sleep(2500);
    check('card: no on-screen timeout', nearby.card === card);
    d.emit('clicked', 1);
    await waitFor('card: Decline answers', () => calls('Answer').at(-1)?.args.join() === 'o1,decline');
    check('card: gone after Decline', !nearby.card);

    await offer('o2', ALEX);
    await waitFor('card: unverified shows', () => nearby.card?.offer.id === 'o2');
    const un = nearby.card;
    check('card: unverified title', un.title === 'Alex’s phone wants to send 3 photos', un.title);
    check('card: not verified line', !un.trust.ok && un.trust.text.startsWith('Not verified'), un.trust.text);
    check('card: Block this device', un.block.accessible_name === 'Block this device', un.block.accessible_name);
    await capture('receive-unverified', un.actor, 30, 'receive-unverified');
    un.block.emit('clicked', 1);
    await waitFor('card: Block answers', () => calls('Answer').at(-1)?.args.join() === 'o2,block');

    // Two at once: the second waits for the first.
    await offer('o3', PRIYA, {items: [{name: '', mime: 'text/plain', size: 120, kind: 'text'}], total: 120, count: 1,
        preview: 'The address is 14 Linden Street\nsecond line'});
    await offer('o4', ALEX);
    await waitFor('card: text offer', () => nearby.card?.offer.id === 'o3');
    check('card: text title', nearby.card?.title === 'Priya Raman wants to send some text', nearby.card?.title);
    await capture('receive-text', nearby.card.actor, 30);
    await mock('MockFinished', '(sss)', ['o3', 'cancelled', '{}']);
    await waitFor('card: sender gave up, next offer shows', () => nearby.card?.offer.id === 'o4');
    nearby.card.buttons[0].emit('clicked', 1);
    await sleep(300);
}

async function progress(nearby) {
    const lip = peekNotificationLip();
    await offer('o5', PRIYA);
    await waitFor('progress: card', () => nearby.card?.offer.id === 'o5');
    nearby.card.buttons[1].emit('clicked', 1);
    await waitFor('progress: Accept answers', () => calls('Answer').at(-1)?.args.join() === 'o5,accept');
    // From 33.9% to 42% in ~1 s: the pill reads "8 s" left, as the spec.
    await mock('MockProgress', '(stt)', ['o5', Math.round(0.339 * 14 * MB), 14 * MB]);
    await sleep(1000);
    await mock('MockProgress', '(stt)', ['o5', Math.round(0.42 * 14 * MB), 14 * MB]);
    await waitFor('progress: in the lip', () => lip._status && nearby._status);
    const want = posture === 'phone' ? 'luma-glide-lip-card' : 'luma-glide-lip-pill';
    check('progress: lip status', lip._status?.className === want, lip._status?.className);
    check('progress: words', nearby._status?.text?.text === 'Receiving 3 photos from Priya', nearby._status?.text?.text);
    if (posture !== 'phone')
        check('progress: time left', /^\d+ s$/.test(nearby._status.left.text), nearby._status.left.text);
    await waitFor('progress: shown in the lip', () => lip._statusShown, 15000);
    if (posture === 'phone') {
        await sleep(700);
        const [lx, ly] = lip.get_transformed_position();
        const [lw] = lip.get_transformed_size();
        check('progress: phone lip card 338 at x 31, top 0', lx === 31 && ly === 0 && lw === 338, `${lx},${ly} ${lw}`);
    }
    await capture('progress', lip, 30, 'progress', lip._statusChild ?? lip);
    if (posture === 'phone') {
        await waitFor('progress: rests as the tab', () => lip._status?.className === 'luma-glide-lip-tab', 6000);
        await capture('progress-tab', lip, 30);
    }
    let banner = null;
    nearby.connectObject('received', (_n, notification) => {
        banner = notification;
    }, nearby);
    await mock('MockFinished', '(sss)', ['o5', 'received', JSON.stringify({
        paths: ['/tmp/Received/IMG_200.jpg', '/tmp/Received/IMG_201.jpg', '/tmp/Received/IMG_202.jpg'],
        landed: 'photos'})]);
    await waitFor('done: banner', () => banner);
    check('done: status gone', !lip._statuses?.has('nearby'));
    check('done: title', banner?.title === '3 photos from Priya Raman', banner?.title);
    check('done: where it landed', banner?.body === 'Saved in Photos › Received.', banner?.body);
    check('done: Show', banner?.actions?.map(x => x.label).join() === 'Show', banner?.actions?.map(x => x.label).join());
    await capture('done', lip, 30, 'done');
    nearby.disconnectObject(nearby);
    banner?.destroy();
    await sleep(800);

    // Cancel from the lip.
    await offer('o6', PRIYA, {accepted: true});
    check('auto-accepted: no card', !nearby.card);
    await mock('MockProgress', '(stt)', ['o6', 1 * MB, 14 * MB]);
    await waitFor('cancel: in the lip', () => nearby._status);
    const button = nearby._status.actor.get_children().at(-1);
    button.emit('clicked', 1);
    await waitFor('cancel: Cancel called', () => calls('Cancel').at(-1)?.args[0] === 'o6');
    await mock('MockFinished', '(sss)', ['o6', 'cancelled', '{}']);
    await waitFor('cancel: lip clear', () => !lip._statuses?.has('nearby'));
}

async function vanish(nearby) {
    const toggle = nearby._indicator.quickSettingsItems[0];
    await offer('o7', ALEX);
    await waitFor('vanish: card up', () => nearby.card);
    await mock('MockRelease');
    await waitFor('vanish: hidden without the service', () => !nearby.available && !toggle.visible && !nearby.card);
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
        const nearby = Main.lumaNearby;
        check('nearby: started', !!nearby);
        await waitFor('nearby: service seen', () => nearby.available);
        await quickOptions(nearby);
        await receive(nearby);
        await progress(nearby);
        await vanish(nearby);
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
