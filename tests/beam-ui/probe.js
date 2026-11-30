// Beam UI rig: drives the real Luma Shell (gnome-shell --headless, Beam overlay) through
// every Beam scene against mock_beam1.py, asserts actors and the D-Bus calls the Shell
// made, and saves the stage as $OUT/$TAG-<scene>.png. Results: $OUT/$TAG.txt (PASS/FAIL lines).
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const OUT = GLib.getenv('OUT') ?? '/out';
const TAG = GLib.getenv('TAG') ?? 'run';
const MODE = GLib.getenv('MODE') ?? 'dark';
const POSTURE = GLib.getenv('POSTURE') ?? 'desktop';
const wait = ms => new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => { r(); return GLib.SOURCE_REMOVE; }));
const lines = [];
let failed = 0;
const log = s => { lines.push(s); console.log(`BEAMPROBE ${s}`); };
const check = (name, ok, detail = '') => { if (!ok) failed++; log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` (${detail})` : ''}`); };
async function until(pred, ms = 8000, step = 50) {
    const end = Date.now() + ms;
    while (Date.now() < end) { try { if (pred()) return true; } catch (_e) {} await wait(step); }
    return false;
}
function call(path, iface, method, args = null, sig = null) {
    return new Promise((resolve, reject) => Gio.DBus.session.call('org.projectluma.Beam1', path, iface, method, args,
        sig ? new GLib.VariantType(sig) : null, Gio.DBusCallFlags.NONE, 5000, null, (c, r) => {
            try { resolve(c.call_finish(r)); } catch (e) { reject(e); }
        }));
}
const T = '/org/projectluma/Beam1/Test';
const scene = name => call(T, 'org.projectluma.Beam1.Test', 'Scene', new GLib.Variant('(s)', [name]));
const calls = async () => JSON.parse((await call(T, 'org.projectluma.Beam1.Test', 'Calls', null, '(s)')).deepUnpack()[0]);
const reset = () => call(T, 'org.projectluma.Beam1.Test', 'Reset');
const named = (list, method) => list.filter(c => c[1] === method);

// The reference's spot for a desktop part (mockups/beam/beam.html at 1280x800). Its shelf holds
// fewer apps than the Shell's, so its parts sit further left: Quick Options end at x 900 (right
// edge on the status island), the Beam panel starts at x 547, the island at x 647. A part is moved
// there for its shot only, so the same part of the wallpaper is behind its translucent material.
const SPEC_SPOT = {pop: w => 900 - w, panel: () => 547, island: () => 647};

// shot(name, actor, spot): the whole stage, and the actor's box for the conform crop
// (out/TAG.txt "box NAME x y w h"). spot = [SPEC_SPOT key, actor to move] on the desktop.
async function shot(name, actor = null, spot = null) {
    const root = POSTURE === 'desktop' && spot && actor?.mapped ? spot[1] : null;
    if (root) {
        const [ax] = actor.get_transformed_position();
        root.translation_x = SPEC_SPOT[spot[0]](Math.round(actor.get_transformed_size()[0])) - Math.round(ax);
        await wait(500);
    }
    if (actor?.mapped) {
        const [x, y] = actor.get_transformed_position();
        const [w, h] = actor.get_transformed_size();
        log(`box ${name} ${Math.round(x)} ${Math.round(y)} ${Math.round(w)} ${Math.round(h)}`);
    }
    try {
        const file = Gio.File.new_for_path(`${OUT}/${TAG}-${name}.png`);
        const stream = file.replace(null, false, Gio.FileCreateFlags.NONE, null);
        const shooter = new Shell.Screenshot();
        await new Promise((res, rej) => shooter.screenshot(false, stream, (o, r) => { try { o.screenshot_finish(r); res(); } catch (e) { rej(e); } }));
        stream.close(null);
        log(`shot ${name}`);
    } catch (e) { log(`shot ${name} failed: ${e}`); }
    if (root) {
        root.translation_x = 0;
        await wait(300);
    }
}
function setAppearance() {
    const iface = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
    const shell = new Gio.Settings({schema_id: 'org.project_luma.shell-state'});
    iface.set_string('color-scheme', MODE === 'light' ? 'default' : 'prefer-dark');
    if (shell.settings_schema.has_key('surface-treatment'))
        shell.set_string('surface-treatment', MODE === 'light' ? 'light' : 'dark');
    const bg = new Gio.Settings({schema_id: 'org.gnome.desktop.background'});
    const uri = `file:///usr/share/backgrounds/luma/${MODE === 'light' ? 'meadow' : 'prism'}.png`;
    bg.set_string('picture-uri', uri);
    bg.set_string('picture-uri-dark', uri);
}
async function setPosture() {
    if (POSTURE === 'desktop')
        return;
    const p = Main.presentation;
    if (!p) { log('no presentation'); return; }
    await until(() => p._proxy?.g_name_owner, 15000, 100);
    if (p._proxy?.g_name_owner) {
        if (POSTURE === 'tv') p._call('SetPosture', new GLib.Variant('(s)', ['tv']), () => p._refresh(), e => log(`SetPosture: ${e}`));
        else p._call('SetPresentation', new GLib.Variant('(s)', [POSTURE === 'phone' ? 'mobile' : 'tablet']), () => p._refresh(), e => log(`SetPresentation: ${e}`));
        await until(() => POSTURE === 'tv' ? p._tv?.active : p.mode !== 'desktop', 8000, 100);
    } else {
        const snap = JSON.parse(JSON.stringify(p._state ?? {}));
        if (POSTURE === 'tv') snap.posture = {effective: 'tv', selected: 'tv'};
        else { snap.presentation = {effective: POSTURE === 'phone' ? 'mobile' : 'tablet', selected: POSTURE === 'phone' ? 'mobile' : 'tablet'}; snap.posture = {effective: 'handheld', selected: 'automatic'}; }
        snap.favorites ??= []; snap.home_layouts ??= {};
        p._snapshot(snap);
    }
    log(`posture ${POSTURE}: mode=${p.mode} tv=${p._tv?.active}`);
}

const B = () => Main.lumaBeam?._beam;
const qs = () => Main.panel.statusArea.quickSettings;
const toggle = () => qs()?._cast?.quickSettingsItems?.find(i => i.constructor.name.includes('BeamToggle')) ??
    [...(qs()?.menu?._grid?.get_children() ?? [])].find(i => i.constructor.name.includes('BeamToggle'));
const island = () => Main.shelf?._beam;
const rows = page => [...page._rows.values()];
const rowOf = (page, name) => rows(page).find(r => r._titleLabel.text === name);
// The whole Quick Options popup (the mockup's #pop) and the island's material.
const qsBox = () => qs().menu.box;
const islandBox = () => {
    for (let a = island(); a; a = a.get_parent()) {
        if ((a.style_class ?? '').includes('luma-shelf-material'))
            return a;
    }
    return island();
};
const pickOf = page => page.pickItems.find(p => p.visible);

// DUMP=1: the chain from an actor up to the stage, with boxes and classes.
function dumpUp(actor) {
    for (let a = actor; a; a = a.get_parent()) {
        const [x, y] = a.get_transformed_position();
        const n = a.get_theme_node?.();
        const pad = n ? ['top', 'right', 'bottom', 'left'].map(s => n.get_padding(St.Side[s.toUpperCase()])).join(',') : '';
        log(`DUMP ${a.constructor.name} ${a.style_class ?? ''} #${a.name ?? ''} at ${Math.round(x)},${Math.round(y)} ${a.width}x${a.height} pad ${pad} spacing ${a.layout_manager?.spacing ?? ''}`);
        if (GLib.getenv('DUMP') === '2')
            for (const c of a.get_children()) log(`DUMP   - ${c.style_class ?? c.constructor.name} y=${Math.round(c.get_transformed_position()[1])} h=${c.height} vis=${c.visible}`);
    }
}

// DUMP=down: the visible tree under an actor (6 levels), boxes relative to it.
function dumpDown(actor, d, origin = actor.get_transformed_position()) {
    if (!actor.visible || d > 6)
        return;
    const [x, y] = actor.get_transformed_position();
    const n = actor.get_theme_node?.();
    const pad = n ? ['top', 'right', 'bottom', 'left'].map(s => n.get_padding(St.Side[s.toUpperCase()])).join(',') : '';
    log(`DOWN ${' '.repeat(d)}${actor.constructor.name} ${actor.style_class ?? ''} ${Math.round(x - origin[0])},${Math.round(y - origin[1])} ${Math.round(actor.width)}x${Math.round(actor.height)} pad ${pad}${actor.text !== undefined ? ` "${actor.text}"` : ''}`);
    for (const c of actor.get_children())
        dumpDown(c, d + 1, origin);
}

async function openPage() {
    qs().menu.open();
    await wait(400);
    const t = toggle();
    t.menu.open();
    await wait(600);
    return t.page;
}
async function closeAll() {
    toggle()?.menu.close();
    qs()?.menu.close();
    island()?._menu?.close();
    await wait(400);
}

async function sender() {
    const page0 = toggle()?.page;
    check('Beam tile shown, Cast tile hidden', !!toggle()?.visible &&
        !(qs()?._cast?.quickSettingsItems ?? []).some(i => i.constructor.name === 'CastToggle' && i.visible));
    let page = await openPage();
    check('page open holds discovery', B().discovering === true);
    await until(() => rows(page).length >= 5, 4000);
    const names = rows(page).map(r => r._titleLabel.text);
    check('rows: yours first, then Nearby', JSON.stringify(names) ===
        JSON.stringify(['Living room TV', 'Surface Pro 11', 'Bedroom TV', 'Office projector', 'Den TV']), names.join('|'));
    check('modes line', rowOf(page, 'Living room TV')._stateLabel.text === 'Mirror · Extend · One app');
    check('media only line', rowOf(page, 'Den TV')._stateLabel.text === 'Media only');
    check('cloud only on the one over the internet', rowOf(page, 'Surface Pro 11')._net.visible && !rowOf(page, 'Living room TV')._net.visible);
    if (GLib.getenv('DUMP'))
        dumpUp(rowOf(page, 'Living room TV'));
    if (GLib.getenv('DUMP') === 'down')
        dumpDown(qsBox(), 0);
    await shot('qo', qsBox(), ['pop', qs().menu.actor]);
    // pick: modes in place
    rowOf(page, 'Living room TV').activate(null);
    await wait(300);
    const pick = pickOf(page);
    check('pick shows three modes', pick?._box.get_first_child()?.get_n_children() === 3);
    await shot('pick', qsBox(), ['pop', qs().menu.actor]);
    rowOf(page, 'Den TV').activate(null);
    await wait(300);
    check('media only hint', pickOf(page)?._box.get_first_child()?.text?.startsWith('Start it from'));
    if (GLib.getenv('DUMP'))
        dumpUp(pickOf(page));
    await shot('pick-media', qsBox(), ['pop', qs().menu.actor]);
    // code: Bedroom TV asks for its code
    rowOf(page, 'Bedroom TV').activate(null);
    await wait(300);
    pickOf(page)._box.get_first_child().get_child_at_index(0).emit('clicked', 0);   // Mirror
    await until(() => B().sender?.state === 'needs-code', 3000);
    await wait(300);
    check('needs-code shows the wells', !!pickOf(page)?._box.get_first_child()?.get_child_at_index(1));
    page.typeDigit('4'); page.typeDigit('8');
    await wait(200);
    if (GLib.getenv('DUMP'))
        dumpUp(pickOf(page));
    await shot('pick-code', qsBox(), ['pop', qs().menu.actor]);
    page.typeDigit('1'); page.typeDigit('7');
    await until(() => B().sender?.state === 'active', 3000);
    let c = await calls();
    check('Cast(Bedroom TV, mirror)', named(c, 'Cast').some(x => x[2][0] === 'scr-0000000000000003' && x[2][1] === 'mirror'));
    check('SubmitCode(4817)', named(c, 'SubmitCode').some(x => x[2][0] === '4817'));
    B().sender.stop();
    await until(() => !B().sender, 3000);
    await closeAll();
    // connecting: held in connecting, the row shows the spinner and Connecting… after 150 ms
    await scene('hold');
    page = await openPage();
    // (the spec's: Living room TV, Mirror chosen)
    rowOf(page, 'Living room TV').activate(null);
    await wait(300);
    pickOf(page)._box.get_first_child().get_child_at_index(0).emit('clicked', 0);   // Mirror
    await wait(80);
    check('no Connecting… before 150 ms', rowOf(page, 'Living room TV')._stateLabel.text !== 'Connecting…');
    await wait(300);
    check('Connecting… after 150 ms', rowOf(page, 'Living room TV')._stateLabel.text === 'Connecting…');
    await shot('connecting', qsBox(), ['pop', qs().menu.actor]);
    await scene('release');
    await until(() => B().sender?.state === 'active', 3000);
    B().sender.stop();
    await until(() => !B().sender, 3000);
    await closeAll();
    await scene('idle');
    // beaming to the Living room TV: island, Now well, mode switch, sound, pause, stop
    page = await openPage();
    rowOf(page, 'Living room TV').activate(null);
    await wait(200);
    pickOf(page)._box.get_first_child().get_child_at_index(0).emit('clicked', 0);
    await until(() => B().sender?.state === 'active', 3000);
    await closeAll();
    await wait(600);
    if (POSTURE === 'desktop') {
        check('island shown while beaming', !!island()?.visible && island()._name.text === 'Living room TV' &&
            island()._line.text === 'Mirroring', `${island()?._name.text}/${island()?._line.text}`);
        await shot('island', islandBox(), ['island', Main.shelf]);
        island().toggleMenu();
        await wait(600);
        const ipage = island().page;
        check('panel above the island has the Now well', ipage._now.actor.visible && !rows(ipage).some(r => r._titleLabel.text === 'Living room TV'));
        await shot('panel', island()._menu.box, ['panel', island()._menu.actor]);
        const modes = ipage._nowControls._box.get_first_child();
        modes.get_child_at_index(1).emit('clicked', 0);   // Extend
        await until(() => B().sender?.mode === 'extend', 2000);
        const seg = ipage._nowControls._box.get_child_at_index(1).get_child_at_index(1);
        seg.get_child_at_index(1).emit('clicked', 0);   // Here
        await wait(300);
        island()._menu.close();
        await wait(300);
        island()._pause.emit('clicked', 0);
        await until(() => B().sender?.state === 'paused', 2000);
        await wait(300);
        check('paused line', island()._line.text === 'Paused');
        await shot('paused', islandBox(), ['island', Main.shelf]);
        island()._pause.emit('clicked', 0);
        await until(() => B().sender?.state === 'active', 2000);
    } else if (POSTURE === 'phone') {
        const lip = (await import('resource:///org/gnome/shell/ui/lumaNotificationBeacon.js')).peekNotificationLip();
        check('lip card while beaming', lip?._statusClass === 'luma-glide-lip-card', lip?._statusClass);
        await shot('island', lip);
        await wait(4300);
        check('resting tab after 4 s', lip?._statusClass === 'luma-glide-lip-tab', lip?._statusClass);
        await shot('island-rest', lip);
        page = await openPage();
        await shot('panel', qsBox());
        await closeAll();
    }
    // the receiver ends it: island folds, Quick Options says it once
    await scene('peer-stop');
    await until(() => !B().sender, 3000);
    await wait(400);
    check('island folds', !island()?.visible);
    page = await openPage();
    check('ended line once', page._ended.visible && page._endedLabel.text === 'Living room TV ended Beam', page._endedLabel.text);
    await shot('ended', qsBox(), ['pop', qs().menu.actor]);
    await closeAll();
    page = await openPage();
    check('ended line not said twice', !page._ended.visible);
    await closeAll();
    c = await calls();
    const starts = named(c, 'StartDiscovery').length, stops = named(c, 'StopDiscovery').length;
    check('Start/StopDiscovery balanced', starts > 0 && starts === stops, `${starts}/${stops}`);
    check('Update mode=extend', named(c, 'Update').some(x => x[2][0]?.mode === 'extend') || POSTURE !== 'desktop');
    check('Update audio=false', named(c, 'Update').some(x => x[2][0]?.audio === false) || POSTURE !== 'desktop');
    check('Pause and Resume', (named(c, 'Pause').length > 0 && named(c, 'Resume').length > 0) || POSTURE !== 'desktop');
    check('Stop', named(c, 'Stop').length >= 2);
    void page0;
}

// TV receiving, staged as the mockup's state: what is beamed here fills the screen under the bar
// (.tvbeamed: the picture contained on black, the bar's shade over its top 22%) and Stop has focus.
function beamedStandIn(pill) {
    if (!pill)
        return null;
    const stop = pill.get_children().find(c => c instanceof St.Button);
    stop?.grab_key_focus();
    const file = '/h/beamed.jpg';
    if (!GLib.file_test(file, GLib.FileTest.EXISTS)) {
        log('no beamed stand-in');
        return null;
    }
    const [sw, sh] = [global.stage.width, global.stage.height];
    const full = a => a && a.width >= sw && a.height >= sh;
    let under = pill;
    while (under.get_parent() && !full(under.get_parent()))
        under = under.get_parent();
    const standIn = new St.Widget({x: 0, y: 0, width: sw, height: sh,
        style: `background-color: #000; background-image: url("file://${file}"); background-size: contain;
            background-position: center; background-repeat: no-repeat;`});
    standIn.add_child(new St.Widget({x: 0, y: 0, width: sw, height: Math.round(sh * 0.22),
        style: 'background-gradient-direction: vertical; background-gradient-start: rgba(0,0,0,0.5); background-gradient-end: rgba(0,0,0,0);'}));
    under.get_parent()?.insert_child_below(standIn, under);
    return standIn;
}

async function receiver() {
    for (const [sceneName, verified] of [['approve', true], ['approve-unverified', false]]) {
        await scene(sceneName);
        await until(() => Main.lumaBeam.card, 3000);
        await wait(500);
        const card = Main.lumaBeam.card;
        check(`card shown (${sceneName})`, !!card && card._title.text === 'Beam from Priya’s Pixel?');
        await shot(sceneName, card?.actor);
        card.buttons[verified ? 1 : 0].emit('clicked', 0);
        await wait(500);
        check(`card gone after answer (${sceneName})`, !Main.lumaBeam.card);
    }
    await until(() => B().incoming?.state === 'active', 3000);
    await wait(500);
    check('receiving pill', POSTURE === 'tv' ? !!Main.lumaBeam.tvPill : !!Main.lumaBeam._pillKey);
    const beamed = POSTURE === 'tv' ? beamedStandIn(Main.lumaBeam.tvPill) : null;
    await shot('receiving', POSTURE === 'tv' ? Main.lumaBeam.tvPill : null);
    beamed?.destroy();
    B().incoming?.stop();
    await until(() => !B().incoming, 3000);
    const c = await calls();
    check('Respond allow then deny', named(c, 'Respond').map(x => x[2][1]).join() === 'allow,deny');
    if (POSTURE === 'tv') {
        await scene('room');
        await until(() => Main.lumaBeam.roomSheet, 3000);
        await wait(500);
        check('room code sheet', Main.lumaBeam.roomSheet?.code === '4817');
        await shot('room', Main.lumaBeam.roomSheet?.actor);
        await scene('receiver-off');
        await wait(300);
        check('room sheet leaves', !Main.lumaBeam.roomSheet);
    }
}

async function work() {
    setAppearance();
    await setPosture();
    setAppearance();
    await wait(1500);
    log(`stage ${global.stage.width}x${global.stage.height} posture=${POSTURE} mode=${MODE}`);
    const up = await until(() => B()?.available && B().screens.size >= 5, 20000, 200);
    check('Beam1 on the bus', up);
    if (!up)
        return;
    await reset();
    if (POSTURE !== 'tv')
        await sender();
    await receiver();
    log(failed ? `RESULT FAIL ${failed}` : 'RESULT PASS');
}
let started = false;
export function init() {
    GLib.mkdir_with_parents(OUT, 0o755);
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, Number(GLib.getenv('SETTLE') ?? 10000), () => {
        if (!started) {
            started = true;
            work().catch(e => log(`ERROR ${e}\n${e.stack}`)).finally(() => {
                GLib.file_set_contents(`${OUT}/${TAG}.txt`, lines.join('\n') + '\n');
                global.context.terminate();
            });
        }
        return GLib.SOURCE_REMOVE;
    });
}
export async function run() { await new Promise(() => {}); }
