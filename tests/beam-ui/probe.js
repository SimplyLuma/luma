// Beam UI rig: drives the real Luma Shell (gnome-shell --headless, Beam overlay) through
// every Beam scene against mock_beam1.py, asserts actors and the D-Bus calls the Shell
// made, and saves the stage as $OUT/$TAG-<scene>.png. Results: $OUT/$TAG.txt (PASS/FAIL lines).
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {AppMenu} from 'resource:///org/gnome/shell/ui/appMenu.js';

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

// The phone reference draws a lip-borne part on the bare wallpaper (beam.html: the screen holds the
// part only), so for its shot everything else on the stage is hidden: the same wallpaper is behind
// its translucent material, as SPEC_SPOT does on the desktop. Returns the undo.
function onWallpaper(actor) {
    const bg = Main.layoutManager._backgroundGroup;
    const chain = a => { const s = []; for (let p = a?.get_parent(); p; p = p.get_parent()) s.push(p); return s; };
    const keep = new Set([actor, bg, ...chain(actor), ...chain(bg)]);
    const hidden = [];
    for (const a of [...chain(actor), ...chain(bg)])
        for (const c of a.get_children())
            if (!keep.has(c) && c.visible) { c.visible = false; hidden.push(c); }
    return () => hidden.forEach(c => (c.visible = true));
}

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
    const uri = POSTURE === 'tv' && GLib.file_test(TV_HOME, GLib.FileTest.EXISTS) ? `file://${TV_HOME}`
        : `file:///usr/share/backgrounds/luma/${MODE === 'light' ? 'meadow' : 'prism'}.png`;
    bg.set_string('picture-uri', uri);
    bg.set_string('picture-uri-dark', uri);
}
// TV: the reference's home backdrop as the wallpaper (beam.html .tvbg + .tvshade, rendered by Chromium at
// 1920x1080: the rig's tvhome.mjs), with the home's own blur and shade off, so the parts sit on the
// reference's pixels rather than a second rendering of the same recipe.
const TV_HOME = '/h/tv-home.png';
function tvHomeAsReference() {
    const tv = Main.presentation?._tv;
    if (POSTURE !== 'tv' || !tv?._wallpaperBlur || !GLib.file_test(TV_HOME, GLib.FileTest.EXISTS)) {
        if (POSTURE === 'tv') log('no TV home reference backdrop');
        return;
    }
    tv._wallpaperBlur.enabled = false;
    tv._shadeTop?.hide();
    tv._shadeBottom?.hide();
    // The clock reads 6:23 PM, as the scenario's frozen Date draws it, so the bar's cluster (and the
    // pill left of it) has the reference's width whenever the rig runs.
    tv._clock = {clock: '6:23 PM'};
    tv._tick();
    tv._layout?.();
    log('TV home: reference backdrop, clock 6:23 PM');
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
    if (!actor.visible || d > 12)
        return;
    const [x, y] = actor.get_transformed_position();
    const n = actor.get_theme_node?.();
    const pad = n ? ['top', 'right', 'bottom', 'left'].map(s => n.get_padding(St.Side[s.toUpperCase()])).join(',') : '';
    log(`DOWN ${' '.repeat(d)}${actor.constructor.name} ${actor.style_class ?? ''} ${Math.round(x - origin[0])},${Math.round(y - origin[1])} ${Math.round(actor.width)}x${Math.round(actor.height)} pad ${pad}${actor.text !== undefined ? ` "${actor.text}"` : ''}${actor instanceof Clutter.Text ? ` layout ${(actor.get_layout().get_extents()[1].width / Pango.SCALE).toFixed(2)}` : ''}`);
    for (const c of actor.get_children())
        dumpDown(c, d + 1, origin);
}

const downAt = name => {
    if (GLib.getenv('DUMP') === 'down') {
        log(`DOWN @${name}`);
        dumpDown(qsBox(), 0);
    }
};
// Nothing of the old Cast UI on the stage (its shelf indicator, its page, their strings or
// glyphs), and no 'cast' role in the panel: Beam replaces it on every posture.
const OLD_CAST = ['Cast', 'Casting', 'Casting stopped', 'Cast Settings', 'Choose a screen', 'Looking for screens…',
    'No screens found', 'TVs and displays on this network appear here as they’re found.'];
function noOldCast(where) {
    const oldParts = [];
    const walk = a => {
        if (a instanceof St.Label && OLD_CAST.includes(a.text) && a.mapped)
            oldParts.push(a.text);
        if (a instanceof St.Icon && a.mapped && a.icon_name?.startsWith('luma-cast'))
            oldParts.push(a.icon_name);
        if (a.mapped && (a.style_class ?? '').match(/\bluma-cast-(indicator|pane|menu)\b/))
            oldParts.push(a.style_class);
        a.get_children().forEach(walk);
    };
    walk(global.stage);
    if (Main.panel.statusArea.cast)
        oldParts.push('panel role cast');
    check(`no old Cast toggle, page or glyph (${POSTURE}, ${where})`, oldParts.length === 0, oldParts.join('|'));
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
    check('Beam tile shown, no Cast tile', !!toggle()?.visible &&
        !(qs()?._cast?.quickSettingsItems ?? []).some(i => i.constructor.name === 'CastToggle'));
    qs().menu.open();
    await wait(400);
    noOldCast('Quick Settings open');
    await closeAll();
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
    downAt('pick-media');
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
    downAt('pick-code');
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
        noOldCast('beaming');
        island().toggleMenu();
        await wait(600);
        const ipage = island().page;
        check('panel above the island has the Now well', ipage._now.actor.visible && !rows(ipage).some(r => r._titleLabel.text === 'Living room TV'));
        if (GLib.getenv('DUMP') === 'panel') {
            for (const a of [island()._menu.actor, island()._menu.box, qs().menu.actor, qsBox()])
            {
                const n = a.get_theme_node(), c = n.get_background_color();
                log(`PANEL ${a.constructor.name} ${a.style_class} bg=${c.red},${c.green},${c.blue},${c.alpha} op=${a.opacity} effects=${a.get_effects().map(e => `${e.constructor.name}:${e.enabled}:${e.radius ?? ''}:${e.saturation ?? ''}:${e.brightness ?? ''}`).join(',')}`);
            }
            dumpDown(island()._menu.box, 0);
            log(`PANEL redirect beam=${island()._menu.actor.offscreen_redirect} qo=${qs().menu._boxPointer?.offscreen_redirect}`);
        }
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
        if (GLib.getenv('DUMP') === 'down')
            dumpDown(lip, 0);
        const undo = onWallpaper(lip);
        await wait(300);
        await shot('island', lip);
        undo();
        noOldCast('beaming');
        await wait(4000);
        check('resting tab after 4 s', lip?._statusClass === 'luma-glide-lip-tab', lip?._statusClass);
        await shot('island-rest', lip);
        page = await openPage();
        check('phone: the page is the drawer', !!toggle().drawer?.actor && page === toggle().page && page !== toggle()._page);
        if (GLib.getenv('DUMP') === 'down')
            dumpDown(toggle().drawer.actor, 0);
        await shot('panel', toggle().drawer?.actor);
        await closeAll();
        check('phone: drawer closed', !toggle().drawer);
    }
    // the receiver ends it: island folds, Quick Options says it once
    await scene('peer-stop');
    await until(() => !B().sender, 3000);
    await wait(400);
    check('island folds', !island()?.visible);
    page = await openPage();
    check('ended line once', page._ended.visible && page._endedLabel.text === 'Living room TV ended Beam', page._endedLabel.text);
    downAt('ended');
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
// What is beamed behind the TV pill: the reference's .tvbeamed with its bar shade, rendered by Chromium at
// 1920x1080 (rig tvhome.mjs: tv-beamed.png), as one full-stage picture under the pill's layer.
function beamedStandIn(pill, file = '/h/tv-beamed.png') {
    if (!pill)
        return null;
    const stop = pill._stop;
    stop?.grab_key_focus();
    if (!GLib.file_test(file, GLib.FileTest.EXISTS)) {
        log(`no stand-in ${file}`);
        return null;
    }
    const [sw, sh] = [global.stage.width, global.stage.height];
    const full = a => a && a.width >= sw && a.height >= sh;
    let under = pill;
    while (under.get_parent() && !full(under.get_parent()))
        under = under.get_parent();
    const standIn = new St.Widget({x: 0, y: 0, width: sw, height: sh,
        style: `background-color: #000; background-image: url("file://${file}"); background-size: ${sw}px ${sh}px;`});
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
        if (GLib.getenv('DUMP') === 'tv' && card) { log(`DOWN @${sceneName}`); dumpDown(card.actor, 0); }
        const undo = POSTURE === 'phone' && card?.actor ? onWallpaper(card.actor) : () => {};
        await wait(POSTURE === 'phone' ? 300 : 0);
        if (GLib.getenv('DUMP') === 'down' && POSTURE === 'phone')
            dumpDown(card.actor, 0);
        await shot(sceneName, card?.actor);
        undo();
        card.buttons[verified ? 1 : 0].emit('clicked', 0);
        await wait(500);
        check(`card gone after answer (${sceneName})`, !Main.lumaBeam.card);
    }
    await until(() => B().incoming?.state === 'active', 3000);
    await wait(500);
    check('receiving pill', POSTURE === 'tv' ? !!Main.lumaBeam.tvPill : !!Main.lumaBeam._pillKey);
    const beamed = POSTURE === 'tv' ? beamedStandIn(Main.lumaBeam.tvPill) : null;
    const pillDump = GLib.getenv('DUMP') === 'tv' && Main.lumaBeam.tvPill;
    if (pillDump) {
        log('DOWN @receiving'); dumpDown(Main.lumaBeam.tvPill, 0);
        log('DOWN @now'); dumpDown(Main.lumaBeam.tvPill.get_parent(), 0);
        for (let a = Main.lumaBeam.tvPill; a; a = a.get_parent())
            log(`PILL ${a.constructor.name} ${a.style_class ?? ''} redirect=${a.offscreen_redirect} op=${a.opacity} effects=${a.get_effects().map(e => `${e.constructor.name}:${e.enabled}:${e.radius ?? ''}:${e.saturation ?? ''}`).join(',')}`);
    }
    await shot('receiving', POSTURE === 'tv' ? Main.lumaBeam.tvPill : null);
    if (pillDump) {
        // A/B: the same frame with the pill's backdrop blur off, to prove the frost draws.
        const blurs = Main.lumaBeam.tvPill.get_effects().filter(e => e instanceof Shell.BlurEffect);
        blurs.forEach(e => (e.enabled = false));
        await wait(300);
        await shot('receiving-noblur', Main.lumaBeam.tvPill);
        blurs.forEach(e => (e.enabled = true));
        // The same A/B on a high-contrast backdrop (6 px black/white stripes): with the frost drawing, the
        // stripes under the pill blur to an even grey; without it they show through the fill.
        const stripes = beamedStandIn(Main.lumaBeam.tvPill, '/h/stripes.png');
        await wait(300);
        await shot('receiving-stripes', Main.lumaBeam.tvPill);
        blurs.forEach(e => (e.enabled = false));
        await wait(300);
        await shot('receiving-stripes-noblur', Main.lumaBeam.tvPill);
        blurs.forEach(e => (e.enabled = true));
        stripes?.destroy();
    }
    noOldCast('receiving');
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
        if (GLib.getenv('DUMP') === 'tv' && Main.lumaBeam.roomSheet) { log('DOWN @room'); dumpDown(Main.lumaBeam.roomSheet.sheet ?? Main.lumaBeam.roomSheet.actor, 0); }
        await shot('room', Main.lumaBeam.roomSheet?.sheet ?? Main.lumaBeam.roomSheet?.actor);
        noOldCast('room code');
        await scene('receiver-off');
        await wait(300);
        check('room sheet leaves', !Main.lumaBeam.roomSheet);
    }
}


// MENUS=1: other popup menus (status area, desktop background) shot twice: the BoxPointer
// offscreen redirect at boxpointer.js's ALWAYS (before 0417) and at NEVER (popupMenu.js in 0417).
async function otherMenus() {
    const list = [];
    const bg = Main.layoutManager._bgManagers?.[0]?.backgroundActor?._backgroundMenu;
    if (bg) list.push(['background', bg]);
    for (const [k, ind] of Object.entries(Main.panel.statusArea)) {
        if (k !== 'quickSettings' && ind?.menu instanceof PopupMenu.PopupMenu && ind.visible)
            list.push([k, ind.menu]);
    }
    // An app's context menu (as the shelf and app grid open it), over a busy part of the wallpaper.
    const src = new St.Widget({x: 300, y: 640, width: 48, height: 48});
    Main.uiGroup.add_child(src);
    const app = Shell.AppSystem.get_default().get_installed().map(i => Shell.AppSystem.get_default().lookup_app(i.get_id())).find(a => a);
    if (app) {
        const am = new AppMenu(src, St.Side.BOTTOM);
        am.setApp(app);
        Main.uiGroup.add_child(am.actor);
        list.push(['app', am]);
    }
    log(`menus ${list.map(m => m[0]).join(' ')}`);
    for (const [k, menu] of list.slice(0, 4)) {
        for (const r of ['always', 'never']) {
            if (k === 'background') Main.layoutManager.setDummyCursorGeometry(Math.round(global.stage.width * 0.25), Math.round(global.stage.height * 0.45), 0, 0);
            menu.open(false);
            await wait(800);
            menu._boxPointer.set_offscreen_redirect(r === 'always' ? Clutter.OffscreenRedirect.ALWAYS : Clutter.OffscreenRedirect.NEVER);
            menu._boxPointer.queue_redraw();
            await wait(600);
            log(`menu ${k} ${r} redirect=${menu._boxPointer.offscreen_redirect} open=${menu.isOpen}`);
            await shot(`menu-${k}-${r}`, menu._boxPointer);
            menu.close(false);
            await wait(500);
        }
    }
}
async function work() {
    setAppearance();
    await setPosture();
    setAppearance();
    tvHomeAsReference();
    await wait(1500);
    log(`stage ${global.stage.width}x${global.stage.height} posture=${POSTURE} mode=${MODE}`);
    if (GLib.getenv('MENUS')) {
        await otherMenus();
        log('RESULT MENUS');
        return;
    }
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
